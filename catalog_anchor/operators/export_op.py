"""Operadores Blender para exportação unitária e em lote com dependências."""

import bpy

from ..adapters.blender.scene_collector import collect_scene_facts
from ..adapters.blender.selection import (
    ModeSwitchError, SelectionError, ensure_dependencies_selectable, object_mode_guard, temporary_selection,
)
from ..application.integration import IntegrationError, resolve_output_directory, resolve_settings, run_export, ui_choices
from ..core.dependencies import resolve_export_scope
from ..core.models import ModelValidationError
from ..core.paths import unique_sanitized_basenames
from ..core.profiles import get_profile
from .batch_units import collection_objects, run_collection_units
from .export_settings import (
    batch_settings_from_operator, collect_options_for as _collect_options, draw_integration as _draw_integration,
    output_directory as _output_directory, remember_report as _remember_report, settings_for as _settings,
    write_text_block as _write_text_block,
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


_CHOICES = ui_choices()
_PRESET_ITEMS = (("NONE", "Default", "Sem preset de configuração"), *((name.upper(), name, name) for name in _CHOICES["presets"]))
_EXPORTER_ITEMS = (("AUTO", "Automatic", "Escolhe pelo formato"), *((name.upper(), name, name) for name in _CHOICES["exporters"]))
_SNAPSHOT_ITEMS = (
    ("NONE", "Off", "Não grava snapshot do .blend antes do export"),
    ("VERSION", "Version _vNNN", "Grava <nome>_vNNN.blend na pasta _snapshots (opt-in)"),
    ("TIMESTAMP", "Timestamp", "Grava <nome>_AAAAMMDD-HHMMSS.blend na pasta _snapshots (opt-in)"),
    ("STORE", "Deduplicated store", "Grava o conteúdo uma vez em _snapshots/store com índice de versões (opt-in)"),
)


class CATALOG_OT_export_selection(bpy.types.Operator):
    bl_idname = "catalog_anchor.export_selection"
    bl_label = "Export Selection"
    bl_description = "Exporta a seleção e inclui colisões, LODs e sockets relacionados reconhecidos"
    bl_options = {"REGISTER"}

    target: bpy.props.EnumProperty(name="Target", items=_TARGET_ITEMS, default="GODOT")  # type: ignore[valid-type]
    export_format: bpy.props.EnumProperty(name="Format", items=_FORMAT_ITEMS, default="AUTO")  # type: ignore[valid-type]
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
    report_pdf: bpy.props.BoolProperty(name="PDF BOM Report", description="Gera <base>.<alvo>.bom.pdf (sem dependências)", default=False)  # type: ignore[valid-type]
    pre_export_snapshot: bpy.props.EnumProperty(name="Pre-export Snapshot", items=_SNAPSHOT_ITEMS, default="NONE")  # type: ignore[valid-type]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=430)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "target")
        layout.prop(self, "export_format")
        layout.prop(self, "directory")
        layout.prop(self, "basename")
        layout.separator()
        layout.prop(self, "include_related")
        layout.prop(self, "export_animations")
        layout.prop(self, "require_valid")
        layout.prop(self, "pre_export_snapshot")
        layout.prop(self, "report_pdf")
        layout.prop(self, "overwrite")
        _draw_integration(layout, self)

    def execute(self, context):
        requested = tuple(context.selected_objects)
        if not requested:
            self.report({"ERROR"}, "Nenhum objeto selecionado.")
            return {"CANCELLED"}

        try:
            output_dir = _output_directory(self)
            # Modo Objeto garantido (dados de malha sincronizados) e restaurado ao final: o exportador
            # glTF oficial força o modo Objeto sem devolvê-lo ao usuário.
            with object_mode_guard(context):
                all_facts = collect_scene_facts(context)
                resolution = resolve_export_scope(
                    all_facts.objects,
                    (obj.name for obj in requested),
                    include_related=bool(self.include_related),
                )
                scene_objects = {obj.name: obj for obj in context.scene.objects}
                resolved_objects = tuple(scene_objects[name] for name in (fact.name for fact in resolution.objects) if name in scene_objects)
                with temporary_selection(context, resolved_objects, require_selectable=False) as unselectable:
                    skipped_hidden = ensure_dependencies_selectable(unselectable, resolution.auto_included_names)
                    facts = collect_scene_facts(context, objects=resolved_objects, options=_collect_options(self))
                    run = run_export(
                        facts,
                        _settings(self),
                        output_dir=output_dir,
                        basename=self.basename,
                        selected_only=True,
                        require_valid=self.require_valid,
                        overwrite=self.overwrite,
                        export_animations=bool(self.export_animations),
                        source_blend=bpy.data.filepath,
                    )
        except IntegrationError as exc:
            self.report({"ERROR"}, f"Configuração inválida: {exc}")
            return {"CANCELLED"}
        except (ModeSwitchError, SelectionError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, f"Não foi possível preparar o escopo da exportação: {exc}")
            return {"CANCELLED"}

        result = run.result
        _remember_report(run)
        result_data = run.to_dict()
        result_data["scope"] = {
            "requested_objects": list(resolution.requested_names),
            "auto_included_objects": list(resolution.auto_included_names),
            "include_related": bool(self.include_related),
            "unselectable_objects": list(skipped_hidden),
        }
        _write_text_block("CatalogAnchor_LastExport", result_data)
        if result.success:
            extra = f"; dependências incluídas: {len(resolution.auto_included_names)}" if resolution.auto_included_names else ""
            self.report({"INFO"}, f"{result.message} {result.status.value}: {len(result.output_files)} arquivo(s){extra}.")
            return {"FINISHED"}
        self.report({"ERROR"}, result.message)
        return {"CANCELLED"}


class CATALOG_OT_export_collections(bpy.types.Operator):
    bl_idname = "catalog_anchor.export_collections"
    bl_label = "Batch Export Collections"
    bl_description = "Exporta Collections de primeiro nível como unidades independentes"
    bl_options = {"REGISTER"}

    target: bpy.props.EnumProperty(name="Target", items=_TARGET_ITEMS, default="GODOT")  # type: ignore[valid-type]
    export_format: bpy.props.EnumProperty(name="Format", items=_FORMAT_ITEMS, default="AUTO")  # type: ignore[valid-type]
    directory: bpy.props.StringProperty(name="Output Directory", subtype="DIR_PATH", default="//catalog_anchor_exports/")  # type: ignore[valid-type]
    include_related: bpy.props.BoolProperty(name="Include Related Helpers", default=True)  # type: ignore[valid-type]
    export_animations: bpy.props.BoolProperty(name="Export Animations", default=False)  # type: ignore[valid-type]
    require_valid: bpy.props.BoolProperty(name="Block invalid Collections", default=True)  # type: ignore[valid-type]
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
    report_pdf: bpy.props.BoolProperty(name="PDF BOM Report", description="Gera <base>.<alvo>.bom.pdf (sem dependências)", default=False)  # type: ignore[valid-type]
    pre_export_snapshot: bpy.props.EnumProperty(name="Pre-export Snapshot", items=_SNAPSHOT_ITEMS, default="NONE")  # type: ignore[valid-type]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=430)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "target")
        layout.prop(self, "export_format")
        layout.prop(self, "directory")
        layout.separator()
        layout.prop(self, "include_related")
        layout.prop(self, "export_animations")
        layout.prop(self, "require_valid")
        layout.prop(self, "pre_export_snapshot")
        layout.prop(self, "report_pdf")
        layout.prop(self, "overwrite")
        _draw_integration(layout, self)

    # Mantido como atributo da classe para compatibilidade com chamadores existentes.
    _collection_objects = staticmethod(collection_objects)

    def _export_all(self, context, root_collections, output_dir, results, skipped) -> None:
        """Exporta cada Collection de primeiro nível (caminho compartilhado com o lote com progresso)."""
        outcome = run_collection_units(
            context,
            root_collections,
            settings=batch_settings_from_operator(self),
            output_dir=output_dir,
            basenames=unique_sanitized_basenames([collection.name for collection in root_collections]),
            source_blend=bpy.data.filepath,
        )
        results.extend(outcome.results)
        skipped.extend(outcome.skipped)

    def execute(self, context):
        root_collections = tuple(context.scene.collection.children)
        if not root_collections:
            self.report({"ERROR"}, "A cena não possui Collections de primeiro nível para exportar.")
            return {"CANCELLED"}

        try:
            output_dir = _output_directory(self)
        except IntegrationError as exc:
            self.report({"ERROR"}, f"Configuração inválida: {exc}")
            return {"CANCELLED"}
        results = []
        skipped = []
        try:
            # Um único ciclo de modo para o lote inteiro; o modo anterior é restaurado ao final.
            with object_mode_guard(context):
                self._export_all(context, root_collections, output_dir, results, skipped)
        except IntegrationError as exc:
            self.report({"ERROR"}, f"Configuração inválida: {exc}")
            return {"CANCELLED"}
        except ModeSwitchError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        succeeded = sum(bool(result["success"]) for result in results)
        failed = sum(not bool(result["success"]) for result in results)
        payload = {
            "target": self.target.lower(),
            "collections_total": len(results),
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
            "results": results,
        }
        _write_text_block("CatalogAnchor_LastBatchExport", payload)
        if succeeded == len(results) and results:
            self.report({"INFO"}, f"Batch concluído: {succeeded}/{len(results)} Collections exportadas; {len(skipped)} ignorada(s).")
            return {"FINISHED"}
        if succeeded:
            self.report({"WARNING"}, f"Batch parcial: {succeeded}/{len(results)} Collections exportadas. Consulte CatalogAnchor_LastBatchExport.")
            return {"FINISHED"}
        self.report({"ERROR"}, "Nenhuma Collection foi exportada. Consulte CatalogAnchor_LastBatchExport.")
        return {"CANCELLED"}


class CATALOG_OT_open_report(bpy.types.Operator):
    bl_idname = "catalog_anchor.open_report"
    bl_label = "Open HTML Report"
    bl_description = "Abre no navegador o último relatório HTML navegável gerado pela exportação"
    bl_options = {"INTERNAL"}

    path: bpy.props.StringProperty(name="Report Path", subtype="FILE_PATH", default="")  # type: ignore[valid-type]

    def execute(self, context):
        import pathlib

        target = pathlib.Path(self.path or context.window_manager.catalog_anchor_last_report_html)
        # Só relatórios HTML: ``url_open`` entregaria qualquer outro arquivo (ex.: .exe, .bat) ao programa
        # associado do sistema, e ``path`` pode vir de um .blend de terceiros.
        if target.suffix.lower() not in (".html", ".htm") or not target.is_file():
            self.report({"ERROR"}, "Nenhum relatório HTML encontrado. Exporte com a opção HTML Report ativa.")
            return {"CANCELLED"}
        return bpy.ops.wm.url_open(url=target.resolve().as_uri())
