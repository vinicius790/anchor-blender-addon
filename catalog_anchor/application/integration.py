"""Cola entre UI/CLI e o serviço de exportação: configuração, orçamento e relatório HTML.

Sem dependência de ``bpy``: operadores Blender e a CLI headless montam um
:class:`ExportSettings` e chamam :func:`run_export`, que resolve
perfil < preset < projeto < overrides (``core.config``), exporta
(``execute_export``) e, opcionalmente, grava o relatório HTML navegável (P4-3).

Códigos de issue emitidos aqui (estáveis)
    ``REPORT_HTML_FAILED`` (W): o relatório HTML não foi gerado; a exportação em si não é afetada.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from ..core.config import ConfigError, ResolvedConfig, available_presets, load_config_file, load_project_config, resolve_config
from ..core.paths import sanitize_basename
from ..core.profiles import available_profiles
from ..core.report import Issue, IssueLevel
from ..core.report_html import HtmlReportOptions, render_report_html, write_report_html
from ..core.report_pdf import BomPdfOptions, render_bom_pdf, write_bom_pdf
from ..core.results import ExportResult
from ..core.rules import SceneFacts
from ..exporters.registry import list_exporters
from .export_service import execute_export
from .pre_export_snapshot import MODE_TIMESTAMP, MODE_VERSION, SnapshotError, SnapshotInfo, create_pre_export_snapshot
from .preview_manifest import ManifestAttachError, attach_artifacts

#: Campos de orçamento expostos na UI/CLI (``0`` = herdar do perfil/preset).
BUDGET_FIELDS = (
    "max_triangles", "max_materials", "max_texture_size_px", "max_file_size_mb",
)


class IntegrationError(ValueError):
    """Configuração de exportação inválida, com mensagem acionável."""


@dataclass(frozen=True)
class ExportSettings:
    """Opções de uma exportação orquestrada.

    Attributes:
        target: Perfil de destino (``godot``, ``unity``, ``unreal``, ``web``).
        preset: Preset de configuração embutido ou ``None``.
        config_path: ``catalog_anchor.toml`` explícito; ``None`` procura a partir de ``project_dir``.
        project_dir: Ponto de partida da busca da configuração do projeto.
        overrides: Overrides planos (ver ``core.config.resolve_config``), incluindo ``budget``.
        export_format: ``FBX``/``GLB``/``GLTF``/... ou ``None`` (padrão do perfil).
        exporter_id: Exportador do registro ou ``None``.
        export_options: ``operator_options`` do exportador.
        material_sidecar: Grava o JSON de materiais por engine.
        verify_gltf: Valida o GLB/glTF produzido.
        khronos_validator: ``True``/caminho do Khronos Validator ou ``None``.
        report_html: Grava ``<basename>.<target>.report.html`` ao lado do manifesto.
        locale: Idioma do relatório HTML.
        pre_export_snapshot: ``None`` (desligado, padrão), ``"version"``, ``"timestamp"`` ou ``"store"``:
            cria o snapshot do ``.blend`` salvo antes da exportação e o registra em ``artifacts`` (P4-5).
        report_pdf: Grava ``<basename>.<target>.bom.pdf`` ao lado do manifesto (P4-8).
    """

    target: str = "godot"
    preset: str | None = None
    config_path: str | None = None
    project_dir: str | None = None
    overrides: Mapping[str, Any] = field(default_factory=dict)
    export_format: str | None = None
    exporter_id: str | None = None
    export_options: Mapping[str, Any] = field(default_factory=dict)
    material_sidecar: bool = False
    verify_gltf: bool = False
    khronos_validator: str | bool | None = None
    report_html: bool = False
    locale: str = "pt_BR"
    pre_export_snapshot: str | None = None
    report_pdf: bool = False


#: Valores aceitos para ``ExportSettings.pre_export_snapshot`` (``None`` desliga o snapshot).
SNAPSHOT_CHOICES = ("version", "timestamp", "store")


@dataclass(frozen=True)
class ExportRun:
    """Resultado de :func:`run_export`: exportação, configuração e relatório."""

    result: ExportResult
    config: ResolvedConfig
    report_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON determinístico (resultado + proveniência da configuração + relatório)."""
        data = self.result.to_dict()
        data["config"] = {"preset": self.config.preset, "sources": list(self.config.sources), "provenance": dict(self.config.provenance)}
        data["report_html"] = str(self.report_path) if self.report_path else None
        return data


