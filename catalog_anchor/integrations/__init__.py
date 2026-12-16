"""Infraestrutura comum das integrações externas opt-in do Catalog Anchor (somente stdlib).

Propósito
    Concentrar o que Kitsu/Zou (``kitsu``), webhooks (``webhook``) e o servidor MCP
    (``tools/mcp_server.py``) compartilham: hierarquia de erros, validação de JSON Schema (subconjunto), manipulação de segredos,
    detecção de vazamentos, validação de URLs, política de novas tentativas e um transporte
    HTTP baseado em ``urllib`` que **não segue redirecionamentos** (evita reenviar o
    cabeçalho ``Authorization`` ou a assinatura HMAC para outro host).

Limites e garantias
    * Nenhuma chamada de rede acontece na importação; toda integração é explicitamente
      solicitada (``publish``/``send``) e respeita ``bpy.app.online_access`` quando executada
      dentro do Blender 4.2+ (preferência "Allow Online Access").
    * Segredos (tokens, chaves HMAC) só entram via variáveis de ambiente e ficam encapsulados
      em ``SecretValue``, cujo ``repr``/``str`` é sempre ``***``; nunca são registrados em log,
      gravados em manifesto ou incluídos em relatórios.
    * ``catalog_anchor.core`` nunca importa este pacote; aqui não se importa ``bpy``.
    * Corpos de resposta são limitados em tamanho; URLs com credenciais embutidas são recusadas.
"""

from __future__ import annotations

import email.utils
import http.client
import ipaddress
import json
import logging
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

_LOG = logging.getLogger(__name__)

#: Tamanho máximo padrão de um corpo de resposta HTTP lido para memória.
DEFAULT_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
#: Tamanho máximo de URL aceito nas fronteiras.
MAX_URL_LENGTH = 2048
#: Profundidade máxima percorrida ao procurar segredos em estruturas JSON.
MAX_SCAN_DEPTH = 64
#: Comprimento mínimo de um segredo literal para busca por substring (evita falsos positivos).
MIN_SECRET_LENGTH_FOR_SCAN = 6
#: Hosts considerados de loopback (HTTP sem TLS permitido apenas para eles).
LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
#: Métodos HTTP idempotentes (elegíveis a novas tentativas em falha de transporte).
IDEMPOTENT_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})
#: Valor usado no lugar de qualquer segredo redigido.
REDACTED = "***"


def _package_version() -> str:
    try:
        from .. import bl_info  # import tardio: o pacote raiz é leve fora do Blender
    except ImportError:  # pragma: no cover - layout inesperado
        return "0.0.0"
    version = bl_info.get("version", (0, 0, 0))
    return ".".join(str(part) for part in version)


#: User-Agent sem dados pessoais nem identificadores de máquina.
USER_AGENT = f"CatalogAnchor/{_package_version()} (integrations; stdlib-urllib)"


# --------------------------------------------------------------------------- erros


class IntegrationError(RuntimeError):
    """Erro base de integrações; ``code`` é estável e em MAIÚSCULAS.

    Args:
        message: Mensagem acionável em pt-BR (nunca contém segredos).
        code: Código estável; padrão é o ``default_code`` da classe.
    """

    default_code = "INTEGRATION_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code or self.default_code


class IntegrationConfigError(IntegrationError, ValueError):
    """Configuração inválida (URL, variável de ambiente ausente, limites fora da faixa)."""

    default_code = "INTEGRATION_CONFIG_INVALID"


class NetworkDisabledError(IntegrationError):
    """Acesso à rede bloqueado pela preferência "Allow Online Access" do Blender."""

    default_code = "NETWORK_DISABLED"


class SecretLeakError(IntegrationError):
    """Um payload/relatório conteria segredo; ``paths`` lista apenas os locais (nunca valores)."""

    default_code = "SECRET_LEAK_BLOCKED"

    def __init__(self, message: str, *, paths: Iterable[str] = (), code: str | None = None) -> None:
        super().__init__(message, code=code)
        self.paths = tuple(paths)


class TransportError(IntegrationError):
    """Falha de rede (DNS, conexão, TLS, timeout) depois de esgotadas as tentativas."""

    default_code = "TRANSPORT_ERROR"


class ResponseTooLargeError(IntegrationError):
    """Resposta HTTP maior que o limite configurado."""

    default_code = "RESPONSE_TOO_LARGE"


# --------------------------------------------------------------------------- segredos


