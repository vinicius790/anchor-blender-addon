"""Webhooks opt-in do Catalog Anchor: avisos de fim de exportação, de lote e de CI.

Propósito
    Enviar uma notificação JSON (``POST``) para um endpoint HTTP(S) quando uma exportação, um
    lote ou uma etapa de CI termina. O envelope é estável (``catalog_anchor.webhook/v1``) e
    pode ser entregue em três formatos: ``generic`` (JSON completo), ``slack`` (``text``) e
    ``discord`` (``content``, sem menções).

Limites e garantias
    * **Opt-in e dry-run por padrão**: ``send_webhook`` só faz rede com ``dry_run=False`` (CLI:
      ``--send``). Nada acontece na importação; o dry-run não exige URL, segredo nem rede.
    * **Sem segredos no payload**: os dados passam por ``scrub_secrets`` (campos sensíveis são
      removidos, padrões de token/JWT/chave privada e a própria URL/chave HMAC são redigidos,
      caminhos absolutos viram apenas o nome do arquivo) e por uma verificação final
      (``assert_no_secret_leaks``) que bloqueia o envio em caso de vazamento.
    * **URL e chave HMAC só por variável de ambiente** (``CATALOG_ANCHOR_WEBHOOK_URL`` /
      ``CATALOG_ANCHOR_WEBHOOK_SECRET`` por padrão): URLs de Slack/Discord contêm um token no
      caminho, por isso a URL nunca aparece em logs, relatórios ou erros (apenas
      ``esquema://host``). ``https`` obrigatório (``http`` só em ``localhost``).
    * **Assinatura HMAC-SHA256 opcional**: ``X-CatalogAnchor-Signature: sha256=<hex>`` sobre
      ``"<timestamp>." + corpo``; ``verify_signature`` implementa a checagem do receptor com
      comparação em tempo constante e janela de tolerância contra *replay*.
    * Timeout por requisição, tamanho máximo do corpo, sem redirecionamentos, resposta do
      servidor jamais ecoada (apenas o código HTTP). ``POST`` só é repetido em 429/503; o
      cabeçalho ``X-CatalogAnchor-Delivery`` permite deduplicar no receptor.
    * Respeita ``bpy.app.online_access`` quando executado no Blender 4.2+.

Códigos de saída da CLI (``python -m catalog_anchor.integrations.webhook --help``)
    0 sucesso (dry-run válido ou entrega 2xx) · 1 payload bloqueado (vazamento, tamanho, dados
    inválidos) · 2 uso inválido · 3 configuração inválida (URL, segredo) · 4 falha remota
    (HTTP não 2xx, rede).
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..core.report import Issue, IssueLevel
from . import (
    USER_AGENT,
    HttpRequest,
    HttpTransport,
    IntegrationConfigError,
    IntegrationError,
    RetryPolicy,
    SecretLeakError,
    SecretValue,
    UrllibTransport,
    _package_version,
    assert_no_secret_leaks,
    canonical_json_bytes,
    load_json_document,
    load_json_object,
    redact_text,
    redact_url,
    require_online_access,
    scrub_secrets,
    secret_from_env,
    send_with_retries,
    utc_timestamp,
    validate_endpoint_url,
    write_json_atomic,
)

_LOG = logging.getLogger(__name__)

DEFAULT_URL_ENV = "CATALOG_ANCHOR_WEBHOOK_URL"
DEFAULT_SECRET_ENV = "CATALOG_ANCHOR_WEBHOOK_SECRET"
PAYLOAD_SCHEMA = "catalog_anchor.webhook/v1"
REPORT_SCHEMA = "catalog_anchor.webhook_report/v1"

SIGNATURE_HEADER = "X-CatalogAnchor-Signature"
TIMESTAMP_HEADER = "X-CatalogAnchor-Timestamp"
EVENT_HEADER = "X-CatalogAnchor-Event"
DELIVERY_HEADER = "X-CatalogAnchor-Delivery"
SIGNATURE_PREFIX = "sha256="

EVENT_EXPORT_COMPLETED = "export.completed"
EVENT_EXPORT_FAILED = "export.failed"
EVENT_BATCH_COMPLETED = "batch.completed"
EVENT_CI_COMPLETED = "ci.completed"
EVENT_TEST_PING = "test.ping"
EVENTS: tuple[str, ...] = (
    EVENT_EXPORT_COMPLETED, EVENT_EXPORT_FAILED, EVENT_BATCH_COMPLETED, EVENT_CI_COMPLETED, EVENT_TEST_PING,
)
FORMAT_GENERIC = "generic"
FORMAT_SLACK = "slack"
FORMAT_DISCORD = "discord"
PAYLOAD_FORMATS: tuple[str, ...] = (FORMAT_GENERIC, FORMAT_SLACK, FORMAT_DISCORD)

DEFAULT_TIMEOUT_S = 10.0
MAX_TIMEOUT_S = 120.0
DEFAULT_MAX_PAYLOAD_BYTES = 256 * 1024
MAX_PAYLOAD_BYTES_LIMIT = 4 * 1024 * 1024
DEFAULT_SIGNATURE_TOLERANCE_S = 300
MAX_BATCH_ITEMS = 100
MAX_ERROR_CODES = 20
MAX_FILES = 50
MAX_TEXT_CHARS = 1000
SLACK_TEXT_LIMIT = 3000
DISCORD_CONTENT_LIMIT = 2000
#: Respostas do receptor são descartadas; este limite só protege a leitura em memória.
MAX_RESPONSE_BYTES = 64 * 1024

EXIT_OK = 0
EXIT_BLOCKED = 1
EXIT_USAGE = 2
EXIT_CONFIG = 3
EXIT_REMOTE = 4

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")
#: Endpoint fictício usado só para montar o corpo em dry-run sem URL configurada.
_PLACEHOLDER_URL = "https://webhook.invalid/dry-run"


# --------------------------------------------------------------------------- erros


class WebhookError(IntegrationError):
    """Erro base dos webhooks."""

    default_code = "WEBHOOK_ERROR"


class WebhookConfigError(WebhookError, IntegrationConfigError):
    """Configuração inválida (URL, formato, limites, nomes de variável)."""

    default_code = "WEBHOOK_CONFIG_INVALID"


class WebhookPayloadError(WebhookError):
    """Dados do evento inválidos ou grandes demais."""

    default_code = "WEBHOOK_PAYLOAD_INVALID"


# --------------------------------------------------------------------------- configuração


def _env_name(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or _ENV_NAME.fullmatch(value) is None:
        raise WebhookConfigError(f"{field_name} deve ser o NOME de uma variável de ambiente; recebido: {value!r}.")
    return value


@dataclass(frozen=True)
class WebhookConfig:
    """Destino e política de entrega.

    Attributes:
        url: URL do endpoint (``https``; ``http`` só em ``localhost`` ou com
            ``allow_insecure_http``). Fica fora do ``repr`` (pode conter token no caminho).
        secret_env: Nome da variável com a chave HMAC; ``None`` envia sem assinatura.
        payload_format: ``generic``, ``slack`` ou ``discord``.
        timeout_s: Timeout por requisição, em (0, 120].
        retry: Política de novas tentativas (``POST`` repete apenas em 429/503).
        allow_insecure_http: Permite ``http://`` fora de loopback (rede confiável).
        max_payload_bytes: Teto do corpo serializado.
        redact_local_paths: Reduz caminhos absolutos ao nome do arquivo (privacidade).

    Raises:
        WebhookConfigError: Qualquer valor inválido.
    """

    url: str = field(repr=False)
    secret_env: str | None = None
    payload_format: str = FORMAT_GENERIC
    timeout_s: float = DEFAULT_TIMEOUT_S
    retry: RetryPolicy = field(default_factory=lambda: RetryPolicy(max_retries=2, backoff_base_s=0.5, backoff_max_s=10.0))
    allow_insecure_http: bool = False
    max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES
    redact_local_paths: bool = True

    def __post_init__(self) -> None:
        try:
            normalized = validate_endpoint_url(self.url, allow_insecure_http=bool(self.allow_insecure_http), purpose="webhook")
        except IntegrationConfigError as exc:
            raise WebhookConfigError(str(exc), code=exc.code) from exc
        object.__setattr__(self, "url", normalized)
        if self.secret_env is not None:
            _env_name(self.secret_env, "secret_env")
        if self.payload_format not in PAYLOAD_FORMATS:
            raise WebhookConfigError(f"payload_format deve ser um de {', '.join(PAYLOAD_FORMATS)}; recebido: {self.payload_format!r}.")
        if isinstance(self.timeout_s, bool) or not isinstance(self.timeout_s, (int, float)) or not 0 < self.timeout_s <= MAX_TIMEOUT_S:
            raise WebhookConfigError(f"timeout_s deve estar em (0, {MAX_TIMEOUT_S:g}]; recebido: {self.timeout_s!r}.")
        if not isinstance(self.retry, RetryPolicy):
            raise WebhookConfigError("retry deve ser um RetryPolicy.")
        if (
            isinstance(self.max_payload_bytes, bool)
            or not isinstance(self.max_payload_bytes, int)
            or not 1024 <= self.max_payload_bytes <= MAX_PAYLOAD_BYTES_LIMIT
        ):
            raise WebhookConfigError(f"max_payload_bytes deve estar entre 1024 e {MAX_PAYLOAD_BYTES_LIMIT}.")

    @classmethod
    def from_environment(
        cls, *, url_env: str = DEFAULT_URL_ENV, environ: Mapping[str, str] | None = None, **kwargs: Any,
    ) -> WebhookConfig:
        """Cria a configuração lendo a URL de ``url_env``.

        Raises:
            WebhookConfigError: Variável ausente/vazia (``WEBHOOK_URL_MISSING``) ou inválida.
        """
        _env_name(url_env, "url_env")
        try:
            secret = secret_from_env(url_env, environ=environ, required=True, purpose="URL do webhook")
        except IntegrationConfigError as exc:
            raise WebhookConfigError(str(exc), code="WEBHOOK_URL_MISSING") from exc
        assert secret is not None
        return cls(url=secret.reveal(), **kwargs)


# --------------------------------------------------------------------------- assinatura


def sign_body(secret: SecretValue, body: bytes, timestamp: int) -> str:
    """Assinatura ``sha256=<hex>`` de ``f"{timestamp}." + body`` com HMAC-SHA256.

    Args:
        secret: Chave HMAC.
        body: Corpo exato enviado.
        timestamp: Segundos Unix (o mesmo valor do cabeçalho ``X-CatalogAnchor-Timestamp``).
    """
    digest = hmac.new(secret.reveal().encode("utf-8"), f"{int(timestamp)}.".encode("ascii") + body, hashlib.sha256)
    return SIGNATURE_PREFIX + digest.hexdigest()


def verify_signature(
    secret: SecretValue,
    body: bytes,
    *,
    timestamp: str | int,
    signature: str,
    tolerance_s: float = DEFAULT_SIGNATURE_TOLERANCE_S,
    now: float | None = None,
) -> bool:
    """Valida assinatura e idade da requisição (lado receptor).

    Returns:
        ``True`` somente se o timestamp é inteiro, está dentro de ``tolerance_s`` do relógio
        e a assinatura confere (comparação em tempo constante). Nunca lança em entrada hostil.
    """
    text = str(timestamp).strip()
    # Somente dígitos ASCII: ``int()`` aceitaria sublinhados, sinais e dígitos Unicode (``"1_0"``, ``"٣"``).
    if not re.fullmatch(r"\d{1,15}", text, re.ASCII):
        return False
    moment = int(text)
    reference = time.time() if now is None else now
    try:
        if not abs(reference - moment) <= tolerance_s:  # também falha fechado quando a tolerância é NaN
            return False
    except (OverflowError, TypeError):
        return False
    expected = sign_body(secret, body, moment)
    return hmac.compare_digest(expected.encode("ascii"), str(signature).strip().encode("utf-8", errors="replace"))


# --------------------------------------------------------------------------- resumos de eventos


def _short(value: Any, limit: int = MAX_TEXT_CHARS) -> str:
    text = value if isinstance(value, str) else ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _issue_codes(items: Any) -> list[str]:
    codes = {item["code"] for item in items if isinstance(item, Mapping) and isinstance(item.get("code"), str)} if isinstance(items, list) else set()
    return sorted(codes)[:MAX_ERROR_CODES]


def _file_name(value: Any) -> str:
    return re.split(r"[\\/]", value.rstrip("\\/"))[-1] if isinstance(value, str) and value else ""


def summarize_export_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Resumo seguro de ``ExportResult.to_dict()``: sem caminhos absolutos nem mensagens de issue.

    Args:
        result: Dicionário do resultado de exportação.

    Returns:
        ``success``, ``status``, ``target``, ``profile``, nomes de arquivos, contagens e códigos
        de issue (ordenados, limitados).

    Raises:
        WebhookPayloadError: ``result`` não é objeto.
    """
    if not isinstance(result, Mapping):
        raise WebhookPayloadError("O resultado da exportação deve ser um objeto JSON.")
    files = result.get("output_files") if isinstance(result.get("output_files"), list) else []
    errors = result.get("errors") if isinstance(result.get("errors"), list) else []
    warnings = result.get("warnings") if isinstance(result.get("warnings"), list) else []
    return {
        "success": bool(result.get("success")),
        "status": _short(result.get("status"), 40),
        "target": _short(result.get("target"), 60),
        "profile": _short(result.get("profile"), 60),
        "output_files": [name for name in (_file_name(item) for item in files[:MAX_FILES]) if name],
        "manifest": _file_name(result.get("manifest_path")),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "error_codes": _issue_codes(errors),
        "warning_codes": _issue_codes(warnings),
        "message": _short(result.get("message"), 300),
    }


