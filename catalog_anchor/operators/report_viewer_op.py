"""Visualizador de relatório (P4-3): carrega as issues da última validação e leva ao objeto.

Operadores
    * ``catalog_anchor.load_report_viewer`` — lê ``CatalogAnchor_LastReport`` (gerado por
      *Validate Scene*) e preenche a lista ``WindowManager.catalog_anchor_issues`` mostrada no painel.
    * ``catalog_anchor.go_to_object`` — seleciona o objeto da issue, torna-o ativo e enquadra-o.
      Não altera geometria, modo nem valores: só a seleção e a câmera do viewport.

Funções puras (:func:`issues_from_report`, :func:`object_name_for_path`,
:func:`matches_severity`) não importam ``bpy`` e são testadas no host.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Any

import bpy

from ..i18n import tr

REPORT_TEXT_NAME = "CatalogAnchor_LastReport"
#: Filtro de severidade "todas" (padrão do painel).
SEVERITY_ALL = "ALL"
_SEVERITIES = frozenset({"error", "warning", "info"})


class ReportViewerError(ValueError):
    """Relatório ausente ou malformado; a mensagem diz como obter um válido."""


def issues_from_report(payload: Mapping[str, Any]) -> list[dict[str, str]]:
    """Issues de um relatório de validação, normalizadas em ``level``/``code``/``message``/``path``.

    Raises:
        ReportViewerError: ``issues`` ausente, não é lista ou contém itens sem ``code``.
    """
    issues = payload.get("issues")
    if not isinstance(issues, list):
        raise ReportViewerError("O relatório não tem a lista 'issues'; rode Validate Scene de novo.")
    result: list[dict[str, str]] = []
    for item in issues:
        if not isinstance(item, Mapping) or not item.get("code"):
            raise ReportViewerError("Issue sem código no relatório; rode Validate Scene de novo.")
        level = str(item.get("level", "info")).lower()
        result.append({
            "level": level if level in _SEVERITIES else "info",
            "code": str(item["code"]),
            "message": str(item.get("message", "")),
            "path": str(item.get("path", "") or ""),
        })
    return result


def object_name_for_path(path: str, object_names: Collection[str]) -> str:
    """Nome do objeto que uma issue aponta, ou ``""`` se o caminho não corresponde a um objeto.

    O caminho pode ser o próprio nome do objeto ou começar por ele (``Objeto/malha``).
    """
    if not path:
        return ""
    if path in object_names:
        return path
    head = path.split("/", 1)[0]
    return head if head in object_names else ""


def matches_severity(level: str, selected: str) -> bool:
    """``True`` se a severidade passa no filtro (``ALL`` passa tudo)."""
    return selected == SEVERITY_ALL or level == selected


def load_issues_from_text(text: str) -> list[dict[str, str]]:
    """JSON do Text Editor -> issues; erros viram :class:`ReportViewerError` acionável."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReportViewerError(f"Relatório ilegível (JSON inválido): {exc}.") from exc
    if not isinstance(payload, Mapping):
        raise ReportViewerError("O relatório deve ser um objeto JSON.")
    return issues_from_report(payload)


class CATALOG_OT_load_report_viewer(bpy.types.Operator):
    bl_idname = "catalog_anchor.load_report_viewer"
    bl_label = "Load Report"
    bl_description = "Carrega as issues da última validação na lista navegável"
    bl_options = {"REGISTER"}

    def execute(self, context):
        from ..ui.report_viewer import ensure_window_properties

        text = bpy.data.texts.get(REPORT_TEXT_NAME)
        if text is None:
            self.report({"WARNING"}, tr("Nenhum relatório de validação. Rode Validate Scene primeiro."))
            return {"CANCELLED"}
        try:
            issues = load_issues_from_text(text.as_string())
        except ReportViewerError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        ensure_window_properties()
        window_manager = context.window_manager
        items = window_manager.catalog_anchor_issues
        items.clear()
        object_names = set(bpy.data.objects.keys())
        for issue in issues:
            item = items.add()
            item.level = issue["level"]
            item.code = issue["code"]
            item.message = issue["message"]
            item.path = issue["path"]
            item.object_name = object_name_for_path(issue["path"], object_names)
        window_manager.catalog_anchor_issue_index = 0
        self.report({"INFO"}, tr("Issues carregadas: {count}.", count=len(issues)))
        return {"FINISHED"}


class CATALOG_OT_go_to_object(bpy.types.Operator):
    bl_idname = "catalog_anchor.go_to_object"
    bl_label = "Go to Object"
    bl_description = "Seleciona o objeto da issue, torna-o ativo e enquadra-o no viewport"
    bl_options = {"REGISTER"}

    name: bpy.props.StringProperty(name="Object", default="")  # type: ignore[valid-type]

    def execute(self, context):
        obj = bpy.data.objects.get(self.name)
        view_layer = context.view_layer
        if obj is None or view_layer.objects.get(self.name) is None:
            self.report({"ERROR"}, tr("Object not found: {name}", name=self.name))
            return {"CANCELLED"}
        if obj.hide_get(view_layer=view_layer):
            self.report({"WARNING"}, tr("Objeto oculto no View Layer: {name}", name=self.name))
            return {"CANCELLED"}
        for other in view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
        view_layer.objects.active = obj
        try:
            bpy.ops.view3d.view_selected()
        except (RuntimeError, TypeError):  # sem viewport 3D no contexto (ex.: execução em background)
            pass
        return {"FINISHED"}


__all__ = [
    "CATALOG_OT_go_to_object", "CATALOG_OT_load_report_viewer", "REPORT_TEXT_NAME", "ReportViewerError",
    "SEVERITY_ALL", "issues_from_report", "load_issues_from_text", "matches_severity", "object_name_for_path",
]
