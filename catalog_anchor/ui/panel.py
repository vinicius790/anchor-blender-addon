"""Painel de interface Catalog Anchor no N-panel do Viewport 3D."""

import bpy

from ..i18n import tr
from ..operators.batch_op import active_job, last_batch


def _draw_batch(layout) -> None:
    box = layout.box()
    box.label(text="Batch with Progress", icon="TIME")
    job = active_job()
    if job is not None:
        tracker = job.tracker
        box.label(text=tr("Batch running: {done}/{total} — {current}", done=tracker.completed, total=tracker.total, current=tracker.current or "…"), icon="SORTTIME")
        box.operator("catalog_anchor.batch_export_cancel", text="Cancel Batch", icon="CANCEL")
        return
    box.label(text="Runs in a background Blender on a copy of the scene. ESC cancels.", icon="INFO")
    box.operator("catalog_anchor.batch_export_start", text="Batch with Progress...", icon="EXPORT")
    previous = last_batch()
    if previous is not None:
        box.operator("catalog_anchor.batch_export_retry", text="Retry Failed Collections", icon="FILE_REFRESH")


def _draw_temp_copy_and_scope(layout) -> None:
    box = layout.box()
    box.label(text="Temporary Copy & Scope", icon="DUPLICATE")
    box.label(text="Temporary copies never change the original scene.", icon="INFO")
    box.operator("catalog_anchor.export_temp_copy", text="Export From Temporary Copy...", icon="DUPLICATE")
    row = box.row(align=True)
    row.operator("catalog_anchor.preview_scope", text="Preview Scope...", icon="VIEWZOOM")
    row.operator("catalog_anchor.export_scope", text="Export Scope...", icon="EXPORT")


def _draw_material_marks(layout) -> None:
    box = layout.box()
    box.label(text="Material Problems", icon="MATERIAL")
    row = box.row(align=True)
    row.operator("catalog_anchor.mark_problem_materials", text="Mark Problem Materials", icon="NODE_MATERIAL")
    row.operator("catalog_anchor.clear_material_marks", text="Clear Material Marks", icon="X")


class CATALOG_PT_main_panel(bpy.types.Panel):
    bl_label = "Catalog Anchor"
    bl_idname = "CATALOG_PT_main_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Catalog"

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        box = layout.box()
        box.label(text="Scene Preflight", icon="CHECKMARK")
        row = box.row(align=True)
        row.operator("catalog_anchor.validate_scene", text="Validate Scene", icon="SCENE_DATA").selection_only = False
        row = box.row(align=True)
        op = row.operator("catalog_anchor.validate_scene", text="Validate Selection + Dependencies", icon="RESTRICT_SELECT_OFF")
        op.selection_only = True
        op.include_related = True
        op = box.operator("catalog_anchor.validate_scene", text="Deep Topology Scan", icon="MOD_MESHDEFORM")
        op.deep_topology = True
        op.selection_only = False

        box = layout.box()
        box.label(text="Single Asset Export", icon="EXPORT")
        box.label(text="Selecionar um asset inclui colisões, LODs e sockets relacionados.", icon="INFO")
        for target, label in (("GODOT", "Godot · GLB"), ("UNITY", "Unity · FBX"), ("UNREAL", "Unreal · FBX"), ("WEB", "Web · GLB")):
            op = box.operator("catalog_anchor.export_selection", text=f"Export → {label}")
            op.target = target
            op.export_format = "AUTO"

        _draw_temp_copy_and_scope(layout)

        box = layout.box()
        box.label(text="Batch Export", icon="OUTLINER_COLLECTION")
        box.label(text="Cada Collection de primeiro nível é exportada separadamente.")
        for target, label in (("GODOT", "Batch → Godot"), ("UNITY", "Batch → Unity"), ("UNREAL", "Batch → Unreal"), ("WEB", "Batch → Web")):
            op = box.operator("catalog_anchor.export_collections", text=label)
            op.target = target
            op.export_format = "AUTO"

        _draw_batch(layout)

        box = layout.box()
        box.label(text="Assisted Preparation", icon="MODIFIER")
        op = box.operator("catalog_anchor.prepare_assets", text="Preview Preparation (Dry Run)")
        op.dry_run = True
        box.operator("catalog_anchor.prepare_assets", text="Prepare Assets...").dry_run = False
        box.operator("catalog_anchor.undo_preparation", text="Undo Preparation")

        _draw_material_marks(layout)

        box = layout.box()
        box.label(text="Last Reports", icon="TEXT")
        for name in ("CatalogAnchor_LastReport", "CatalogAnchor_LastExport", "CatalogAnchor_LastBatchExport"):
            text_block = bpy.data.texts.get(name)
            row = box.row(align=True)
            row.label(text=name, icon="FILE_TEXT" if text_block else "DOT")
            row.enabled = text_block is not None
        row = box.row()
        row.enabled = bool(getattr(context.window_manager, "catalog_anchor_last_report_html", ""))
        row.operator("catalog_anchor.open_report", text="Open HTML Report", icon="URL")

        layout.separator(factor=0.5)
        layout.label(text=tr("Catalog Anchor 1.2.0 · Scene: {scene}", scene=scene.name), icon="INFO")
