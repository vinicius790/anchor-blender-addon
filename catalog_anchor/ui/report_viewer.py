"""Lista navegável de issues no N-panel (P4-3): PropertyGroup, UIList com filtros e subpainel.

As propriedades de ``WindowManager`` são criadas sob demanda por :func:`ensure_window_properties`,
porque um ``CollectionProperty`` só pode apontar para um tipo já registrado, e os tipos são
registrados depois do import deste módulo. A função roda no ``draw`` do painel e no operador de
carga, sempre após o registro.
"""

from __future__ import annotations

import bpy

from ..operators.report_viewer_op import SEVERITY_ALL, matches_severity

_LEVEL_ICONS: dict[str, str] = {"error": "CANCEL", "warning": "ERROR", "info": "INFO"}
_SEVERITY_ITEMS = (
    (SEVERITY_ALL, "All Severities", ""),
    ("error", "Errors", ""),
    ("warning", "Warnings", ""),
    ("info", "Infos", ""),
)


class CatalogAnchorIssueItem(bpy.types.PropertyGroup):
    """Uma issue da última validação, pronta para a lista."""

    level: bpy.props.StringProperty(name="Level", default="info")  # type: ignore[valid-type]
    code: bpy.props.StringProperty(name="Code", default="")  # type: ignore[valid-type]
    message: bpy.props.StringProperty(name="Message", default="")  # type: ignore[valid-type]
    path: bpy.props.StringProperty(name="Path", default="")  # type: ignore[valid-type]
    object_name: bpy.props.StringProperty(name="Object", default="")  # type: ignore[valid-type]


class CATALOG_UL_report_issues(bpy.types.UIList):
    """Lista de issues com busca por texto e filtro de severidade (no cabeçalho)."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.label(text=item.message or item.code, icon=_LEVEL_ICONS.get(item.level, "INFO"))
        if item.object_name:
            op = row.operator("catalog_anchor.go_to_object", text="", icon="RESTRICT_SELECT_OFF")
            op.name = item.object_name

    def draw_filter(self, context, layout):
        row = layout.row(align=True)
        row.prop(self, "filter_name", text="")
        row.prop(context.window_manager, "catalog_anchor_issue_severity", text="")

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        selected = context.window_manager.catalog_anchor_issue_severity
        flags = [self.bitflag_filter_item if matches_severity(item.level, selected) else 0 for item in items]
        if self.filter_name:
            by_name = bpy.types.UI_UL_list.filter_items_by_name(
                f"*{self.filter_name}*", self.bitflag_filter_item, items, propname="message",
            )
            flags = [flag & match for flag, match in zip(flags, by_name)]
        return flags, []


class CATALOG_PT_report_viewer(bpy.types.Panel):
    bl_label = "Report Viewer"
    bl_idname = "CATALOG_PT_report_viewer"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Catalog"
    bl_parent_id = "CATALOG_PT_main_panel"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        ensure_window_properties()
        window_manager = context.window_manager
        layout = self.layout
        layout.operator("catalog_anchor.load_report_viewer", icon="FILE_REFRESH")
        items = window_manager.catalog_anchor_issues
        if len(items) == 0:
            layout.label(text="No issues.", icon="CHECKMARK")
            return
        layout.template_list(
            "CATALOG_UL_report_issues", "catalog_anchor_issues",
            window_manager, "catalog_anchor_issues",
            window_manager, "catalog_anchor_issue_index",
            rows=6,
        )


def ensure_window_properties() -> None:
    """Cria as propriedades de ``WindowManager`` da lista (idempotente)."""
    window_manager_type = bpy.types.WindowManager
    if not hasattr(window_manager_type, "catalog_anchor_issues"):
        window_manager_type.catalog_anchor_issues = bpy.props.CollectionProperty(type=CatalogAnchorIssueItem)
    if not hasattr(window_manager_type, "catalog_anchor_issue_index"):
        window_manager_type.catalog_anchor_issue_index = bpy.props.IntProperty(name="Issue Index", default=0, min=0)
    if not hasattr(window_manager_type, "catalog_anchor_issue_severity"):
        window_manager_type.catalog_anchor_issue_severity = bpy.props.EnumProperty(
            name="Filter by Severity", items=_SEVERITY_ITEMS, default=SEVERITY_ALL,
        )


__all__ = ["CATALOG_PT_report_viewer", "CATALOG_UL_report_issues", "CatalogAnchorIssueItem", "ensure_window_properties"]