class SecretValue:
    """Segredo opaco: ``repr``/``str`` nunca revelam o valor; ``reveal()`` é explícito.

    Args:
        value: Texto não vazio, sem quebras de linha nem caracteres de controle
            (impede injeção de cabeçalhos HTTP).

    Raises:
        IntegrationConfigError: Valor vazio ou com caracteres de controle.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise IntegrationConfigError("O segredo está vazio; defina um valor não vazio na variável de ambiente.")
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise IntegrationConfigError(
                "O segredo contém quebras de linha ou caracteres de controle; copie o token novamente sem espaços extras.",
                code="SECRET_INVALID",
            )
        self._value = value.strip()

    def reveal(self) -> str:
        """Retorna o valor real; use somente ao montar cabeçalhos/assinaturas."""
        return self._value

    def __repr__(self) -> str:
        return f"SecretValue({REDACTED!r})"

    def __str__(self) -> str:
        return REDACTED

    def __reduce__(self) -> Any:  # impede pickling acidental (ex.: multiprocessing, caches)
        raise TypeError("SecretValue não pode ser serializado.")


def secret_from_env(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
    required: bool = False,
    purpose: str = "integração",
) -> SecretValue | None:
    """Lê um segredo de variável de ambiente.

    Args:
        name: Nome da variável (``[A-Za-z_][A-Za-z0-9_]*``).
        environ: Mapeamento alternativo (testes); padrão ``os.environ``.
        required: Lança erro quando a variável está ausente/vazia.
        purpose: Texto usado na mensagem de erro.

    Returns:
        ``SecretValue`` ou ``None`` quando ausente e não obrigatório.

    Raises:
        IntegrationConfigError: Nome inválido, valor inválido ou ausente com ``required``.
    """
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise IntegrationConfigError(f"Nome de variável de ambiente inválido: {name!r}.")
    source = os.environ if environ is None else environ
    raw = source.get(name)
    if raw is None or not str(raw).strip():
        if required:
            raise IntegrationConfigError(
                f"A variável de ambiente {name} não está definida; defina-a com o segredo da {purpose} "
                "antes de executar (o valor nunca é gravado em logs, manifestos ou no .blend).",
                code="SECRET_MISSING",
            )
        return None
    return SecretValue(str(raw))


_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SENSITIVE_PARTS: frozenset[str] = frozenset({
    "password", "passwd", "passphrase", "pwd", "secret", "secrets", "token", "tokens", "apikey",
    "authorization", "auth", "cookie", "cookies", "credential", "credentials", "bearer", "jwt",
    "privatekey", "sessionid", "accesskey", "secretkey",
})
_SENSITIVE_PAIRS: frozenset[tuple[str, str]] = frozenset({
    ("api", "key"), ("private", "key"), ("access", "key"), ("secret", "key"), ("session", "id"),
    ("client", "secret"), ("signing", "key"),
})
#: Sufixos que indicam *nome* de variável (não o valor do segredo), ex.: ``token_env``.
_NAME_ONLY_SUFFIXES: frozenset[str] = frozenset({"env", "envvar", "variable"})

_SECRET_VALUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("url_credentials", re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")),
    ("slack_webhook", re.compile(r"hooks\.slack\.com/services/[A-Za-z0-9/]{10,}")),
)


def _key_parts(key: str) -> list[str]:
    spaced = _CAMEL_BOUNDARY.sub("_", key)
    return [part for part in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if part]


def is_sensitive_key(key: Any) -> bool:
    """Indica se o nome de campo sugere segredo (``api_key``, ``Authorization``, ``kitsuToken``...).

    Nomes que apenas *referenciam* variáveis de ambiente (``token_env``) não são sensíveis;
    ``author`` não é confundido com ``auth``.
    """
    if not isinstance(key, str):
        return False
    parts = _key_parts(key)
    if not parts or parts[-1] in _NAME_ONLY_SUFFIXES or tuple(parts[-2:]) == ("env", "var"):
        return False
    if any(part in _SENSITIVE_PARTS for part in parts):
        return True
    return any(pair in _SENSITIVE_PAIRS for pair in zip(parts, parts[1:]))


def secret_pattern_name(text: str) -> str | None:
    """Nome do padrão de segredo encontrado em ``text`` (JWT, Bearer, chave privada...) ou ``None``."""
    for name, pattern in _SECRET_VALUE_PATTERNS:
        if pattern.search(text):
            return name
    return None


def _secret_strings(secrets: Iterable[SecretValue | str | None]) -> list[str]:
    values: list[str] = []
    for item in secrets:
        if item is None:
            continue
        value = item.reveal() if isinstance(item, SecretValue) else str(item)
        if len(value) >= MIN_SECRET_LENGTH_FOR_SCAN:
            values.append(value)
    return values


def _child_path(path: str, key: Any) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    text = str(key)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        return f"{path}.{text}"
    return f"{path}[{json.dumps(text, ensure_ascii=False)}]"


def find_secret_leaks(
    data: Any,
    *,
    secrets: Iterable[SecretValue | str | None] = (),
    root: str = "$",
) -> list[str]:
    """Procura segredos em uma estrutura JSON-like sem jamais devolver os valores.

    Detecta: (1) campos com nome sensível contendo texto não vazio; (2) textos com formato de
    segredo conhecido (JWT, ``Bearer ...``, chave privada, tokens GitHub/Slack/AWS, URL com
    credenciais); (3) ocorrências literais dos ``secrets`` informados (também em chaves).

    Args:
        data: Estrutura composta de ``dict``/``list``/``tuple``/escalares.
        secrets: Segredos conhecidos cuja presença literal é proibida.
        root: Prefixo do caminho retornado.

    Returns:
        Lista ordenada de ``"caminho: motivo"``; vazia quando nada suspeito foi encontrado.

    Raises:
        IntegrationError: Estrutura mais profunda que ``MAX_SCAN_DEPTH`` (possível ciclo).
    """
    literal = _secret_strings(secrets)
    findings: list[str] = []

    def scan_text(text: str, path: str, sensitive: bool) -> None:
        if sensitive and text.strip():
            findings.append(f"{path}: campo sensível com valor")
            return
        if any(value in text for value in literal):
            findings.append(f"{path}: contém segredo configurado")
            return
        pattern = secret_pattern_name(text)
        if pattern is not None:
            findings.append(f"{path}: valor com formato de segredo ({pattern})")

    def walk(value: Any, path: str, sensitive: bool, depth: int) -> None:
        if depth > MAX_SCAN_DEPTH:
            raise IntegrationError(
                f"Estrutura excede {MAX_SCAN_DEPTH} níveis em {path}; verifique se há referências cíclicas.",
                code="PAYLOAD_TOO_DEEP",
            )
        if isinstance(value, Mapping):
            for key, item in value.items():
                child = _child_path(path, key)
                if isinstance(key, str) and any(secret in key for secret in literal):
                    findings.append(f"{child}: nome de campo contém segredo configurado")
                walk(item, child, sensitive or is_sensitive_key(key), depth + 1)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, _child_path(path, index), sensitive, depth + 1)
        elif isinstance(value, str):
            scan_text(value, path, sensitive)
        elif isinstance(value, (bytes, bytearray)):
            scan_text(bytes(value).decode("utf-8", errors="replace"), path, sensitive)

    walk(data, root, False, 0)
    return sorted(set(findings))


def assert_no_secret_leaks(
    data: Any,
    *,
    secrets: Iterable[SecretValue | str | None] = (),
    context: str = "payload",
) -> None:
    """Lança ``SecretLeakError`` se ``find_secret_leaks`` encontrar algo.

    Raises:
        SecretLeakError: Com os caminhos suspeitos (sem valores) em ``paths``.
    """
    leaks = find_secret_leaks(data, secrets=secrets)
    if leaks:
        raise SecretLeakError(
            f"Envio bloqueado: o {context} conteria dados sensíveis em {', '.join(leaks[:10])}"
            + (" (…)" if len(leaks) > 10 else "")
            + ". Remova tokens/senhas dos dados; segredos devem vir só de variáveis de ambiente.",
            paths=leaks,
        )


def redact_text(text: str, secrets: Iterable[SecretValue | str | None] = ()) -> str:
    """Substitui segredos literais e padrões conhecidos por ``***``."""
    result = str(text)
    for value in sorted(_secret_strings(secrets), key=len, reverse=True):
        result = result.replace(value, REDACTED)
    for _name, pattern in _SECRET_VALUE_PATTERNS:
        result = pattern.sub(REDACTED, result)
    return result


_WINDOWS_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/])")


def is_absolute_local_path(text: str) -> bool:
    """``True`` para caminhos absolutos locais (``C:\\...``, ``\\\\host\\...``, ``/home/...``).

    Caminhos relativos do Blender (``//pasta``) e URLs não são considerados absolutos.
    """
    if not isinstance(text, str) or not text or "\n" in text:
        return False
    if _WINDOWS_ABSOLUTE.match(text):
        return True
    return text.startswith("/") and not text.startswith("//")


def _basename_of(text: str) -> str:
    return re.split(r"[\\/]", text.rstrip("\\/"))[-1] or REDACTED


def scrub_secrets(
    data: Any,
    *,
    secrets: Iterable[SecretValue | str | None] = (),
    redact_local_paths: bool = False,
) -> Any:
    """Cópia profunda JSON-compatível sem segredos.

    Campos de nome sensível são removidos; textos com segredo literal/padrão são redigidos;
    opcionalmente caminhos absolutos locais viram apenas o nome do arquivo (privacidade:
    evita expor usuário/estrutura de pastas da máquina).

    Raises:
        IntegrationError: Estrutura profunda demais ou tipo não serializável.
    """
    literal = _secret_strings(secrets)

    def clean_text(text: str) -> str:
        value = redact_text(text, literal) if (literal or secret_pattern_name(text)) else text
        if redact_local_paths and is_absolute_local_path(value):
            return _basename_of(value)
        return value

    def walk(value: Any, depth: int) -> Any:
        if depth > MAX_SCAN_DEPTH:
            raise IntegrationError(f"Estrutura excede {MAX_SCAN_DEPTH} níveis.", code="PAYLOAD_TOO_DEEP")
        if isinstance(value, Mapping):
            cleaned: dict[str, Any] = {}
            for key, item in value.items():
                if is_sensitive_key(key):
                    continue
                cleaned[clean_text(str(key))] = walk(item, depth + 1)
            return cleaned
        if isinstance(value, (list, tuple)):
            return [walk(item, depth + 1) for item in value]
        if isinstance(value, str):
            return clean_text(value)
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise IntegrationError("Payload contém número não finito (NaN/Infinito).", code="PAYLOAD_NOT_JSON")
            return value
        if isinstance(value, Path):
            return clean_text(str(value))
        raise IntegrationError(
            f"Tipo não serializável no payload: {type(value).__name__}; converta para texto/número antes de enviar.",
            code="PAYLOAD_NOT_JSON",
        )

    return walk(data, 0)


def canonical_json_bytes(data: Any) -> bytes:
    """JSON canônico (chaves ordenadas, sem espaços, UTF-8) — base para hashes e HMAC.

    Raises:
        IntegrationError: Dados não serializáveis ou com NaN/Infinito.
    """
    try:
        text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise IntegrationError(f"Dados não serializáveis em JSON canônico: {exc}", code="PAYLOAD_NOT_JSON") from exc
    return text.encode("utf-8")


def write_json_atomic(path: str | Path, data: Any) -> Path:
    """Grava JSON (indentado, chaves ordenadas) de forma atômica: temporário + ``os.replace``.

    Raises:
        IntegrationError: Falha de E/S ou dados não serializáveis.
    """
    target = Path(path).expanduser().resolve()
    try:
        text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    except (TypeError, ValueError) as exc:
        raise IntegrationError(f"Relatório não serializável: {exc}", code="PAYLOAD_NOT_JSON") from exc
    temp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temp_name = stream.name
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        temp_name = None
    except OSError as exc:
        raise IntegrationError(f"Não foi possível gravar {target}: {exc}", code="REPORT_WRITE_FAILED") from exc
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
    return target


# --------------------------------------------------------------------------- URLs


#: Hosts escritos só com números/pontos/hex (``2130706433``, ``0x7f.1``, ``017700000001``): o resolvedor do
#: sistema os interpreta como IPv4, o que permitiria disfarçar loopback/metadados de nuvem.
_NUMERIC_HOST = re.compile(r"(?:0[xX][0-9a-fA-F]*|\d+)(?:\.(?:0[xX][0-9a-fA-F]*|\d+))*")


def _reject_dangerous_host(host: str, purpose: str) -> None:
    """Recusa hosts que apontam para endereços de link local (metadados de nuvem), não especificados ou multicast.

    Faixas privadas (10/8, 192.168/16...) continuam permitidas: um Kitsu/webhook em rede interna é um uso legítimo.
    Formas numéricas não canônicas de IPv4 são recusadas porque disfarçam o endereço real.

    Raises:
        IntegrationConfigError: ``URL_HOST_BLOCKED``.
    """
    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    candidate = candidate.split("%", 1)[0]  # zona IPv6 (fe80::1%eth0)
    candidate = candidate.rstrip(".")  # FQDN com ponto final: ``169.254.169.254.`` é o mesmo endereço
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(candidate)
    except ValueError:
        address = None
        if _NUMERIC_HOST.fullmatch(candidate):
            raise IntegrationConfigError(
                f"O host da URL do {purpose} usa uma forma numérica ambígua ({host!r}); escreva o IPv4 em notação "
                "decimal com pontos (a.b.c.d) ou use o nome do servidor.",
                code="URL_HOST_BLOCKED",
            ) from None
    if address is None:
        return
    if any(_is_unroutable(item) for item in _embedded_addresses(address)):
        raise IntegrationConfigError(
            f"O host da URL do {purpose} ({host}) é um endereço de link local/não roteável (por exemplo, metadados de "
            "nuvem 169.254.169.254); informe o endereço real do servidor.",
            code="URL_HOST_BLOCKED",
        )


_NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")


def _is_unroutable(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address.is_link_local or address.is_unspecified or address.is_multicast


def _embedded_addresses(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """O próprio endereço e os IPv4 que um IPv6 de tradução carrega (mapeado, 6to4, Teredo, NAT64, compatível)."""
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            found.append(address.ipv4_mapped)
        if address.sixtofour is not None:
            found.append(address.sixtofour)
        if address.teredo is not None:
            found.append(address.teredo[1])
        packed = address.packed
        if address in _NAT64_PREFIX or not any(packed[:12]):  # 64:ff9b::/96 e ::a.b.c.d (IPv4-compatível)
            found.append(ipaddress.IPv4Address(packed[12:]))
    return found


def validate_endpoint_url(url: Any, *, allow_insecure_http: bool = False, purpose: str = "endpoint") -> str:
    """Valida uma URL de serviço externo.

    Regras: texto ≤ 2048 caracteres sem espaços/controle; esquema ``https`` (``http`` só para
    loopback ou com ``allow_insecure_http``); host obrigatório e fora de link local/não especificado/
    multicast (``URL_HOST_BLOCKED``); sem ``usuário:senha@``; sem fragmento; porta válida.

    Returns:
        URL normalizada (sem espaços nas pontas).

    Raises:
        IntegrationConfigError: Qualquer regra violada (mensagem acionável).
    """
    if not isinstance(url, str) or not url.strip():
        raise IntegrationConfigError(f"Informe a URL do {purpose} (ex.: https://servidor.exemplo/api).")
    text = url.strip()
    if len(text) > MAX_URL_LENGTH:
        raise IntegrationConfigError(f"A URL do {purpose} excede {MAX_URL_LENGTH} caracteres.")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in text):
        raise IntegrationConfigError(f"A URL do {purpose} contém espaços ou caracteres de controle.")
    parsed = urllib.parse.urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise IntegrationConfigError(f"A URL do {purpose} deve usar https:// (recebido esquema {parsed.scheme or 'vazio'!r}).")
    if parsed.username is not None or parsed.password is not None:
        raise IntegrationConfigError(
            f"A URL do {purpose} não pode conter usuário/senha; use a variável de ambiente do token.",
            code="URL_HAS_CREDENTIALS",
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise IntegrationConfigError(f"A URL do {purpose} não tem host.")
    _reject_dangerous_host(host, purpose)
    try:
        _ = parsed.port
    except ValueError as exc:
        raise IntegrationConfigError(f"Porta inválida na URL do {purpose}.") from exc
    if parsed.fragment:
        raise IntegrationConfigError(f"A URL do {purpose} não pode conter fragmento (#...).")
    if scheme == "http" and host.rstrip(".") not in LOOPBACK_HOSTS and not allow_insecure_http:
        raise IntegrationConfigError(
            f"HTTP sem TLS só é aceito para localhost; use https:// para o {purpose} "
            "(ou habilite explicitamente allow_insecure_http em rede confiável).",
            code="URL_INSECURE",
        )
    return text


def redact_url(url: str) -> str:
    """Forma segura para logs: apenas ``esquema://host[:porta]`` (caminho/query podem conter segredos)."""
    try:
        parsed = urllib.parse.urlsplit(str(url))
        host = parsed.hostname or "?"
        if ":" in host:
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:
        return "<url inválida>"
    return f"{parsed.scheme or '?'}://{host}{port}/…"


# --------------------------------------------------------------------------- Blender


def online_access_allowed(bpy_module: Any | None = None) -> bool:
    """Consulta ``bpy.app.online_access`` (Blender 4.2+) sem importar ``bpy``.

    Fora do Blender (CLI/CI) retorna ``True``: a decisão de usar rede é do chamador, que já
    precisou pedir a operação explicitamente. Versões sem o atributo também retornam ``True``.
    """
    module = bpy_module if bpy_module is not None else sys.modules.get("bpy")
    if module is None:
        return True
    value = getattr(getattr(module, "app", None), "online_access", None)
    return True if value is None else bool(value)


def require_online_access(*, purpose: str, bpy_module: Any | None = None) -> None:
    """Garante que a rede está liberada.

    Raises:
        NetworkDisabledError: "Allow Online Access" desativado nas preferências do Blender.
    """
    if not online_access_allowed(bpy_module):
        raise NetworkDisabledError(
            f"{purpose}: o acesso online está desativado no Blender. Habilite em "
            "Edit > Preferences > System > Network > Allow Online Access e tente novamente."
        )


# --------------------------------------------------------------------------- HTTP


class FileStreamBody:
    """Corpo HTTP reiterável que transmite ``prefix`` + arquivo + ``suffix`` em blocos.

    Reabre o arquivo a cada iteração (permite novas tentativas) e verifica que o número de
    bytes lidos corresponde ao tamanho anunciado em ``Content-Length``.

    Args:
        path: Arquivo a transmitir.
        prefix: Bytes enviados antes do arquivo (ex.: cabeçalho multipart).
        suffix: Bytes enviados depois do arquivo.
        chunk_size: Tamanho do bloco de leitura.

    Raises:
        IntegrationError: Arquivo inacessível.
    """

    def __init__(self, path: str | Path, *, prefix: bytes = b"", suffix: bytes = b"", chunk_size: int = 1024 * 1024) -> None:
        self.path = Path(path)
        self.prefix = bytes(prefix)
        self.suffix = bytes(suffix)
        self.chunk_size = max(4096, int(chunk_size))
        try:
            self.file_size = self.path.stat().st_size
        except OSError as exc:
            raise IntegrationError(f"Arquivo para envio inacessível: {self.path.name} ({exc}).", code="UPLOAD_FILE_UNREADABLE") from exc

    @property
    def length(self) -> int:
        """Total de bytes do corpo."""
        return len(self.prefix) + self.file_size + len(self.suffix)

    def __iter__(self) -> Iterator[bytes]:
        if self.prefix:
            yield self.prefix
        sent = 0
        with self.path.open("rb") as stream:
            while True:
                chunk = stream.read(self.chunk_size)
                if not chunk:
                    break
                sent += len(chunk)
                if sent > self.file_size:
                    raise IntegrationError(f"{self.path.name} cresceu durante o envio; repita a operação.", code="UPLOAD_FILE_CHANGED")
                yield chunk
        if sent != self.file_size:
            raise IntegrationError(f"{self.path.name} mudou de tamanho durante o envio; repita a operação.", code="UPLOAD_FILE_CHANGED")
        if self.suffix:
            yield self.suffix

    def read_all(self) -> bytes:
        """Materializa o corpo inteiro (útil em testes e transportes simulados)."""
        return b"".join(self)


@dataclass(frozen=True)
class HttpRequest:
    """Requisição HTTP imutável; cabeçalhos e corpo ficam fora do ``repr`` (podem conter segredos)."""

    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    body: bytes | FileStreamBody | None = field(default=None, repr=False)
    timeout_s: float = 30.0

    def header(self, name: str) -> str | None:
        """Valor de cabeçalho sem diferenciar maiúsculas."""
        wanted = name.lower()
        return next((value for key, value in self.headers.items() if key.lower() == wanted), None)

    def body_bytes(self) -> bytes:
        """Corpo materializado (``b''`` quando ausente)."""
        if self.body is None:
            return b""
        if isinstance(self.body, FileStreamBody):
            return self.body.read_all()
        return bytes(self.body)


@dataclass(frozen=True)
class HttpResponse:
    """Resposta HTTP; ``headers`` com chaves minúsculas."""

    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def ok(self) -> bool:
        """``True`` para 2xx."""
        return 200 <= self.status < 300

    def header(self, name: str) -> str | None:
        """Valor de cabeçalho (chave sem diferenciar maiúsculas)."""
        return self.headers.get(name.lower())

    def json(self) -> Any:
        """Decodifica o corpo como JSON.

        Raises:
            IntegrationError: Corpo vazio ou JSON inválido (código ``RESPONSE_NOT_JSON``).
        """
        if not self.body:
            raise IntegrationError(f"Resposta HTTP {self.status} sem corpo JSON.", code="RESPONSE_NOT_JSON")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:  # RecursionError: aninhamento hostil
            raise IntegrationError(f"Resposta HTTP {self.status} não é JSON válido: {exc}", code="RESPONSE_NOT_JSON") from exc

    def text_excerpt(self, limit: int = 300) -> str:
        """Trecho decodificado do corpo para mensagens de erro (truncado)."""
        text = self.body[: limit * 4].decode("utf-8", errors="replace").strip()
        return text if len(text) <= limit else text[:limit] + "…"


class HttpTransport(Protocol):
    """Contrato de transporte injetável (testes usam implementações simuladas)."""

    def __call__(self, request: HttpRequest) -> HttpResponse:  # pragma: no cover - protocolo
        ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Recusa redirecionamentos: o 3xx chega ao chamador como resposta comum."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


#: Bloco de leitura do corpo de resposta (permite conferir o prazo total entre os blocos).
RESPONSE_CHUNK_BYTES = 64 * 1024
#: O prazo total para ler um corpo de resposta é este múltiplo do timeout por operação de socket (mínimo 30 s).
RESPONSE_DEADLINE_FACTOR = 4.0
MIN_RESPONSE_DEADLINE_S = 30.0


def _read_limited(
    stream: Any,
    limit: int,
    *,
    truncate: bool = False,
    deadline_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Lê até ``limit`` bytes em blocos; ``deadline_s`` limita o tempo *total* (o timeout do socket é por operação).

    Sem o prazo total, um servidor hostil que envia um byte a cada ``timeout`` segundos manteria a chamada
    (e a interface do Blender) presa por horas.

    Raises:
        ResponseTooLargeError: Mais de ``limit`` bytes (a menos que ``truncate``).
        TransportError: O corpo não terminou dentro de ``deadline_s``.
    """
    if stream is None:
        return b""
    started = clock()
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        if deadline_s is not None and clock() - started > deadline_s:
            raise TransportError(
                f"A resposta não terminou em {deadline_s:g}s (servidor lento demais); a conexão foi encerrada.",
                code="RESPONSE_TOO_SLOW",
            )
        block = stream.read(min(RESPONSE_CHUNK_BYTES, limit + 1 - total))
        if not block:
            break
        chunks.append(bytes(block))
        total += len(block)
    data = b"".join(chunks)
    if len(data) > limit:
        if truncate:
            return data[:limit]
        raise ResponseTooLargeError(f"A resposta excede o limite de {limit} bytes; aumente max_response_bytes se for esperado.")
    return data


def _response_deadline(timeout_s: float) -> float:
    return max(MIN_RESPONSE_DEADLINE_S, RESPONSE_DEADLINE_FACTOR * float(timeout_s))


def _lower_headers(items: Iterable[tuple[str, str]]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key, value in items:
        name = key.lower()
        headers[name] = f"{headers[name]}, {value}" if name in headers else value
    return headers


class UrllibTransport:
    """Transporte HTTP(S) padrão sobre ``urllib`` (sem dependências externas).

    Args:
        max_response_bytes: Limite de leitura do corpo de resposta.
        use_env_proxies: Usa proxies das variáveis de ambiente/sistema (padrão ``True``).
        truncate_oversize: Corta o corpo no limite em vez de falhar (para chamadores que descartam a resposta).
        ssl_context: Contexto TLS alternativo (ex.: CA corporativa). Verificação nunca é desligada aqui.
    """

    def __init__(
        self,
        *,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        use_env_proxies: bool = True,
        truncate_oversize: bool = False,
        ssl_context: Any | None = None,
    ) -> None:
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes < 1:
            raise IntegrationConfigError("max_response_bytes deve ser um inteiro positivo.")
        self.max_response_bytes = max_response_bytes
        self.truncate_oversize = bool(truncate_oversize)
        handlers: list[Any] = [_NoRedirectHandler()]
        if not use_env_proxies:
            handlers.append(urllib.request.ProxyHandler({}))
        if ssl_context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
        self._opener = urllib.request.build_opener(*handlers)

    def __call__(self, request: HttpRequest) -> HttpResponse:
        headers = dict(request.headers)
        data: Any = request.body
        if isinstance(request.body, FileStreamBody):
            headers["Content-Length"] = str(request.body.length)
        # O opener padrão também atende ``file:``, ``ftp:`` e ``data:``; esta camada só fala HTTP(S).
        if urllib.parse.urlsplit(str(request.url)).scheme.lower() not in {"http", "https"}:
            raise IntegrationConfigError(f"Esquema de URL não permitido na requisição: {redact_url(request.url)}.", code="URL_SCHEME_BLOCKED")
        try:
            urllib_request = urllib.request.Request(request.url, data=data, method=request.method, headers=headers)
        except ValueError as exc:
            raise IntegrationConfigError(f"URL inválida para requisição: {redact_url(request.url)}.") from exc
        deadline = _response_deadline(request.timeout_s)
        try:
            with self._opener.open(urllib_request, timeout=request.timeout_s) as response:
                return HttpResponse(
                    status=int(response.status),
                    headers=_lower_headers(response.headers.items()),
                    body=_read_limited(response, self.max_response_bytes, truncate=self.truncate_oversize, deadline_s=deadline),
                )
        except urllib.error.HTTPError as exc:
            try:
                body = _read_limited(exc, self.max_response_bytes, truncate=self.truncate_oversize, deadline_s=deadline)
            except (OSError, http.client.HTTPException):
                body = b""
            finally:
                exc.close()
            return HttpResponse(status=int(exc.code), headers=_lower_headers((exc.headers or {}).items()), body=body)
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise TransportError(f"Falha de rede ao acessar {redact_url(request.url)}: {reason}.") from exc
        except (TimeoutError, ConnectionError, http.client.HTTPException, OSError) as exc:
            raise TransportError(f"Falha de rede ao acessar {redact_url(request.url)}: {type(exc).__name__}: {exc}.") from exc


def parse_retry_after(value: str | None, *, now: float | None = None) -> float | None:
    """Interpreta ``Retry-After`` (segundos ou data HTTP); ``None`` quando ausente/inválido."""
    if value is None:
        return None
    text = value.strip()
    if re.fullmatch(r"\d{1,9}", text):
        return float(int(text))
    try:
        moment = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    reference = time.time() if now is None else now
    return max(0.0, moment.timestamp() - reference)


@dataclass(frozen=True)
class RetryPolicy:
    """Política de novas tentativas com backoff exponencial limitado.

    Métodos idempotentes repetem em ``retry_statuses`` e em falhas de transporte; métodos não
    idempotentes (POST) repetem apenas em ``non_idempotent_retry_statuses`` (429/503: o servidor
    sinaliza que não processou), evitando comentários/arquivos duplicados.

    Raises:
        IntegrationConfigError: Valores fora das faixas.
    """

    max_retries: int = 3
    backoff_base_s: float = 0.5
    backoff_max_s: float = 30.0
    retry_statuses: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})
    non_idempotent_retry_statuses: frozenset[int] = frozenset({429, 503})

    def __post_init__(self) -> None:
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or not 0 <= self.max_retries <= 10:
            raise IntegrationConfigError(f"max_retries deve ser inteiro entre 0 e 10; recebido: {self.max_retries!r}.")
        for name in ("backoff_base_s", "backoff_max_s"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise IntegrationConfigError(f"{name} deve ser número finito ≥ 0; recebido: {value!r}.")
        if self.backoff_base_s > self.backoff_max_s:
            raise IntegrationConfigError("backoff_base_s não pode ser maior que backoff_max_s.")
        object.__setattr__(self, "retry_statuses", frozenset(int(code) for code in self.retry_statuses))
        object.__setattr__(self, "non_idempotent_retry_statuses", frozenset(int(code) for code in self.non_idempotent_retry_statuses))

    def delay_for(self, attempt: int, retry_after: float | None = None) -> float:
        """Espera antes da tentativa ``attempt + 1`` (0-based); respeita ``Retry-After`` até o teto."""
        exponential = min(self.backoff_max_s, self.backoff_base_s * (2 ** max(0, attempt)))
        if retry_after is not None and math.isfinite(retry_after):
            return min(self.backoff_max_s, max(exponential, retry_after))
        return exponential

    def retries_status(self, method: str, status: int, attempt: int) -> bool:
        """Indica se a resposta ``status`` deve ser repetida na tentativa ``attempt``."""
        if attempt >= self.max_retries:
            return False
        allowed = self.retry_statuses if method.upper() in IDEMPOTENT_METHODS else self.non_idempotent_retry_statuses
        return status in allowed

    def retries_transport(self, method: str, attempt: int) -> bool:
        """Falhas de transporte só são repetidas para métodos idempotentes."""
        return attempt < self.max_retries and method.upper() in IDEMPOTENT_METHODS


@dataclass(frozen=True)
class SendOutcome:
    """Resposta final e quantidade de tentativas realizadas."""

    response: HttpResponse
    attempts: int


def send_with_retries(
    transport: HttpTransport,
    request: HttpRequest,
    *,
    policy: RetryPolicy,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> SendOutcome:
    """Envia ``request`` aplicando ``policy``; registra novas tentativas sem expor URL completa.

    Returns:
        ``SendOutcome`` com a última resposta (pode ser 4xx/5xx não repetível).

    Raises:
        TransportError: Falha de rede persistente (ou não repetível para POST).
    """
    attempt = 0
    while True:
        try:
            response = transport(request)
        except TransportError as exc:
            if not policy.retries_transport(request.method, attempt):
                raise TransportError(f"{exc} (tentativas: {attempt + 1})", code=exc.code) from exc
            delay = policy.delay_for(attempt)
            _LOG.warning("Falha de transporte em %s %s; nova tentativa em %.2fs (%d/%d).",
                         request.method, redact_url(request.url), delay, attempt + 1, policy.max_retries)
            sleep(delay)
            attempt += 1
            continue
        if policy.retries_status(request.method, response.status, attempt):
            delay = policy.delay_for(attempt, parse_retry_after(response.header("retry-after"), now=now()))
            _LOG.warning("HTTP %d em %s %s; nova tentativa em %.2fs (%d/%d).",
                         response.status, request.method, redact_url(request.url), delay, attempt + 1, policy.max_retries)
            sleep(delay)
            attempt += 1
            continue
        return SendOutcome(response=response, attempts=attempt + 1)


def utc_timestamp(clock: Callable[[], float] = time.time) -> str:
    """Instante UTC ISO-8601 com sufixo ``Z`` (segundos inteiros)."""
    return datetime.fromtimestamp(int(clock()), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- JSON de entrada


#: Tamanho máximo padrão de um arquivo JSON de entrada (manifestos, relatórios, resultados).
DEFAULT_MAX_JSON_BYTES = 32 * 1024 * 1024


def load_json_document(path: str | Path, *, max_bytes: int = DEFAULT_MAX_JSON_BYTES, what: str = "arquivo JSON") -> Any:
    """Carrega um arquivo JSON qualquer, com limite de tamanho e JSON estrito.

    Args:
        path: Caminho do arquivo (UTF-8; BOM aceito).
        max_bytes: Tamanho máximo aceito.
        what: Descrição usada nas mensagens ("manifesto", "relatório"...).

    Returns:
        O valor decodificado (objeto, lista ou escalar).

    Raises:
        IntegrationError: ``INPUT_UNREADABLE`` (ausente, grande demais, ilegível, JSON inválido
            ou com ``NaN``/``Infinity``).
    """
    source = Path(path).expanduser()
    if not source.is_file():
        raise IntegrationError(f"O {what} não foi encontrado: {source.name}.", code="INPUT_UNREADABLE")

    def reject_constant(value: str) -> Any:
        raise ValueError(f"constante não permitida em JSON: {value}")

    try:
        size = source.stat().st_size
        if size > max_bytes:
            raise IntegrationError(f"O {what} {source.name} tem {size} bytes; o limite é {max_bytes}.", code="INPUT_UNREADABLE")
        with source.open("rb") as stream:  # leitura limitada: o arquivo pode crescer depois do ``stat``
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise IntegrationError(f"O {what} {source.name} excede o limite de {max_bytes} bytes.", code="INPUT_UNREADABLE")
        return json.loads(raw.decode("utf-8-sig"), parse_constant=reject_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:  # JSONDecodeError é ValueError
        raise IntegrationError(f"O {what} {source.name} é ilegível: {exc}", code="INPUT_UNREADABLE") from exc


def load_json_object(path: str | Path, *, max_bytes: int = DEFAULT_MAX_JSON_BYTES, what: str = "arquivo JSON") -> dict[str, Any]:
    """Como ``load_json_document``, exigindo objeto JSON na raiz.

    Raises:
        IntegrationError: ``INPUT_UNREADABLE`` (inclui raiz que não é objeto).
    """
    data = load_json_document(path, max_bytes=max_bytes, what=what)
    if not isinstance(data, dict):
        raise IntegrationError(f"O {what} {Path(path).name} deve conter um objeto JSON na raiz.", code="INPUT_UNREADABLE")
    return data


# --------------------------------------------------------------------------- JSON Schema (subconjunto)


#: Palavras-chave puramente informativas (ignoradas na validação).
_SCHEMA_ANNOTATIONS: frozenset[str] = frozenset({
    "$schema", "$id", "$comment", "$defs", "definitions", "title", "description", "default", "examples",
    "format", "deprecated", "readOnly", "writeOnly", "contentEncoding", "contentMediaType",
})
#: Palavras-chave estruturais que este validador **não** implementa: recusadas em vez de ignoradas.
_SCHEMA_UNSUPPORTED: frozenset[str] = frozenset({
    "contains", "minContains", "maxContains", "dependentRequired", "dependentSchemas", "propertyNames",
    "unevaluatedProperties", "unevaluatedItems", "$dynamicRef", "$dynamicAnchor", "$recursiveRef", "multipleOf",
    "contentSchema",
})


@dataclass(frozen=True)
class SchemaViolation:
    """Violação de schema: ``path`` no estilo ``$.a.b[0]`` e ``message`` em pt-BR."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _schema_type_ok(name: str, value: Any) -> bool:
    if name == "object":
        return isinstance(value, Mapping)
    if name == "array":
        return isinstance(value, (list, tuple))
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and value.is_integer())
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    raise IntegrationError(f"Tipo de schema desconhecido: {name!r}.", code="SCHEMA_UNSUPPORTED")


def _schema_resolve(ref: Any, root: Any) -> Any:
    if not isinstance(ref, str) or not ref.startswith("#"):
        raise IntegrationError(f"Somente $ref locais ('#/...') são suportados; recebido: {ref!r}.", code="SCHEMA_UNSUPPORTED")
    node: Any = root
    for part in ref[1:].split("/"):
        if not part:
            continue
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, Mapping) or key not in node:
            raise IntegrationError(f"$ref não resolvido: {ref!r}.", code="SCHEMA_UNSUPPORTED")
        node = node[key]
    return node