def summarize_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Resumo seguro de um manifesto v3: asset, destino, verificação e arquivos (nome/tamanho/hash).

    Raises:
        WebhookPayloadError: ``manifest`` não é objeto.
    """
    if not isinstance(manifest, Mapping):
        raise WebhookPayloadError("O manifesto deve ser um objeto JSON.")
    asset = manifest.get("asset") if isinstance(manifest.get("asset"), Mapping) else {}
    export = manifest.get("export") if isinstance(manifest.get("export"), Mapping) else {}
    verification = export.get("verification") if isinstance(export.get("verification"), Mapping) else {}
    entries = export.get("output_files") if isinstance(export.get("output_files"), list) else []
    files: list[dict[str, Any]] = []
    for entry in entries[:MAX_FILES]:
        if not isinstance(entry, Mapping):
            continue
        digest = entry.get("sha256")
        size = entry.get("size_bytes")
        files.append({
            "name": _file_name(entry.get("path")),
            "format": _short(entry.get("format"), 20),
            "size_bytes": size if isinstance(size, int) and not isinstance(size, bool) else None,
            "sha256": digest if isinstance(digest, str) and _SHA256_HEX.fullmatch(digest) else None,
        })
    return {
        "asset": {"id": _short(asset.get("id"), 80), "name": _short(asset.get("name"), 200)},
        "status": _short(export.get("status"), 40),
        "target": _short(export.get("target"), 60),
        "profile": _short(export.get("profile"), 60),
        "format": _short(export.get("format"), 20),
        "verification_level": _short(verification.get("level"), 60),
        "external_validator": _short(verification.get("external_validator"), 60) or "not_run",
        "blender_version": _short(export.get("blender_version"), 60),
        "addon_version": _short(export.get("addon_version"), 40),
        "files": files,
    }


def summarize_batch(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Resumo de um lote: totais e, por item, destino/status/sucesso/códigos de erro.

    Args:
        results: Lista de ``ExportResult.to_dict()``.

    Raises:
        WebhookPayloadError: Item que não é objeto.
    """
    items: list[dict[str, Any]] = []
    succeeded = failed = 0
    for index, result in enumerate(results):
        if not isinstance(result, Mapping):
            raise WebhookPayloadError(f"O item {index} do lote deve ser um objeto JSON.")
        summary = summarize_export_result(result)
        succeeded += 1 if summary["success"] else 0
        failed += 0 if summary["success"] else 1
        if len(items) < MAX_BATCH_ITEMS:
            items.append({key: summary[key] for key in ("target", "status", "success", "error_count", "error_codes", "output_files")})
    return {
        "total": succeeded + failed, "succeeded": succeeded, "failed": failed,
        "items": items, "truncated": succeeded + failed > len(items),
    }


