"""Registro central dos operadores Blender."""

from .validate_op import CATALOG_OT_validate_scene
from .export_op import CATALOG_OT_export_selection, CATALOG_OT_export_collections, CATALOG_OT_open_report
from .prepare_op import CATALOG_OT_prepare_assets, CATALOG_OT_undo_preparation
from .batch_op import (
    CATALOG_OT_batch_export_cancel, CATALOG_OT_batch_export_monitor, CATALOG_OT_batch_export_retry, CATALOG_OT_batch_export_start,
)
from .advanced_export_op import CATALOG_OT_export_scope, CATALOG_OT_export_temp_copy, CATALOG_OT_preview_scope
from .material_marks_op import CATALOG_OT_clear_material_marks, CATALOG_OT_mark_problem_materials
from .report_viewer_op import CATALOG_OT_go_to_object, CATALOG_OT_load_report_viewer

CLASSES = (
    CATALOG_OT_validate_scene, CATALOG_OT_export_selection, CATALOG_OT_export_collections,
    CATALOG_OT_open_report, CATALOG_OT_prepare_assets, CATALOG_OT_undo_preparation,
    CATALOG_OT_batch_export_start, CATALOG_OT_batch_export_monitor, CATALOG_OT_batch_export_cancel,
    CATALOG_OT_batch_export_retry, CATALOG_OT_export_temp_copy, CATALOG_OT_export_scope, CATALOG_OT_preview_scope,
    CATALOG_OT_mark_problem_materials, CATALOG_OT_clear_material_marks, CATALOG_OT_load_report_viewer,
    CATALOG_OT_go_to_object,
)

__all__ = [
    "CATALOG_OT_validate_scene", "CATALOG_OT_export_selection", "CATALOG_OT_export_collections",
    "CATALOG_OT_open_report", "CATALOG_OT_prepare_assets", "CATALOG_OT_undo_preparation",
    "CATALOG_OT_batch_export_start", "CATALOG_OT_batch_export_monitor", "CATALOG_OT_batch_export_cancel",
    "CATALOG_OT_batch_export_retry", "CATALOG_OT_export_temp_copy", "CATALOG_OT_export_scope", "CATALOG_OT_preview_scope",
    "CATALOG_OT_mark_problem_materials", "CATALOG_OT_clear_material_marks", "CATALOG_OT_load_report_viewer",
    "CATALOG_OT_go_to_object", "CLASSES",
]
