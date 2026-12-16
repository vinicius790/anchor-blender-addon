#!/usr/bin/env python3
"""Gerador e verificador de repositório remoto de extensões Blender (``index.json`` v1).

Propósito
    Implementa o item P5-1 do plano de desenvolvimento. A partir de extensões
    ``.zip`` (``blender_manifest.toml`` na raiz) gera, de forma determinística,
    os arquivos publicáveis em GitHub Pages ou qualquer servidor estático:

    - ``index.json`` no formato ``"version": "v1"`` consumido pelo Blender 4.2+
      (``blocklist`` e ``data[]`` com os campos do manifesto mais
      ``archive_url``, ``archive_size`` e ``archive_hash`` = ``sha256:<hex>``);
    - ``index.html`` estático (sem scripts, com CSP restritiva) para humanos;
    - ``.nojekyll`` (GitHub Pages serve os arquivos como estão);
    - cópia verificada dos arquivos ``.zip`` (opcional).

    Antes de indexar, cada extensão é auditada por ``check_release`` (estrutura
    ZIP, binários, segredos, manifesto, licença, permissões) e o manifesto é
    validado; extensões com erros não entram no índice e a construção falha.
    O subcomando ``verify`` confere um repositório já gerado (estrutura do
    índice, hashes/tamanhos, confinamento de caminhos e coerência com o
    manifesto de cada ``.zip``).

Limites
    Não faz upload nem acessa a rede: ``archive_url`` absolutos (``https://``)
    não são baixados na verificação (reportados como ``REPO_REMOTE_ARCHIVE_SKIPPED``).
    Não gera assinatura do índice. Só indexa extensões (``.zip``); wheels
    pertencem a ``check_release``/``sbom``.

Códigos de saída (CLI)
    0  repositório gerado/verificado sem issues bloqueantes;
    1  issues bloqueantes (auditoria, manifesto, duplicatas, índice inválido);
    2  uso inválido da linha de comando ou configuração inválida;
    3  falha de E/S ao ler/gravar arquivos.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import html
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
from types import ModuleType
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import quote, unquote, urlsplit

LOGGER = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = ROOT / "dist" / "extension-repo"
TOOL_NAME = "catalog-anchor-build-extension-repo"
TOOL_VERSION = "1.0.0"
REPORT_SCHEMA = "catalog-anchor.extension-repo/v1"

INDEX_VERSION = "v1"
INDEX_FILENAME = "index.json"
INDEX_HTML_FILENAME = "index.html"
NOJEKYLL_FILENAME = ".nojekyll"
ARCHIVE_HASH_PREFIX = "sha256:"
ARCHIVE_SUFFIX = ".zip"
DEFAULT_TITLE = "Catalog Anchor - repositório de extensões Blender"
BUILD_ONLY_MANIFEST_KEYS = frozenset({"build"})
GENERATED_KEYS = ("archive_url", "archive_size", "archive_hash")
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_INDEX_BYTES = 32 * 1024 * 1024
BLOCKLIST_REASON_MAX_LENGTH = 280
COPY_CHUNK_BYTES = 1 << 20
PYTHON_TAG_RE = re.compile(r"^(?:cp|py)(?P<major>\d)(?P<minor>\d*)$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SIZE_UNITS = ("B", "KiB", "MiB", "GiB")

EXIT_OK = 0
EXIT_ISSUES = 1
EXIT_USAGE = 2
EXIT_IO_ERROR = 3


def _load_sibling(name: str) -> ModuleType:
    """Carrega ``tools/<name>.py`` pelo caminho (funciona com ``python -I`` e fora de ``sys.path``)."""
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - ambiente de importação quebrado
        raise ImportError(f"Não foi possível carregar {path.name}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


cr = _load_sibling("check_release")
Severity = cr.Severity
ReleaseIssue = cr.ReleaseIssue
ReleaseToolError = cr.ReleaseToolError

# Catálogo de issues do repositório: código -> (severidade, descrição).
REPO_ISSUE_CATALOG: Mapping[str, tuple[Any, str]] = {
    "REPO_NO_ARCHIVES": (Severity.ERROR, "Nenhuma extensão .zip encontrada para indexar."),
    "REPO_ARCHIVE_NOT_EXTENSION": (Severity.ERROR, "Arquivo informado não é uma extensão .zip."),
    "REPO_ARCHIVE_NAME_COLLISION": (Severity.ERROR, "Dois arquivos de entrada com o mesmo nome."),
    "REPO_ARCHIVE_AUDIT_FAILED": (Severity.ERROR, "A auditoria de release reprovou a extensão."),
    "REPO_MANIFEST_INVALID": (Severity.ERROR, "Manifesto ilegível, inválido ou incompatível com o índice."),
    "REPO_DUPLICATE_PACKAGE": (Severity.ERROR, "Mesma extensão (id, versão e plataformas) listada duas vezes."),
    "REPO_BLOCKLIST_INVALID": (Severity.ERROR, "Entrada de blocklist inválida."),
    "REPO_BLOCKLISTED_PACKAGE": (Severity.WARNING, "Extensão indexada coincide com uma entrada da blocklist."),
    "REPO_WEBSITE_INVALID": (Severity.WARNING, "Campo website não é uma URL http(s)."),
    "REPO_INDEX_INVALID": (Severity.ERROR, "index.json ausente, ilegível ou fora do formato v1."),
    "REPO_ARCHIVE_URL_UNSAFE": (Severity.ERROR, "archive_url inseguro (fora do repositório ou esquema proibido)."),
    "REPO_ARCHIVE_MISSING": (Severity.ERROR, "Arquivo referenciado pelo índice não existe."),
    "REPO_ARCHIVE_SIZE_MISMATCH": (Severity.ERROR, "archive_size difere do tamanho real do arquivo."),
    "REPO_ARCHIVE_HASH_MISMATCH": (Severity.ERROR, "archive_hash difere do SHA-256 real do arquivo."),
    "REPO_INDEX_MANIFEST_MISMATCH": (Severity.ERROR, "id/versão do índice diferem do manifesto do .zip."),
    "REPO_UNLISTED_ARCHIVE": (Severity.WARNING, "Arquivo .zip presente no diretório, mas fora do índice."),
    "REPO_REMOTE_ARCHIVE_SKIPPED": (Severity.INFO, "archive_url remoto não verificado (sem acesso à rede)."),
}


class RepositoryError(ReleaseToolError):
    """Falha ao construir/gravar o repositório (inclui builds com issues bloqueantes)."""


class RepositoryConfigError(RepositoryError, ValueError):
    """Configuração inválida (URL base, blocklist ou parâmetros)."""


def _issue(code: str, message: str, *, member: str | None = None) -> Any:
    return ReleaseIssue(code, REPO_ISSUE_CATALOG[code][0], message, member)


# =============================================================================
# Modelos
# =============================================================================


@dataclass(frozen=True)
class BlocklistEntry:
    """Extensão (ou versão) bloqueada no repositório.

    Attributes:
        id: Identificador da extensão.
        reason: Motivo exibido ao usuário.
        version: Versão exata bloqueada (``None`` bloqueia todas).
    """

    id: str
    reason: str
    version: str | None = None

    def matches(self, extension_id: str, version: str) -> bool:
        """Indica se a entrada se aplica ao ``id``/``version`` informados."""
        return self.id == extension_id and (self.version is None or self.version == version)

    def to_dict(self) -> dict[str, str]:
        """Serializa no formato esperado pelo Blender (``id``, ``reason`` e ``version`` opcional)."""
        data = {"id": self.id, "reason": self.reason}
        if self.version is not None:
            data["version"] = self.version
        return data


@dataclass(frozen=True)
class RepositoryOptions:
    """Opções da construção do repositório.

    Attributes:
        base_url: URL base pública do repositório (``None`` gera ``archive_url`` relativos ``./arquivo.zip``).
        blocklist: Entradas de blocklist.
        audit: Executa a auditoria de ``check_release`` em cada extensão.
        audit_options: Opções da auditoria (padrão: sem verificação de assinatura).
        title: Título do ``index.html``.
    """

    base_url: str | None = None
    blocklist: tuple[BlocklistEntry, ...] = ()
    audit: bool = True
    audit_options: Any = None
    title: str = DEFAULT_TITLE


@dataclass(frozen=True)
class RepositoryEntry:
    """Extensão indexada."""

    archive: Path
    record: Mapping[str, Any]

    @property
    def id(self) -> str:
        """Identificador da extensão."""
        return str(self.record["id"])

    @property
    def version(self) -> str:
        """Versão da extensão."""
        return str(self.record["version"])


@dataclass(frozen=True)
class RepositoryBuild:
    """Resultado de :func:`build_repository`."""

    index: Mapping[str, Any]
    entries: tuple[RepositoryEntry, ...]
    issues: tuple[Any, ...] = ()

    @property
    def errors(self) -> tuple[Any, ...]:
        """Issues de severidade ``error``."""
        return tuple(issue for issue in self.issues if issue.severity is Severity.ERROR)

    @property
    def ok(self) -> bool:
        """``True`` quando não há erros bloqueantes."""
        return not self.errors

    def exit_code(self, *, strict: bool = False) -> int:
        """Código de saída da CLI (``strict`` trata warnings como bloqueantes)."""
        if self.errors or (strict and any(issue.severity is Severity.WARNING for issue in self.issues)):
            return EXIT_ISSUES
        return EXIT_OK

    def to_dict(self) -> dict[str, Any]:
        """Resumo JSON da construção."""
        return {
            "schema": REPORT_SCHEMA,
            "tool": {"name": TOOL_NAME, "version": TOOL_VERSION},
            "status": "failed" if self.errors else cr.status_from_issues(self.issues),
            "entries": [
                {"id": item.id, "version": item.version, "archive": item.archive.name,
                 "archive_url": item.record["archive_url"], "archive_size": item.record["archive_size"],
                 "archive_hash": item.record["archive_hash"]}
                for item in self.entries
            ],
            "issues": [issue.to_dict() for issue in cr.sort_issues(self.issues)],
        }


# =============================================================================
# Configuração (URL base e blocklist)
# =============================================================================


def normalize_base_url(url: str | None) -> str | None:
    """Valida e normaliza a URL base pública (sem barra final).

    Args:
        url: URL ``https://...`` (``http://`` só para localhost) ou ``None``.

    Returns:
        A URL normalizada, ou ``None``.

    Raises:
        RepositoryConfigError: Esquema/host inválidos, credenciais embutidas,
            query/fragmento ou espaços.
    """
    if url is None:
        return None
    text = url.strip()
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    if not text or any(char.isspace() for char in text) or not host:
        raise RepositoryConfigError(f"URL base inválida: {url!r}. Use algo como https://usuario.github.io/repo.")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise RepositoryConfigError("URL base deve usar https:// (http:// só é aceito para localhost).")
    if parts.scheme not in ("http", "https"):
        raise RepositoryConfigError(f"Esquema não suportado na URL base: {parts.scheme!r}.")
    if parts.username or parts.password:
        raise RepositoryConfigError("URL base não pode conter credenciais.")
    if parts.query or parts.fragment:
        raise RepositoryConfigError("URL base não pode conter query nem fragmento.")
    return text.rstrip("/")


def archive_url_for(filename: str, base_url: str | None) -> str:
    """Retorna o ``archive_url`` de um arquivo: relativo (``./nome.zip``) ou sob ``base_url``."""
    escaped = quote(filename, safe="-._~+")
    return f"{base_url}/{escaped}" if base_url else f"./{escaped}"


def parse_blocklist(raw: Any) -> tuple[BlocklistEntry, ...]:
    """Valida a blocklist (lista de dicts com ``id``, ``reason`` e ``version`` opcional).

    Raises:
        RepositoryConfigError: Estrutura, ``id``, ``version`` ou ``reason`` inválidos.
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise RepositoryConfigError("blocklist deve ser uma lista de objetos {id, reason, version?}.")
    entries: list[BlocklistEntry] = []
    for index, item in enumerate(raw):
        where = f"blocklist[{index}]"
        if not isinstance(item, dict):
            raise RepositoryConfigError(f"{where}: esperado objeto, recebido {type(item).__name__}.")
        unknown = sorted(set(item) - {"id", "reason", "version"})
        if unknown:
            raise RepositoryConfigError(f"{where}: campo(s) desconhecido(s): {', '.join(unknown)}.")
        identifier, reason, version = item.get("id"), item.get("reason"), item.get("version")
        if not isinstance(identifier, str) or cr.check_extension_identifier(identifier):
            raise RepositoryConfigError(f"{where}: 'id' inválido ({cr.check_extension_identifier(str(identifier)) or 'texto esperado'}).")
        if (not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > BLOCKLIST_REASON_MAX_LENGTH
                or cr.CONTROL_CHARS_RE.search(reason)):
            raise RepositoryConfigError(
                f"{where}: 'reason' deve ser texto não vazio, sem caracteres de controle e com até "
                f"{BLOCKLIST_REASON_MAX_LENGTH} caracteres.")
        if version is not None:
            if not isinstance(version, str):
                raise RepositoryConfigError(f"{where}: 'version' deve ser texto SemVer.")
            try:
                cr.SemanticVersion.parse(version)
            except ValueError as exc:
                raise RepositoryConfigError(f"{where}: {exc}") from exc
        entries.append(BlocklistEntry(identifier, reason.strip(), version))
    return tuple(entries)