def summarize_ci(*, passed: bool, job: str = "", ref: str = "", run_url: str = "", summary: str = "") -> dict[str, Any]:
    """Dados de um evento ``ci.completed`` (apenas campos de texto curtos e conhecidos).

    ``run_url`` é reduzida a ``esquema://host/caminho`` sem query/fragmento (tokens costumam ir
    na query) e deve ser http(s).

    Raises:
        WebhookPayloadError: ``run_url`` com esquema inválido ou credenciais.
    """
    clean_url = ""
    if run_url:
        try:
            clean_url = validate_endpoint_url(run_url.split("#", 1)[0].split("?", 1)[0], allow_insecure_http=True, purpose="run_url")
        except IntegrationConfigError as exc:
            raise WebhookPayloadError(f"run_url inválida: {exc}") from exc
    return {
        "passed": bool(passed), "job": _short(job, 120), "ref": _short(ref, 200), "run_url": clean_url,
        "summary": _short(summary, 500),
    }


def render_message(event: str, data: Mapping[str, Any]) -> str:
    """Texto curto em pt-BR para ``slack``/``discord`` (sem markup perigoso; não inclui URLs de segredo)."""
    if event in (EVENT_EXPORT_COMPLETED, EVENT_EXPORT_FAILED):
        name = _short(
            (data.get("asset") or {}).get("name") if isinstance(data.get("asset"), Mapping) else data.get("target"), 120
        ) or "exportação"
        state = "concluída" if event == EVENT_EXPORT_COMPLETED else "FALHOU"
        files = data.get("files") if isinstance(data.get("files"), list) else data.get("output_files")
        count = len(files) if isinstance(files, list) else 0
        extra = f" — {data['error_count']} erro(s)" if data.get("error_count") else ""
        return f"Catalog Anchor: exportação de {name} {state} ({data.get('target') or '?'}, {count} arquivo(s)){extra}."
    if event == EVENT_BATCH_COMPLETED:
        return (
            f"Catalog Anchor: lote finalizado — {data.get('succeeded', 0)} de {data.get('total', 0)} "
            f"exportação(ões) com sucesso, {data.get('failed', 0)} com falha."
        )
    if event == EVENT_CI_COMPLETED:
        state = "passou" if data.get("passed") else "FALHOU"
        job = f" ({data['job']})" if data.get("job") else ""
        ref = f" em {data['ref']}" if data.get("ref") else ""
        return f"Catalog Anchor CI{job}{ref}: {state}." + (f" {data['summary']}" if data.get("summary") else "")
    return "Catalog Anchor: teste de webhook (test.ping) recebido."


