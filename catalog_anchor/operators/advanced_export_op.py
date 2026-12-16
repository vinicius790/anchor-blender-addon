"""Exportação avançada: a partir de cópias temporárias (P2-14) e por escopo (P3-8).

* ``catalog_anchor.export_temp_copy`` — exporta a seleção (com dependências) a partir de cópias numa
  coleção temporária: pivôs e nomes só valem para as cópias; a cena original fica intacta.
* ``catalog_anchor.export_scope`` — exporta os objetos que casam com um escopo (tags, collections,
  propriedade customizada, seleção), resolvido por :func:`catalog_anchor.core.scope.resolve_scope`.
* ``catalog_anchor.preview_scope`` — mostra quantos objetos o escopo pega, sem exportar, e grava a
  explicação (por que cada objeto entrou) em ``CatalogAnchor_LastScope``.
"""

from __future__ import annotations

import bpy

from ..adapters.blender.scene_collector import collect_scene_facts
from ..adapters.blender.selection import (
    ModeSwitchError, SelectionError, ensure_dependencies_selectable, object_mode_guard, temporary_selection,
)
from ..application.integration import IntegrationError, run_export
from ..application.temp_copy_export import PIVOT_KEEP, TempCopyExportError, export_from_temporary_copies
from ..core.dependencies import resolve_export_scope
from ..core.models import ModelValidationError
from ..core.scope import resolve_scope
from ..i18n import tr
from .export_settings import (
    collect_options_for, draw_integration, output_directory, remember_report, settings_for, write_text_block,
)

_PIVOT_ITEMS = (
    ("KEEP", "Keep Pivot", "Mantém o pivô original"),
    ("BOUNDING_BOX_CENTER", "Bounding Box Center", "Pivô no centro da caixa delimitadora"),
    ("BOTTOM_CENTER", "Bottom Center", "Pivô no centro da base"),
    ("WORLD_ORIGIN", "World Origin", "Pivô na origem do mundo"),
)
_TARGET_ITEMS = (
    ("GODOT", "Godot", "GLB + manifesto; GLTF separado opcional"),
    ("UNITY", "Unity", "FBX padrão; GLB/GLTF quando houver importador no Unity"),
    ("UNREAL", "Unreal Engine", "FBX"),
    ("WEB", "Web", "GLB + manifesto; GLTF separado opcional"),
)
_FORMAT_ITEMS = (
    ("AUTO", "Automatic", "Formato padrão do perfil"),
    ("FBX", "FBX", "Formato FBX"),
    ("GLB", "GLB", "glTF binário autocontido"),
    ("GLTF", "glTF Separate", "glTF JSON com recursos externos"),
)
_MATCH_ITEMS = (("ANY", "Any Tag", "Qualquer uma das tags"), ("ALL", "All Tags", "Todas as tags"))
_COMBINE_ITEMS = (("ALL", "All Selectors", "Interseção dos seletores"), ("ANY", "Any Selector", "União dos seletores"))
_PRESET_ITEMS = (("NONE", "Default", "Sem preset de configuração"),)
_EXPORTER_ITEMS = (("AUTO", "Automatic", "Escolhe pelo formato"),)