def budget_overrides(**values: int | float | None) -> dict[str, int | float]:
    """Mantém apenas os campos de orçamento positivos (``0``/``None`` herdam do perfil).

    Raises:
        IntegrationError: Campo desconhecido.
    """
    unknown = sorted(set(values) - set(BUDGET_FIELDS))
    if unknown:
        raise IntegrationError(f"Campos de orçamento desconhecidos: {', '.join(unknown)}. Válidos: {', '.join(BUDGET_FIELDS)}.")
    return {key: value for key, value in values.items() if value}


def resolve_settings(settings: ExportSettings) -> ResolvedConfig:
    """Resolve a configuração efetiva de ``settings``.

    Raises:
        IntegrationError: Arquivo/camada/preset inválidos (mensagem do ``ConfigError``).
    """
    try:
        project = load_config_file(settings.config_path) if settings.config_path else load_project_config(settings.project_dir)
        return resolve_config(settings.target, preset=settings.preset, project=project, overrides=dict(settings.overrides) or None)
    except ConfigError as exc:
        raise IntegrationError(str(exc)) from exc


def run_export(
    scene: SceneFacts,
    settings: ExportSettings,
    *,
    output_dir: str | Path,
    basename: str,
    selected_only: bool = True,
    require_valid: bool = True,
    overwrite: bool = False,
    export_animations: bool = False,
    source_blend: str = "",
) -> ExportRun:
    """Resolve a configuração, exporta e (opcional) grava o relatório HTML.

    O relatório só é gravado quando a exportação publica o manifesto; falha ao gravá-lo vira
    aviso no resultado e não desfaz a exportação já verificada.

    Raises:
        IntegrationError: Configuração inválida.
    """
    config = resolve_settings(settings)
    snapshot = take_pre_export_snapshot(settings, source_blend) if settings.pre_export_snapshot else None
    result = execute_export(
        scene,
        target=settings.target,
        output_dir=output_dir,
        basename=basename,
        selected_only=selected_only,
        require_valid=require_valid,
        overwrite=overwrite,
        export_format=settings.export_format,
        export_animations=export_animations,
        profile=config.profile,
        source_blend=source_blend,
        rule_options=config.options,
        exporter_id=settings.exporter_id,
        export_options=dict(settings.export_options) or None,
        material_sidecar=settings.material_sidecar,
        verify_gltf=settings.verify_gltf,
        khronos_validator=settings.khronos_validator,
    )
    if snapshot is not None and result.success and result.manifest_path:
        _attach_snapshot(result, snapshot)
    report_path = write_html_report(result, output_dir, basename, settings) if settings.report_html and result.manifest_path else None
    if settings.report_pdf and result.manifest_path:
        write_pdf_report(result, output_dir, basename, settings)
    return ExportRun(result=result, config=config, report_path=report_path)


def take_pre_export_snapshot(settings: ExportSettings, source_blend: str) -> SnapshotInfo:
    """Cria o snapshot pré-export do ``.blend`` salvo, conforme ``settings.pre_export_snapshot``.

    Falha aqui cancela a exportação (fail-closed): quem pediu o snapshot não deve receber um export sem ele.

    Raises:
        IntegrationError: Modo inválido, ``.blend`` não salvo ou falha de E/S ao gravar o snapshot.
    """
    choice = settings.pre_export_snapshot
    if choice not in SNAPSHOT_CHOICES:
        raise IntegrationError(f"Snapshot pré-export inválido: {choice!r}; use {', '.join(SNAPSHOT_CHOICES)} ou desligue a opção.")
    try:
        return create_pre_export_snapshot(
            source_blend,
            mode=MODE_TIMESTAMP if choice == "timestamp" else MODE_VERSION,
            store=choice == "store",
        )
    except SnapshotError as exc:
        raise IntegrationError(f"Snapshot pré-export não criado; exportação cancelada: {exc}") from exc


def _attach_snapshot(result: ExportResult, snapshot: SnapshotInfo) -> None:
    try:
        attach_artifacts(result.manifest_path or "", snapshot.manifest_fields())
    except ManifestAttachError as exc:  # a exportação já foi verificada; o aviso não a desfaz
        result.warnings.append(Issue(IssueLevel.WARNING, "SNAPSHOT_NOT_ATTACHED", f"Snapshot não registrado no manifesto: {exc}", "<export>"))


