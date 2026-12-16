"""Registro central da interface Blender."""

from .panel import CATALOG_PT_main_panel
from .report_viewer import CATALOG_PT_report_viewer, CATALOG_UL_report_issues, CatalogAnchorIssueItem

#: Ordem importa: o painel pai antes do subpainel, e o PropertyGroup antes da lista.
CLASSES = (CatalogAnchorIssueItem, CATALOG_UL_report_issues, CATALOG_PT_main_panel, CATALOG_PT_report_viewer)

__all__ = ["CATALOG_PT_main_panel", "CATALOG_PT_report_viewer", "CATALOG_UL_report_issues", "CatalogAnchorIssueItem", "CLASSES"]