def _split(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


def _report_result(operator, run, message_scope: str) -> set[str]:
    result = run.result
    if result.success:
        operator.report({"INFO"}, f"{result.message} {result.status.value}: {len(result.output_files)} arquivo(s){message_scope}.")
        return {"FINISHED"}
    operator.report({"ERROR"}, result.message)
    return {"CANCELLED"}


class CATALOG_OT_export_temp_copy(bpy.types.Operator):
    bl_idname = "catalog_anchor.export_temp_copy"
    bl_label = "Export From Temporary Copy"
    bl_description = "Exporta a seleção a partir de cópias temporárias: a cena original não muda e os pivôs valem só para as cópias"
    bl_options = {"REGISTER"}

    target: bpy.props.EnumProperty(name="Target", items=_TARGET_ITEMS, default="GODOT")  # type: ignore[valid-type]
    export_format: bpy.props.EnumProperty(name="Format", items=_FORMAT_ITEMS, default="AUTO")  # type: ignore[valid-type]
    pivot_mode: bpy.props.EnumProperty(name="Pivot", items=_PIVOT_ITEMS, default=PIVOT_KEEP)  # type: ignore[valid-type]
    keep_names: bpy.props.BoolProperty(name="Keep Original Names", description="As cópias assumem os nomes dos originais durante a exportação", default=True)  # type: ignore[valid-type]
    directory: bpy.props.StringProperty(name="Output Directory", subtype="DIR_PATH", default="//catalog_anchor_exports/")  # type: ignore[valid-type]
    basename: bpy.props.StringProperty(name="Basename", default="selection")  # type: ignore[valid-type]
    include_related: bpy.props.BoolProperty(name="Include Related Helpers", default=True)  # type: ignore[valid-type]
    export_animations: bpy.props.BoolProperty(name="Export Animations", default=False)  # type: ignore[valid-type]
    require_valid: bpy.props.BoolProperty(name="Block if validation fails", default=True)  # type: ignore[valid-type]
    overwrite: bpy.props.BoolProperty(name="Overwrite Existing Files", default=False)  # type: ignore[valid-type]
    preset: bpy.props.EnumProperty(name="Config Preset", items=_PRESET_ITEMS, default="NONE")  # type: ignore[valid-type]
    exporter: bpy.props.EnumProperty(name="Exporter", items=_EXPORTER_ITEMS, default="AUTO")  # type: ignore[valid-type]
    budget_max_triangles: bpy.props.IntProperty(name="Max Triangles", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_materials: bpy.props.IntProperty(name="Max Materials", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_texture_px: bpy.props.IntProperty(name="Max Texture Size", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    material_sidecar: bpy.props.BoolProperty(name="Material Sidecar JSON", default=False)  # type: ignore[valid-type]
    verify_gltf: bpy.props.BoolProperty(name="Verify glTF", default=True)  # type: ignore[valid-type]
    khronos: bpy.props.BoolProperty(name="Khronos Validator", description="Usa o gltf_validator se instalado", default=False)  # type: ignore[valid-type]
    report_html: bpy.props.BoolProperty(name="HTML Report", default=True)  # type: ignore[valid-type]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "target")
        layout.prop(self, "export_format")
        layout.prop(self, "pivot_mode")
        layout.prop(self, "keep_names")
        layout.prop(self, "directory")
        layout.prop(self, "basename")
        layout.separator()
        layout.prop(self, "include_related")
        layout.prop(self, "export_animations")
        layout.prop(self, "require_valid")
        layout.prop(self, "overwrite")
        draw_integration(layout, self)

    def execute(self, context):
        requested = tuple(context.selected_objects)
        if not requested:
            self.report({"ERROR"}, tr("Nenhum objeto selecionado."))
            return {"CANCELLED"}
        try:
            output_dir = output_directory(self)
            with object_mode_guard(context):
                all_facts = collect_scene_facts(context)
                resolution = resolve_export_scope(all_facts.objects, (obj.name for obj in requested), include_related=bool(self.include_related))
                names = tuple(fact.name for fact in resolution.objects if context.scene.objects.get(fact.name) is not None)
                run = export_from_temporary_copies(
                    names,
                    lambda copies: _export_copies(context, copies, self, output_dir),
                    pivot_mode=self.pivot_mode,
                    keep_names=bool(self.keep_names),
                ).value
        except IntegrationError as exc:
            self.report({"ERROR"}, tr("Configuração inválida: {exc}", exc=str(exc)))
            return {"CANCELLED"}
        except TempCopyExportError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except (ModeSwitchError, SelectionError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, tr("Não foi possível exportar a partir de cópias temporárias: {exc}", exc=str(exc)))
            return {"CANCELLED"}

        remember_report(run)
        data = run.to_dict()
        data["scope"] = {
            "temporary_copies": True,
            "pivot_mode": self.pivot_mode,
            "keep_names": bool(self.keep_names),
            "requested_objects": list(resolution.requested_names),
            "auto_included_objects": list(resolution.auto_included_names),
        }
        write_text_block("CatalogAnchor_LastExport", data)
        extra = tr("; dependências incluídas: {count}", count=len(resolution.auto_included_names)) if resolution.auto_included_names else ""
        return _report_result(self, run, extra)


def _export_copies(context, copies, op, output_dir):
    """Exporta as cópias já selecionadas pelo ``temporary_copies``; devolve o ``ExportRun``."""
    facts = collect_scene_facts(context, objects=tuple(copies), options=collect_options_for(op))
    return run_export(
        facts,
        settings_for(op),
        output_dir=output_dir,
        basename=op.basename,
        selected_only=True,
        require_valid=bool(op.require_valid),
        overwrite=bool(op.overwrite),
        export_animations=bool(op.export_animations),
        source_blend=bpy.data.filepath,
    )


class CATALOG_OT_preview_scope(bpy.types.Operator):
    bl_idname = "catalog_anchor.preview_scope"
    bl_label = "Preview Scope"
    bl_description = "Mostra quais objetos o escopo avançado pega, sem exportar, e por quê"
    bl_options = {"REGISTER"}

    scope_tags: bpy.props.StringProperty(name="Tags", description="Separadas por vírgula; aceita * e ?", default="")  # type: ignore[valid-type]
    scope_collections: bpy.props.StringProperty(name="Collections", description="Separadas por vírgula; inclui subcollections", default="")  # type: ignore[valid-type]
    scope_property: bpy.props.StringProperty(name="Custom Property", description="chave, chave=valor ou chave!=valor", default="")  # type: ignore[valid-type]
    scope_selected_only: bpy.props.BoolProperty(name="Selection Only", default=False)  # type: ignore[valid-type]
    tags_match: bpy.props.EnumProperty(name="Tag Match", items=_MATCH_ITEMS, default="ANY")  # type: ignore[valid-type]
    combine: bpy.props.EnumProperty(name="Combine", items=_COMBINE_ITEMS, default="ALL")  # type: ignore[valid-type]
    include_children: bpy.props.BoolProperty(name="Include Children", default=False)  # type: ignore[valid-type]
    include_related: bpy.props.BoolProperty(name="Include Related Helpers", default=False)  # type: ignore[valid-type]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context):
        draw_scope_fields(self.layout, self)

    def execute(self, context):
        try:
            selection = resolve_scope_for(context, self)
        except ModelValidationError as exc:
            self.report({"ERROR"}, tr("Escopo inválido: {reason}", reason=str(exc)))
            return {"CANCELLED"}
        write_text_block("CatalogAnchor_LastScope", selection.to_dict())
        if not selection.names:
            self.report({"WARNING"}, tr("Nenhum objeto corresponde ao escopo."))
            return {"FINISHED"}
        self.report({"INFO"}, tr("Escopo: {count} objeto(s) selecionado(s).", count=len(selection.names)))
        return {"FINISHED"}


class CATALOG_OT_export_scope(bpy.types.Operator):
    bl_idname = "catalog_anchor.export_scope"
    bl_label = "Export Scope"
    bl_description = "Exporta os objetos que casam com o escopo avançado (tags, collections, propriedade, seleção)"
    bl_options = {"REGISTER"}

    scope_tags: bpy.props.StringProperty(name="Tags", description="Separadas por vírgula; aceita * e ?", default="")  # type: ignore[valid-type]
    scope_collections: bpy.props.StringProperty(name="Collections", description="Separadas por vírgula; inclui subcollections", default="")  # type: ignore[valid-type]
    scope_property: bpy.props.StringProperty(name="Custom Property", description="chave, chave=valor ou chave!=valor", default="")  # type: ignore[valid-type]
    scope_selected_only: bpy.props.BoolProperty(name="Selection Only", default=False)  # type: ignore[valid-type]
    tags_match: bpy.props.EnumProperty(name="Tag Match", items=_MATCH_ITEMS, default="ANY")  # type: ignore[valid-type]
    combine: bpy.props.EnumProperty(name="Combine", items=_COMBINE_ITEMS, default="ALL")  # type: ignore[valid-type]
    include_children: bpy.props.BoolProperty(name="Include Children", default=False)  # type: ignore[valid-type]
    include_related: bpy.props.BoolProperty(name="Include Related Helpers", default=False)  # type: ignore[valid-type]
    target: bpy.props.EnumProperty(name="Target", items=_TARGET_ITEMS, default="GODOT")  # type: ignore[valid-type]
    export_format: bpy.props.EnumProperty(name="Format", items=_FORMAT_ITEMS, default="AUTO")  # type: ignore[valid-type]
    directory: bpy.props.StringProperty(name="Output Directory", subtype="DIR_PATH", default="//catalog_anchor_exports/")  # type: ignore[valid-type]
    basename: bpy.props.StringProperty(name="Basename", default="scope")  # type: ignore[valid-type]
    export_animations: bpy.props.BoolProperty(name="Export Animations", default=False)  # type: ignore[valid-type]
    require_valid: bpy.props.BoolProperty(name="Block if validation fails", default=True)  # type: ignore[valid-type]
    overwrite: bpy.props.BoolProperty(name="Overwrite Existing Files", default=False)  # type: ignore[valid-type]
    preset: bpy.props.EnumProperty(name="Config Preset", items=_PRESET_ITEMS, default="NONE")  # type: ignore[valid-type]
    exporter: bpy.props.EnumProperty(name="Exporter", items=_EXPORTER_ITEMS, default="AUTO")  # type: ignore[valid-type]
    budget_max_triangles: bpy.props.IntProperty(name="Max Triangles", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_materials: bpy.props.IntProperty(name="Max Materials", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_texture_px: bpy.props.IntProperty(name="Max Texture Size", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    material_sidecar: bpy.props.BoolProperty(name="Material Sidecar JSON", default=False)  # type: ignore[valid-type]
    verify_gltf: bpy.props.BoolProperty(name="Verify glTF", default=True)  # type: ignore[valid-type]
    khronos: bpy.props.BoolProperty(name="Khronos Validator", description="Usa o gltf_validator se instalado", default=False)  # type: ignore[valid-type]
    report_html: bpy.props.BoolProperty(name="HTML Report", default=True)  # type: ignore[valid-type]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context):
        layout = self.layout
        draw_scope_fields(layout, self)
        layout.separator()
        layout.prop(self, "target")
        layout.prop(self, "export_format")
        layout.prop(self, "directory")
        layout.prop(self, "basename")
        layout.prop(self, "require_valid")
        layout.prop(self, "overwrite")
        draw_integration(layout, self)

    def execute(self, context):
        try:
            output_dir = output_directory(self)
            with object_mode_guard(context):
                selection = resolve_scope_for(context, self)
                if not selection.names:
                    self.report({"WARNING"}, tr("Nenhum objeto corresponde ao escopo."))
                    return {"CANCELLED"}
                objects = tuple(obj for obj in (context.scene.objects.get(name) for name in selection.names) if obj is not None)
                with temporary_selection(context, objects, require_selectable=False) as unselectable:
                    skipped_hidden = ensure_dependencies_selectable(unselectable, selection.auto_included_names)
                    facts = collect_scene_facts(context, objects=objects, options=collect_options_for(self))
                    run = run_export(
                        facts,
                        settings_for(self),
                        output_dir=output_dir,
                        basename=self.basename,
                        selected_only=True,
                        require_valid=bool(self.require_valid),
                        overwrite=bool(self.overwrite),
                        export_animations=bool(self.export_animations),
                        source_blend=bpy.data.filepath,
                    )
        except IntegrationError as exc:
            self.report({"ERROR"}, tr("Configuração inválida: {exc}", exc=str(exc)))
            return {"CANCELLED"}
        except ModelValidationError as exc:
            self.report({"ERROR"}, tr("Escopo inválido: {reason}", reason=str(exc)))
            return {"CANCELLED"}
        except (ModeSwitchError, SelectionError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        remember_report(run)
        data = run.to_dict()
        data["scope"] = {**selection.to_dict(), "unselectable_objects": list(skipped_hidden)}
        write_text_block("CatalogAnchor_LastExport", data)
        return _report_result(self, run, "")


def draw_scope_fields(layout, op) -> None:
    """Campos do escopo avançado (mesmos nomes nos dois operadores)."""
    box = layout.box()
    box.prop(op, "scope_tags")
    box.prop(op, "tags_match")
    box.prop(op, "scope_collections")
    box.prop(op, "scope_property")
    box.prop(op, "scope_selected_only")
    box.prop(op, "combine")
    row = box.row(align=True)
    row.prop(op, "include_children")
    row.prop(op, "include_related")


def resolve_scope_for(context, op):
    """Resolve o escopo dos campos do operador sobre os fatos da cena (não altera a cena)."""
    facts = collect_scene_facts(context)
    return resolve_scope(
        facts,
        tags=_split(op.scope_tags),
        collections=_split(op.scope_collections),
        custom_property=op.scope_property or None,
        selected_only=bool(op.scope_selected_only),
        tags_match=op.tags_match.lower(),
        combine=op.combine.lower(),
        include_children=bool(op.include_children),
        include_related=bool(op.include_related),
    )


__all__ = [
    "CATALOG_OT_export_scope", "CATALOG_OT_export_temp_copy", "CATALOG_OT_preview_scope", "draw_scope_fields",
    "resolve_scope_for",
]
