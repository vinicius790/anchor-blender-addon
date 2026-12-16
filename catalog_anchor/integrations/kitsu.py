"""Publicador Kitsu/Zou opt-in: manifesto Catalog Anchor → working/output/preview files + comentário.

Propósito
    Registrar no Kitsu (API Zou) o resultado de uma exportação verificada, a partir do
    manifesto v3/v3.x gravado ao lado dos arquivos exportados:

    * ``working_file`` (opcional) — referência ao ``.blend`` de origem na tarefa;
    * ``output_file`` — um por arquivo de ``export.output_files`` (tamanho e SHA-256 vão em
      ``data.catalog_anchor``; o caminho é calculado pela árvore de arquivos do Kitsu);
    * comentário na tarefa — resumo determinístico do manifesto, com troca de status opcional;
    * ``preview_file`` (opcional) — GLB/FBX/glTF/imagem anexado ao comentário.

Rotas Zou utilizadas (conferidas no código-fonte do Zou; base ``https://servidor/api``)
    ``GET /auth/authenticated`` · ``GET /data/tasks/<task_id>`` · ``GET /data/task-status`` ·
    ``GET /data/softwares`` · ``GET /data/output-types`` ·
    ``POST /data/tasks/<task_id>/working-files/new`` · ``PUT /data/working-files/<id>`` ·
    ``POST /data/entities/<entity_id>/output-files/new`` · ``PUT /data/output-files/<id>`` ·
    ``POST /actions/tasks/<task_id>/comment`` ·
    ``POST /actions/tasks/<task_id>/comments/<comment_id>/add-preview`` ·
    ``POST /pictures/preview-files/<preview_file_id>`` (multipart, campo ``file``).
    Coleções aceitam ``?page=N`` e devolvem ``{data, nb_pages, ...}``; listas simples também
    são aceitas.

Limites e garantias
    * **Opt-in**: ``publish_manifest`` é *dry-run* por padrão; a CLI só envia com ``--publish``.
    * O token JWT vem **somente** da variável de ambiente (``CATALOG_ANCHOR_KITSU_TOKEN`` por
      padrão), fica em ``SecretValue`` e é redigido de qualquer mensagem; relatórios passam por
      verificação de vazamento antes de serem devolvidos.
    * Caminhos vindos do manifesto ficam confinados à pasta do manifesto; hashes e tamanhos são
      conferidos antes do envio; uploads têm limite de tamanho e são transmitidos em blocos.
    * Sem *rollback* automático: em falha parcial o relatório lista os IDs já criados para
      revisão manual (apagar no Kitsu é destrutivo e fica a critério do usuário).
    * Criar ``working_file`` atribui a tarefa ao usuário do token (comportamento do Zou).
    * POST não é repetido após falha de transporte (evita duplicatas); apenas em 429/503.

Códigos de saída da CLI (``python -m catalog_anchor.integrations.kitsu --help``)
    0 sucesso (plano válido ou publicação concluída) · 1 manifesto com problemas bloqueantes ·
    2 uso inválido · 3 configuração/entrada inválida (URL, token, manifesto ilegível) ·
    4 falha remota durante a publicação (HTTP/rede; pode haver publicação parcial).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import mimetypes
import os
import re
import secrets as _secrets
import sys
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..core.paths import confined_output_path
from ..core.report import Issue, IssueLevel
from . import (
    DEFAULT_MAX_RESPONSE_BYTES,
    USER_AGENT,
    FileStreamBody,
    HttpRequest,
    HttpTransport,
    IntegrationConfigError,
    IntegrationError,
    RetryPolicy,
    SecretLeakError,
    SecretValue,
    TransportError,
    UrllibTransport,
    assert_no_secret_leaks,
    find_secret_leaks,
    redact_text,
    redact_url,
    require_online_access,
    secret_from_env,
    send_with_retries,
    validate_endpoint_url,
    write_json_atomic,
)

_LOG = logging.getLogger(__name__)

DEFAULT_TOKEN_ENV = "CATALOG_ANCHOR_KITSU_TOKEN"
DEFAULT_URL_ENV = "CATALOG_ANCHOR_KITSU_URL"
DEFAULT_OUTPUT_TYPE = "Geometry"
DEFAULT_SOFTWARE = "Blender"
DEFAULT_TIMEOUT_S = 30.0
MAX_TIMEOUT_S = 600.0
DEFAULT_MAX_PAGES = 200
MAX_PAGES_LIMIT = 10_000
DEFAULT_MAX_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_COMMENT_PREFIX_CHARS = 2000
MAX_KITSU_NAME_CHARS = 250
MAX_WORKING_DESCRIPTION_CHARS = 200
#: Colunas ``size`` do Zou são ``Integer`` (int32); valores maiores ficam só em ``data``.
INT32_MAX = 2**31 - 1
HASH_CHUNK_BYTES = 1024 * 1024
MANIFEST_SCHEMA_PREFIX = "catalog_anchor.export_manifest/v3"

#: Extensões aceitas pelo Zou em ``/pictures/preview-files/<id>`` (imagens, vídeos e arquivos).
KITSU_PICTURE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".jpe"})
KITSU_MOVIE_EXTENSIONS: frozenset[str] = frozenset({".avi", ".mp4", ".m4v", ".mkv", ".mov", ".wmv"})
KITSU_FILE_EXTENSIONS: frozenset[str] = frozenset({
    ".ae", ".ai", ".blend", ".comp", ".exr", ".fbx", ".fla", ".flv", ".gif", ".hip", ".ma", ".mb", ".obj",
    ".pdf", ".psd", ".rar", ".sbbkp", ".svg", ".swf", ".zip", ".mp3", ".wav", ".glb", ".gltf",
})
KITSU_PREVIEW_EXTENSIONS: frozenset[str] = KITSU_PICTURE_EXTENSIONS | KITSU_MOVIE_EXTENSIONS | KITSU_FILE_EXTENSIONS
#: Ordem de escolha automática do preview entre os arquivos exportados.
AUTO_PREVIEW_PRIORITY: tuple[str, ...] = (".glb", ".fbx", ".gltf", ".obj", ".png", ".jpg", ".jpeg")

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ROUTE = re.compile(r"/[A-Za-z0-9._~/-]*")
_MIME_OVERRIDES = {".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".fbx": "application/octet-stream",
                   ".blend": "application/octet-stream", ".obj": "model/obj"}

EXIT_OK = 0
EXIT_ISSUES = 1
EXIT_USAGE = 2
EXIT_CONFIG = 3
EXIT_REMOTE = 4


# --------------------------------------------------------------------------- erros


class KitsuError(IntegrationError):
    """Erro base do publicador Kitsu."""

    default_code = "KITSU_ERROR"


class KitsuConfigError(KitsuError, IntegrationConfigError):
    """Configuração ou opção inválida (URL, IDs, limites)."""

    default_code = "KITSU_CONFIG_INVALID"


class KitsuAuthError(KitsuError):
    """Token ausente ou rejeitado (HTTP 401)."""

    default_code = "KITSU_AUTH_FAILED"


class KitsuPermissionError(KitsuError):
    """Usuário do token sem permissão (HTTP 403)."""

    default_code = "KITSU_FORBIDDEN"


class KitsuNotFoundError(KitsuError):
    """Recurso inexistente (HTTP 404)."""

    default_code = "KITSU_NOT_FOUND"


class KitsuHTTPError(KitsuError):
    """Outra resposta HTTP de erro; ``status`` guarda o código."""

    default_code = "KITSU_HTTP_ERROR"

    def __init__(self, message: str, *, status: int, code: str | None = None) -> None:
        super().__init__(message, code=code)
        self.status = status


class KitsuResponseError(KitsuError):
    """Resposta com formato inesperado (campo ausente, paginação inválida)."""

    default_code = "KITSU_UNEXPECTED_RESPONSE"


class KitsuLookupError(KitsuError):
    """Status, software ou tipo de saída não encontrado pelo nome."""

    default_code = "KITSU_LOOKUP_FAILED"


class KitsuManifestError(KitsuError):
    """Manifesto ilegível (arquivo ausente, grande demais, JSON inválido)."""

    default_code = "KITSU_MANIFEST_UNREADABLE"


def _require_uuid(value: Any, field_name: str, *, error: type[KitsuError] = KitsuConfigError) -> str:
    if not isinstance(value, str) or _UUID.fullmatch(value.strip()) is None:
        raise error(f"{field_name} deve ser um UUID do Kitsu (ex.: 2f1c...-....); recebido: {value!r}.")
    return value.strip().lower()


def _finite_positive(value: Any, name: str, *, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= maximum:
        raise KitsuConfigError(f"{name} deve estar em (0, {maximum:g}]; recebido: {value!r}.")
    return float(value)


def _positive_int(value: Any, name: str, *, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or (maximum is not None and value > maximum):
        limit = f" e ≤ {maximum}" if maximum is not None else ""
        raise KitsuConfigError(f"{name} deve ser inteiro ≥ 1{limit}; recebido: {value!r}.")
    return value


# --------------------------------------------------------------------------- configuração


@dataclass(frozen=True)
class KitsuConfig:
    """Conexão com a API Zou.

    Attributes:
        base_url: URL do Kitsu; sem caminho, ``/api`` é acrescentado (``https://kitsu.x`` →
            ``https://kitsu.x/api``). HTTP só para localhost (ou ``allow_insecure_http``).
        token_env: Variável de ambiente com o token JWT (nunca o próprio token).
        timeout_s: Timeout por requisição.
        retry: Política de novas tentativas.
        max_pages: Limite de páginas lidas por coleção (proteção contra laços).
        max_response_bytes: Limite de corpo de resposta.
        max_upload_bytes: Limite do arquivo de preview enviado.
        allow_insecure_http: Permite ``http://`` fora de loopback (rede confiável apenas).
        api_url: URL normalizada da API (calculada).

    Raises:
        KitsuConfigError: Algum valor inválido.
    """

    base_url: str
    token_env: str = DEFAULT_TOKEN_ENV
    timeout_s: float = DEFAULT_TIMEOUT_S
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    max_pages: int = DEFAULT_MAX_PAGES
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    allow_insecure_http: bool = False
    api_url: str = field(init=False, default="")

    def __post_init__(self) -> None:
        try:
            url = validate_endpoint_url(self.base_url, allow_insecure_http=bool(self.allow_insecure_http), purpose="Kitsu")
        except IntegrationConfigError as exc:
            raise KitsuConfigError(str(exc), code=exc.code) from exc
        parts = urllib.parse.urlsplit(url)
        if parts.query:
            raise KitsuConfigError("A URL do Kitsu não deve conter query string (?...).")
        path = parts.path.rstrip("/")
        if not path:
            path = "/api"
        object.__setattr__(self, "api_url", urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc, path, "", "")))
        if not isinstance(self.token_env, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.token_env) is None:
            raise KitsuConfigError(f"token_env deve ser o NOME de uma variável de ambiente; recebido: {self.token_env!r}.")
        _finite_positive(self.timeout_s, "timeout_s", maximum=MAX_TIMEOUT_S)
        if not isinstance(self.retry, RetryPolicy):
            raise KitsuConfigError("retry deve ser um RetryPolicy.")
        _positive_int(self.max_pages, "max_pages", maximum=MAX_PAGES_LIMIT)
        _positive_int(self.max_response_bytes, "max_response_bytes")
        _positive_int(self.max_upload_bytes, "max_upload_bytes")


@dataclass(frozen=True)
class KitsuPublishOptions:
    """O que publicar e onde.

    Attributes:
        task_id: UUID da tarefa Kitsu que recebe a publicação.
        task_status: Nome ou ``short_name`` do status a aplicar no comentário (ex.: ``wfa``);
            ``None`` mantém o status atual da tarefa.
        output_type: Nome do tipo de saída (padrão ``Geometry``).
        software: Nome do software do working file (padrão ``Blender``).
        include_working_file: Cria ``working_file`` para o ``.blend`` de origem.
        include_output_files: Cria um ``output_file`` por arquivo exportado.
        include_preview: Anexa preview ao comentário.
        preview_path: Preview explícito escolhido pelo operador (qualquer arquivo regular);
            sem ele, o primeiro GLB/FBX/glTF/OBJ exportado é usado.
        verify_files: Confere existência, tamanho e SHA-256 dos arquivos antes de publicar.
        require_verified: Exige ``export.status == "verified"``.
        comment_prefix: Texto livre colocado antes do resumo automático.

    Raises:
        KitsuConfigError: Valores inválidos ou ``comment_prefix`` com segredo.
    """

    task_id: str
    task_status: str | None = None
    output_type: str = DEFAULT_OUTPUT_TYPE
    software: str = DEFAULT_SOFTWARE
    include_working_file: bool = True
    include_output_files: bool = True
    include_preview: bool = True
    preview_path: str | None = None
    verify_files: bool = True
    require_verified: bool = True
    comment_prefix: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _require_uuid(self.task_id, "task_id"))
        for name in ("output_type", "software"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > MAX_KITSU_NAME_CHARS:
                raise KitsuConfigError(f"{name} deve ser um nome não vazio de até {MAX_KITSU_NAME_CHARS} caracteres.")
            object.__setattr__(self, name, value.strip())
        if self.task_status is not None:
            if not isinstance(self.task_status, str) or not self.task_status.strip():
                raise KitsuConfigError("task_status deve ser o nome ou short_name de um status, ou None.")
            object.__setattr__(self, "task_status", self.task_status.strip())
        if self.preview_path is not None and (not isinstance(self.preview_path, str) or not self.preview_path.strip()):
            raise KitsuConfigError("preview_path deve ser um caminho não vazio ou None.")
        if not isinstance(self.comment_prefix, str) or len(self.comment_prefix) > MAX_COMMENT_PREFIX_CHARS:
            raise KitsuConfigError(f"comment_prefix deve ser texto de até {MAX_COMMENT_PREFIX_CHARS} caracteres.")
        try:
            assert_no_secret_leaks({"comment_prefix": self.comment_prefix}, context="comentário")
        except SecretLeakError as exc:
            raise KitsuConfigError("comment_prefix parece conter um segredo (token/senha); remova-o.", code=exc.code) from exc


# --------------------------------------------------------------------------- plano


@dataclass(frozen=True)
class PlannedFile:
    """Arquivo do manifesto pronto para publicação.

    Attributes:
        relative_path: Caminho como registrado no manifesto (POSIX, relativo).
        absolute_path: Caminho resolvido e confinado à pasta do manifesto.
        format: Formato declarado (``glb``, ``fbx``, ``bin``...).
        extension: Extensão com ponto, minúscula.
        size_bytes: Tamanho declarado no manifesto.
        sha256: Hash declarado (``None`` se ausente).
        role: ``main`` (artefato principal) ou ``auxiliary``.
        output_name: Nome enviado ao Kitsu.
        exists: Se o arquivo foi encontrado no disco.
    """

    relative_path: str
    absolute_path: Path
    format: str
    extension: str
    size_bytes: int
    sha256: str | None
    role: str
    output_name: str
    exists: bool = True


@dataclass(frozen=True)
class PublicationPlan:
    """Resultado puro (sem rede) da análise do manifesto."""

    asset_id: str
    asset_name: str
    manifest_schema: str
    target: str
    profile: str
    export_format: str
    export_status: str
    verification_level: str
    external_validator: str
    blender_version: str
    addon_version: str
    source_blend: str
    source_scene: str
    files: tuple[PlannedFile, ...]
    preview: PlannedFile | None
    comment: str
    issues: tuple[Issue, ...]

    @property
    def ok(self) -> bool:
        """``True`` quando não há issue de nível erro."""
        return not any(issue.level is IssueLevel.ERROR for issue in self.issues)


def _issue(level: IssueLevel, code: str, message: str, path: str = "") -> Issue:
    return Issue(level, code, message, path)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _base_name(value: str) -> str:
    """Último componente de um caminho de qualquer plataforma (``C:\\x\\a.blend`` também em POSIX).

    ``Path(...).name`` só entende os separadores do sistema atual e vazaria o caminho absoluto de um
    manifesto gravado no Windows quando o publicador roda em Linux/macOS.
    """
    parts = [part for part in re.split(r"[\\/]", value) if part]
    return parts[-1] if parts else ""


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024**2:
        return f"{size / 1024:.1f} KiB"
    if size < 1024**3:
        return f"{size / 1024**2:.2f} MiB"
    return f"{size / 1024**3:.2f} GiB"


def file_sha256(path: Path) -> str:
    """SHA-256 em blocos de 1 MiB.

    Raises:
        OSError: Arquivo ilegível.
    """
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unique_name(base: str, used: set[str]) -> str:
    name = base[:MAX_KITSU_NAME_CHARS] or "main"
    candidate, index = name, 2
    while candidate.casefold() in used:
        suffix = f"_{index}"
        candidate = name[: MAX_KITSU_NAME_CHARS - len(suffix)] + suffix
        index += 1
    used.add(candidate.casefold())
    return candidate


def build_comment(plan_fields: Mapping[str, Any], files: Sequence[PlannedFile], *, prefix: str = "") -> str:
    """Comentário Markdown determinístico resumindo o manifesto (sem caminhos absolutos).

    Args:
        plan_fields: Campos do plano (``asset_name``, ``target``, ``profile``...).
        files: Arquivos planejados.
        prefix: Texto do operador colocado antes do resumo.

    Returns:
        Texto do comentário.
    """
    lines: list[str] = []
    if prefix.strip():
        lines.extend([prefix.strip(), ""])
    lines.append(f"**Catalog Anchor** — publicação de `{plan_fields.get('asset_name') or '?'}`")
    lines.append(
        f"- Destino: {plan_fields.get('target') or '?'} (perfil {plan_fields.get('profile') or '?'}), "
        f"formato {plan_fields.get('export_format') or '?'}"
    )
    lines.append(
        f"- Verificação: {plan_fields.get('verification_level') or '?'} "
        f"(validador externo: {plan_fields.get('external_validator') or 'not_run'})"
    )
    blender = plan_fields.get("blender_version") or "?"
    addon = plan_fields.get("addon_version") or "?"
    lines.append(f"- Blender {blender} · Catalog Anchor {addon}")
    if plan_fields.get("source_blend"):
        lines.append(f"- Origem: `{plan_fields['source_blend']}`")
    if files:
        lines.append("- Arquivos:")
        for item in files:
            digest = f", sha256 {item.sha256[:12]}…" if item.sha256 else ""
            lines.append(f"  - `{item.relative_path}` ({_human_size(item.size_bytes)}{digest})")
    else:
        lines.append("- Nenhum arquivo exportado listado no manifesto.")
    lines.append(f"- Asset ID: `{plan_fields.get('asset_id') or '?'}`")
    return "\n".join(lines)


def _resolve_manifest_file(manifest_dir: Path, raw: str) -> Path:
    if "\x00" in raw or raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        raise ValueError("caminho absoluto ou inválido")
    return confined_output_path(manifest_dir, raw)


def plan_publication(
    manifest: Mapping[str, Any],
    *,
    manifest_dir: str | Path,
    options: KitsuPublishOptions,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
) -> PublicationPlan:
    """Analisa o manifesto sem rede e produz o plano de publicação com issues.

    Códigos emitidos: ``KITSU_MANIFEST_INVALID``, ``KITSU_MANIFEST_UNSUPPORTED``,
    ``KITSU_MANIFEST_SECRET``, ``KITSU_MANIFEST_NOT_VERIFIED``, ``KITSU_NO_OUTPUT_FILES``,
    ``KITSU_OUTPUT_ENTRY_INVALID``, ``KITSU_OUTPUT_PATH_UNSAFE``, ``KITSU_OUTPUT_DUPLICATE``,
    ``KITSU_OUTPUT_MISSING``, ``KITSU_OUTPUT_UNREADABLE``, ``KITSU_OUTPUT_SIZE_MISMATCH``,
    ``KITSU_OUTPUT_HASH_MISMATCH``, ``KITSU_OUTPUT_HASH_ABSENT``, ``KITSU_SIZE_NOT_STORED``,
    ``KITSU_PREVIEW_MISSING``, ``KITSU_PREVIEW_UNSUPPORTED``, ``KITSU_PREVIEW_TOO_LARGE``,
    ``KITSU_PREVIEW_SKIPPED``, ``KITSU_WORKING_FILE_SKIPPED``.

    Args:
        manifest: Manifesto já carregado.
        manifest_dir: Pasta do manifesto (raiz de confinamento dos caminhos).
        options: Opções de publicação.
        max_upload_bytes: Limite do preview.

    Returns:
        ``PublicationPlan`` (use ``plan.ok`` antes de publicar).

    Raises:
        KitsuConfigError: ``options`` de tipo errado.
    """
    if not isinstance(options, KitsuPublishOptions):
        raise KitsuConfigError("options deve ser KitsuPublishOptions.")
    root = Path(manifest_dir).expanduser().resolve()
    issues: list[Issue] = []
    if not isinstance(manifest, Mapping):
        issues.append(_issue(IssueLevel.ERROR, "KITSU_MANIFEST_INVALID", "O manifesto deve ser um objeto JSON.", "$"))
        manifest = {}

    schema = _text(manifest.get("schema"))
    if not schema.startswith(MANIFEST_SCHEMA_PREFIX):
        issues.append(_issue(
            IssueLevel.ERROR, "KITSU_MANIFEST_UNSUPPORTED",
            f"Schema de manifesto não suportado para publicação: {schema or 'ausente'!r}; migre para v3 "
            "(catalog_anchor.core.migrations.migrate_manifest_to_latest) e exporte novamente.", "$.schema",
        ))
    try:
        leaks = find_secret_leaks(manifest)
    except IntegrationError as exc:  # estrutura profunda demais (ou cíclica): recusa em vez de abortar a CLI
        leaks = []
        issues.append(_issue(IssueLevel.ERROR, "KITSU_MANIFEST_INVALID", f"Manifesto recusado: {exc}", "$"))
    for leak in leaks:
        location, _, reason = leak.partition(": ")
        issues.append(_issue(
            IssueLevel.ERROR, "KITSU_MANIFEST_SECRET",
            f"O manifesto contém dado sensível ({reason}); remova-o antes de publicar.", location,
        ))

    asset = manifest.get("asset") if isinstance(manifest.get("asset"), Mapping) else {}
    export = manifest.get("export") if isinstance(manifest.get("export"), Mapping) else {}
    verification = export.get("verification") if isinstance(export.get("verification"), Mapping) else {}
    asset_name = _text(asset.get("name"))
    asset_id = _text(asset.get("id"))
    if not asset_name or not asset_id:
        issues.append(_issue(IssueLevel.ERROR, "KITSU_MANIFEST_INVALID", "asset.id e asset.name são obrigatórios.", "$.asset"))
    if not export:
        issues.append(_issue(IssueLevel.ERROR, "KITSU_MANIFEST_INVALID", "O bloco export é obrigatório.", "$.export"))
    status = _text(export.get("status"))
    if status != "verified":
        level = IssueLevel.ERROR if options.require_verified else IssueLevel.WARNING
        issues.append(_issue(
            level, "KITSU_MANIFEST_NOT_VERIFIED",
            f"export.status é {status or 'ausente'!r}; publique apenas exportações verificadas "
            "(ou desative require_verified conscientemente).", "$.export.status",
        ))

    raw_files = export.get("output_files", [])
    if not isinstance(raw_files, list):
        issues.append(_issue(IssueLevel.ERROR, "KITSU_MANIFEST_INVALID", "export.output_files deve ser uma lista.", "$.export.output_files"))
        raw_files = []
    export_format = _text(export.get("format")).upper()
    files: list[PlannedFile] = []
    seen_paths: set[str] = set()
    used_names: set[str] = set()
    main_assigned = False
    for index, entry in enumerate(raw_files):
        where = f"$.export.output_files[{index}]"
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            issues.append(_issue(IssueLevel.ERROR, "KITSU_OUTPUT_ENTRY_INVALID", "Entrada sem 'path' textual.", where))
            continue
        raw_path = entry["path"].strip()
        size = entry.get("size_bytes")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            issues.append(_issue(IssueLevel.ERROR, "KITSU_OUTPUT_ENTRY_INVALID", "size_bytes deve ser inteiro ≥ 0.", where))
            continue
        digest = entry.get("sha256")
        if digest is not None and (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None):
            issues.append(_issue(IssueLevel.ERROR, "KITSU_OUTPUT_ENTRY_INVALID", "sha256 deve ter 64 hexadecimais minúsculos.", where))
            continue
        try:
            absolute = _resolve_manifest_file(root, raw_path)
        except (ValueError, OSError, RuntimeError):  # inclui nomes inválidos no sistema de arquivos e laços de symlink
            issues.append(_issue(
                IssueLevel.ERROR, "KITSU_OUTPUT_PATH_UNSAFE",
                f"O caminho {raw_path!r} é absoluto ou escapa da pasta do manifesto; somente caminhos relativos internos são publicados.",
                where,
            ))
            continue
        key = str(absolute).casefold()
        if key in seen_paths:
            issues.append(_issue(IssueLevel.ERROR, "KITSU_OUTPUT_DUPLICATE", f"Arquivo listado mais de uma vez: {raw_path}.", where))
            continue
        seen_paths.add(key)
        extension = absolute.suffix.lower()
        fmt = _text(entry.get("format")).lower() or extension.lstrip(".")
        exists = absolute.is_file()
        if not exists:
            if options.verify_files:
                issues.append(_issue(IssueLevel.ERROR, "KITSU_OUTPUT_MISSING", f"Arquivo exportado não encontrado: {raw_path}.", where))
        elif options.verify_files:
            try:
                actual_size = absolute.stat().st_size
                actual_digest = file_sha256(absolute) if digest else None
            except OSError as exc:
                issues.append(_issue(IssueLevel.ERROR, "KITSU_OUTPUT_UNREADABLE", f"Não foi possível ler {raw_path}: {exc}.", where))
                continue
            if actual_size != size:
                issues.append(_issue(
                    IssueLevel.ERROR, "KITSU_OUTPUT_SIZE_MISMATCH",
                    f"{raw_path}: tamanho em disco {actual_size} B difere do manifesto ({size} B); exporte novamente.", where,
                ))
            elif digest and actual_digest != digest:
                issues.append(_issue(
                    IssueLevel.ERROR, "KITSU_OUTPUT_HASH_MISMATCH",
                    f"{raw_path}: SHA-256 em disco difere do manifesto; o arquivo foi alterado após a exportação.", where,
                ))
        if digest is None:
            issues.append(_issue(IssueLevel.WARNING, "KITSU_OUTPUT_HASH_ABSENT", f"{raw_path} não tem SHA-256 no manifesto.", where))
        if size > INT32_MAX:
            issues.append(_issue(
                IssueLevel.INFO, "KITSU_SIZE_NOT_STORED",
                f"{raw_path}: tamanho excede o campo inteiro do Kitsu; fica registrado apenas em data.catalog_anchor.", where,
            ))
        is_main = not main_assigned and (fmt.upper() == export_format or extension.lstrip(".").upper() == export_format)
        main_assigned = main_assigned or is_main
        base_name = asset_name or absolute.stem if is_main else f"{asset_name}_{absolute.stem}" if asset_name else absolute.stem
        files.append(PlannedFile(
            relative_path=raw_path, absolute_path=absolute, format=fmt, extension=extension, size_bytes=size,
            sha256=digest, role="main" if is_main else "auxiliary", output_name=_unique_name(base_name, used_names),
            exists=exists,
        ))
    if not main_assigned and files:
        first = files[0]
        files[0] = replace(first, role="main")

    if not files and options.include_output_files:
        issues.append(_issue(
            IssueLevel.WARNING, "KITSU_NO_OUTPUT_FILES",
            "O manifesto não lista arquivos exportados; apenas o comentário será publicado.", "$.export.output_files",
        ))
    if options.include_working_file and not _text(asset.get("source_blend")):
        issues.append(_issue(
            IssueLevel.INFO, "KITSU_WORKING_FILE_SKIPPED",
            "asset.source_blend vazio (arquivo não salvo); o working_file não será criado.", "$.asset.source_blend",
        ))

    preview = _plan_preview(options, files, issues, max_upload_bytes) if options.include_preview else None
    fields = {
        "asset_id": asset_id, "asset_name": asset_name, "target": _text(export.get("target")),
        "profile": _text(export.get("profile")), "export_format": export_format,
        "verification_level": _text(verification.get("level")),
        "external_validator": _text(verification.get("external_validator")) or "not_run",
        "blender_version": _text(export.get("blender_version")), "addon_version": _text(export.get("addon_version")),
        "source_blend": _base_name(_text(asset.get("source_blend"))),
    }
    comment = build_comment(fields, files, prefix=options.comment_prefix)
    return PublicationPlan(
        asset_id=asset_id, asset_name=asset_name, manifest_schema=schema, target=fields["target"],
        profile=fields["profile"], export_format=export_format, export_status=status,
        verification_level=fields["verification_level"], external_validator=fields["external_validator"],
        blender_version=fields["blender_version"], addon_version=fields["addon_version"],
        source_blend=fields["source_blend"], source_scene=_text(asset.get("source_scene")),
        files=tuple(files), preview=preview, comment=comment,
        issues=tuple(sorted(issues, key=Issue.sort_key)),
    )


def _plan_preview(
    options: KitsuPublishOptions, files: Sequence[PlannedFile], issues: list[Issue], max_upload_bytes: int,
) -> PlannedFile | None:
    if options.preview_path is not None:
        candidate = Path(options.preview_path).expanduser().resolve()
        if not candidate.is_file():
            issues.append(_issue(IssueLevel.ERROR, "KITSU_PREVIEW_MISSING", f"Preview não encontrado: {candidate.name}.", "preview_path"))
            return None
        extension = candidate.suffix.lower()
        if extension not in KITSU_PREVIEW_EXTENSIONS:
            issues.append(_issue(
                IssueLevel.ERROR, "KITSU_PREVIEW_UNSUPPORTED",
                f"Extensão {extension or '(nenhuma)'} não é aceita como preview pelo Kitsu "
                f"(use {', '.join(sorted(KITSU_PICTURE_EXTENSIONS | {'.mp4', '.glb', '.fbx'}))}).", "preview_path",
            ))
            return None
        try:
            size = candidate.stat().st_size
        except OSError as exc:
            issues.append(_issue(IssueLevel.ERROR, "KITSU_PREVIEW_MISSING", f"Preview ilegível ({candidate.name}): {exc.strerror or exc}.", "preview_path"))
            return None
        chosen = PlannedFile(
            relative_path=candidate.name, absolute_path=candidate, format=extension.lstrip("."), extension=extension,
            size_bytes=size, sha256=None, role="preview", output_name=candidate.stem,
        )
    else:
        ranked = sorted(
            (item for item in files if item.exists and item.extension in AUTO_PREVIEW_PRIORITY),
            key=lambda item: (AUTO_PREVIEW_PRIORITY.index(item.extension), item.relative_path),
        )
        if not ranked:
            issues.append(_issue(
                IssueLevel.INFO, "KITSU_PREVIEW_SKIPPED",
                "Nenhum arquivo exportado serve de preview (GLB/FBX/glTF/OBJ/imagem); informe preview_path se desejar.",
                "preview_path",
            ))
            return None
        chosen = ranked[0]
    if chosen.size_bytes > max_upload_bytes:
        issues.append(_issue(
            IssueLevel.ERROR, "KITSU_PREVIEW_TOO_LARGE",
            f"Preview {chosen.relative_path} tem {_human_size(chosen.size_bytes)}; limite {_human_size(max_upload_bytes)}.",
            "preview_path",
        ))
        return None
    return chosen


# --------------------------------------------------------------------------- cliente


def _safe_upload_name(path: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem).strip("._") or "preview"
    return f"{stem[:120]}{path.suffix.lower()}"


class KitsuClient:
    """Cliente HTTP mínimo e tipado da API Zou.

    Args:
        config: Configuração validada.
        token: Token JWT encapsulado.
        transport: Transporte injetável (padrão ``UrllibTransport`` sem redirecionamentos).
        sleep: Função de espera entre tentativas (injetável em testes).
        now: Relógio para ``Retry-After`` com data.
        bpy_module: Módulo ``bpy`` (para ``online_access``); ``None`` usa ``sys.modules``.
        boundary_factory: Gera a fronteira multipart (injetável para testes determinísticos).

    Raises:
        KitsuConfigError: Tipos inválidos.
    """

    def __init__(
        self,
        config: KitsuConfig,
        token: SecretValue,
        *,
        transport: HttpTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.time,
        bpy_module: Any | None = None,
        boundary_factory: Callable[[], str] | None = None,
    ) -> None:
        if not isinstance(config, KitsuConfig):
            raise KitsuConfigError("config deve ser KitsuConfig.")
        if not isinstance(token, SecretValue):
            raise KitsuConfigError("token deve ser SecretValue (leia-o com secret_from_env).")
        self.config = config
        self._token = token
        self._transport: HttpTransport = transport or UrllibTransport(max_response_bytes=config.max_response_bytes)
        self._sleep = sleep
        self._now = now
        self._bpy = bpy_module
        self._boundary_factory = boundary_factory or (lambda: "CatalogAnchorBoundary" + _secrets.token_hex(16))

    @classmethod
    def from_environment(
        cls, config: KitsuConfig, *, environ: Mapping[str, str] | None = None, **kwargs: Any,
    ) -> KitsuClient:
        """Cria o cliente lendo o token de ``config.token_env``.

        Raises:
            KitsuAuthError: Variável ausente/vazia (código ``KITSU_TOKEN_MISSING``).
        """
        try:
            token = secret_from_env(config.token_env, environ=environ, required=True, purpose="API do Kitsu")
        except IntegrationConfigError as exc:
            raise KitsuAuthError(str(exc), code="KITSU_TOKEN_MISSING") from exc
        assert token is not None
        return cls(config, token, **kwargs)

    def __repr__(self) -> str:
        return f"KitsuClient(api={redact_url(self.config.api_url)!r})"

    # ------------------------------------------------------------------ HTTP

    def url_for(self, route: str, params: Mapping[str, Any] | None = None) -> str:
        """URL absoluta para ``route`` (``/data/...``) com query ordenada.

        Raises:
            KitsuConfigError: Rota com caracteres/segmentos não permitidos.
        """
        if not isinstance(route, str) or _ROUTE.fullmatch(route) is None or ".." in route or "//" in route:
            raise KitsuConfigError(f"Rota inválida: {route!r}.")
        url = self.config.api_url + route
        if params:
            query = urllib.parse.urlencode(sorted((str(k), str(v)) for k, v in params.items() if v is not None))
            url = f"{url}?{query}"
        return url

    def _redact(self, text: str) -> str:
        return redact_text(text, (self._token,))

    def request(
        self,
        method: str,
        route: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        body: bytes | FileStreamBody | None = None,
        content_type: str | None = None,
    ) -> Any:
        """Executa uma chamada autenticada e devolve o JSON (``None`` para corpo vazio).

        Raises:
            NetworkDisabledError: Blender sem acesso online.
            TransportError: Falha de rede persistente.
            KitsuAuthError/KitsuPermissionError/KitsuNotFoundError/KitsuHTTPError: Erros HTTP.
            KitsuResponseError: JSON inválido em resposta 2xx.
        """
        require_online_access(purpose="Publicação no Kitsu", bpy_module=self._bpy)
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token.reveal()}",
            "User-Agent": USER_AGENT,
        }
        if json_body is not None:
            try:
                body = json.dumps(json_body, ensure_ascii=False, allow_nan=False, sort_keys=True).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise KitsuConfigError(f"Corpo JSON inválido para {method} {route}: {exc}") from exc
            content_type = "application/json; charset=utf-8"
        if content_type:
            headers["Content-Type"] = content_type
        http_request = HttpRequest(method=method.upper(), url=self.url_for(route, params), headers=headers, body=body,
                                   timeout_s=self.config.timeout_s)
        try:
            outcome = send_with_retries(self._transport, http_request, policy=self.config.retry, sleep=self._sleep, now=self._now)
        except TransportError as exc:
            raise TransportError(self._redact(str(exc)), code=exc.code) from None
        response = outcome.response
        _LOG.debug("Kitsu %s %s → HTTP %d (%d tentativa(s)).", method.upper(), route, response.status, outcome.attempts)
        if response.ok:
            if not response.body.strip():
                return None
            try:
                return response.json()
            except IntegrationError as exc:
                raise KitsuResponseError(f"{method.upper()} {route}: {self._redact(str(exc))}") from None
        raise self._status_error(method.upper(), route, response.status, response.text_excerpt())

    def _status_error(self, method: str, route: str, status: int, excerpt: str) -> KitsuError:
        detail = excerpt
        try:
            payload = json.loads(excerpt) if excerpt.startswith("{") else None
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, Mapping):
            detail = str(payload.get("message") or payload.get("error") or excerpt)
        detail = self._redact(detail)[:300]
        where = f"{method} {route}"
        if status == 401:
            return KitsuAuthError(
                f"Token rejeitado pelo Kitsu (HTTP 401) em {where}; gere um novo token e atualize {self.config.token_env}."
            )
        if status == 403:
            return KitsuPermissionError(
                f"Sem permissão para {where} (HTTP 403); confira o acesso do usuário do token ao projeto/tarefa. {detail}".strip()
            )
        if status == 404:
            return KitsuNotFoundError(f"Recurso não encontrado em {where} (HTTP 404); confira os IDs informados. {detail}".strip())
        if 300 <= status < 400:
            return KitsuHTTPError(
                f"Redirecionamento recusado em {where} (HTTP {status}); configure a URL final da API (https://…/api).",
                status=status, code="KITSU_REDIRECT_REFUSED",
            )
        return KitsuHTTPError(f"Kitsu respondeu HTTP {status} em {where}: {detail or 'sem detalhes'}.", status=status)

    def get(self, route: str, params: Mapping[str, Any] | None = None) -> Any:
        """``GET`` autenticado."""
        return self.request("GET", route, params=params)

    def post(self, route: str, payload: Mapping[str, Any]) -> Any:
        """``POST`` JSON autenticado."""
        return self.request("POST", route, json_body=dict(payload))

    def put(self, route: str, payload: Mapping[str, Any]) -> Any:
        """``PUT`` JSON autenticado."""
        return self.request("PUT", route, json_body=dict(payload))

    def iter_collection(self, route: str, params: Mapping[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """Itera uma coleção paginada do Zou (``?page=N``; aceita também lista simples).

        Raises:
            KitsuResponseError: Formato inesperado ou mais páginas que ``max_pages``.
        """
        page = 1
        while True:
            data = self.get(route, {**dict(params or {}), "page": page})
            if isinstance(data, list):
                yield from (item for item in data if isinstance(item, dict))
                return
            if not isinstance(data, Mapping) or not isinstance(data.get("data"), list):
                raise KitsuResponseError(f"GET {route}: resposta paginada sem lista 'data'.")
            items = data["data"]
            yield from (item for item in items if isinstance(item, dict))
            nb_pages = data.get("nb_pages")
            if isinstance(nb_pages, bool) or not isinstance(nb_pages, int) or nb_pages < 0:
                raise KitsuResponseError(f"GET {route}: campo nb_pages inválido ({nb_pages!r}).")
            if not items or page >= nb_pages:
                return
            page += 1
            if page > self.config.max_pages:
                raise KitsuResponseError(f"GET {route}: mais de {self.config.max_pages} páginas; aumente max_pages se for esperado.")

    def list_collection(self, route: str, params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """Lista completa de uma coleção (ver ``iter_collection``)."""
        return list(self.iter_collection(route, params))

    # ------------------------------------------------------------------ domínio

    def authenticated_user(self) -> dict[str, Any]:
        """Confere o token (``GET /auth/authenticated``) e devolve o usuário.

        Raises:
            KitsuAuthError: Token não autenticado.
        """
        data = self.get("/auth/authenticated")
        if not isinstance(data, Mapping) or not data.get("authenticated"):
            raise KitsuAuthError(f"O Kitsu não reconheceu o token; atualize {self.config.token_env}.")
        user = data.get("user")
        return dict(user) if isinstance(user, Mapping) else {}

    def get_task(self, task_id: str) -> dict[str, Any]:
        """Tarefa com ``entity_id``, ``task_type_id``, ``task_status_id`` e ``project_id`` validados."""
        task_id = _require_uuid(task_id, "task_id")
        data = self.get(f"/data/tasks/{task_id}")
        if not isinstance(data, Mapping):
            raise KitsuResponseError("GET /data/tasks: resposta não é objeto.")
        for key in ("entity_id", "task_type_id", "task_status_id", "project_id"):
            _require_uuid(data.get(key), f"task.{key}", error=KitsuResponseError)
        return dict(data)

    def find_named(self, route: str, wanted: str, *, kind: str) -> dict[str, Any]:
        """Procura por ``name`` ou ``short_name`` (sem diferenciar maiúsculas).

        Raises:
            KitsuLookupError: Nenhuma correspondência (lista nomes disponíveis).
        """
        key = wanted.strip().casefold()
        entries = self.list_collection(route)
        for attribute in ("short_name", "name"):
            for entry in entries:
                value = entry.get(attribute)
                if isinstance(value, str) and value.strip().casefold() == key:
                    _require_uuid(entry.get("id"), f"{kind}.id", error=KitsuResponseError)
                    return entry
        available = sorted({str(entry.get("short_name") or entry.get("name")) for entry in entries if entry.get("name")})
        listing = ", ".join(available[:15]) + (" …" if len(available) > 15 else "")
        raise KitsuLookupError(f"{kind} {wanted!r} não encontrado no Kitsu; disponíveis: {listing or 'nenhum'}.",
                               code=f"KITSU_{kind.upper().replace(' ', '_')}_NOT_FOUND")

    def find_task_status(self, name: str) -> dict[str, Any]:
        """Status de tarefa por nome/short_name (``KITSU_TASK_STATUS_NOT_FOUND``)."""
        return self.find_named("/data/task-status", name, kind="task status")

    def find_software(self, name: str) -> dict[str, Any]:
        """Software por nome/short_name (``KITSU_SOFTWARE_NOT_FOUND``)."""
        return self.find_named("/data/softwares", name, kind="software")

    def find_output_type(self, name: str) -> dict[str, Any]:
        """Tipo de saída por nome/short_name (``KITSU_OUTPUT_TYPE_NOT_FOUND``)."""
        return self.find_named("/data/output-types", name, kind="output type")

    def create_working_file(self, task_id: str, *, name: str, comment: str, description: str, software_id: str) -> dict[str, Any]:
        """``POST /data/tasks/<task_id>/working-files/new`` (revisão calculada pelo Zou)."""
        payload = {
            "name": name[:MAX_KITSU_NAME_CHARS], "comment": comment, "description": description[:MAX_WORKING_DESCRIPTION_CHARS],
            "software_id": _require_uuid(software_id, "software_id"), "mode": "working", "sep": "/",
        }
        return self._entity(self.post(f"/data/tasks/{_require_uuid(task_id, 'task_id')}/working-files/new", payload), "working file")

    def update_working_file(self, working_file_id: str, data: Mapping[str, Any]) -> dict[str, Any]:
        """``PUT /data/working-files/<id>``."""
        return self._entity(self.put(f"/data/working-files/{_require_uuid(working_file_id, 'working_file_id')}", data), "working file")

    def create_output_file(
        self,
        entity_id: str,
        *,
        output_type_id: str,
        task_type_id: str,
        name: str,
        comment: str,
        extension: str,
        representation: str,
        working_file_id: str | None = None,
    ) -> dict[str, Any]:
        """``POST /data/entities/<entity_id>/output-files/new`` (revisão calculada pelo Zou)."""
        payload: dict[str, Any] = {
            "output_type_id": _require_uuid(output_type_id, "output_type_id"),
            "task_type_id": _require_uuid(task_type_id, "task_type_id"),
            "name": name[:MAX_KITSU_NAME_CHARS], "comment": comment, "extension": extension[:10],
            "representation": representation[:20], "nb_elements": 1, "sep": "/",
        }
        if working_file_id:
            payload["working_file_id"] = _require_uuid(working_file_id, "working_file_id")
        return self._entity(self.post(f"/data/entities/{_require_uuid(entity_id, 'entity_id')}/output-files/new", payload), "output file")

    def update_output_file(self, output_file_id: str, data: Mapping[str, Any]) -> dict[str, Any]:
        """``PUT /data/output-files/<id>``."""
        return self._entity(self.put(f"/data/output-files/{_require_uuid(output_file_id, 'output_file_id')}", data), "output file")

    def comment_task(self, task_id: str, *, task_status_id: str, comment: str) -> dict[str, Any]:
        """``POST /actions/tasks/<task_id>/comment`` (define o status da tarefa)."""
        payload = {"task_status_id": _require_uuid(task_status_id, "task_status_id"), "comment": comment}
        return self._entity(self.post(f"/actions/tasks/{_require_uuid(task_id, 'task_id')}/comment", payload), "comment")

    def add_preview(self, task_id: str, comment_id: str) -> dict[str, Any]:
        """``POST /actions/tasks/<task_id>/comments/<comment_id>/add-preview`` (cria o preview_file)."""
        route = f"/actions/tasks/{_require_uuid(task_id, 'task_id')}/comments/{_require_uuid(comment_id, 'comment_id')}/add-preview"
        return self._entity(self.post(route, {}), "preview file")

    def upload_preview(self, preview_file_id: str, path: str | Path) -> dict[str, Any]:
        """Envia o arquivo do preview (multipart ``file``) em blocos.

        Raises:
            KitsuConfigError: Arquivo ausente, extensão não aceita ou maior que o limite.
        """
        source = Path(path)
        if not source.is_file():
            raise KitsuConfigError(f"Arquivo de preview não encontrado: {source.name}.")
        extension = source.suffix.lower()
        if extension not in KITSU_PREVIEW_EXTENSIONS:
            raise KitsuConfigError(f"Extensão {extension or '(nenhuma)'} não é aceita como preview pelo Kitsu.")
        size = source.stat().st_size
        if size > self.config.max_upload_bytes:
            raise KitsuConfigError(f"Preview com {_human_size(size)} excede o limite de {_human_size(self.config.max_upload_bytes)}.")
        boundary = self._boundary_factory()
        if not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", boundary):
            raise KitsuConfigError("Fronteira multipart inválida.")
        mime = _MIME_OVERRIDES.get(extension) or mimetypes.guess_type(source.name)[0] or "application/octet-stream"
        prefix = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{_safe_upload_name(source)}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        body = FileStreamBody(source, prefix=prefix, suffix=f"\r\n--{boundary}--\r\n".encode("ascii"))
        route = f"/pictures/preview-files/{_require_uuid(preview_file_id, 'preview_file_id')}"
        return self._entity(
            self.request("POST", route, body=body, content_type=f"multipart/form-data; boundary={boundary}"), "preview file"
        )

    @staticmethod
    def _entity(data: Any, kind: str) -> dict[str, Any]:
        if not isinstance(data, Mapping):
            raise KitsuResponseError(f"Resposta do Kitsu para {kind} não é um objeto.")
        _require_uuid(data.get("id"), f"{kind}.id", error=KitsuResponseError)
        return dict(data)


# --------------------------------------------------------------------------- publicação


STEP_PLANNED = "planned"
STEP_DONE = "done"
STEP_SKIPPED = "skipped"
STEP_FAILED = "failed"


@dataclass(frozen=True)
class PublishStep:
    """Uma chamada da publicação (planejada ou executada)."""

    key: str
    method: str
    route: str
    description: str
    status: str = STEP_PLANNED
    result_id: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Forma JSON estável."""
        return {
            "key": self.key, "method": self.method, "route": self.route, "description": self.description,
            "status": self.status, "result_id": self.result_id, "detail": self.detail,
        }


@dataclass(frozen=True)
class KitsuPublishReport:
    """Relatório final (dry-run ou publicação) — nunca contém token nem caminhos absolutos."""

    dry_run: bool
    ok: bool
    api: str
    task_id: str
    asset_id: str
    asset_name: str
    steps: tuple[PublishStep, ...] = ()
    issues: tuple[Issue, ...] = ()
    created: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    comment_preview: str = ""

    @property
    def errors(self) -> list[Issue]:
        """Issues de nível erro."""
        return [issue for issue in self.issues if issue.level is IssueLevel.ERROR]

    @property
    def remote_failure(self) -> bool:
        """``True`` quando alguma etapa remota falhou."""
        return any(step.status == STEP_FAILED for step in self.steps)

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável."""
        return {
            "schema": "catalog_anchor.kitsu_publish_report/v1",
            "dry_run": self.dry_run,
            "ok": self.ok,
            "api": self.api,
            "task_id": self.task_id,
            "asset": {"id": self.asset_id, "name": self.asset_name},
            "steps": [step.to_dict() for step in self.steps],
            "issues": [issue.to_dict() for issue in self.issues],
            "created": {key: list(value) for key, value in sorted(self.created.items())},
            "comment_preview": self.comment_preview,
        }


def _catalog_anchor_data(plan: PublicationPlan, item: PlannedFile | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "asset_id": plan.asset_id, "manifest_schema": plan.manifest_schema, "target": plan.target,
        "profile": plan.profile, "verification_level": plan.verification_level,
        "blender_version": plan.blender_version, "addon_version": plan.addon_version,
    }
    if item is not None:
        data.update({"relative_path": item.relative_path, "format": item.format, "size_bytes": item.size_bytes,
                     "sha256": item.sha256, "role": item.role})
    else:
        data.update({"source_blend": plan.source_blend, "source_scene": plan.source_scene})
    return {"catalog_anchor": data}


def _planned_steps(plan: PublicationPlan, options: KitsuPublishOptions) -> list[PublishStep]:
    task = options.task_id
    steps = [PublishStep("resolve_task", "GET", f"/data/tasks/{task}", "Ler tarefa (entidade, tipo e status atual)")]
    if options.task_status:
        steps.append(PublishStep("resolve_task_status", "GET", "/data/task-status", f"Localizar status {options.task_status!r}"))
    with_working = options.include_working_file and bool(plan.source_blend)
    if with_working:
        steps.append(PublishStep("resolve_software", "GET", "/data/softwares", f"Localizar software {options.software!r}"))
    if options.include_output_files and plan.files:
        steps.append(PublishStep("resolve_output_type", "GET", "/data/output-types", f"Localizar tipo de saída {options.output_type!r}"))
    if with_working:
        steps.append(PublishStep("working_file", "POST", f"/data/tasks/{task}/working-files/new", f"Criar working file de {plan.source_blend}"))
        steps.append(PublishStep("working_file_data", "PUT", "/data/working-files/{working_file_id}", "Registrar metadados Catalog Anchor"))
    if options.include_output_files:
        for item in plan.files:
            steps.append(PublishStep(f"output_file:{item.relative_path}", "POST", "/data/entities/{entity_id}/output-files/new",
                                     f"Criar output file {item.output_name} ({item.format})"))
            steps.append(PublishStep(f"output_file_data:{item.relative_path}", "PUT", "/data/output-files/{output_file_id}",
                                     "Registrar tamanho e SHA-256"))
    status_text = f"status {options.task_status!r}" if options.task_status else "status atual"
    steps.append(PublishStep("comment", "POST", f"/actions/tasks/{task}/comment", f"Comentar resumo do manifesto ({status_text})"))
    if plan.preview is not None:
        steps.append(PublishStep("preview", "POST", f"/actions/tasks/{task}/comments/{{comment_id}}/add-preview",
                                 "Criar preview no comentário"))
        steps.append(PublishStep("preview_upload", "POST", "/pictures/preview-files/{preview_file_id}",
                                 f"Enviar {plan.preview.relative_path} ({_human_size(plan.preview.size_bytes)})"))
    return steps


def publish_manifest(
    manifest: Mapping[str, Any],
    *,
    manifest_dir: str | Path,
    options: KitsuPublishOptions,
    config: KitsuConfig,
    dry_run: bool = True,
    client: KitsuClient | None = None,
    environ: Mapping[str, str] | None = None,
    transport: HttpTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    bpy_module: Any | None = None,
) -> KitsuPublishReport:
    """Planeja e (opcionalmente) executa a publicação no Kitsu.

    Args:
        manifest: Manifesto carregado.
        manifest_dir: Pasta do manifesto.
        options: O que publicar.
        config: Conexão.
        dry_run: ``True`` (padrão) apenas planeja, sem rede nem token.
        client: Cliente pronto (testes); senão é criado a partir do ambiente.
        environ: Ambiente alternativo para ler o token.
        transport: Transporte injetável usado ao criar o cliente.
        sleep: Espera entre tentativas.
        bpy_module: Para checar ``online_access``.

    Returns:
        ``KitsuPublishReport``; ``ok`` é ``False`` se o plano tiver erros ou alguma etapa falhar.

    Raises:
        KitsuConfigError: ``options``/``config`` de tipos errados.
        SecretLeakError: Defesa final — relatório conteria o token (não deveria ocorrer).
    """
    if not isinstance(config, KitsuConfig):
        raise KitsuConfigError("config deve ser KitsuConfig.")
    plan = plan_publication(manifest, manifest_dir=manifest_dir, options=options, max_upload_bytes=config.max_upload_bytes)
    steps = _planned_steps(plan, options)
    issues = list(plan.issues)
    base = {
        "api": redact_url(config.api_url), "task_id": options.task_id, "asset_id": plan.asset_id,
        "asset_name": plan.asset_name, "comment_preview": plan.comment,
    }
    if not plan.ok:
        skipped = tuple(replace(step, status=STEP_SKIPPED, detail="Plano com erros; nada foi enviado.") for step in steps)
        return KitsuPublishReport(dry_run=dry_run, ok=False, steps=skipped, issues=plan.issues, **base)
    if dry_run:
        token_present = secret_from_env_safe(config.token_env, environ)
        if not token_present:
            issues.append(_issue(
                IssueLevel.WARNING, "KITSU_TOKEN_MISSING",
                f"{config.token_env} não está definida; a publicação real exigirá o token nessa variável.", "token_env",
            ))
        return KitsuPublishReport(dry_run=True, ok=True, steps=tuple(steps), issues=tuple(sorted(issues, key=Issue.sort_key)), **base)

    token: SecretValue | None = None
    try:
        if client is None:
            client = KitsuClient.from_environment(config, environ=environ, transport=transport, sleep=sleep, bpy_module=bpy_module)
        token = client._token
        executed, created, failure = _execute(client, plan, options, steps)
    except IntegrationError as exc:  # token ausente antes da primeira etapa
        executed = [replace(step, status=STEP_SKIPPED, detail="Não executado.") for step in steps]
        created, failure = {}, exc
    if failure is not None:
        issues.append(_issue(IssueLevel.ERROR, failure.code, redact_text(str(failure), (token,)), "kitsu"))
    report = KitsuPublishReport(
        dry_run=False, ok=failure is None, steps=tuple(executed), issues=tuple(sorted(issues, key=Issue.sort_key)),
        created={key: tuple(value) for key, value in created.items()}, **base,
    )
    assert_no_secret_leaks(report.to_dict(), secrets=(token,), context="relatório Kitsu")
    return report


def secret_from_env_safe(name: str, environ: Mapping[str, str] | None) -> bool:
    """Indica se a variável de segredo está presente e válida (sem expor o valor)."""
    try:
        return secret_from_env(name, environ=environ) is not None
    except IntegrationConfigError:
        return False


def _execute(
    client: KitsuClient, plan: PublicationPlan, options: KitsuPublishOptions, steps: list[PublishStep],
) -> tuple[list[PublishStep], dict[str, list[str]], IntegrationError | None]:
    created: dict[str, list[str]] = {}
    context: dict[str, Any] = {}
    done: list[PublishStep] = []
    by_key = {item.relative_path: item for item in plan.files}

    def run_step(step: PublishStep) -> PublishStep:
        key = step.key
        if key == "resolve_task":
            task = client.get_task(options.task_id)
            context["task"] = task
            return replace(step, status=STEP_DONE, result_id=task.get("id") if isinstance(task.get("id"), str) else options.task_id)
        if key == "resolve_task_status":
            status = client.find_task_status(str(options.task_status))
            context["task_status_id"] = status["id"]
            return replace(step, status=STEP_DONE, result_id=status["id"])
        if key == "resolve_software":
            software = client.find_software(options.software)
            context["software_id"] = software["id"]
            return replace(step, status=STEP_DONE, result_id=software["id"])
        if key == "resolve_output_type":
            output_type = client.find_output_type(options.output_type)
            context["output_type_id"] = output_type["id"]
            return replace(step, status=STEP_DONE, result_id=output_type["id"])
        if key == "working_file":
            working = client.create_working_file(
                options.task_id, name=plan.asset_name or "main", comment=f"Catalog Anchor · {plan.asset_name}",
                description=f"Catalog Anchor · {plan.source_blend}", software_id=context["software_id"],
            )
            context["working_file_id"] = working["id"]
            created.setdefault("working_file", []).append(working["id"])
            return replace(step, status=STEP_DONE, result_id=working["id"])
        if key == "working_file_data":
            identifier = context["working_file_id"]
            client.update_working_file(identifier, {"data": _catalog_anchor_data(plan)})
            return replace(step, status=STEP_DONE, route=f"/data/working-files/{identifier}", result_id=identifier)
        if key.startswith("output_file:"):
            item = by_key[key.split(":", 1)[1]]
            task = context["task"]
            output = client.create_output_file(
                task["entity_id"], output_type_id=context["output_type_id"], task_type_id=task["task_type_id"],
                name=item.output_name, comment=f"Catalog Anchor · {item.relative_path}", extension=item.extension,
                representation=item.format, working_file_id=context.get("working_file_id"),
            )
            context[f"output:{item.relative_path}"] = output["id"]
            created.setdefault("output_file", []).append(output["id"])
            return replace(step, status=STEP_DONE, route=f"/data/entities/{task['entity_id']}/output-files/new", result_id=output["id"])
        if key.startswith("output_file_data:"):
            item = by_key[key.split(":", 1)[1]]
            identifier = context[f"output:{item.relative_path}"]
            payload: dict[str, Any] = {"data": _catalog_anchor_data(plan, item), "source": "catalog_anchor"}
            if item.size_bytes <= INT32_MAX:
                payload["size"] = item.size_bytes
            client.update_output_file(identifier, payload)
            return replace(step, status=STEP_DONE, route=f"/data/output-files/{identifier}", result_id=identifier)
        if key == "comment":
            status_id = context.get("task_status_id") or context["task"]["task_status_id"]
            comment = client.comment_task(options.task_id, task_status_id=status_id, comment=plan.comment)
            context["comment_id"] = comment["id"]
            created.setdefault("comment", []).append(comment["id"])
            return replace(step, status=STEP_DONE, result_id=comment["id"])
        if key == "preview":
            preview = client.add_preview(options.task_id, context["comment_id"])
            context["preview_file_id"] = preview["id"]
            created.setdefault("preview_file", []).append(preview["id"])
            return replace(step, status=STEP_DONE, route=f"/actions/tasks/{options.task_id}/comments/{context['comment_id']}/add-preview",
                           result_id=preview["id"])
        if key == "preview_upload":
            assert plan.preview is not None
            identifier = context["preview_file_id"]
            client.upload_preview(identifier, plan.preview.absolute_path)
            return replace(step, status=STEP_DONE, route=f"/pictures/preview-files/{identifier}", result_id=identifier)
        raise KitsuConfigError(f"Etapa desconhecida: {key}")  # pragma: no cover - defesa

    for index, step in enumerate(steps):
        try:
            done.append(run_step(step))
        except IntegrationError as exc:
            _LOG.error("Falha na etapa %s da publicação Kitsu: %s", step.key, exc.code)
            done.append(replace(step, status=STEP_FAILED, detail=client._redact(str(exc))[:500]))
            done.extend(replace(rest, status=STEP_SKIPPED, detail="Não executado após falha anterior.") for rest in steps[index + 1:])
            return done, created, exc
    return done, created, None


# --------------------------------------------------------------------------- CLI


def load_manifest(path: str | Path, *, max_bytes: int = MAX_MANIFEST_BYTES) -> dict[str, Any]:
    """Carrega um manifesto JSON com limite de tamanho e JSON estrito (sem NaN/Infinity).

    Raises:
        KitsuManifestError: Arquivo ausente, grande demais, ilegível ou não-objeto.
    """
    source = Path(path).expanduser()
    if not source.is_file():
        raise KitsuManifestError(f"Manifesto não encontrado: {source}.")
    try:
        size = source.stat().st_size
    except OSError as exc:
        raise KitsuManifestError(f"Manifesto ilegível ({source.name}): {exc.strerror or exc}") from exc
    if size > max_bytes:
        raise KitsuManifestError(f"Manifesto com {size} bytes excede o limite de {max_bytes}.")

    def reject_constant(value: str) -> Any:
        raise ValueError(f"constante não permitida em JSON: {value}")

    try:
        with source.open("rb") as stream:  # leitura limitada: o arquivo pode crescer depois do ``stat``
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise KitsuManifestError(f"Manifesto excede o limite de {max_bytes} bytes.")
        data = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:  # RecursionError: JSON aninhado ao extremo
        raise KitsuManifestError(f"Manifesto ilegível ({source.name}): {exc}") from exc
    if not isinstance(data, dict):
        raise KitsuManifestError("O manifesto deve ser um objeto JSON.")
    return data


def build_parser() -> argparse.ArgumentParser:
    """Parser da CLI (``--help`` documenta opções e códigos de saída)."""
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.integrations.kitsu",
        description="Publica um manifesto Catalog Anchor no Kitsu/Zou (dry-run por padrão; use --publish para enviar).",
        epilog=(
            f"Token: variável {DEFAULT_TOKEN_ENV} (ou --token-env). URL: --url ou {DEFAULT_URL_ENV}. "
            "Códigos de saída: 0 ok; 1 manifesto com erros; 2 uso inválido; 3 configuração/entrada inválida; "
            "4 falha remota (pode haver publicação parcial)."
        ),
    )
    parser.add_argument("manifest", help="Arquivo *.catalog.json gerado pela exportação")
    parser.add_argument("--task-id", required=True, help="UUID da tarefa Kitsu")
    parser.add_argument("--url", default=None, help=f"URL do Kitsu (padrão: ${DEFAULT_URL_ENV})")
    parser.add_argument("--token-env", default=DEFAULT_TOKEN_ENV, help="Nome da variável de ambiente com o token JWT")
    parser.add_argument("--status", default=None, help="Nome/short_name do status a aplicar (ex.: wfa)")
    parser.add_argument("--output-type", default=DEFAULT_OUTPUT_TYPE, help="Tipo de saída Kitsu (padrão: Geometry)")
    parser.add_argument("--software", default=DEFAULT_SOFTWARE, help="Software do working file (padrão: Blender)")
    parser.add_argument("--comment-prefix", default="", help="Texto antes do resumo automático")
    parser.add_argument("--preview", default=None, help="Arquivo de preview explícito (imagem, vídeo, GLB...)")
    parser.add_argument("--no-working-file", action="store_true", help="Não cria working_file")
    parser.add_argument("--no-output-files", action="store_true", help="Não cria output_files")
    parser.add_argument("--no-preview", action="store_true", help="Não anexa preview")
    parser.add_argument("--skip-file-check", action="store_true", help="Não confere tamanho/SHA-256 em disco")
    parser.add_argument("--allow-unverified", action="store_true", help="Aceita manifesto com export.status != verified")
    parser.add_argument("--allow-insecure-http", action="store_true", help="Permite http:// fora de localhost")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Timeout por requisição (s)")
    parser.add_argument("--retries", type=int, default=3, help="Novas tentativas (0–10)")
    parser.add_argument("--publish", action="store_true", help="Envia de fato (sem isso, apenas planeja)")
    parser.add_argument("--json", action="store_true", help="Imprime o relatório JSON em stdout")
    parser.add_argument("--report", default=None, help="Grava o relatório JSON (escrita atômica)")
    parser.add_argument("--verbose", action="store_true", help="Logs detalhados em stderr")
    return parser


def _print_human(report: KitsuPublishReport, stream: Any) -> None:
    mode = "DRY-RUN" if report.dry_run else "PUBLICAÇÃO"
    state = "OK" if report.ok else "FALHOU"
    print(f"[{mode}] {state} — asset {report.asset_name or '?'} → tarefa {report.task_id} ({report.api})", file=stream)
    for step in report.steps:
        suffix = f" → {step.result_id}" if step.result_id and step.status == STEP_DONE else ""
        detail = f" ({step.detail})" if step.detail else ""
        print(f"  [{step.status}] {step.method} {step.route}: {step.description}{suffix}{detail}", file=stream)
    for issue in report.issues:
        print(f"  {issue.level.value.upper()} {issue.code} {issue.path}: {issue.message}", file=stream)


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
        url = args.url or env.get(DEFAULT_URL_ENV, "")
        config = KitsuConfig(
            base_url=url, token_env=args.token_env, timeout_s=args.timeout,
            retry=RetryPolicy(max_retries=args.retries), allow_insecure_http=args.allow_insecure_http,
        )
        options = KitsuPublishOptions(
            task_id=args.task_id, task_status=args.status, output_type=args.output_type, software=args.software,
            include_working_file=not args.no_working_file, include_output_files=not args.no_output_files,
            include_preview=not args.no_preview, preview_path=args.preview, verify_files=not args.skip_file_check,
            require_verified=not args.allow_unverified, comment_prefix=args.comment_prefix,
        )
        manifest_path = Path(args.manifest).expanduser().resolve()
        manifest = load_manifest(manifest_path)
    except IntegrationError as exc:
        print(f"ERRO [{exc.code}]: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        report = publish_manifest(manifest, manifest_dir=manifest_path.parent, options=options, config=config,
                                  dry_run=not args.publish, environ=env, transport=transport)
    except SecretLeakError as exc:  # defesa final: o relatório conteria o token; nada é impresso
        print(f"ERRO [{exc.code}]: {exc}", file=sys.stderr)
        return EXIT_ISSUES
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
    if any(issue.code in {"KITSU_TOKEN_MISSING", "SECRET_INVALID"} for issue in report.errors):
        return EXIT_CONFIG
    return EXIT_REMOTE if report.remote_failure or any(i.path == "kitsu" for i in report.errors) else EXIT_ISSUES


__all__ = [
    "AUTO_PREVIEW_PRIORITY", "DEFAULT_OUTPUT_TYPE", "DEFAULT_SOFTWARE", "DEFAULT_TOKEN_ENV", "DEFAULT_URL_ENV",
    "EXIT_CONFIG", "EXIT_ISSUES", "EXIT_OK", "EXIT_REMOTE", "EXIT_USAGE", "KITSU_PREVIEW_EXTENSIONS",
    "KitsuAuthError", "KitsuClient", "KitsuConfig", "KitsuConfigError", "KitsuError", "KitsuHTTPError",
    "KitsuLookupError", "KitsuManifestError", "KitsuNotFoundError", "KitsuPermissionError", "KitsuPublishOptions",
    "KitsuPublishReport", "KitsuResponseError", "PlannedFile", "PublicationPlan", "PublishStep", "build_comment",
    "build_parser", "file_sha256", "load_manifest", "main", "plan_publication", "publish_manifest",
    "secret_from_env_safe",
]


if __name__ == "__main__":  # pragma: no cover - execução direta
    raise SystemExit(main())
