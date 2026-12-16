#!/usr/bin/env python3
"""Servidor MCP (Model Context Protocol) do Catalog Anchor sobre stdio, com ferramentas tipadas.

Propósito
    Permitir que agentes (Claude Code, Cursor, etc.) validem manifestos, resumam relatórios,
    consultem perfis de destino e disparem exportações headless do Catalog Anchor **sem**
    qualquer ferramenta genérica de execução de código: não existe ``run_python``, ``eval``
    nem shell. Cada ferramenta tem ``inputSchema`` (validado antes da execução) e, quando o
    cliente negocia ``2025-06-18`` ou mais novo, ``outputSchema`` + ``structuredContent``.

Protocolo (MCP 2025-06-18; também negocia 2025-03-26 e 2024-11-05)
    JSON-RPC 2.0, uma mensagem JSON por linha em stdin/stdout (stdout só carrega protocolo;
    logs vão para stderr). Métodos: ``initialize`` (``protocolVersion``, ``capabilities``,
    ``serverInfo``, ``instructions``), ``notifications/initialized``, ``ping``, ``tools/list``
    e ``tools/call``. Erros padronizados: -32700 (JSON inválido), -32600 (requisição inválida),
    -32601 (método inexistente), -32602 (parâmetros/ferramenta inválidos), -32603 (erro interno)
    e -32002 (servidor não inicializado). Falhas *dentro* de uma ferramenta voltam como
    resultado com ``isError: true`` (o agente enxerga a mensagem e pode corrigir a chamada).

Ferramentas
    ``validate_manifest``  valida o manifesto contra o JSON Schema v3 (migra v1/v2), procura
                           segredos e, opcionalmente, confere arquivos (existência/tamanho/SHA-256).
    ``summarize_report``   resume um relatório de validação ou resultado de exportação.
    ``list_profiles``      lista perfis de destino (formatos, eixos, capacidades, orçamento).
    ``export_headless``    roda ``tools/run_headless_export.py`` em um Blender configurado pelo
                           operador (``--blender``/``CATALOG_ANCHOR_BLENDER``), com timeout.

Segurança (P8-7)
    * Transporte **somente stdio**: não há socket, porta nem bind; portanto não existe superfície
      de rede a proteger com token. A confiança vem do processo pai que inicia o servidor.
    * Todo caminho recebido é resolvido e **confinado** às pastas de trabalho
      (``--workspace``, repetível; padrão: diretório atual); symlinks que escapam são recusados.
    * O executável do Blender é decidido pelo operador, nunca pelos argumentos da ferramenta; o
      subprocesso usa lista de argumentos (sem ``shell=True``), ``--background
      --factory-startup --disable-autoexec``, ``stdin`` fechado, timeout e ambiente sem variáveis
      de aparência sensível (tokens/senhas/URLs de webhook).
    * ``--read-only`` remove ``export_headless``. Mensagens de erro e ``stderr`` do Blender passam
      por redação de segredos; manifestos com segredos são reportados (sem exibir valores).
    * O servidor é sequencial: uma exportação longa bloqueia as demais chamadas até terminar
      (limitada por ``timeout_s``).

Códigos de saída (``python tools/mcp_server.py --help``)
    0 fim normal (EOF no stdin) · 2 uso inválido · 3 configuração inválida (pasta de trabalho).
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import hashlib
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, TextIO

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from catalog_anchor import bl_info  # noqa: E402
from catalog_anchor.core.migrations import migrate_manifest_to_latest  # noqa: E402
from catalog_anchor.core.paths import confined_output_path, find_executable  # noqa: E402
from catalog_anchor.core.profiles import PROFILES, available_profiles  # noqa: E402
from catalog_anchor.core.report import (  # noqa: E402
    InvalidIssueError,
    Issue,
    IssueLevel,
    ReportFormatError,
    ValidationReport,
)
from catalog_anchor.integrations import (  # noqa: E402
    IntegrationError,
    find_secret_leaks,
    is_sensitive_key,
    load_json_object,
    redact_text,
    scrub_secrets,
    validate_json_schema,
)
from catalog_anchor.integrations.imported_assets import (  # noqa: E402
    DEFAULT_MAX_BYTES,
    ImportPolicy,
    ImportValidationError,
    validate_imported_assets,
)

_LOG = logging.getLogger("catalog_anchor.mcp")

SERVER_NAME = "catalog-anchor"
SERVER_VERSION = ".".join(str(part) for part in bl_info.get("version", (0, 0, 0)))
#: Versões do protocolo suportadas, da mais nova para a mais antiga.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
#: ``structuredContent``/``outputSchema`` existem a partir desta versão.
STRUCTURED_CONTENT_SINCE = "2025-06-18"

# Códigos JSON-RPC 2.0 / MCP.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
SERVER_NOT_INITIALIZED = -32002

MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_PATH_CHARS = 4096
MAX_FILE_BYTES = 32 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024
MAX_SCHEMA_ERRORS = 50
MAX_STDERR_CHARS = 4000
MAX_LISTED_ISSUES = 50

BLENDER_ENV = "CATALOG_ANCHOR_BLENDER"
WORKSPACE_ENV = "CATALOG_ANCHOR_WORKSPACE"
RESULT_PREFIX = "CATALOG_ANCHOR_RESULT="
DEFAULT_EXPORT_TIMEOUT_S = 600.0
MAX_EXPORT_TIMEOUT_S = 3600.0
MANIFEST_SCHEMA_FILE = "catalog-anchor-manifest-v3.schema.json"
MANIFEST_SCHEMA_V31_FILE = "catalog-anchor-manifest-v3.1.schema.json"
MANIFEST_SCHEMA_PREFIX = "catalog_anchor.export_manifest/"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CONFIG = 3

_SHA256 = re.compile(r"[0-9a-f]{64}")
_LEVELS = ("error", "warning", "info")

INSTRUCTIONS = (
    "Catalog Anchor valida e exporta assets 3D (FBX/glTF) com manifesto versionado. Fluxo recomendado: "
    "list_profiles para escolher o destino; export_headless para exportar um .blend (se habilitado); "
    "validate_manifest com check_files=true para conferir o resultado; summarize_report para resumir "
    "problemas. Todos os caminhos devem ficar dentro das pastas de trabalho do servidor. "
    "Não há ferramenta para executar código arbitrário."
)


# --------------------------------------------------------------------------- erros


class ToolError(IntegrationError):
    """Falha de execução de uma ferramenta (vira ``isError: true``); a mensagem é acionável e em pt-BR."""

    default_code = "TOOL_ERROR"


@dataclass(frozen=True)
class ToolResult:
    """Retorno de uma ferramenta: dados estruturados e se representa falha de execução."""

    data: dict[str, Any]
    is_error: bool = False


ToolHandler = Callable[[dict[str, Any]], ToolResult]


@dataclass(frozen=True)
class ToolSpec:
    """Definição de uma ferramenta MCP."""

    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    handler: ToolHandler
    read_only: bool = True
    requires_write: bool = False

    def listing(self, *, structured: bool) -> dict[str, Any]:
        """Entrada de ``tools/list`` (``outputSchema`` só quando o protocolo negociado o suporta)."""
        entry: dict[str, Any] = {
            "name": self.name, "title": self.title, "description": self.description, "inputSchema": self.input_schema,
            "annotations": {
                "title": self.title, "readOnlyHint": self.read_only, "destructiveHint": False,
                "idempotentHint": self.read_only, "openWorldHint": False,
            },
        }
        if structured:
            entry["outputSchema"] = self.output_schema
        return entry


# --------------------------------------------------------------------------- configuração


def _default_schema_path() -> Path:
    return _ROOT / "catalog_anchor" / "schemas" / MANIFEST_SCHEMA_FILE


def _default_schema_v31_path() -> Path:
    return _ROOT / "catalog_anchor" / "schemas" / MANIFEST_SCHEMA_V31_FILE


@dataclass(frozen=True)
class ServerConfig:
    """Configuração do servidor.

    Attributes:
        workspace_roots: Pastas absolutas dentro das quais todo caminho deve ficar.
        blender_executable: Executável (ou nome no ``PATH``) do Blender; ``None`` desabilita export.
        headless_script: ``tools/run_headless_export.py``.
        export_timeout_s: Timeout padrão da exportação (máximo ``MAX_EXPORT_TIMEOUT_S``).
        read_only: Remove ``export_headless``.
        max_file_bytes: Limite de leitura de manifestos/relatórios.
        schema_path: JSON Schema do manifesto v3.
        schema_v31_path: JSON Schema do manifesto v3.1 (o formato gravado pelas exportações atuais).

    Raises:
        ValueError: Configuração inválida (sem pastas, timeout fora da faixa).
    """

    workspace_roots: tuple[Path, ...]
    blender_executable: str | None = None
    headless_script: Path = field(default_factory=lambda: Path(__file__).with_name("run_headless_export.py"))
    export_timeout_s: float = DEFAULT_EXPORT_TIMEOUT_S
    read_only: bool = False
    max_file_bytes: int = MAX_FILE_BYTES
    schema_path: Path = field(default_factory=_default_schema_path)
    schema_v31_path: Path = field(default_factory=_default_schema_v31_path)

    def __post_init__(self) -> None:
        if not self.workspace_roots:
            raise ValueError("Informe ao menos uma pasta de trabalho (--workspace).")
        roots = tuple(Path(root).expanduser().resolve() for root in self.workspace_roots)
        missing = [str(root) for root in roots if not root.is_dir()]
        if missing:
            raise ValueError(f"Pasta de trabalho inexistente: {', '.join(missing)}.")
        object.__setattr__(self, "workspace_roots", roots)
        if isinstance(self.export_timeout_s, bool) or not 0 < float(self.export_timeout_s) <= MAX_EXPORT_TIMEOUT_S:
            raise ValueError(f"export_timeout_s deve estar em (0, {MAX_EXPORT_TIMEOUT_S:g}].")


# --------------------------------------------------------------------------- utilidades


def _jsonable(value: Any) -> Any:
    """Converte dataclasses/enums/tuplas/conjuntos/caminhos em estruturas JSON puras."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {item.name: _jsonable(getattr(value, item.name)) for item in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return _jsonable(value.value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_jsonable(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True, default=str))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and value != value:  # NaN
        return None
    return value


