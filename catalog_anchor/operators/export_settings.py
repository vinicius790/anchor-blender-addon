"""Ponte entre as propriedades dos operadores (ou :class:`BatchSettings`) e a camada de aplicação.

Centraliza o que antes ficava duplicado no módulo de exportação: montar ``ExportSettings``,
coletar as opções de regra, resolver a pasta de saída, gravar o JSON em Text Editor e
desenhar o bloco de integração. Usado pelos operadores síncronos, pelo lote com progresso
(P4-1) e pelo worker que roda no subprocesso Blender.
"""

from __future__ import annotations

import json
from typing import Any

import bpy

from ..adapters.blender.scene_collector import collect_options_for_rules
from ..application.batch_service import BatchSettings
from ..application.integration import ExportSettings, IntegrationError, budget_overrides, resolve_output_directory, resolve_settings
from ..core.models import ModelValidationError
from ..core.profiles import get_profile

#: Idiomas com relatório HTML; o relatório não traduz para os demais.
REPORT_LOCALES: tuple[str, ...] = ("pt_BR", "en_US")


def _format_value(value: str) -> str | None:
    return None if value == "AUTO" else value


def report_locale(locale: str | None = None) -> str:
    """Idioma do relatório HTML: o da interface quando suportado, senão ``en_US``."""
    from ..i18n import I18nLocaleError, current_locale, normalize_locale

    try:
        normalized = normalize_locale(locale or current_locale())
    except I18nLocaleError:
        return "en_US"
    return normalized if normalized in REPORT_LOCALES else "en_US"


def _project_dir(op: Any) -> str | None:
    if isinstance(op, BatchSettings):
        return op.project_dir or None
    return str(bpy.path.abspath("//")) if bpy.data.filepath else None


def _locale(op: Any) -> str:
    if isinstance(op, BatchSettings):
        return report_locale(op.locale)
    return report_locale()


def settings_for(op: Any, *, target: str | None = None) -> ExportSettings:
    """Monta as opções de integração a partir das propriedades do operador (sem tocar na cena).

    ``op`` pode ser um operador Blender ou um :class:`BatchSettings`; ambos expõem os mesmos nomes.
    """
    exporter = None if op.exporter == "AUTO" else op.exporter.lower()
    overrides: dict[str, Any] = {}
    budget = budget_overrides(
        max_triangles=op.budget_max_triangles, max_materials=op.budget_max_materials, max_texture_size_px=op.budget_max_texture_px,
    )
    if budget:
        overrides["budget"] = budget
    return ExportSettings(
        target=(target or op.target).lower(),
        preset=None if op.preset == "NONE" else op.preset.lower(),
        project_dir=_project_dir(op),
        overrides=overrides,
        export_format=_format_value(op.export_format),
        exporter_id=exporter,
        material_sidecar=bool(op.material_sidecar),
        verify_gltf=bool(op.verify_gltf),
        khronos_validator=True if op.khronos else None,
        report_html=bool(op.report_html),
        locale=_locale(op),
        pre_export_snapshot=_snapshot_choice(op),
        report_pdf=bool(getattr(op, "report_pdf", False)),
    )


def _snapshot_choice(op: Any) -> str | None:
    """Snapshot pré-export opt-in: ``NONE`` (padrão) desliga; os demais valores vêm do enum do operador (P4-5)."""
    choice = str(getattr(op, "pre_export_snapshot", "NONE") or "NONE")
    return None if choice == "NONE" else choice.lower()


def collect_options_for(op: Any, *, target: str | None = None):
    """Opções de coleta derivadas da configuração efetiva (UV/convexidade só quando alguma regra as consome).

    Configuração inválida devolve ``None``: ``run_export`` a reporta com a mensagem acionável.
    """
    try:
        settings = settings_for(op, target=target)
        config = resolve_settings(settings)
        return collect_options_for_rules(config.options, config.profile or get_profile(settings.target))
    except (IntegrationError, ModelValidationError):
        return None


def output_directory(op: Any) -> str:
    """Pasta de saída absoluta; recusa ``//`` sem .blend salvo (evita gravar no diretório de trabalho)."""
    return resolve_output_directory(op.directory, abspath=bpy.path.abspath, blend_filepath=bpy.data.filepath)


def batch_settings_from_operator(op: Any) -> BatchSettings:
    """Converte as propriedades de um operador de lote em :class:`BatchSettings` serializável."""
    return BatchSettings(
        target=op.target,
        export_format=op.export_format,
        include_related=bool(op.include_related),
        export_animations=bool(op.export_animations),
        require_valid=bool(op.require_valid),
        overwrite=bool(op.overwrite),
        preset=op.preset,
        exporter=op.exporter,
        budget_max_triangles=int(op.budget_max_triangles),
        budget_max_materials=int(op.budget_max_materials),
        budget_max_texture_px=int(op.budget_max_texture_px),
        material_sidecar=bool(op.material_sidecar),
        verify_gltf=bool(op.verify_gltf),
        khronos=bool(op.khronos),
        report_html=bool(op.report_html),
        locale=report_locale(),
        project_dir=str(bpy.path.abspath("//")) if bpy.data.filepath else "",
        pre_export_snapshot=str(getattr(op, "pre_export_snapshot", "NONE") or "NONE"),
        report_pdf=bool(getattr(op, "report_pdf", False)),
    )


def remember_report(run: Any) -> None:
    """Guarda o caminho do último relatório HTML para o botão "Abrir relatório"."""
    if run.report_path is not None:
        bpy.context.window_manager.catalog_anchor_last_report_html = str(run.report_path)


def write_text_block(name: str, value: dict[str, Any]) -> None:
    """Grava ``value`` como JSON legível num Text Editor de nome ``name`` (cria se preciso)."""
    text = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    text.clear()
    text.write(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


def draw_integration(layout, op) -> None:
    """Bloco compartilhado de opções de integração (preset, exportador, orçamento, relatórios)."""
    box = layout.box()
    box.prop(op, "preset")
    box.prop(op, "exporter")
    row = box.row(align=True)
    row.prop(op, "budget_max_triangles")
    row.prop(op, "budget_max_materials")
    row.prop(op, "budget_max_texture_px")
    box.prop(op, "material_sidecar")
    box.prop(op, "verify_gltf")
    box.prop(op, "khronos")
    box.prop(op, "report_html")


__all__ = [
    "REPORT_LOCALES", "batch_settings_from_operator", "collect_options_for", "draw_integration", "output_directory",
    "remember_report", "report_locale", "settings_for", "write_text_block",
]