def write_pdf_report(result: ExportResult, output_dir: str | Path, basename: str, settings: ExportSettings) -> Path | None:
    """Grava o relatório PDF de BOM e registra seu hash em ``artifacts.report_pdf``; ``None`` se falhar."""
    try:
        manifest = json.loads(Path(result.manifest_path or "").read_text(encoding="utf-8"))
        data = render_bom_pdf(manifest, validation=result.validation_report, options=BomPdfOptions(locale=settings.locale))
        root = Path(output_dir).expanduser().resolve()
        name = f"{sanitize_basename(basename)}.{result.target}.bom.pdf"
        written = write_bom_pdf(name, data, root=root)
    except Exception as exc:  # o PDF é complementar; nunca invalida a exportação
        result.warnings.append(Issue(IssueLevel.WARNING, "REPORT_PDF_FAILED", f"Relatório PDF não gerado: {exc}", "<export>"))
        return None
    try:
        attach_artifacts(result.manifest_path or "", {"report_pdf": {
            "path": written.name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "locale": BomPdfOptions(locale=settings.locale).locale,
        }})
    except ManifestAttachError as exc:
        result.warnings.append(Issue(IssueLevel.WARNING, "REPORT_PDF_NOT_ATTACHED", f"PDF gravado, mas não registrado no manifesto: {exc}", "<export>"))
    return written


def write_html_report(result: ExportResult, output_dir: str | Path, basename: str, settings: ExportSettings) -> Path | None:
    """Renderiza o manifesto publicado + validação em HTML; ``None`` se não for possível."""
    try:
        manifest = json.loads(Path(result.manifest_path or "").read_text(encoding="utf-8"))
        document = render_report_html(manifest, validation=result.validation_report, options=HtmlReportOptions(locale=settings.locale))
        root = Path(output_dir).expanduser().resolve()
        name = f"{sanitize_basename(basename)}.{result.target}.report.html"
        return write_report_html(name, document, root=root)
    except Exception as exc:  # o relatório é complementar; nunca invalida a exportação
        result.warnings.append(Issue(IssueLevel.WARNING, "REPORT_HTML_FAILED", f"Relatório HTML não gerado: {exc}", "<export>"))
        return None


def resolve_output_directory(
    directory: str | Path | None,
    *,
    abspath: Callable[[str], str] | None = None,
    blend_filepath: str = "",
) -> str:
    """Resolve a pasta de saída escolhida na UI/CLI para um caminho absoluto.

    ``bpy.path.abspath("//x")`` num ``.blend`` ainda não salvo devolve um caminho *relativo*
    (``x``), que seria gravado no diretório de trabalho do processo (a pasta de instalação do
    Blender, no Windows). Esse caso, e a pasta vazia, são recusados com mensagem acionável.

    Args:
        directory: Valor digitado (absoluto, ``~`` ou ``//`` relativo ao ``.blend``).
        abspath: Resolvedor de ``//`` (``bpy.path.abspath``); ``None`` não resolve ``//``.
        blend_filepath: ``bpy.data.filepath`` (vazio quando o arquivo não foi salvo).

    Returns:
        Caminho absoluto em texto.

    Raises:
        IntegrationError: Pasta vazia, ``//`` sem ``.blend`` salvo ou caminho relativo.
    """
    raw = str(directory or "").strip()
    if not raw:
        raise IntegrationError("Informe a pasta de saída da exportação.")
    if raw.startswith("//"):
        if not blend_filepath:
            raise IntegrationError(
                "A pasta de saída é relativa ao arquivo .blend (//), mas o arquivo ainda não foi salvo. "
                "Salve o .blend ou escolha uma pasta absoluta."
            )
        if abspath is None:
            raise IntegrationError("Não foi possível resolver o caminho relativo ao .blend (//) fora do Blender.")
        raw = str(abspath(raw))
    if not Path(raw).expanduser().is_absolute():
        raise IntegrationError(f"A pasta de saída deve ser um caminho absoluto (ou // relativo a um .blend salvo): {raw!r}.")
    return raw


def ui_choices() -> dict[str, tuple[str, ...]]:
    """Listas para a UI/CLI: perfis, presets de configuração e exportadores do registro."""
    return {
        "profiles": tuple(available_profiles()),
        "presets": tuple(available_presets()),
        "exporters": tuple(item.id for item in list_exporters()),
    }


__all__ = [
    "BUDGET_FIELDS", "ExportRun", "ExportSettings", "IntegrationError",
    "budget_overrides", "resolve_output_directory", "resolve_settings", "run_export", "ui_choices", "write_html_report",
]