def resolve_workspace_path(
    raw: Any, roots: Sequence[Path], *, kind: str, want: str = "file", must_exist: bool = True,
) -> Path:
    """Resolve ``raw`` e garante que fica dentro de alguma pasta de trabalho.

    Args:
        raw: Texto do caminho (relativo é resolvido contra a primeira pasta de trabalho).
        roots: Pastas de trabalho resolvidas.
        kind: Nome usado nas mensagens ("manifesto", "arquivo .blend"...).
        want: ``"file"``, ``"dir"`` ou ``"any"``.
        must_exist: Exige existência do caminho.

    Returns:
        Caminho absoluto resolvido (symlinks seguidos).

    Raises:
        ToolError: ``PATH_INVALID``, ``PATH_OUTSIDE_WORKSPACE`` ou ``PATH_NOT_FOUND``.
    """
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_PATH_CHARS or "\x00" in raw:
        raise ToolError(f"Caminho de {kind} inválido; informe um texto não vazio de até {MAX_PATH_CHARS} caracteres.", code="PATH_INVALID")
    text = raw.strip()
    if text.startswith(("//", "\\\\")):
        raise ToolError(f"O caminho de {kind} não pode ser de rede/UNC nem relativo ao Blender (//).", code="PATH_INVALID")
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise ToolError(f"Não foi possível resolver o caminho de {kind}: {exc}", code="PATH_INVALID") from exc
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise ToolError(
            f"O caminho de {kind} fica fora das pastas de trabalho do servidor; use um caminho dentro de: "
            f"{', '.join(str(root) for root in roots)}.",
            code="PATH_OUTSIDE_WORKSPACE",
        )
    if must_exist:
        ok = resolved.is_file() if want == "file" else resolved.is_dir() if want == "dir" else resolved.exists()
        if not ok:
            raise ToolError(f"O {kind} não foi encontrado: {resolved.name}.", code="PATH_NOT_FOUND")
    return resolved


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _issue(level: IssueLevel, code: str, message: str, path: str = "") -> Issue:
    return Issue(level, code, message, path)


def _issue_counts(issues: Sequence[Issue]) -> dict[str, int]:
    counts = {level: 0 for level in _LEVELS}
    for item in issues:
        counts[item.level.value] += 1
    return counts


def _object_schema(properties: dict[str, Any], required: Sequence[str] = (), **extra: Any) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    schema.update(extra)
    return schema


_ISSUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["level", "code", "message", "path"],
    "properties": {
        "level": {"enum": list(_LEVELS)}, "code": {"type": "string"}, "message": {"type": "string"}, "path": {"type": "string"},
    },
}
_COUNTS_SCHEMA: dict[str, Any] = {
    "type": "object", "required": list(_LEVELS), "properties": {level: {"type": "integer", "minimum": 0} for level in _LEVELS},
}


# --------------------------------------------------------------------------- servidor


class McpServer:
    """Servidor MCP síncrono; ``handle_line`` é a unidade testável (sem E/S).

    Args:
        config: Configuração validada.
        runner: Substituto de ``subprocess.run`` (testes).
        which: Substituto de ``shutil.which`` (testes).
        environ: Ambiente base do subprocesso (padrão ``os.environ``).
        monotonic: Relógio monotônico (duração das exportações).
    """

    def __init__(
        self,
        config: ServerConfig,
        *,
        runner: Callable[..., Any] = subprocess.run,
        which: Callable[[str], str | None] = shutil.which,
        environ: Mapping[str, str] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._runner = runner
        self._which = which
        self._environ = os.environ if environ is None else environ
        self._monotonic = monotonic
        self.protocol_version: str | None = None
        self._initialized = False
        self._tools: dict[str, ToolSpec] = {spec.name: spec for spec in self._build_tools() if not (config.read_only and spec.requires_write)}

    # ------------------------------------------------------------------ registro de ferramentas

    @property
    def tools(self) -> Mapping[str, ToolSpec]:
        """Ferramentas habilitadas."""
        return self._tools

    def _build_tools(self) -> list[ToolSpec]:
        path_prop = {"type": "string", "minLength": 1, "maxLength": MAX_PATH_CHARS}
        return [
            ToolSpec(
                name="validate_manifest", title="Validar manifesto",
                description=(
                    "Valida um manifesto *.catalog.json (v1/v2 são migrados para v3) contra o JSON Schema, procura segredos "
                    "e, com check_files=true, confere existência, tamanho e SHA-256 dos arquivos exportados. Somente leitura."
                ),
                input_schema=_object_schema(
                    {
                        "manifest_path": {**path_prop, "description": "Caminho do manifesto dentro da pasta de trabalho."},
                        "manifest": {"type": "object", "description": "Manifesto inline (alternativa a manifest_path)."},
                        "check_files": {"type": "boolean", "default": False, "description": "Conferir arquivos exportados (exige manifest_path)."},
                        "migrate": {"type": "boolean", "default": True, "description": "Migrar manifestos v1/v2 para v3 antes de validar."},
                    },
                    oneOf=[{"required": ["manifest_path"]}, {"required": ["manifest"]}],
                ),
                output_schema=_object_schema(
                    {
                        "ok": {"type": "boolean"}, "manifest_schema": {"type": "string"},
                        "migrated_from": {"type": ["string", "null"]}, "export_status": {"type": "string"},
                        "target": {"type": "string"}, "asset": {"type": "object"}, "output_file_count": {"type": "integer", "minimum": 0},
                        "files_checked": {"type": "boolean"}, "summary": _COUNTS_SCHEMA,
                        "issues": {"type": "array", "items": _ISSUE_SCHEMA}, "truncated": {"type": "boolean"},
                    },
                    ["ok", "summary", "issues"],
                ),
                handler=self._tool_validate_manifest,
            ),
            ToolSpec(
                name="summarize_report", title="Resumir relatório",
                description=(
                    "Resume um relatório de validação (ok/checked/issues) ou um resultado de exportação (validation_report): "
                    "contagens por severidade, códigos mais frequentes e as principais issues. Somente leitura."
                ),
                input_schema=_object_schema(
                    {
                        "report_path": {**path_prop, "description": "JSON de relatório ou resultado de exportação."},
                        "report": {"type": "object", "description": "Relatório inline (alternativa a report_path)."},
                        "max_issues": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                        "min_level": {"enum": list(_LEVELS), "default": "info", "description": "Menor severidade listada."},
                    },
                    oneOf=[{"required": ["report_path"]}, {"required": ["report"]}],
                ),
                output_schema=_object_schema(
                    {
                        "source_kind": {"enum": ["validation_report", "export_result"]}, "ok": {"type": "boolean"},
                        "checked": {"type": "integer", "minimum": 0}, "counts": _COUNTS_SCHEMA,
                        "by_code": {"type": "array", "items": {"type": "object"}}, "issues": {"type": "array", "items": _ISSUE_SCHEMA},
                        "truncated": {"type": "boolean"}, "text": {"type": "string"}, "export": {"type": "object"},
                    },
                    ["source_kind", "ok", "counts", "by_code", "issues", "text"],
                ),
                handler=self._tool_summarize_report,
            ),
            ToolSpec(
                name="list_profiles", title="Listar perfis de destino",
                description="Lista os perfis de destino (Unreal, Unity, Godot, Web...) com formatos, eixos, capacidades e orçamento. Somente leitura.",
                input_schema=_object_schema({"profile": {"type": "string", "minLength": 1, "maxLength": 64, "description": "Filtra por id."}}),
                output_schema=_object_schema(
                    {"profiles": {"type": "array", "items": {"type": "object", "required": ["id"]}}, "count": {"type": "integer", "minimum": 0}},
                    ["profiles", "count"],
                ),
                handler=self._tool_list_profiles,
            ),
            ToolSpec(
                name="validate_imported_assets", title="Validar assets importados",
                description=(
                    "Valida assets importados de ferramentas de IA/geração (glb, gltf, fbx, obj, usd*) dentro da pasta de trabalho: "
                    "formato, assinatura, tamanho, estrutura glTF e referências externas. Somente leitura e local: nada é enviado "
                    "para a rede nem importado no Blender."
                ),
                input_schema=_object_schema(
                    {
                        "files": {
                            "type": "array", "minItems": 1, "maxItems": 100,
                            "items": {**path_prop, "description": "Caminho dentro da pasta de trabalho."},
                        },
                        "max_mb": {"type": "number", "exclusiveMinimum": 0, "maximum": 1024, "default": DEFAULT_MAX_BYTES // (1024 * 1024)},
                    },
                    ["files"],
                ),
                output_schema=_object_schema(
                    {"ok": {"type": "boolean"}, "privacy": {"type": "object"}, "assets": {"type": "array", "items": {"type": "object"}}},
                    ["ok", "privacy", "assets"],
                ),
                handler=self._tool_validate_imported_assets,
            ),
            ToolSpec(
                name="export_headless", title="Exportar .blend (headless)",
                description=(
                    "Exporta um arquivo .blend em modo background com tools/run_headless_export.py, usando o Blender configurado "
                    "pelo operador. Grava somente dentro da pasta de trabalho; overwrite=false por padrão. Pode demorar (timeout_s)."
                ),
                input_schema=_object_schema(
                    {
                        "blend_file": {**path_prop, "description": "Arquivo .blend dentro da pasta de trabalho."},
                        "target": {"type": "string", "minLength": 1, "maxLength": 40, "description": "Perfil de destino (ver list_profiles)."},
                        "output_dir": {**path_prop, "description": "Pasta de saída dentro da pasta de trabalho (criada se necessário)."},
                        "scope": {"enum": ["scene", "selection"], "default": "scene"},
                        "basename": {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$", "default": "catalog_anchor_export"},
                        "format": {"type": "string", "minLength": 2, "maxLength": 20, "description": "FBX, GLB ou GLTF (padrão do perfil)."},
                        "allow_invalid": {"type": "boolean", "default": False},
                        "overwrite": {"type": "boolean", "default": False},
                        "export_animations": {"type": "boolean", "default": False},
                        "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_EXPORT_TIMEOUT_S},
                    },
                    ["blend_file", "target", "output_dir"],
                ),
                output_schema=_object_schema(
                    {
                        "success": {"type": "boolean"}, "timed_out": {"type": "boolean"}, "exit_code": {"type": ["integer", "null"]},
                        "duration_s": {"type": "number", "minimum": 0}, "blender": {"type": "string"},
                        "result": {"type": ["object", "null"]}, "stderr_tail": {"type": "string"}, "message": {"type": "string"},
                    },
                    ["success", "timed_out", "exit_code", "duration_s", "result", "message"],
                ),
                handler=self._tool_export_headless, read_only=False, requires_write=True,
            ),
        ]

    # ------------------------------------------------------------------ ferramentas

    @staticmethod
    def _load_schema(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ToolError(f"O JSON Schema do manifesto não pôde ser carregado: {exc}", code="SCHEMA_UNAVAILABLE") from exc

    @functools.cached_property
    def _manifest_schema(self) -> Any:
        return self._load_schema(self.config.schema_path)

    @functools.cached_property
    def _manifest_schema_v31(self) -> Any:
        return self._load_schema(self.config.schema_v31_path)

    def _tool_validate_manifest(self, arguments: dict[str, Any]) -> ToolResult:
        roots = self.config.workspace_roots
        issues: list[Issue] = []
        manifest_dir: Path | None = None
        manifest: Any
        if "manifest_path" in arguments:
            path = resolve_workspace_path(arguments["manifest_path"], roots, kind="manifesto")
            manifest_dir = path.parent
            try:
                manifest = load_json_object(path, max_bytes=self.config.max_file_bytes, what="manifesto")
            except IntegrationError as exc:
                issues.append(_issue(IssueLevel.ERROR, "MANIFEST_UNREADABLE", str(exc), path.name))
                return ToolResult(self._manifest_result(None, issues, files_checked=False, migrated_from=None, truncated=False))
        else:
            manifest = arguments["manifest"]
        schema_id = manifest.get("schema") if isinstance(manifest.get("schema"), str) else ""
        migrated_from: str | None = None
        if not schema_id.startswith(MANIFEST_SCHEMA_PREFIX):
            issues.append(_issue(
                IssueLevel.ERROR, "MANIFEST_SCHEMA_UNSUPPORTED",
                f"Campo schema ausente ou desconhecido ({schema_id or 'ausente'!r}); esperado {MANIFEST_SCHEMA_PREFIX}v3.", "$.schema",
            ))
            return ToolResult(self._manifest_result(manifest, issues, files_checked=False, migrated_from=None, truncated=False))
        if not schema_id.endswith(("/v3", "/v3.1")):  # v3.1 é o que as exportações atuais gravam
            if not arguments.get("migrate", True):
                issues.append(_issue(IssueLevel.ERROR, "MANIFEST_SCHEMA_OUTDATED",
                                     f"O manifesto usa {schema_id}; habilite migrate=true ou exporte novamente com a versão atual.", "$.schema"))
                return ToolResult(self._manifest_result(manifest, issues, files_checked=False, migrated_from=None, truncated=False))
            try:
                migrated = migrate_manifest_to_latest(manifest)
            except (ValueError, KeyError, TypeError) as exc:
                issues.append(_issue(IssueLevel.ERROR, "MANIFEST_MIGRATION_FAILED", f"Não foi possível migrar {schema_id} para v3: {exc}", "$.schema"))
                return ToolResult(self._manifest_result(manifest, issues, files_checked=False, migrated_from=None, truncated=False))
            migrated_from, manifest = schema_id, migrated
            issues.append(_issue(IssueLevel.INFO, "MANIFEST_MIGRATED", f"Manifesto {schema_id} migrado para v3 em memória (o arquivo não foi alterado).", "$.schema"))
        schema = self._manifest_schema_v31 if str(manifest.get("schema", "")).endswith("/v3.1") else self._manifest_schema
        violations = validate_json_schema(manifest, schema, max_errors=MAX_SCHEMA_ERRORS)
        truncated = len(violations) >= MAX_SCHEMA_ERRORS
        issues.extend(_issue(IssueLevel.ERROR, "MANIFEST_SCHEMA_INVALID", item.message, item.path) for item in violations)
        for leak in find_secret_leaks(manifest):
            location, _, reason = leak.partition(": ")
            issues.append(_issue(IssueLevel.ERROR, "MANIFEST_SECRET_FOUND", f"Dado sensível no manifesto ({reason}); remova-o e exporte novamente.", location))
        export = manifest.get("export") if isinstance(manifest.get("export"), dict) else {}
        entries = export.get("output_files") if isinstance(export.get("output_files"), list) else []
        if export.get("status") == "verified" and not entries:
            issues.append(_issue(IssueLevel.WARNING, "MANIFEST_VERIFIED_WITHOUT_FILES",
                                 "export.status é 'verified' mas output_files está vazio.", "$.export.output_files"))
        files_checked = False
        if arguments.get("check_files", False):
            if manifest_dir is None:
                issues.append(_issue(IssueLevel.INFO, "MANIFEST_FILES_NOT_CHECKED",
                                     "check_files exige manifest_path (a pasta do manifesto é a raiz dos arquivos).", "$.export.output_files"))
            else:
                files_checked = True
                issues.extend(self._check_output_files(manifest_dir, entries))
        return ToolResult(self._manifest_result(manifest, issues, files_checked=files_checked, migrated_from=migrated_from, truncated=truncated))

    @staticmethod
    def _check_output_files(manifest_dir: Path, entries: Sequence[Any]) -> list[Issue]:
        found: list[Issue] = []
        for index, entry in enumerate(entries):
            where = f"$.export.output_files[{index}]"
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
                continue  # o schema já reportou a entrada malformada
            raw = entry["path"].strip()
            if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw) or "\x00" in raw:
                found.append(_issue(IssueLevel.ERROR, "MANIFEST_FILE_PATH_UNSAFE", f"Caminho absoluto ou inválido: {raw!r}.", where))
                continue
            try:
                target = confined_output_path(manifest_dir, raw)
            except (ValueError, OSError, RuntimeError):  # fora da pasta, ciclo de symlink ou nome inválido no SO
                found.append(_issue(IssueLevel.ERROR, "MANIFEST_FILE_PATH_UNSAFE", f"O caminho {raw!r} escapa da pasta do manifesto.", where))
                continue
            if not target.is_file():
                found.append(_issue(IssueLevel.ERROR, "MANIFEST_FILE_MISSING", f"Arquivo exportado não encontrado: {raw}.", where))
                continue
            size, digest = entry.get("size_bytes"), entry.get("sha256")
            try:
                actual_size = target.stat().st_size
                actual_digest = _sha256_of(target) if isinstance(digest, str) and _SHA256.fullmatch(digest) else None
            except OSError as exc:
                found.append(_issue(IssueLevel.ERROR, "MANIFEST_FILE_UNREADABLE", f"Não foi possível ler {raw}: {exc}.", where))
                continue
            if isinstance(size, int) and not isinstance(size, bool) and actual_size != size:
                found.append(_issue(IssueLevel.ERROR, "MANIFEST_FILE_SIZE_MISMATCH",
                                    f"{raw}: {actual_size} B em disco, {size} B no manifesto.", where))
            elif actual_digest is not None and actual_digest != digest:
                found.append(_issue(IssueLevel.ERROR, "MANIFEST_FILE_HASH_MISMATCH",
                                    f"{raw}: o SHA-256 em disco difere do manifesto (arquivo alterado após a exportação).", where))
            if actual_digest is None:
                found.append(_issue(IssueLevel.WARNING, "MANIFEST_FILE_HASH_ABSENT", f"{raw} não tem SHA-256 válido no manifesto.", where))
        return found

    @staticmethod
    def _manifest_result(manifest: Any, issues: list[Issue], *, files_checked: bool, migrated_from: str | None, truncated: bool) -> dict[str, Any]:
        ordered = sorted(issues, key=Issue.sort_key)
        data = manifest if isinstance(manifest, dict) else {}
        export = data.get("export") if isinstance(data.get("export"), dict) else {}
        asset = data.get("asset") if isinstance(data.get("asset"), dict) else {}
        files = export.get("output_files")
        return {
            "ok": not any(item.level is IssueLevel.ERROR for item in ordered),
            "manifest_schema": data.get("schema") if isinstance(data.get("schema"), str) else "",
            "migrated_from": migrated_from,
            "export_status": export.get("status") if isinstance(export.get("status"), str) else "",
            "target": export.get("target") if isinstance(export.get("target"), str) else "",
            "asset": {"id": str(asset.get("id") or ""), "name": str(asset.get("name") or "")},
            "output_file_count": len(files) if isinstance(files, list) else 0,
            "files_checked": files_checked,
            "summary": _issue_counts(ordered),
            "issues": [item.to_dict() for item in ordered],
            "truncated": truncated,
        }

    def _tool_summarize_report(self, arguments: dict[str, Any]) -> ToolResult:
        if "report_path" in arguments:
            path = resolve_workspace_path(arguments["report_path"], self.config.workspace_roots, kind="relatório")
            try:
                source = load_json_object(path, max_bytes=self.config.max_file_bytes, what="relatório")
            except IntegrationError as exc:
                raise ToolError(str(exc), code="REPORT_UNREADABLE") from exc
        else:
            source = arguments["report"]
        export_info: dict[str, Any] | None = None
        if isinstance(source.get("validation_report"), dict):
            kind, body = "export_result", source["validation_report"]
            export_info = _compact_export_result(source)
        elif isinstance(source.get("issues"), list):
            kind, body = "validation_report", source
        else:
            raise ToolError(
                "Formato não reconhecido: esperado um relatório com 'issues' (ValidationReport) ou um resultado de "
                "exportação com 'validation_report'.", code="REPORT_FORMAT_UNSUPPORTED",
            )
        try:
            report = ValidationReport.from_dict(body)
        except (ReportFormatError, InvalidIssueError) as exc:
            raise ToolError(f"Relatório inválido: {exc}", code="REPORT_INVALID") from exc
        counts = _issue_counts(report.issues)
        minimum = _LEVELS.index(arguments.get("min_level", "info"))
        limit = int(arguments.get("max_issues", 20))
        visible = sorted((i for i in report.issues if i.level.rank <= minimum), key=lambda i: (i.level.rank, *i.sort_key()))
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for item in report.issues:
            group = groups.setdefault((item.level.value, item.code), {
                "code": item.code, "level": item.level.value, "count": 0, "example_path": item.path, "example_message": item.message,
            })
            group["count"] += 1
        by_code = sorted(groups.values(), key=lambda g: (_LEVELS.index(g["level"]), -g["count"], g["code"]))
        top = ", ".join(f"{g['code']} ({g['count']})" for g in by_code[:5])
        text = (
            f"{'Sem erros' if not counts['error'] else 'Com erros'}: {counts['error']} erro(s), {counts['warning']} aviso(s) e "
            f"{counts['info']} informação(ões) em {report.checked} objeto(s) verificado(s)." + (f" Principais códigos: {top}." if top else "")
        )
        data: dict[str, Any] = {
            "source_kind": kind, "ok": report.ok, "checked": report.checked, "counts": counts, "by_code": by_code[:MAX_LISTED_ISSUES],
            "issues": [item.to_dict() for item in visible[:limit]], "truncated": len(visible) > limit, "text": text,
        }
        if export_info is not None:
            data["export"] = export_info
        return ToolResult(data)

    def _tool_list_profiles(self, arguments: dict[str, Any]) -> ToolResult:
        wanted = arguments.get("profile")
        if wanted is not None:
            key = wanted.strip().lower()
            if key not in PROFILES:
                raise ToolError(f"Perfil desconhecido: {wanted!r}; válidos: {', '.join(available_profiles())}.", code="UNKNOWN_PROFILE")
            names: tuple[str, ...] = (key,)
        else:
            names = available_profiles()
        profiles = [_jsonable(PROFILES[name]) for name in names]
        return ToolResult({"profiles": profiles, "count": len(profiles)})

    def _tool_validate_imported_assets(self, arguments: dict[str, Any]) -> ToolResult:
        root = self.config.workspace_roots[0]
        files = arguments.get("files")
        if not isinstance(files, list) or not files:
            raise ToolError("files deve ser uma lista não vazia de caminhos.", code="ARGUMENTS_INVALID")
        resolved = [resolve_workspace_path(item, (root,), kind="asset importado", must_exist=False) for item in files]
        max_mb = arguments.get("max_mb", DEFAULT_MAX_BYTES // (1024 * 1024))
        try:
            policy = ImportPolicy(max_bytes=int(float(max_mb) * 1024 * 1024))
            report = validate_imported_assets(resolved, root=root, policy=policy)
        except ImportValidationError as exc:
            raise ToolError(str(exc), code=exc.code) from exc
        return ToolResult(_jsonable(report.to_dict()))

    # ------------------------------------------------------------------ export headless

    def resolve_blender(self) -> str:
        """Caminho do executável do Blender configurado pelo operador.

        Raises:
            ToolError: ``BLENDER_NOT_CONFIGURED`` (nada configurado, inexistente ou não parece o Blender).
        """
        configured = self.config.blender_executable or self._environ.get(BLENDER_ENV) or "blender"
        if os.sep in configured or (os.altsep is not None and os.altsep in configured):
            found = configured if Path(configured).is_file() else None  # caminho explícito do operador
        else:
            # Nome simples: só o PATH vale. ``Path("blender").is_file()`` aceitaria um arquivo ``blender`` plantado
            # no diretório de trabalho (o workspace do projeto) e o executaria.
            found = find_executable(configured, which=self._which, path_env=self._environ.get("PATH"))
        if not found or not Path(found).is_file() or "blender" not in Path(found).stem.lower():
            raise ToolError(
                "O Blender não está configurado. Inicie o servidor com --blender <executável> ou defina "
                f"{BLENDER_ENV} (o executável deve ser o Blender).", code="BLENDER_NOT_CONFIGURED",
            )
        return str(found)

    def _child_environment(self) -> dict[str, str]:
        """Ambiente do Blender sem variáveis de aparência sensível (tokens, senhas, URLs de webhook)."""
        return {
            name: value for name, value in self._environ.items()
            if not is_sensitive_key(name) and not (name.upper().startswith("CATALOG_ANCHOR_") and name.upper().endswith("_URL"))
        }

    def _validated_cli_args(self, arguments: dict[str, Any], output_dir: Path) -> list[str]:
        cli = ["--target", str(arguments["target"]).strip().lower(), "--scope", arguments.get("scope", "scene"),
               "--output-dir", str(output_dir), "--basename", arguments.get("basename", "catalog_anchor_export")]
        if arguments.get("format"):
            cli += ["--format", str(arguments["format"]).strip().upper()]
        for flag, name in (("--allow-invalid", "allow_invalid"), ("--overwrite", "overwrite"), ("--export-animations", "export_animations")):
            if arguments.get(name):
                cli.append(flag)
        spec = importlib.util.spec_from_file_location("catalog_anchor_headless_cli", self.config.headless_script)
        if spec is None or spec.loader is None:
            raise ToolError("O script de exportação headless não foi encontrado.", code="HEADLESS_SCRIPT_MISSING")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        captured = io.StringIO()
        try:
            with contextlib.redirect_stderr(captured):
                module.build_parser().parse_args(cli)
        except SystemExit as exc:
            detail = captured.getvalue().strip().splitlines()[-1:] or ["argumentos recusados"]
            raise ToolError(f"Argumentos de exportação inválidos: {detail[0]}", code="EXPORT_ARGS_INVALID") from exc
        return cli

    def _tool_export_headless(self, arguments: dict[str, Any]) -> ToolResult:
        roots = self.config.workspace_roots
        blend = resolve_workspace_path(arguments["blend_file"], roots, kind="arquivo .blend")
        if blend.suffix.lower() != ".blend":
            raise ToolError("blend_file deve ser um arquivo .blend.", code="PATH_INVALID")
        output_dir = resolve_workspace_path(arguments["output_dir"], roots, kind="pasta de saída", want="dir", must_exist=False)
        cli = self._validated_cli_args(arguments, output_dir)
        blender = self.resolve_blender()
        timeout = float(arguments.get("timeout_s", self.config.export_timeout_s))
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"Não foi possível criar a pasta de saída: {exc}", code="PATH_INVALID") from exc
        command = [blender, "--background", "--factory-startup", "--disable-autoexec", str(blend),
                   "--python", str(self.config.headless_script), "--", *cli]
        started = self._monotonic()
        timed_out, exit_code = False, None
        stdout_text = stderr_text = ""
        try:
            completed = self._runner(
                command, capture_output=True, timeout=timeout, check=False, shell=False, stdin=subprocess.DEVNULL,
                env=self._child_environment(), cwd=str(roots[0]),
            )
            exit_code = int(completed.returncode)
            stdout_text, stderr_text = _decode(completed.stdout), _decode(completed.stderr)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            stdout_text, stderr_text = _decode(exc.stdout), _decode(exc.stderr)
        except OSError as exc:
            raise ToolError(f"Não foi possível executar o Blender: {exc}", code="BLENDER_LAUNCH_FAILED") from exc
        duration = round(max(0.0, self._monotonic() - started), 3)
        stderr_tail = redact_text(stderr_text[-MAX_STDERR_CHARS:])
        result = _parse_result_line(stdout_text)
        if timed_out:
            message = f"A exportação excedeu o timeout de {timeout:g}s e o Blender foi encerrado; reduza o escopo ou aumente timeout_s."
        elif result is None:
            message = "O Blender terminou sem devolver o resultado do Catalog Anchor; veja stderr_tail (arquivo .blend corrompido, versão incompatível?)."
        elif result.get("success"):
            message = "Exportação concluída."
        else:
            message = str(result.get("error") or result.get("message") or "A exportação falhou; veja errors no resultado.")[:500]
        success = bool(result and result.get("success")) and not timed_out and exit_code in (0, None)
        data = {
            "success": success, "timed_out": timed_out, "exit_code": exit_code, "duration_s": duration,
            "blender": Path(blender).name, "result": _compact_export_result(result) if result is not None else None,
            "stderr_tail": stderr_tail, "message": redact_text(message),
        }
        return ToolResult(_jsonable(data), is_error=not success)

    # ------------------------------------------------------------------ JSON-RPC

    @staticmethod
    def _error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": request_id, "error": error}

    def handle_message(self, message: Any) -> Any | None:
        """Processa uma mensagem JSON-RPC (objeto ou lote) e devolve a resposta (ou ``None``)."""
        if isinstance(message, list):
            if not message:
                return self._error(None, INVALID_REQUEST, "Lote vazio.")
            responses = [response for response in (self._handle_single(item) for item in message) if response is not None]
            return responses or None
        return self._handle_single(message)

    def _handle_single(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return self._error(None, INVALID_REQUEST, "A mensagem deve ser um objeto JSON-RPC.")
        has_id = "id" in message
        request_id = message.get("id")
        valid_id = isinstance(request_id, (str, int)) and not isinstance(request_id, bool)
        if "method" not in message:  # resposta de cliente (result/error): nada a fazer
            return None if has_id and ("result" in message or "error" in message) else self._error(None, INVALID_REQUEST, "Campo method ausente.")
        method = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method or (has_id and not valid_id):
            return self._error(request_id if valid_id else None, INVALID_REQUEST, "Requisição JSON-RPC 2.0 inválida.")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return self._error(request_id, INVALID_PARAMS, "params deve ser um objeto.") if has_id else None
        try:
            if not has_id:
                self._notification(method)
                return None
            return {"jsonrpc": "2.0", "id": request_id, "result": self._request(method, params)}
        except _RpcError as exc:
            return self._error(request_id, exc.code, exc.message, exc.data) if has_id else None
        except Exception:  # noqa: BLE001 - fronteira do protocolo: nunca derrubar o servidor
            _LOG.exception("Erro interno ao processar %s", method)
            return self._error(request_id, INTERNAL_ERROR, "Erro interno do servidor.") if has_id else None

    def _notification(self, method: str) -> None:
        if method == "notifications/initialized":
            self._initialized = True
        # demais notificações (cancelled, roots/list_changed...) são ignoradas por desenho

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "ping":
            return {}
        if method == "initialize":
            return self._initialize(params)
        if self.protocol_version is None:
            raise _RpcError(SERVER_NOT_INITIALIZED, "Servidor não inicializado: envie initialize primeiro.")
        if method == "tools/list":
            if "cursor" in params:
                raise _RpcError(INVALID_PARAMS, "cursor inválido: a lista de ferramentas não é paginada.")
            structured = self._structured()
            return {"tools": [spec.listing(structured=structured) for spec in self._tools.values()]}
        if method == "tools/call":
            return self._call_tool(params)
        raise _RpcError(METHOD_NOT_FOUND, f"Método não suportado: {method}", {"method": method})

    def _structured(self) -> bool:
        return self.protocol_version is not None and self.protocol_version >= STRUCTURED_CONTENT_SINCE

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.protocol_version is not None:
            raise _RpcError(INVALID_REQUEST, "initialize já foi recebido nesta sessão.")
        violations = validate_json_schema(params, _INITIALIZE_SCHEMA, max_errors=5)
        if violations:
            raise _RpcError(INVALID_PARAMS, "Parâmetros de initialize inválidos: " + "; ".join(str(v) for v in violations))
        requested = params["protocolVersion"]
        self.protocol_version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        return {
            "protocolVersion": self.protocol_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "Catalog Anchor", "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _RpcError(INVALID_PARAMS, "params.name (nome da ferramenta) é obrigatório.")
        spec = self._tools.get(name)
        if spec is None:
            raise _RpcError(INVALID_PARAMS, f"Ferramenta desconhecida: {name}", {"available": sorted(self._tools)})
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            raise _RpcError(INVALID_PARAMS, "params.arguments deve ser um objeto.")
        violations = validate_json_schema(arguments, spec.input_schema, max_errors=10)
        if violations:
            return self._tool_payload({"error": {"code": "INVALID_ARGUMENTS", "message": "Argumentos inválidos: " + "; ".join(str(v) for v in violations)}}, True, conforms=False)
        try:
            result = spec.handler(arguments)
        except ToolError as exc:
            return self._tool_payload({"error": {"code": exc.code, "message": redact_text(str(exc))}}, True, conforms=False)
        except Exception as exc:  # noqa: BLE001 - erro inesperado da ferramenta não derruba o servidor
            _LOG.exception("Falha inesperada na ferramenta %s", name)
            return self._tool_payload({"error": {"code": "TOOL_INTERNAL_ERROR", "message": f"Erro interno ao executar {name} ({type(exc).__name__}); veja o log do servidor."}}, True, conforms=False)
        return self._tool_payload(result.data, result.is_error)

    def _tool_payload(self, data: dict[str, Any], is_error: bool, *, conforms: bool = True) -> dict[str, Any]:
        """Resultado de ``tools/call``; envelopes de erro (``conforms=False``) não vão em ``structuredContent``."""
        safe = scrub_secrets(_jsonable(data))
        payload: dict[str, Any] = {
            "content": [{"type": "text", "text": json.dumps(safe, ensure_ascii=False, indent=2, allow_nan=False)}],
            "isError": is_error,
        }
        if self._structured() and conforms:
            payload["structuredContent"] = safe
        return payload

    def handle_line(self, line: str) -> str | None:
        """Processa uma linha do stdin e devolve a linha de resposta (sem ``\\n``) ou ``None``."""
        text = line.strip()
        if not text:
            return None
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):  # RecursionError: linha com aninhamento extremo
            return _encode(self._error(None, PARSE_ERROR, "JSON inválido."))
        response = self.handle_message(message)
        return None if response is None else _encode(response)

    def serve(self, stdin: TextIO, stdout: TextIO) -> int:
        """Laço principal: uma mensagem por linha até EOF. Retorna ``EXIT_OK``."""
        while True:
            try:
                line = stdin.readline(MAX_MESSAGE_BYTES + 1)
            except KeyboardInterrupt:
                return EXIT_OK
            if not line:
                return EXIT_OK
            if len(line) > MAX_MESSAGE_BYTES and not line.endswith("\n"):
                while line and not line.endswith("\n"):  # descarta o restante da linha gigante
                    line = stdin.readline(MAX_MESSAGE_BYTES)
                reply: str | None = _encode(self._error(None, INVALID_REQUEST, f"Mensagem maior que {MAX_MESSAGE_BYTES} bytes."))
            else:
                reply = self.handle_line(line)
            if reply is None:
                continue
            try:
                stdout.write(reply + "\n")
                stdout.flush()
            except (BrokenPipeError, ValueError):
                return EXIT_OK


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


_INITIALIZE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["protocolVersion", "capabilities", "clientInfo"],
    "properties": {
        "protocolVersion": {"type": "string", "minLength": 1},
        "capabilities": {"type": "object"},
        "clientInfo": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string", "minLength": 1}}},
    },
}


def _encode(message: Any) -> str:
    try:
        return json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        request_id = message.get("id") if isinstance(message, dict) else None
        return json.dumps({"jsonrpc": "2.0", "id": request_id, "error": {"code": INTERNAL_ERROR, "message": "Resposta não serializável."}})


def _decode(value: Any) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", errors="replace") if isinstance(value, (bytes, bytearray)) else str(value)


def _parse_result_line(stdout: str) -> dict[str, Any] | None:
    """Último ``CATALOG_ANCHOR_RESULT=<json>`` do stdout do Blender (``None`` se ausente/ilegível)."""
    for line in reversed(stdout.splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                data = json.loads(line[len(RESULT_PREFIX):])
            except (ValueError, RecursionError):
                return None
            return data if isinstance(data, dict) else None
    return None


def _compact_export_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Versão enxuta de ``ExportResult.to_dict()``: issues limitadas e relatório reduzido a contagens."""
    def limited(items: Any) -> list[Any]:
        return list(items[:MAX_LISTED_ISSUES]) if isinstance(items, list) else []

    validation = result.get("validation_report") if isinstance(result.get("validation_report"), Mapping) else {}
    issues = validation.get("issues") if isinstance(validation.get("issues"), list) else []
    errors, warnings = result.get("errors"), result.get("warnings")
    return {
        "success": bool(result.get("success")), "status": str(result.get("status") or ""), "target": str(result.get("target") or ""),
        "profile": str(result.get("profile") or ""),
        "output_files": [str(item) for item in result.get("output_files", [])] if isinstance(result.get("output_files"), list) else [],
        "manifest_path": result.get("manifest_path") if isinstance(result.get("manifest_path"), str) else None,
        "artifacts": limited(result.get("artifacts")),
        "error_count": len(errors) if isinstance(errors, list) else 0, "warning_count": len(warnings) if isinstance(warnings, list) else 0,
        "errors": limited(errors), "warnings": limited(warnings),
        "validation": {"ok": bool(validation.get("ok", True)), "checked": validation.get("checked", 0), "issue_count": len(issues)},
        "message": str(result.get("message") or result.get("error") or ""),
    }


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    """Parser da CLI do servidor."""
    parser = argparse.ArgumentParser(
        prog="mcp_server.py",
        description="Servidor MCP (stdio, JSON-RPC 2.0) do Catalog Anchor com ferramentas tipadas e sem execução de código arbitrário.",
        epilog="Códigos de saída: 0 fim normal (EOF); 2 uso inválido; 3 configuração inválida. Logs vão para stderr; stdout é só protocolo.",
    )
    parser.add_argument("--workspace", action="append", default=None, metavar="DIR",
                        help=f"Pasta de trabalho permitida (repetível; env {WORKSPACE_ENV} separado por '{os.pathsep}'; padrão: diretório atual)")
    parser.add_argument("--blender", default=None, metavar="EXE", help=f"Executável do Blender para export_headless (env {BLENDER_ENV})")
    parser.add_argument("--export-timeout", type=float, default=DEFAULT_EXPORT_TIMEOUT_S, metavar="S", help="Timeout padrão da exportação (s)")
    parser.add_argument("--read-only", action="store_true", help="Desabilita export_headless (apenas ferramentas de leitura)")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="WARNING", help="Nível de log em stderr")
    parser.add_argument("--list-tools", action="store_true", help="Imprime as ferramentas em JSON e sai")
    parser.add_argument("--version", action="version", version=f"{SERVER_NAME} {SERVER_VERSION}")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Ponto de entrada; retorna o código de saída documentado no módulo."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE
    env = os.environ if environ is None else environ
    logging.basicConfig(level=getattr(logging, args.log_level), stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    raw_roots = args.workspace or [item for item in env.get(WORKSPACE_ENV, "").split(os.pathsep) if item] or [os.getcwd()]
    try:
        config = ServerConfig(
            workspace_roots=tuple(Path(item) for item in raw_roots), blender_executable=args.blender or env.get(BLENDER_ENV) or None,
            export_timeout_s=args.export_timeout, read_only=args.read_only,
        )
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    server = McpServer(config, environ=env)
    out = stdout or sys.stdout
    if args.list_tools:
        listing = [spec.listing(structured=True) for spec in server.tools.values()]
        print(json.dumps(listing, ensure_ascii=False, indent=2), file=out)
        return EXIT_OK
    source = stdin or sys.stdin
    if stdin is None and stdout is None:  # UTF-8 e quebra de linha "\n" também no Windows
        with contextlib.suppress(AttributeError, ValueError, OSError):
            sys.stdin.reconfigure(encoding="utf-8")
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    _LOG.info("%s %s pronto (stdio); pastas: %s; export=%s", SERVER_NAME, SERVER_VERSION,
              ", ".join(str(root) for root in config.workspace_roots), "off" if config.read_only else "on")
    return server.serve(source, out)


__all__ = [
    "BLENDER_ENV", "INSTRUCTIONS", "LATEST_PROTOCOL_VERSION", "McpServer", "SERVER_NAME", "SERVER_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS", "ServerConfig", "ToolError", "ToolResult", "ToolSpec", "build_parser", "main",
    "resolve_workspace_path",
]


if __name__ == "__main__":
    raise SystemExit(main())