# --------------------------------------------------------------------------- payload


def build_payload(
    event: str,
    data: Mapping[str, Any],
    *,
    secrets: Sequence[SecretValue | str | None] = (),
    redact_local_paths: bool = True,
    clock: Callable[[], float] = time.time,
    delivery_id: str | None = None,
) -> dict[str, Any]:
    """Envelope ``catalog_anchor.webhook/v1`` já higienizado e verificado.

    Args:
        event: Um item de ``EVENTS``.
        data: Dados do evento (use os ``summarize_*``).
        secrets: Segredos conhecidos (URL, chave HMAC) cuja presença é proibida.
        redact_local_paths: Reduz caminhos absolutos ao nome do arquivo.
        clock: Relógio (injetável para determinismo).
        delivery_id: Identificador da entrega; padrão UUID4.

    Returns:
        Dicionário JSON-compatível.

    Raises:
        WebhookPayloadError: Evento desconhecido, dados não objeto/serializáveis.
        SecretLeakError: Restou algo com aparência de segredo após a higienização.
    """
    if event not in EVENTS:
        raise WebhookPayloadError(f"Evento desconhecido: {event!r} (válidos: {', '.join(EVENTS)}).", code="WEBHOOK_EVENT_UNKNOWN")
    if not isinstance(data, Mapping):
        raise WebhookPayloadError("Os dados do evento devem ser um objeto.")
    try:
        clean = scrub_secrets(dict(data), secrets=secrets, redact_local_paths=redact_local_paths)
    except IntegrationError as exc:
        raise WebhookPayloadError(f"Dados do evento inválidos: {exc}") from exc
    payload = {
        "schema": PAYLOAD_SCHEMA,
        "event": event,
        "delivery_id": delivery_id or uuid.uuid4().hex,
        "created_at": utc_timestamp(clock),
        "source": {"application": "catalog-anchor", "version": _package_version()},
        "data": clean,
    }
    assert_no_secret_leaks(payload, secrets=secrets, context="payload do webhook")
    return payload