def _schema_errors(value: Any, schema: Any, root: Any, path: str, depth: int) -> Iterator[SchemaViolation]:
    if depth > MAX_SCAN_DEPTH:
        raise IntegrationError(f"Schema/instância excede {MAX_SCAN_DEPTH} níveis em {path}.", code="PAYLOAD_TOO_DEEP")
    if schema is True:
        return
    if schema is False:
        yield SchemaViolation(path, "nenhum valor é permitido aqui")
        return
    if not isinstance(schema, Mapping):
        raise IntegrationError("Schema inválido: esperado objeto ou booleano.", code="SCHEMA_UNSUPPORTED")
    unsupported = sorted(set(schema) & _SCHEMA_UNSUPPORTED)
    if unsupported:
        raise IntegrationError(f"Palavra-chave de schema não suportada: {', '.join(unsupported)}.", code="SCHEMA_UNSUPPORTED")
    if "$ref" in schema:
        yield from _schema_errors(value, _schema_resolve(schema["$ref"], root), root, path, depth + 1)
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_schema_type_ok(str(name), value) for name in names):
            yield SchemaViolation(path, f"esperado tipo {' ou '.join(map(str, names))}; recebido {type(value).__name__}")
            return
    if "const" in schema and value != schema["const"]:
        yield SchemaViolation(path, f"o valor deve ser {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        allowed = ", ".join(repr(item) for item in schema["enum"][:12])
        yield SchemaViolation(path, f"valor {value!r} fora dos permitidos ({allowed})")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            yield SchemaViolation(path, f"texto com menos de {schema['minLength']} caractere(s)")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            yield SchemaViolation(path, f"texto com mais de {schema['maxLength']} caractere(s)")
        if "pattern" in schema:
            try:
                matched = re.search(str(schema["pattern"]), value) is not None
            except re.error as exc:
                raise IntegrationError(f"Padrão de schema inválido: {exc}", code="SCHEMA_UNSUPPORTED") from exc
            if not matched:
                yield SchemaViolation(path, f"texto não corresponde ao padrão {schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        for keyword, failed, text in (
            ("minimum", lambda limit: value < limit, "menor que o mínimo"),
            ("maximum", lambda limit: value > limit, "maior que o máximo"),
            ("exclusiveMinimum", lambda limit: value <= limit, "não é maior que"),
            ("exclusiveMaximum", lambda limit: value >= limit, "não é menor que"),
        ):
            if keyword in schema and failed(schema[keyword]):
                yield SchemaViolation(path, f"{text} {schema[keyword]}")
    if isinstance(value, (list, tuple)):
        if "minItems" in schema and len(value) < schema["minItems"]:
            yield SchemaViolation(path, f"lista com menos de {schema['minItems']} item(ns)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            yield SchemaViolation(path, f"lista com mais de {schema['maxItems']} item(ns)")
        prefix = schema.get("prefixItems", [])
        for index, (item, sub) in enumerate(zip(value, prefix)):
            yield from _schema_errors(item, sub, root, _child_path(path, index), depth + 1)
        if "items" in schema:
            for index in range(len(prefix), len(value)):
                yield from _schema_errors(value[index], schema["items"], root, _child_path(path, index), depth + 1)
        if schema.get("uniqueItems") and len({json.dumps(item, sort_keys=True, default=str) for item in value}) != len(value):
            yield SchemaViolation(path, "os itens da lista devem ser únicos")
    if isinstance(value, Mapping):
        for name in schema.get("required", []):
            if name not in value:
                yield SchemaViolation(path, f"campo obrigatório ausente: {name!r}")
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            yield SchemaViolation(path, f"objeto com menos de {schema['minProperties']} campo(s)")
        properties = schema.get("properties", {})
        patterns = schema.get("patternProperties", {})
        for key, item in value.items():
            child = _child_path(path, key)
            matched = False
            if key in properties:
                matched = True
                yield from _schema_errors(item, properties[key], root, child, depth + 1)
            for pattern, sub in patterns.items():
                if re.search(pattern, str(key)):
                    matched = True
                    yield from _schema_errors(item, sub, root, child, depth + 1)
            if not matched and "additionalProperties" in schema:
                extra = schema["additionalProperties"]
                if extra is False:
                    yield SchemaViolation(path, f"campo não permitido: {key!r}")
                else:
                    yield from _schema_errors(item, extra, root, child, depth + 1)
    for sub in schema.get("allOf", []):
        yield from _schema_errors(value, sub, root, path, depth + 1)
    if "anyOf" in schema and not any(next(_schema_errors(value, sub, root, path, depth + 1), None) is None for sub in schema["anyOf"]):
        yield SchemaViolation(path, "o valor não satisfaz nenhuma das alternativas permitidas")
    if "oneOf" in schema:
        valid = sum(1 for sub in schema["oneOf"] if next(_schema_errors(value, sub, root, path, depth + 1), None) is None)
        if valid != 1:
            yield SchemaViolation(path, f"o valor deve satisfazer exatamente uma alternativa ({valid} satisfeitas)")
    if "not" in schema and next(_schema_errors(value, schema["not"], root, path, depth + 1), None) is None:
        yield SchemaViolation(path, "o valor corresponde a um formato proibido")
    if "if" in schema:
        holds = next(_schema_errors(value, schema["if"], root, path, depth + 1), None) is None
        branch = schema.get("then") if holds else schema.get("else")
        if branch is not None:
            yield from _schema_errors(value, branch, root, path, depth + 1)


def validate_json_schema(instance: Any, schema: Any, *, max_errors: int = 50, root: str = "$") -> list[SchemaViolation]:
    """Valida ``instance`` contra um subconjunto do JSON Schema 2020-12 (somente stdlib).

    Suporta ``type``, ``enum``, ``const``, ``required``, ``properties``, ``patternProperties``,
    ``additionalProperties``, ``items``/``prefixItems``, limites numéricos/de tamanho,
    ``pattern``, ``uniqueItems``, ``allOf``/``anyOf``/``oneOf``/``not``/``if``-``then``-``else`` e
    ``$ref`` local. ``format`` é tratado como anotação. Palavras-chave estruturais não
    implementadas são **recusadas** (nunca ignoradas em silêncio).

    Args:
        instance: Valor JSON-like.
        schema: Schema (objeto ou booleano).
        max_errors: Máximo de violações devolvidas.
        root: Prefixo do caminho nas violações.

    Returns:
        Violações em ordem de descoberta (lista vazia = válido).

    Raises:
        IntegrationError: ``SCHEMA_UNSUPPORTED`` (schema fora do subconjunto) ou
            ``PAYLOAD_TOO_DEEP``.
    """
    limit = max(1, int(max_errors))
    result: list[SchemaViolation] = []
    for violation in _schema_errors(instance, schema, schema, root, 0):
        result.append(violation)
        if len(result) >= limit:
            break
    return result


__all__ = [
    "DEFAULT_MAX_JSON_BYTES", "DEFAULT_MAX_RESPONSE_BYTES", "IDEMPOTENT_METHODS", "LOOPBACK_HOSTS", "MAX_SCAN_DEPTH", "MAX_URL_LENGTH", "REDACTED",
    "USER_AGENT", "FileStreamBody", "HttpRequest", "HttpResponse", "HttpTransport", "IntegrationConfigError",
    "IntegrationError", "NetworkDisabledError", "ResponseTooLargeError", "RetryPolicy", "SecretLeakError",
    "SchemaViolation", "SecretValue", "SendOutcome", "TransportError", "UrllibTransport", "assert_no_secret_leaks",
    "canonical_json_bytes", "find_secret_leaks", "is_absolute_local_path", "is_sensitive_key",
    "load_json_document", "load_json_object", "online_access_allowed", "parse_retry_after", "redact_text", "redact_url", "require_online_access",
    "scrub_secrets", "secret_from_env", "secret_pattern_name", "send_with_retries", "utc_timestamp",
    "validate_endpoint_url", "validate_json_schema", "write_json_atomic",
]
