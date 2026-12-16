"""Exportação de Collections uma a uma: caminho único do lote síncrono e do lote com progresso (P4-1).

Cada Collection de primeiro nível é exportada isoladamente: seus objetos (e dependências
reconhecidas) são selecionados temporariamente, o exportador roda sobre eles e a seleção
original é restaurada. Uma Collection defeituosa vira um resultado ``success=False`` e não
interrompe as demais; apenas :class:`~catalog_anchor.application.integration.IntegrationError`
(configuração inválida, que afeta o lote inteiro) propaga.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..adapters.blender.scene_collector import collect_scene_facts
from ..adapters.blender.selection import ensure_dependencies_selectable, temporary_selection
from ..application.batch_service import BatchSettings
from ..application.integration import IntegrationError, run_export
from ..core.dependencies import resolve_export_scope
from .export_settings import collect_options_for, remember_report, settings_for

#: Código do resultado de uma Collection que falhou com exceção inesperada.
UNIT_FAILED_CODE = "BATCH_COLLECTION_FAILED"


def collection_objects(collection: Any) -> tuple[Any, ...]:
    """Objetos de uma Collection e de todas as suas subcollections, sem repetição."""
    found: dict[str, Any] = {}

    def visit(current: Any) -> None:
        for obj in current.objects:
            found[obj.name] = obj
        for child in current.children:
            visit(child)

    visit(collection)
    return tuple(found.values())


@dataclass
class UnitOutcome:
    """Resultados por Collection exportada e Collections ignoradas.

    Attributes:
        results: Um dicionário por Collection exportada (formato de ``run.to_dict()`` + ``scope``).
        skipped: ``{"collection": nome, "reason": código}`` para Collections sem malha exportável.
    """

    results: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)


def _failure_result(collection_name: str, target: str, message: str, requested: Iterable[str], auto_included: Iterable[str], include_related: bool, excluded: list[str]) -> dict[str, Any]:
    return {
        "success": False,
        "status": "failed",
        "target": target,
        "message": f"Collection '{collection_name}' não foi exportada: {message}",
        "errors": [{"code": UNIT_FAILED_CODE, "message": message, "path": collection_name}],
        "warnings": [],
        "scope": {
            "collection": collection_name,
            "requested_objects": sorted(requested),
            "auto_included_objects": list(auto_included),
            "include_related": include_related,
            "excluded_objects": excluded,
        },
    }


def run_collection_units(
    context: Any,
    collections: Sequence[Any],
    *,
    settings: BatchSettings,
    output_dir: str,
    basenames: Sequence[str],
    source_blend: str,
) -> UnitOutcome:
    """Exporta cada Collection de ``collections`` com o nome-base correspondente em ``basenames``.

    Args:
        context: Contexto Blender (seleção e view layer são lidos e restaurados).
        collections: Collections de primeiro nível, na ordem do lote.
        settings: Opções do lote.
        output_dir: Pasta absoluta de saída.
        basenames: Um nome-base de arquivo por Collection (já sanitizado e único).
        source_blend: Caminho do .blend original para proveniência no manifesto.

    Raises:
        IntegrationError: Configuração inválida (afeta todas as unidades).
        ValueError: ``basenames`` e ``collections`` com tamanhos diferentes.
    """
    if len(basenames) != len(collections):
        raise ValueError("Cada Collection do lote precisa de exatamente um nome-base de arquivo.")
    outcome = UnitOutcome()
    all_facts = collect_scene_facts(context)
    collect_options = collect_options_for(settings)
    all_blender_objects = {obj.name: obj for obj in context.scene.objects}
    in_view_layer = set(context.view_layer.objects.keys())
    for collection, basename in zip(collections, basenames):
        typed_objects = tuple(obj for obj in collection_objects(collection) if obj.type in {"MESH", "EMPTY", "ARMATURE"})
        # Collections filhas excluídas do View Layer são trabalho em andamento deixado de fora de propósito: o
        # Blender não deixa selecioná-las, e tentar exportá-las derrubaria a Collection inteira com SelectionError.
        collection_objs = tuple(obj for obj in typed_objects if obj.name in in_view_layer)
        excluded_names = sorted(obj.name for obj in typed_objects if obj.name not in in_view_layer)
        if not any(obj.type in {"MESH", "ARMATURE"} for obj in collection_objs):
            has_excluded_asset = any(obj.type in {"MESH", "ARMATURE"} for obj in typed_objects)
            outcome.skipped.append({
                "collection": collection.name,
                "reason": "excluded_from_view_layer" if has_excluded_asset else "no_exportable_mesh_or_armature",
            })
            continue

        requested_names = {obj.name for obj in collection_objs}
        resolution = resolve_export_scope(all_facts.objects, requested_names, include_related=settings.include_related)
        objects = tuple(all_blender_objects[name] for name in (fact.name for fact in resolution.objects) if name in all_blender_objects)
        try:
            with temporary_selection(context, objects, require_selectable=False) as unselectable:
                skipped_hidden = ensure_dependencies_selectable(unselectable, resolution.auto_included_names)
                facts = collect_scene_facts(context, objects=objects, options=collect_options)
                run = run_export(
                    facts,
                    settings_for(settings),
                    output_dir=output_dir,
                    basename=basename,
                    selected_only=True,
                    require_valid=settings.require_valid,
                    overwrite=settings.overwrite,
                    export_animations=settings.export_animations,
                    source_blend=source_blend,
                )
            remember_report(run)
            result_data = run.to_dict()
            result_data["scope"] = {
                "collection": collection.name,
                "requested_objects": list(resolution.requested_names),
                "auto_included_objects": list(resolution.auto_included_names),
                "include_related": settings.include_related,
                "unselectable_objects": list(skipped_hidden),
                "excluded_objects": excluded_names,
            }
            outcome.results.append(result_data)
        except IntegrationError:
            raise
        except Exception as exc:
            # Uma Collection defeituosa não deve abortar as demais unidades.
            outcome.results.append(_failure_result(
                collection.name, settings.target.lower(), str(exc), requested_names,
                resolution.auto_included_names, settings.include_related, excluded_names,
            ))
    return outcome


__all__ = ["UNIT_FAILED_CODE", "UnitOutcome", "collection_objects", "run_collection_units"]