def load_blocklist(path: Path) -> tuple[BlocklistEntry, ...]:
    """Carrega a blocklist de ``.json`` (lista ou ``{"blocklist": [...]}``) ou ``.toml`` (``[[blocklist]]``).

    Raises:
        RepositoryConfigError: Arquivo ausente, formato desconhecido ou conteúdo inválido.
        OSError: Falha de leitura.
    """
    source = Path(path)
    if not source.is_file():
        raise RepositoryConfigError(f"Arquivo de blocklist não encontrado: {source.name}.")
    suffix = source.suffix.lower()
    try:
        text = source.read_text(encoding="utf-8")
        if suffix == ".json":
            data = json.loads(text)
        elif suffix == ".toml":
            data = tomllib.loads(text)
        else:
            raise RepositoryConfigError(f"Blocklist {source.name}: use .json ou .toml.")
    except (UnicodeDecodeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise RepositoryConfigError(f"Blocklist {source.name} ilegível: {exc}.") from exc
    if isinstance(data, dict):
        schema = data.get("schema_version")
        if schema is not None and schema != "1.0.0":
            raise RepositoryConfigError(f"Blocklist {source.name}: schema_version {schema!r} não suportado (use 1.0.0).")
        data = data.get("blocklist", [])
    return parse_blocklist(data)


# =============================================================================
# Construção do índice
# =============================================================================


def collect_archives(inputs: Sequence[Path]) -> list[Path]:
    """Expande diretórios em ``*.zip`` (não recursivo, ignora ocultos) e preserva arquivos explícitos."""
    found: list[Path] = []
    for raw in inputs:
        candidate = Path(raw)
        if candidate.is_dir():
            found.extend(sorted(item for item in candidate.iterdir()
                                if item.is_file() and item.suffix.lower() == ARCHIVE_SUFFIX
                                and not item.name.startswith(".")))
        else:
            found.append(candidate)
    return list(dict.fromkeys(found))


def python_versions_from_wheels(wheels: Iterable[Any]) -> list[str]:
    """Deriva ``python_versions`` (``["3.11"]``) das tags de Python dos wheels declarados.

    Apenas tags ``cpXY``/``pyX``/``pyXY`` são consideradas; ``py3`` gera ``"3"``.
    """
    versions: set[tuple[int, ...]] = set()
    for wheel in wheels:
        match = cr.WHEEL_FILENAME_RE.match(Path(str(wheel)).name)
        if match is None:
            continue
        for tag in match.group("python").split("."):
            tag_match = PYTHON_TAG_RE.match(tag)
            if tag_match is None:
                continue
            minor = tag_match.group("minor")
            versions.add((int(tag_match.group("major")),) + ((int(minor),) if minor else ()))
    return [".".join(map(str, version)) for version in sorted(versions)]


def _manifest_record(manifest: Mapping[str, Any], archive: Path, base_url: str | None) -> dict[str, Any]:
    """Monta o registro do índice (campos do manifesto + metadados do arquivo)."""
    clashing = [key for key in GENERATED_KEYS if key in manifest]
    if clashing:
        raise RepositoryError(f"manifesto contém chave(s) reservada(s) do índice: {', '.join(clashing)}")
    record = {key: value for key, value in manifest.items() if key not in BUILD_ONLY_MANIFEST_KEYS}
    try:
        record = json.loads(json.dumps(record, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise RepositoryError(f"manifesto contém valor não serializável em JSON ({exc})") from exc
    wheels = record.get("wheels")
    if isinstance(wheels, list) and wheels:
        versions = python_versions_from_wheels(wheels)
        if versions:
            record["python_versions"] = versions
    record["archive_url"] = archive_url_for(archive.name, base_url)
    record["archive_size"] = archive.stat().st_size
    record["archive_hash"] = ARCHIVE_HASH_PREFIX + cr.sha256_file(archive)
    return record


def _audit_failure_message(audit: Any) -> str:
    errors = [issue for issue in audit.issues if issue.severity is Severity.ERROR]
    shown = "; ".join(f"{issue.code}" + (f" ({issue.member})" if issue.member else "") for issue in errors[:6])
    more = f" (+{len(errors) - 6})" if len(errors) > 6 else ""
    return f"{audit.path}: {len(errors)} erro(s) de auditoria: {shown}{more}. Rode tools/check_release.py para detalhes."


def _index_one(archive: Path, options: RepositoryOptions, base_url: str | None) -> tuple[Any | None, list[Any]]:
    """Audita, valida e indexa uma extensão. Retorna ``(entrada | None, issues)``."""
    issues: list[Any] = []
    if archive.suffix.lower() != ARCHIVE_SUFFIX:
        return None, [_issue("REPO_ARCHIVE_NOT_EXTENSION",
                             f"{archive.name}: apenas extensões .zip entram no repositório.", member=archive.name)]
    if options.audit:
        audit = cr.audit_artifact(archive, options.audit_options or cr.AuditOptions(verify_signatures=False),
                                  display_root=None)
        if audit.kind != cr.KIND_EXTENSION or any(issue.severity is Severity.ERROR for issue in audit.issues):
            return None, [_issue("REPO_ARCHIVE_AUDIT_FAILED", _audit_failure_message(audit), member=archive.name)]
    try:
        manifest = cr.read_extension_manifest(archive)
    except ReleaseToolError as exc:
        return None, [_issue("REPO_MANIFEST_INVALID", str(exc), member=archive.name)]
    if not options.audit:
        problems = [issue for issue in cr.validate_extension_manifest(manifest, member=archive.name)
                    if issue.severity is Severity.ERROR]
        if problems:
            return None, [_issue("REPO_MANIFEST_INVALID", f"{archive.name}: {issue.code}: {issue.message}",
                                 member=archive.name) for issue in problems]
    try:
        record = _manifest_record(manifest, archive, base_url)
    except (RepositoryError, OSError) as exc:
        return None, [_issue("REPO_MANIFEST_INVALID", f"{archive.name}: {exc}", member=archive.name)]
    website = record.get("website")
    if website is not None and urlsplit(str(website)).scheme not in ("http", "https"):
        issues.append(_issue("REPO_WEBSITE_INVALID",
                             f"{archive.name}: website {website!r} deveria ser uma URL http(s).", member=archive.name))
    return RepositoryEntry(archive, record), issues


def _sort_entries(entries: Iterable[Any]) -> tuple[Any, ...]:
    """Ordena por ``id`` crescente e versão decrescente (precedência SemVer), desempatando pelo nome do arquivo."""
    ordered = sorted(entries, key=lambda item: item.archive.name)
    ordered.sort(key=lambda item: cr.SemanticVersion.parse(item.version).precedence_key(), reverse=True)
    ordered.sort(key=lambda item: item.id)
    return tuple(ordered)


def build_repository(archives: Sequence[Path], options: RepositoryOptions | None = None) -> RepositoryBuild:
    """Constrói o índice v1 a partir de extensões ``.zip``.

    Nada é gravado em disco. Extensões reprovadas não entram no índice;
    consulte :attr:`RepositoryBuild.issues` e :attr:`RepositoryBuild.ok`.

    Args:
        archives: Caminhos de ``.zip`` (use :func:`collect_archives` para diretórios).
        options: Opções (padrões seguros quando ``None``).

    Returns:
        O índice, as entradas e as issues.

    Raises:
        RepositoryConfigError: ``options.base_url`` inválida.
    """
    effective = options or RepositoryOptions()
    base_url = normalize_base_url(effective.base_url)
    issues: list[Any] = []
    entries: list[Any] = []
    if not archives:
        issues.append(_issue("REPO_NO_ARCHIVES", "Nenhuma extensão .zip informada; passe arquivos ou um diretório."))
    names: dict[str, Path] = {}
    seen_keys: dict[tuple[str, str, tuple[str, ...]], str] = {}
    for archive in (Path(item) for item in archives):
        if archive.name in names and names[archive.name] != archive:
            issues.append(_issue("REPO_ARCHIVE_NAME_COLLISION",
                                 f"{archive.name}: arquivos distintos com o mesmo nome; renomeie um deles.",
                                 member=archive.name))
            continue
        names[archive.name] = archive
        entry, found = _index_one(archive, effective, base_url)
        issues.extend(found)
        if entry is None:
            continue
        platforms = entry.record.get("platforms")
        key = (entry.id, entry.version, tuple(sorted(platforms)) if isinstance(platforms, list) else ())
        if key in seen_keys:
            issues.append(_issue("REPO_DUPLICATE_PACKAGE",
                                 f"{archive.name}: {entry.id} {entry.version} já indexado a partir de {seen_keys[key]}.",
                                 member=archive.name))
            continue
        seen_keys[key] = archive.name
        for blocked in effective.blocklist:
            if blocked.matches(entry.id, entry.version):
                issues.append(_issue("REPO_BLOCKLISTED_PACKAGE",
                                     f"{archive.name}: {entry.id} {entry.version} está na blocklist ({blocked.reason}).",
                                     member=archive.name))
        entries.append(entry)
    ordered = _sort_entries(entries)
    index = {
        "version": INDEX_VERSION,
        "blocklist": [item.to_dict() for item in effective.blocklist],
        "data": [dict(entry.record) for entry in ordered],
    }
    return RepositoryBuild(index, ordered, cr.sort_issues(issues))


# =============================================================================
# Renderização
# =============================================================================


def render_index_json(index: Mapping[str, Any]) -> str:
    """Serializa o índice em JSON UTF-8 estável (2 espaços, quebra de linha final)."""
    return json.dumps(index, indent=2, ensure_ascii=False) + "\n"


def format_size(size: int) -> str:
    """Formata bytes em B/KiB/MiB/GiB com uma casa decimal."""
    value = float(size)
    for unit in SIZE_UNITS[:-1]:
        if value < 1024:
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} {SIZE_UNITS[-1]}"


def _license_label(licenses: Any) -> str:
    if not isinstance(licenses, list):
        return ""
    return ", ".join(str(item).removeprefix("SPDX:") for item in licenses)


def render_index_html(index: Mapping[str, Any], *, title: str = DEFAULT_TITLE, base_url: str | None = None,
                      generated_at: str | None = None) -> str:
    """Gera o ``index.html`` estático (todo texto dinâmico é escapado; sem scripts).

    Args:
        index: Índice v1.
        title: Título da página.
        base_url: URL pública do repositório (exibe a URL do ``index.json`` para colar no Blender).
        generated_at: Timestamp exibido no rodapé (omitido quando ``None``, mantendo a saída determinística).

    Returns:
        Documento HTML completo.
    """
    esc = html.escape
    repository_url = f"{base_url}/{INDEX_FILENAME}" if base_url else None
    rows: list[str] = []
    for item in index.get("data", []):
        archive_hash = str(item.get("archive_hash", ""))
        short = archive_hash.removeprefix(ARCHIVE_HASH_PREFIX)[:12]
        platforms = ", ".join(map(str, item.get("platforms", []))) or "todas"
        blender = str(item.get("blender_version_min", ""))
        if item.get("blender_version_max"):
            blender += f" a {item['blender_version_max']}"
        rows.append(
            "    <tr>"
            f"<td><strong>{esc(str(item.get('name', item.get('id', ''))))}</strong><br>"
            f"<small>{esc(str(item.get('tagline', '')))}</small></td>"
            f"<td>{esc(str(item.get('version', '')))}</td>"
            f"<td>{esc(str(item.get('type', '')))}</td>"
            f"<td>{esc(blender)}</td>"
            f"<td>{esc(platforms)}</td>"
            f"<td>{esc(_license_label(item.get('license')))}</td>"
            f"<td>{esc(format_size(int(item.get('archive_size', 0))))}</td>"
            f"<td><code title=\"{esc(archive_hash, quote=True)}\">{esc(short)}</code></td>"
            f"<td><a href=\"{esc(str(item.get('archive_url', '')), quote=True)}\" rel=\"noopener\">baixar</a></td>"
            "</tr>"
        )
    blocked = index.get("blocklist", [])
    blocked_lines = [
        f"    <li><code>{esc(str(item.get('id', '')))}</code>"
        + (f" {esc(str(item['version']))}" if item.get("version") else "")
        + f": {esc(str(item.get('reason', '')))}</li>"
        for item in blocked
    ]
    parts = [
        "<!DOCTYPE html>",
        '<html lang="pt-BR">',
        "<head>",
        '  <meta charset="utf-8">',
        '  <meta name="viewport" content="width=device-width, initial-scale=1">',
        "  <meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'\">",
        '  <meta name="referrer" content="no-referrer">',
        f"  <title>{esc(title)}</title>",
        "  <style>body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:70rem;padding:0 1rem;line-height:1.5}"
        "table{border-collapse:collapse;width:100%}th,td{border:1px solid #bbb;padding:.4rem .6rem;text-align:left;"
        "vertical-align:top}th{background:#eee}code{font-size:.9em}</style>",
        "</head>",
        "<body>",
        f"  <h1>{esc(title)}</h1>",
        "  <p>Repositório remoto de extensões para o Blender 4.2 ou superior.</p>",
        "  <h2>Como instalar</h2>",
        "  <ol>",
        "    <li>No Blender, abra Preferências, Extensões, Repositórios e escolha Adicionar Repositório Remoto.</li>",
        "    <li>Cole a URL do índice"
        + (f": <code>{esc(repository_url)}</code>" if repository_url else f" (o arquivo <code>{INDEX_FILENAME}</code> deste diretório)")
        + ".</li>",
        "    <li>Instale a extensão desejada pela lista do repositório.</li>",
        "  </ol>",
        "  <h2>Extensões</h2>",
    ]
    if rows:
        parts += ["  <table>", "    <thead><tr><th>Extensão</th><th>Versão</th><th>Tipo</th><th>Blender</th>"
                  "<th>Plataformas</th><th>Licença</th><th>Tamanho</th><th>SHA-256</th><th>Arquivo</th></tr></thead>",
                  "  <tbody>", *rows, "  </tbody>", "  </table>"]
    else:
        parts.append("  <p>Nenhuma extensão publicada.</p>")
    if blocked_lines:
        parts += ["  <h2>Bloqueadas</h2>", "  <ul>", *blocked_lines, "  </ul>"]
    if generated_at:
        parts.append(f"  <p><small>Gerado em {esc(generated_at)} por {esc(TOOL_NAME)} {esc(TOOL_VERSION)}.</small></p>")
    parts += ["</body>", "</html>", ""]
    return "\n".join(parts)


# =============================================================================
# Gravação
# =============================================================================


def _copy_verified(source: Path, destination: Path, expected_sha256: str, expected_size: int) -> None:
    """Copia ``source`` para ``destination`` de forma atômica, conferindo tamanho e SHA-256 do que foi gravado."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    digest, total = hashlib.sha256(), 0
    try:
        with os.fdopen(descriptor, "wb") as target, source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(COPY_CHUNK_BYTES), b""):
                digest.update(chunk)
                total += len(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        if total != expected_size or digest.hexdigest() != expected_sha256:
            raise RepositoryError(f"{source.name}: o arquivo mudou durante a cópia (tamanho/hash divergem do índice).")
        os.replace(temporary, destination)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def write_repository(build: RepositoryBuild, output_dir: Path, *, copy_archives: bool = True,
                     title: str = DEFAULT_TITLE, base_url: str | None = None,
                     generated_at: str | None = None) -> list[Path]:
    """Grava ``index.json``, ``index.html``, ``.nojekyll`` e (opcionalmente) os arquivos ``.zip``.

    Args:
        build: Resultado de :func:`build_repository` sem erros.
        output_dir: Diretório de saída (criado se necessário).
        copy_archives: Copia os ``.zip`` (verificando hash) para ``output_dir``.
        title: Título do HTML.
        base_url: URL pública (mostrada no HTML).
        generated_at: Timestamp opcional do rodapé do HTML.

    Returns:
        Caminhos gravados, na ordem de escrita (arquivos ``.zip`` primeiro, índice por último).

    Raises:
        RepositoryError: Se ``build`` tiver erros ou o arquivo mudar durante a cópia.
        OSError: Falha de E/S (gravações são atômicas).
    """
    if not build.ok:
        codes = ", ".join(sorted({issue.code for issue in build.errors}))
        raise RepositoryError(f"Construção com erros ({codes}); nada foi gravado.")
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if copy_archives:
        for entry in build.entries:
            target = destination / entry.archive.name
            if target.resolve(strict=False) == entry.archive.resolve(strict=False):
                continue
            _copy_verified(entry.archive, target, str(entry.record["archive_hash"]).removeprefix(ARCHIVE_HASH_PREFIX),
                           int(entry.record["archive_size"]))
            written.append(target)
    written.append(cr.atomic_write_text(destination / INDEX_HTML_FILENAME,
                                        render_index_html(build.index, title=title, base_url=base_url,
                                                          generated_at=generated_at)))
    written.append(cr.atomic_write_text(destination / NOJEKYLL_FILENAME, ""))
    written.append(cr.atomic_write_text(destination / INDEX_FILENAME, render_index_json(build.index)))
    return written


# =============================================================================
# Verificação
# =============================================================================


def _validate_index_structure(data: Any) -> list[Any]:
    """Valida a estrutura do índice (regras equivalentes às do Blender 4.2 + coerência de campos)."""
    if not isinstance(data, dict):
        return [_issue("REPO_INDEX_INVALID", "O índice deve ser um objeto JSON.")]
    issues: list[Any] = []

    def bad(message: str) -> None:
        issues.append(_issue("REPO_INDEX_INVALID", message))

    if data.get("version") != INDEX_VERSION:
        bad(f"'version' deve ser {INDEX_VERSION!r}; recebido {data.get('version')!r}.")
    try:
        parse_blocklist(data.get("blocklist", []))
    except RepositoryConfigError as exc:
        issues.append(_issue("REPO_BLOCKLIST_INVALID", str(exc)))
    records = data.get("data")
    if not isinstance(records, list):
        bad("'data' deve ser uma lista.")
        return issues
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    for position, item in enumerate(records):
        where = f"data[{position}]"
        if not isinstance(item, dict):
            bad(f"{where}: esperado objeto.")
            continue
        identifier, version = item.get("id"), item.get("version")
        if not isinstance(identifier, str) or cr.check_extension_identifier(identifier):
            bad(f"{where}: 'id' inválido.")
            continue
        try:
            cr.SemanticVersion.parse(version)  # type: ignore[arg-type]
        except ValueError:
            bad(f"{where} ({identifier}): 'version' deve ser SemVer.")
            continue
        for key in ("name", "tagline", "type", "maintainer", "license", "blender_version_min"):
            if key not in item:
                bad(f"{where} ({identifier}): campo '{key}' ausente.")
        url, size, digest = item.get("archive_url"), item.get("archive_size"), item.get("archive_hash")
        if not isinstance(url, str) or not url:
            bad(f"{where} ({identifier}): 'archive_url' ausente.")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            bad(f"{where} ({identifier}): 'archive_size' deve ser inteiro positivo.")
        if not isinstance(digest, str) or not digest.startswith(ARCHIVE_HASH_PREFIX) \
                or not SHA256_HEX_RE.match(digest[len(ARCHIVE_HASH_PREFIX):]):
            bad(f"{where} ({identifier}): 'archive_hash' deve ser 'sha256:' + 64 hex minúsculos.")
        platforms = item.get("platforms")
        key = (identifier, str(version), tuple(sorted(map(str, platforms))) if isinstance(platforms, list) else ())
        if key in seen:
            issues.append(_issue("REPO_DUPLICATE_PACKAGE", f"{where}: {identifier} {version} repetido no índice."))
        seen.add(key)
    return issues


def _resolve_local_archive(url: str, base: Path) -> tuple[Path | None, Any | None]:
    """Resolve ``archive_url`` para um caminho local confinado a ``base``. Retorna ``(caminho, issue)``.

    URLs absolutas só são verificadas quando há cópia local de mesmo nome ao lado do índice.
    """
    parts = urlsplit(url)
    if parts.scheme in ("http", "https") and parts.netloc:
        name = unquote(parts.path.rsplit("/", 1)[-1])
        if name and name not in (".", "..") and "\\" not in name and (base / name).is_file():
            return (base / name).resolve(strict=False), None  # cópia local ao lado do índice
        return None, _issue("REPO_REMOTE_ARCHIVE_SKIPPED", f"{url}: não verificado (sem acesso à rede).")
    if parts.scheme or parts.netloc or parts.query or parts.fragment or url.startswith(("/", "\\")):
        return None, _issue("REPO_ARCHIVE_URL_UNSAFE", f"archive_url {url!r} não é relativo ao repositório.")
    relative = unquote(parts.path)
    if relative.startswith("./"):
        relative = relative[2:]
    if not relative or "\\" in relative or any(part in ("", "..") for part in relative.split("/")) \
            or re.match(r"^[A-Za-z]:", relative):
        return None, _issue("REPO_ARCHIVE_URL_UNSAFE", f"archive_url {url!r} sai do diretório do repositório.")
    candidate = (base / relative).resolve(strict=False)
    if not candidate.is_relative_to(base.resolve(strict=False)):
        return None, _issue("REPO_ARCHIVE_URL_UNSAFE", f"archive_url {url!r} sai do diretório do repositório.")
    return candidate, None


def verify_repository(location: Path, *, check_manifests: bool = True) -> tuple[Any, ...]:
    """Verifica um repositório gerado (diretório com ``index.json`` ou o próprio ``index.json``).

    Confere estrutura do índice, confinamento de ``archive_url``, existência,
    tamanho e SHA-256 dos arquivos locais, coerência de ``id``/``version``
    com o ``blender_manifest.toml`` de cada ``.zip`` e arquivos ``.zip`` não
    listados.

    Args:
        location: Diretório do repositório ou caminho do ``index.json``.
        check_manifests: Compara ``id``/``version`` do índice com o manifesto do ``.zip``.

    Returns:
        Issues ordenadas (sem erros quando o repositório é íntegro).
    """
    path = Path(location)
    index_path = path / INDEX_FILENAME if path.is_dir() else path
    if not index_path.is_file():
        return (_issue("REPO_INDEX_INVALID", f"{INDEX_FILENAME} não encontrado em {path.name or str(path)}."),)
    try:
        if index_path.stat().st_size > MAX_INDEX_BYTES:
            return (_issue("REPO_INDEX_INVALID", f"{index_path.name} excede {MAX_INDEX_BYTES} bytes."),)
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return (_issue("REPO_INDEX_INVALID", f"{index_path.name} ilegível: {exc}."),)
    issues = _validate_index_structure(data)
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return cr.sort_issues(issues)
    base = index_path.parent
    listed: set[Path] = set()
    for item in data["data"]:
        if not isinstance(item, dict) or not isinstance(item.get("archive_url"), str):
            continue
        local, problem = _resolve_local_archive(item["archive_url"], base)
        if problem is not None:
            issues.append(problem)
            continue
        assert local is not None
        listed.add(local)
        label = local.name
        if not local.is_file():
            issues.append(_issue("REPO_ARCHIVE_MISSING", f"{label}: arquivo referenciado pelo índice não existe.", member=label))
            continue
        size = local.stat().st_size
        if isinstance(item.get("archive_size"), int) and size != item["archive_size"]:
            issues.append(_issue("REPO_ARCHIVE_SIZE_MISMATCH",
                                 f"{label}: índice declara {item['archive_size']} bytes, arquivo tem {size}.", member=label))
        expected = str(item.get("archive_hash", ""))
        if expected.startswith(ARCHIVE_HASH_PREFIX) and cr.sha256_file(local) != expected[len(ARCHIVE_HASH_PREFIX):].lower():
            issues.append(_issue("REPO_ARCHIVE_HASH_MISMATCH", f"{label}: SHA-256 difere do declarado no índice.", member=label))
            continue
        if check_manifests:
            try:
                manifest = cr.read_extension_manifest(local)
            except ReleaseToolError as exc:
                issues.append(_issue("REPO_MANIFEST_INVALID", str(exc), member=label))
                continue
            if manifest.get("id") != item.get("id") or manifest.get("version") != item.get("version"):
                issues.append(_issue("REPO_INDEX_MANIFEST_MISMATCH",
                                     f"{label}: índice diz {item.get('id')} {item.get('version')}, manifesto diz "
                                     f"{manifest.get('id')} {manifest.get('version')}.", member=label))
    resolved_listed = {item.resolve(strict=False) for item in listed}
    for candidate in sorted(base.glob(f"*{ARCHIVE_SUFFIX}")):
        if candidate.is_file() and candidate.resolve(strict=False) not in resolved_listed:
            issues.append(_issue("REPO_UNLISTED_ARCHIVE", f"{candidate.name}: não consta no índice.", member=candidate.name))
    return cr.sort_issues(issues)


# =============================================================================
# CLI
# =============================================================================


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser da CLI (subcomandos ``build`` e ``verify``)."""
    parser = argparse.ArgumentParser(
        prog="build_extension_repo.py",
        description="Gera e verifica repositórios remotos de extensões Blender (index.json v1).",
        epilog="Códigos de saída: 0 ok; 1 issues bloqueantes; 2 uso/configuração inválida; 3 erro de E/S.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="Gera index.json, index.html e copia as extensões.")
    build.add_argument("paths", nargs="*", type=Path, help="Arquivos .zip ou diretórios (padrão: release/).")
    build.add_argument("--output-dir", "-o", type=Path, default=DEFAULT_OUTPUT_DIR, help="Diretório de saída.")
    build.add_argument("--base-url", help="URL pública do repositório (https://...); padrão: URLs relativas.")
    build.add_argument("--blocklist", type=Path, help="Blocklist em .json ou .toml.")
    build.add_argument("--title", default=DEFAULT_TITLE, help="Título do index.html.")
    build.add_argument("--no-copy", action="store_true", help="Não copia os .zip para o diretório de saída.")
    build.add_argument("--no-audit", action="store_true", help="Pula a auditoria de check_release (mantém a validação do manifesto).")
    build.add_argument("--allow-binary", action="append", default=[], metavar="GLOB",
                       help="Glob de membro binário aceito pela auditoria (repetível).")
    build.add_argument("--strict", action="store_true", help="Warnings também reprovam (exit 1).")
    build.add_argument("--json", action="store_true", help="Imprime o resumo JSON no stdout.")
    verify = sub.add_parser("verify", help="Verifica um repositório gerado.")
    verify.add_argument("location", type=Path, nargs="?", default=DEFAULT_OUTPUT_DIR,
                        help="Diretório do repositório ou index.json.")
    verify.add_argument("--no-manifests", action="store_true", help="Não compara id/versão com o manifesto de cada .zip.")
    verify.add_argument("--strict", action="store_true", help="Warnings também reprovam (exit 1).")
    verify.add_argument("--json", action="store_true", help="Imprime as issues em JSON.")
    return parser


def _print_issues(issues: Iterable[Any]) -> None:
    for issue in issues:
        where = f" [{issue.member}]" if issue.member else ""
        print(f"  [{issue.severity.value.upper()}] {issue.code}{where}: {issue.message}", file=sys.stderr)


def _run_build(args: argparse.Namespace) -> int:
    try:
        blocklist = load_blocklist(args.blocklist) if args.blocklist else ()
        audit_options = cr.AuditOptions(verify_signatures=False, allow_binary_patterns=tuple(args.allow_binary))
        options = RepositoryOptions(base_url=args.base_url, blocklist=blocklist, audit=not args.no_audit,
                                    audit_options=audit_options, title=args.title)
        build = build_repository(collect_archives(args.paths or [cr.DEFAULT_RELEASE_DIR]), options)
    except RepositoryConfigError as exc:
        print(f"Erro de configuração: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as exc:
        print(f"Falha de E/S: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    exit_code = build.exit_code(strict=args.strict)
    if build.ok:
        try:
            written = write_repository(build, args.output_dir, copy_archives=not args.no_copy, title=args.title,
                                       base_url=normalize_base_url(args.base_url), generated_at=cr.utc_timestamp())
        except RepositoryError as exc:
            print(f"Falha ao gravar o repositório: {exc}", file=sys.stderr)
            return EXIT_ISSUES
        except OSError as exc:
            print(f"Falha de E/S ao gravar o repositório: {exc.strerror or exc}", file=sys.stderr)
            return EXIT_IO_ERROR
        print(f"Repositório gravado em {cr.display_path(args.output_dir)} ({len(written)} arquivo(s), "
              f"{len(build.entries)} extensão(ões)).", file=sys.stderr)
    _print_issues(build.issues)
    if args.json:
        print(json.dumps(build.to_dict(), indent=2, ensure_ascii=False))
    return exit_code


def _run_verify(args: argparse.Namespace) -> int:
    issues = verify_repository(args.location, check_manifests=not args.no_manifests)
    status = cr.status_from_issues(issues)
    if args.json:
        print(json.dumps({"schema": REPORT_SCHEMA, "status": status, "issues": [issue.to_dict() for issue in issues]},
                         indent=2, ensure_ascii=False))
    else:
        _print_issues(issues)
        print(f"Verificação: {status}.")
    return EXIT_ISSUES if status == "failed" or (args.strict and status == "passed_with_warnings") else EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI (códigos de saída no docstring do módulo)."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    return _run_build(args) if args.command == "build" else _run_verify(args)


__all__ = [
    "ARCHIVE_HASH_PREFIX", "BlocklistEntry", "EXIT_IO_ERROR", "EXIT_ISSUES", "EXIT_OK", "EXIT_USAGE",
    "INDEX_FILENAME", "INDEX_VERSION", "REPO_ISSUE_CATALOG", "RepositoryBuild", "RepositoryConfigError",
    "RepositoryEntry", "RepositoryError", "RepositoryOptions", "archive_url_for", "build_parser",
    "build_repository", "collect_archives", "format_size", "load_blocklist", "main", "normalize_base_url",
    "parse_blocklist", "python_versions_from_wheels", "render_index_html", "render_index_json",
    "verify_repository", "write_repository",
]


if __name__ == "__main__":
    raise SystemExit(main())
