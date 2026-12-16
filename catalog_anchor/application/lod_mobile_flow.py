"""P3-5: fluxo mobile ``analisar -> LOD -> exportar`` (API; sem botão na UI).

Etapas
    ``analyze``    coleta os fatos dos objetos e valida com o perfil e o preset ``mobile``.
                   Erros bloqueiam as etapas seguintes; avisos seguem.
    ``lod``        com ``generate_lods=False`` só mostra o plano (``skipped``); com
                   ``generate_lods=True`` e ``dry_run=True`` mostra o plano (``dry_run``); com
                   ``dry_run=False`` cria os LODs (opt-in, com undo em :mod:`lod_generation`).
    ``lod_check``  após criar LODs, valida de novo LOD0 + LODs (razões, orçamento, pivôs).
    ``export``     exporta LOD0 + LODs pelo pipeline oficial (``GLB`` por padrão). Com
                   ``dry_run=True`` nada é gravado.

Contratos
    * ``dry_run=True`` (padrão) não altera a cena nem grava arquivos.
    * Qualquer etapa ``blocked`` ou ``failed`` impede as seguintes; o resultado diz qual foi.
    * ``collect``, ``generate`` e ``export`` são injetáveis; os padrões usam o Blender.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters.blender.scene_collector import collect_scene_facts, resolve_bpy
from ..adapters.blender.selection import temporary_selection
from ..application.integration import ExportSettings, run_export
from ..application.lod_generation import LodSession, apply_lod_generation
from ..core.config import ResolvedConfig, resolve_config
from ..core.lod_plan import LodLevel, LodPlanItem, default_lod_levels
from ..core.models import SceneFacts
from ..core.profiles import get_profile
from ..core.report import ValidationReport
from ..core.results import ExportResult
from ..core.rules import validate_scene_facts

__all__ = [
    "MOBILE_TARGET", "STAGE_ANALYZE", "STAGE_EXPORT", "STAGE_LOD", "STAGE_LOD_CHECK", "MobileFlowError",
    "MobileFlowResult", "FlowStage", "run_mobile_flow",
]

#: Perfil e preset usados pelo fluxo (``core/profiles.py`` e ``presets/mobile.json``).
MOBILE_TARGET = "mobile"
STAGE_ANALYZE = "analyze"
STAGE_LOD = "lod"
STAGE_LOD_CHECK = "lod_check"
STAGE_EXPORT = "export"

_OK = "ok"
_WARNING = "warning"
_BLOCKED = "blocked"
_FAILED = "failed"
_SKIPPED = "skipped"
_DRY_RUN = "dry_run"


class MobileFlowError(RuntimeError):
    """Falha acionável do fluxo mobile (objeto inexistente ou dados inconsistentes)."""


@dataclass(frozen=True)
class FlowStage:
    """Resultado de uma etapa do fluxo.

    Attributes:
        name: Uma das constantes ``STAGE_*``.
        status: ``ok``, ``warning``, ``blocked``, ``failed``, ``skipped`` ou ``dry_run``.
        message: Texto curto para a UI e os logs.
    """

    name: str
    status: str
    message: str = ""


@dataclass(frozen=True)
class MobileFlowResult:
    """Saída completa de :func:`run_mobile_flow`.

    Attributes:
        stages: Etapas na ordem de execução (as não executadas aparecem como ``skipped``).
        lod_items: Plano de LODs (inclui itens bloqueados e o que foi criado).
        created_lods: Nomes dos LODs criados (vazio em dry-run).
        analysis: Relatório da etapa ``analyze``.
        lod_check: Relatório da etapa ``lod_check`` quando houve LODs criados.
        export_result: Resultado do exportador quando a etapa ``export`` rodou.
    """

    stages: tuple[FlowStage, ...]
    lod_items: tuple[LodPlanItem, ...] = ()
    created_lods: tuple[str, ...] = ()
    analysis: ValidationReport | None = None
    lod_check: ValidationReport | None = None
    export_result: ExportResult | None = None

    @property
    def ok(self) -> bool:
        """``False`` quando alguma etapa foi bloqueada ou falhou."""
        return not any(stage.status in (_BLOCKED, _FAILED) for stage in self.stages)

    def stage(self, name: str) -> FlowStage:
        """Etapa pelo nome; ``KeyError`` se ela não existe no resultado."""
        for item in self.stages:
            if item.name == name:
                return item
        raise KeyError(name)

    def to_dict(self) -> dict[str, Any]:
        """Serialização determinística para CLI, UI e relatórios."""
        return {
            "ok": self.ok,
            "stages": [{"name": s.name, "status": s.status, "message": s.message} for s in self.stages],
            "lods": [
                {
                    "base": item.base_name, "lod": item.lod_name, "index": item.index, "ratio": item.ratio,
                    "source_triangles": item.source_triangles, "expected_triangles": item.expected_triangles,
                    "applicable": item.applicable, "reason": item.reason,
                }
                for item in self.lod_items
            ],
            "created_lods": list(self.created_lods),
            "analysis": self.analysis.to_dict() if self.analysis is not None else None,
            "lod_check": self.lod_check.to_dict() if self.lod_check is not None else None,
            "export": self.export_result.to_dict() if self.export_result is not None else None,
        }


def _default_collect(names: Sequence[str]) -> SceneFacts:
    bpy_api = resolve_bpy(None)
    objects = []
    for name in names:
        obj = bpy_api.data.objects.get(name)
        if obj is None:
            raise MobileFlowError(f"Objeto '{name}' não existe na cena; atualize a seleção e tente de novo.")
        objects.append(obj)
    return collect_scene_facts(bpy_api.context, objects=objects, bpy_module=bpy_api)


def _default_export(
    names: Sequence[str], *, output_dir: str | Path, basename: str, export_format: str, overwrite: bool,
) -> ExportResult:
    bpy_api = resolve_bpy(None)
    objects = [bpy_api.data.objects[name] for name in names]
    settings = ExportSettings(target=MOBILE_TARGET, preset=MOBILE_TARGET, export_format=export_format)
    with temporary_selection(bpy_api.context, objects):
        facts = collect_scene_facts(bpy_api.context, objects=objects, bpy_module=bpy_api)
        run = run_export(
            facts, settings, output_dir=output_dir, basename=basename, selected_only=True,
            require_valid=True, overwrite=overwrite, source_blend=str(bpy_api.data.filepath or ""),
        )
    return run.result


def _analyze(facts: SceneFacts) -> tuple[ValidationReport, ResolvedConfig]:
    """Valida ``facts`` com o perfil e o preset ``mobile`` (somente leitura)."""
    config = resolve_config(get_profile(MOBILE_TARGET), preset=MOBILE_TARGET)
    report = validate_scene_facts(facts, selection_only=False, profile=config.profile, options=config.options)
    return report, config


def _report_status(report: ValidationReport) -> tuple[str, str]:
    if not report.ok:
        return _BLOCKED, f"{len(report.errors)} erro(s) de validação bloqueiam o fluxo mobile."
    if report.warnings:
        return _WARNING, f"{len(report.warnings)} aviso(s) de validação."
    return _OK, "sem erros nem avisos."


def run_mobile_flow(
    object_names: Sequence[str],
    *,
    output_dir: str | Path,
    basename: str,
    generate_lods: bool = False,
    dry_run: bool = True,
    levels: Sequence[LodLevel] | None = None,
    export_format: str = "GLB",
    overwrite: bool = False,
    collect: Callable[[Sequence[str]], SceneFacts] | None = None,
    generate: Callable[..., LodSession] | None = None,
    export: Callable[..., ExportResult] | None = None,
) -> MobileFlowResult:
    """Executa analisar -> LOD -> exportar para as malhas indicadas.

    Args:
        object_names: Objetos-base (LOD0) a processar.
        output_dir: Pasta de saída do exportador (usada apenas com ``dry_run=False``).
        basename: Nome-base dos arquivos exportados.
        generate_lods: Opt-in da geração de LODs.
        dry_run: ``True`` (padrão) não cria LODs nem exporta.
        levels: Níveis de LOD (padrão :func:`default_lod_levels`).
        export_format: Formato do exportador oficial (``GLB`` por padrão).
        overwrite: Permite sobrescrever arquivos existentes na exportação.
        collect: ``collect(names) -> SceneFacts`` (padrão: coleta do Blender).
        generate: ``generate(names, levels, enabled=, dry_run=, base_facts=) -> LodSession``.
        export: ``export(names, output_dir=, basename=, export_format=, overwrite=) -> ExportResult``.

    Returns:
        :class:`MobileFlowResult`; inspecione ``ok`` e ``stages``.

    Raises:
        MobileFlowError: Nenhum objeto informado ou objeto inexistente (quando coletado do Blender).
    """
    names = tuple(dict.fromkeys(object_names))
    if not names:
        raise MobileFlowError("Selecione ao menos uma malha para o fluxo mobile.")
    chosen_levels = tuple(levels) if levels is not None else default_lod_levels()
    collector = collect or _default_collect
    generator = generate or apply_lod_generation
    exporter = export or _default_export
    stages: list[FlowStage] = []

    facts = collector(names)
    analysis, _ = _analyze(facts)
    status, message = _report_status(analysis)
    stages.append(FlowStage(STAGE_ANALYZE, status, message))
    if status == _BLOCKED:
        for name in (STAGE_LOD, STAGE_LOD_CHECK, STAGE_EXPORT):
            stages.append(FlowStage(name, _SKIPPED, "bloqueado pela análise"))
        return MobileFlowResult(stages=tuple(stages), analysis=analysis)

    created: tuple[str, ...] = ()
    lod_check: ValidationReport | None = None
    preview = generator(names, chosen_levels, enabled=False, dry_run=True, base_facts=facts.objects)
    lod_items: tuple[LodPlanItem, ...] = preview.items
    blocked_count = len(preview.blocked)
    if not generate_lods:
        stages.append(FlowStage(STAGE_LOD, _SKIPPED, "geração de LODs desativada (opt-in); plano disponível em lod_items."))
    elif dry_run:
        stages.append(FlowStage(STAGE_LOD, _DRY_RUN, f"{len(preview.applicable)} LOD(s) planejado(s), {blocked_count} bloqueado(s)."))
    else:
        try:
            session = generator(names, chosen_levels, enabled=True, dry_run=False, base_facts=facts.objects)
        except Exception as exc:  # a geração já se desfez sozinha; o fluxo para aqui
            stages.append(FlowStage(STAGE_LOD, _FAILED, str(exc)))
            stages.append(FlowStage(STAGE_LOD_CHECK, _SKIPPED, "LOD não gerado"))
            stages.append(FlowStage(STAGE_EXPORT, _SKIPPED, "LOD não gerado"))
            return MobileFlowResult(stages=tuple(stages), lod_items=lod_items, analysis=analysis)
        lod_items = session.items
        created = tuple(session.created)
        stages.append(FlowStage(STAGE_LOD, _OK, f"{len(created)} LOD(s) criado(s)."))
        if created:
            lod_check, _ = _analyze(collector(tuple(dict.fromkeys((*names, *created)))))
            lod_status, lod_message = _report_status(lod_check)
            stages.append(FlowStage(STAGE_LOD_CHECK, lod_status, lod_message))
            if lod_status == _BLOCKED:
                stages.append(FlowStage(STAGE_EXPORT, _SKIPPED, "validação dos LODs bloqueou a exportação"))
                return MobileFlowResult(
                    stages=tuple(stages), lod_items=lod_items, created_lods=created, analysis=analysis, lod_check=lod_check,
                )
        else:
            stages.append(FlowStage(STAGE_LOD_CHECK, _SKIPPED, "nenhum LOD criado"))

    if dry_run:
        stages.append(FlowStage(STAGE_EXPORT, _DRY_RUN, "pré-visualização: nada foi exportado."))
        return MobileFlowResult(stages=tuple(stages), lod_items=lod_items, created_lods=created, analysis=analysis, lod_check=lod_check)

    export_names = _export_order(names, lod_items, created)
    result = exporter(export_names, output_dir=output_dir, basename=basename, export_format=export_format, overwrite=overwrite)
    if result.success:
        stages.append(FlowStage(STAGE_EXPORT, _OK, f"{len(export_names)} objeto(s) exportado(s) em {export_format}."))
    else:
        stages.append(FlowStage(STAGE_EXPORT, _FAILED, result.message or "exportação recusada pelo pipeline."))
    return MobileFlowResult(
        stages=tuple(stages), lod_items=lod_items, created_lods=created, analysis=analysis, lod_check=lod_check,
        export_result=result,
    )


def _export_order(names: Sequence[str], items: Sequence[LodPlanItem], created: Sequence[str]) -> tuple[str, ...]:
    """LOD0 seguido dos seus LODs criados, na ordem dos níveis."""
    created_set = set(created)
    ordered: list[str] = []
    for name in names:
        ordered.append(name)
        ordered.extend(item.lod_name for item in items if item.base_name == name and item.lod_name in created_set)
    return tuple(ordered)