def _escape_slack(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_body(payload: Mapping[str, Any], payload_format: str) -> dict[str, Any]:
    """Converte o envelope para o corpo do formato escolhido.

    ``slack`` → ``{"text"}`` com ``&<>`` escapados; ``discord`` → ``{"content",
    "allowed_mentions": {"parse": []}}`` (menções neutralizadas); ``generic`` → o envelope.

    Raises:
        WebhookConfigError: Formato desconhecido.
    """
    if payload_format == FORMAT_GENERIC:
        return dict(payload)
    message = render_message(str(payload.get("event")), payload.get("data") if isinstance(payload.get("data"), Mapping) else {})
    if payload_format == FORMAT_SLACK:
        return {"text": _escape_slack(message)[:SLACK_TEXT_LIMIT]}
    if payload_format == FORMAT_DISCORD:
        return {"content": message.replace("@", "@​")[:DISCORD_CONTENT_LIMIT], "allowed_mentions": {"parse": []}}
    raise WebhookConfigError(f"Formato de payload desconhecido: {payload_format!r}.")


# --------------------------------------------------------------------------- envio


@dataclass(frozen=True)
class WebhookReport:
    """Resultado de um envio (ou dry-run). Nunca contém a URL completa, a chave nem a resposta do servidor."""

    dry_run: bool
    ok: bool
    event: str
    delivery_id: str
    endpoint: str
    payload_format: str
    signed: bool
    attempts: int = 0
    status_code: int | None = None
    payload_bytes: int = 0
    issues: tuple[Issue, ...] = ()
    body: Mapping[str, Any] | None = None

    @property
    def errors(self) -> list[Issue]:
        """Issues de nível erro."""
        return [issue for issue in self.issues if issue.level is IssueLevel.ERROR]

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável (o corpo só aparece em dry-run, já higienizado)."""
        return {
            "schema": REPORT_SCHEMA, "dry_run": self.dry_run, "ok": self.ok, "event": self.event,
            "delivery_id": self.delivery_id, "endpoint": self.endpoint, "payload_format": self.payload_format,
            "signed": self.signed, "attempts": self.attempts, "status_code": self.status_code,
            "payload_bytes": self.payload_bytes, "issues": [issue.to_dict() for issue in self.issues],
            "body": dict(self.body) if self.body is not None else None,
        }


def send_webhook(
    config: WebhookConfig,
    event: str,
    data: Mapping[str, Any],
    *,
    dry_run: bool = True,
    environ: Mapping[str, str] | None = None,
    transport: HttpTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    delivery_id: str | None = None,
    bpy_module: Any | None = None,
) -> WebhookReport:
    """Monta o payload e, com ``dry_run=False``, entrega-o por ``POST``.

    Códigos de issue: ``WEBHOOK_SECRET_MISSING``, ``WEBHOOK_PAYLOAD_TOO_LARGE``,
    ``WEBHOOK_HTTP_ERROR``, ``WEBHOOK_REDIRECT_REFUSED``, ``WEBHOOK_RATE_LIMITED`` e os códigos
    de ``IntegrationError`` (``TRANSPORT_ERROR``, ``NETWORK_DISABLED``...).

    Args:
        config: Destino e política.
        event: Um item de ``EVENTS``.
        data: Dados do evento (use ``summarize_*``).
        dry_run: ``True`` (padrão) só monta e devolve o corpo, sem rede.
        environ: Ambiente alternativo para ler a chave HMAC.
        transport: Transporte injetável (testes).
        sleep: Espera entre tentativas.
        clock: Relógio (timestamp assinado e ``created_at``).
        delivery_id: Identificador fixo da entrega (testes/reenvio idempotente).
        bpy_module: Para checar ``online_access``.

    Returns:
        ``WebhookReport``; ``ok`` é ``False`` quando houve erro de entrega ou de configuração.

    Raises:
        WebhookConfigError: ``config`` de tipo errado.
        WebhookPayloadError: Evento desconhecido ou dados inválidos.
        SecretLeakError: O payload conteria segredo (envio bloqueado; nada sai da máquina).
    """
    if not isinstance(config, WebhookConfig):
        raise WebhookConfigError("config deve ser WebhookConfig.")
    environment = os.environ if environ is None else environ
    secret = secret_from_env(config.secret_env, environ=environment) if config.secret_env else None
    guarded: list[SecretValue | str | None] = [SecretValue(config.url), secret]
    payload = build_payload(
        event, data, secrets=guarded, redact_local_paths=config.redact_local_paths, clock=clock, delivery_id=delivery_id,
    )
    body = format_body(payload, config.payload_format)
    assert_no_secret_leaks(body, secrets=guarded, context="corpo do webhook")
    raw = canonical_json_bytes(body)
    base: dict[str, Any] = {
        "dry_run": dry_run, "event": event, "delivery_id": payload["delivery_id"], "endpoint": redact_url(config.url),
        "payload_format": config.payload_format, "payload_bytes": len(raw),
    }
    issues: list[Issue] = []
    if len(raw) > config.max_payload_bytes:
        issues.append(Issue(
            IssueLevel.ERROR, "WEBHOOK_PAYLOAD_TOO_LARGE",
            f"O corpo tem {len(raw)} bytes; o limite é {config.max_payload_bytes}. Reduza os dados do evento.", "body",
        ))
        return WebhookReport(ok=False, signed=secret is not None, issues=tuple(issues), body=None if not dry_run else body, **base)
    if config.secret_env and secret is None:
        level = IssueLevel.WARNING if dry_run else IssueLevel.ERROR
        issues.append(Issue(
            level, "WEBHOOK_SECRET_MISSING",
            f"{config.secret_env} não está definida; o envio assinado exige a chave HMAC nessa variável.", "secret_env",
        ))
        if not dry_run:
            return WebhookReport(ok=False, signed=False, issues=tuple(issues), **base)
    if dry_run:
        return WebhookReport(ok=not any(i.level is IssueLevel.ERROR for i in issues), signed=secret is not None,
                             issues=tuple(issues), body=body, **base)

    timestamp = int(clock())
    headers = {
        "Content-Type": "application/json; charset=utf-8", "Accept": "*/*", "User-Agent": USER_AGENT,
        EVENT_HEADER: event, DELIVERY_HEADER: payload["delivery_id"], TIMESTAMP_HEADER: str(timestamp),
    }
    if secret is not None:
        headers[SIGNATURE_HEADER] = sign_body(secret, raw, timestamp)
    request = HttpRequest(method="POST", url=config.url, headers=headers, body=raw, timeout_s=float(config.timeout_s))
    try:
        require_online_access(purpose="Envio de webhook", bpy_module=bpy_module)
        outcome = send_with_retries(
            transport or UrllibTransport(max_response_bytes=MAX_RESPONSE_BYTES, truncate_oversize=True),
            request, policy=config.retry, sleep=sleep, now=clock,
        )
    except IntegrationError as exc:
        message = redact_text(str(exc), guarded)
        issues.append(Issue(IssueLevel.ERROR, exc.code, message, "endpoint"))
        return WebhookReport(ok=False, signed=secret is not None, issues=tuple(issues), **base)
    status = outcome.response.status
    if outcome.response.ok:
        return WebhookReport(ok=True, signed=secret is not None, attempts=outcome.attempts, status_code=status,
                             issues=tuple(issues), **base)
    if 300 <= status < 400:
        code, text = "WEBHOOK_REDIRECT_REFUSED", "Redirecionamento recusado; configure a URL final do webhook."
    elif status == 429:
        code, text = "WEBHOOK_RATE_LIMITED", "O receptor limitou a taxa (HTTP 429) mesmo após novas tentativas."
    else:
        code, text = "WEBHOOK_HTTP_ERROR", f"O receptor respondeu HTTP {status}."
    issues.append(Issue(IssueLevel.ERROR, code, f"{text} (HTTP {status}, {outcome.attempts} tentativa(s)).", "endpoint"))
    return WebhookReport(ok=False, signed=secret is not None, attempts=outcome.attempts, status_code=status,
                         issues=tuple(issues), **base)


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    """Parser da CLI (``--help`` documenta fontes de dados e códigos de saída)."""
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.integrations.webhook",
        description="Envia uma notificação JSON (webhook) sobre exportação, lote ou CI. Dry-run por padrão; use --send.",
        epilog=(
            f"URL: variável {DEFAULT_URL_ENV} (ou --url-env). Chave HMAC opcional: --secret-env {DEFAULT_SECRET_ENV}. "
            "Códigos de saída: 0 ok; 1 payload bloqueado; 2 uso inválido; 3 configuração inválida; 4 falha remota."
        ),
    )
    parser.add_argument("--event", choices=("auto", *EVENTS), default="auto",
                        help="Evento (auto: export.completed/failed conforme o resultado/manifesto)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--manifest", help="Manifesto *.catalog.json (evento export.*)")
    source.add_argument("--result", help="JSON de ExportResult (evento export.*)")
    source.add_argument("--batch", help="JSON com lista de ExportResult (ou {\"results\": [...]}) (evento batch.completed)")
    parser.add_argument("--ci-passed", choices=("true", "false"), help="Resultado do CI (evento ci.completed)")
    parser.add_argument("--job", default="", help="Nome do job de CI")
    parser.add_argument("--ref", default="", help="Branch/tag/commit do CI")
    parser.add_argument("--run-url", default="", help="Link da execução de CI (query/fragmento são descartados)")
    parser.add_argument("--summary", default="", help="Resumo curto do CI")
    parser.add_argument("--url-env", default=DEFAULT_URL_ENV, help="Variável de ambiente com a URL do webhook")
    parser.add_argument("--secret-env", default=None, help="Variável de ambiente com a chave HMAC (habilita assinatura)")
    parser.add_argument("--format", dest="payload_format", choices=PAYLOAD_FORMATS, default=FORMAT_GENERIC, help="Formato do corpo")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Timeout por requisição (s)")
    parser.add_argument("--retries", type=int, default=2, help="Novas tentativas em 429/503 (0–10)")
    parser.add_argument("--keep-local-paths", action="store_true", help="Não reduz caminhos absolutos ao nome do arquivo")
    parser.add_argument("--allow-insecure-http", action="store_true", help="Permite http:// fora de localhost")
    parser.add_argument("--send", action="store_true", help="Envia de fato (sem isso, apenas mostra o corpo)")
    parser.add_argument("--json", action="store_true", help="Imprime o relatório JSON em stdout")
    parser.add_argument("--report", default=None, help="Grava o relatório JSON (escrita atômica)")
    parser.add_argument("--verbose", action="store_true", help="Logs detalhados em stderr")
    return parser


def _load_event(args: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    event = args.event
    if args.manifest:
        manifest = load_json_object(args.manifest, what="manifesto")
        data = summarize_manifest(manifest)
        if event == "auto":
            event = EVENT_EXPORT_COMPLETED if data["status"] == "verified" else EVENT_EXPORT_FAILED
        return event, data
    if args.result:
        result = load_json_object(args.result, what="resultado de exportação")
        data = summarize_export_result(result)
        if event == "auto":
            event = EVENT_EXPORT_COMPLETED if data["success"] else EVENT_EXPORT_FAILED
        return event, data
    if args.batch:
        raw = load_json_document(args.batch, what="lote")
        items = raw.get("results") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise WebhookPayloadError("O lote deve ser uma lista de resultados ou um objeto com a chave 'results'.")
        return (EVENT_BATCH_COMPLETED if event == "auto" else event), summarize_batch(items)
    if event in ("auto", EVENT_CI_COMPLETED) and (args.ci_passed is not None or event == EVENT_CI_COMPLETED):
        if args.ci_passed is None:
            raise WebhookPayloadError("O evento ci.completed exige --ci-passed true|false.")
        data = summarize_ci(passed=args.ci_passed == "true", job=args.job, ref=args.ref, run_url=args.run_url, summary=args.summary)
        return (EVENT_CI_COMPLETED if event == "auto" else event), data
    if event in ("auto", EVENT_TEST_PING):
        return EVENT_TEST_PING, {"message": "ping"}
    raise WebhookPayloadError(f"O evento {event} exige --manifest, --result, --batch ou --ci-passed.")


def _print_human(report: WebhookReport, stream: Any) -> None:
    mode = "DRY-RUN" if report.dry_run else "ENVIO"
    print(f"[{mode}] {'OK' if report.ok else 'FALHOU'} — {report.event} → {report.endpoint} "
          f"(formato {report.payload_format}, {'assinado' if report.signed else 'sem assinatura'}, {report.payload_bytes} B)", file=stream)
    if report.status_code is not None:
        print(f"  HTTP {report.status_code} após {report.attempts} tentativa(s)", file=stream)
    for issue in report.issues:
        print(f"  {issue.level.value.upper()} {issue.code} {issue.path}: {issue.message}", file=stream)
    if report.dry_run and report.body is not None:
        print(json.dumps(report.body, ensure_ascii=False, indent=2, sort_keys=True), file=stream)


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None,
         transport: HttpTransport | None = None) -> int:
    """Ponto de entrada da CLI; retorna o código de saída documentado no módulo."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, stream=sys.stderr,
                        format="%(levelname)s %(name)s: %(message)s")
    env = dict(os.environ) if environ is None else dict(environ)
    try:
        event, data = _load_event(args)
        common: dict[str, Any] = {
            "secret_env": args.secret_env, "payload_format": args.payload_format, "timeout_s": args.timeout,
            "retry": RetryPolicy(max_retries=args.retries, backoff_base_s=0.5, backoff_max_s=10.0),
            "allow_insecure_http": args.allow_insecure_http, "redact_local_paths": not args.keep_local_paths,
        }
        if args.send or env.get(args.url_env, "").strip():
            config = WebhookConfig.from_environment(url_env=args.url_env, environ=env, **common)
        else:  # dry-run sem URL: usa um endpoint fictício apenas para montar o corpo
            config = WebhookConfig(url=_PLACEHOLDER_URL, **common)
        report = send_webhook(config, event, data, dry_run=not args.send, environ=env, transport=transport)
        if not args.send and config.url == _PLACEHOLDER_URL:
            report = replace(report, endpoint="(URL não configurada)")
    except SecretLeakError as exc:
        print(f"ERRO [{exc.code}]: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    except WebhookPayloadError as exc:
        print(f"ERRO [{exc.code}]: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    except IntegrationError as exc:
        print(f"ERRO [{exc.code}]: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    if args.report:
        try:
            write_json_atomic(args.report, report.to_dict())
        except IntegrationError as exc:
            print(f"ERRO [{exc.code}]: {exc}", file=sys.stderr)
            return EXIT_CONFIG
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_human(report, sys.stdout)
    if report.ok:
        return EXIT_OK
    codes = {issue.code for issue in report.errors}
    if codes & {"WEBHOOK_SECRET_MISSING", "NETWORK_DISABLED"}:
        return EXIT_CONFIG
    if codes & {"WEBHOOK_PAYLOAD_TOO_LARGE"}:
        return EXIT_BLOCKED
    return EXIT_REMOTE


__all__ = [
    "DEFAULT_SECRET_ENV", "DEFAULT_URL_ENV", "DELIVERY_HEADER", "EVENTS", "EVENT_BATCH_COMPLETED", "EVENT_CI_COMPLETED",
    "EVENT_EXPORT_COMPLETED", "EVENT_EXPORT_FAILED", "EVENT_HEADER", "EVENT_TEST_PING", "EXIT_BLOCKED", "EXIT_CONFIG",
    "EXIT_OK", "EXIT_REMOTE", "EXIT_USAGE", "FORMAT_DISCORD", "FORMAT_GENERIC", "FORMAT_SLACK", "PAYLOAD_FORMATS",
    "PAYLOAD_SCHEMA", "REPORT_SCHEMA", "SIGNATURE_HEADER", "TIMESTAMP_HEADER", "WebhookConfig", "WebhookConfigError",
    "WebhookError", "WebhookPayloadError", "WebhookReport", "build_parser", "build_payload", "format_body", "main",
    "render_message", "send_webhook", "sign_body", "summarize_batch", "summarize_ci", "summarize_export_result",
    "summarize_manifest", "verify_signature",
]


if __name__ == "__main__":  # pragma: no cover - execução direta
    raise SystemExit(main())
