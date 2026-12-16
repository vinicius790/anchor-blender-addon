"""Operador Blender para validação rápida ou profunda e relatório JSON."""

import json

import bpy

from ..adapters.blender.scene_collector import collect_options_for_rules, collect_scene_facts
from ..adapters.blender.selection import ModeSwitchError, SelectionError, object_mode_guard, temporary_selection
from ..application.integration import ExportSettings, IntegrationError, budget_overrides, resolve_settings, ui_choices
from ..application.validation_service import validate
from ..core.dependencies import resolve_export_scope
from ..core.profiles import get_profile


_PRESET_ITEMS = (("NONE", "Default", "Sem preset de configuração"), *((name.upper(), name, name) for name in ui_choices()["presets"]))


class CATALOG_OT_validate_scene(bpy.types.Operator):
    bl_idname = "catalog_anchor.validate_scene"
    bl_label = "Validate Scene"
    bl_description = "Valida nomenclatura, transforms, geometria, UVs, materiais e dependências"
    bl_options = {"REGISTER"}

    # Escolhas de cada botão do painel: o Blender reaproveita o último valor das propriedades que o botão não
    # define, então sem SKIP_SAVE um clique em "Deep Topology Scan" tornaria profundo todo "Validate Scene" seguinte.
    selection_only: bpy.props.BoolProperty(name="Selection Only", default=False, options={"SKIP_SAVE"})  # type: ignore[valid-type]
    include_related: bpy.props.BoolProperty(name="Include Related Helpers", default=True, options={"SKIP_SAVE"})  # type: ignore[valid-type]
    deep_topology: bpy.props.BoolProperty(name="Deep Topology Scan", default=False, description="Verifica arestas non-manifold e faces degeneradas; pode ser lento", options={"SKIP_SAVE"})  # type: ignore[valid-type]
    target: bpy.props.EnumProperty(  # type: ignore[valid-type]
        name="Target Profile",
        items=(("GODOT", "Godot", ""), ("UNITY", "Unity", ""), ("UNREAL", "Unreal", ""), ("WEB", "Web", "")),
        default="GODOT",
    )
    preset: bpy.props.EnumProperty(name="Config Preset", items=_PRESET_ITEMS, default="NONE")  # type: ignore[valid-type]
    budget_max_triangles: bpy.props.IntProperty(name="Max Triangles", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_materials: bpy.props.IntProperty(name="Max Materials", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_texture_px: bpy.props.IntProperty(name="Max Texture Size", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]

    def execute(self, context):
        budget = budget_overrides(
            max_triangles=self.budget_max_triangles, max_materials=self.budget_max_materials, max_texture_size_px=self.budget_max_texture_px,
        )
        try:
            config = resolve_settings(ExportSettings(
                target=self.target.lower(),
                preset=None if self.preset == "NONE" else self.preset.lower(),
                project_dir=str(bpy.path.abspath("//")) if bpy.data.filepath else None,
                overrides={"budget": budget} if budget else {},
            ))
        except IntegrationError as exc:
            self.report({"ERROR"}, f"Configuração inválida: {exc}")
            return {"CANCELLED"}
        requested = tuple(context.selected_objects) if self.selection_only else ()
        if self.selection_only and not requested:
            self.report({"ERROR"}, "Nenhum objeto selecionado.")
            return {"CANCELLED"}
        profile = config.profile or get_profile(self.target.lower())
        # Análises caras (UV, convexidade) só ligam quando alguma regra ativa as consome.
        collect_options = collect_options_for_rules(config.options, profile, deep_topology=bool(self.deep_topology))
        resolution = None
        unselectable: tuple[str, ...] = ()
        try:
            # Os dados de malha só refletem o que o usuário vê fora dos modos de edição/escultura;
            # o modo (e a seleção) são restaurados ao final, então a validação não deixa rastros.
            with object_mode_guard(context):
                if self.selection_only:
                    all_facts = collect_scene_facts(context)
                    resolution = resolve_export_scope(all_facts.objects, (obj.name for obj in requested), include_related=bool(self.include_related))
                    by_name = {obj.name: obj for obj in context.scene.objects}
                    objects = tuple(by_name[item.name] for item in resolution.objects if item.name in by_name)
                    with temporary_selection(context, objects, require_selectable=False) as unselectable:
                        facts = collect_scene_facts(context, objects=objects, options=collect_options)
                else:
                    facts = collect_scene_facts(context, options=collect_options)
        except (ModeSwitchError, SelectionError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        report = validate(facts, selection_only=self.selection_only, profile=profile, options=config.options)
        payload = report.to_dict()
        payload["target"] = self.target.lower()
        payload["preset"] = config.preset
        payload["deep_topology"] = bool(self.deep_topology)
        if resolution is not None:
            payload["scope"] = {
                "requested_objects": list(resolution.requested_names),
                "auto_included_objects": list(resolution.auto_included_names),
                "unselectable_objects": list(unselectable),
            }
        text_name = "CatalogAnchor_LastReport"
        txt = bpy.data.texts.get(text_name) or bpy.data.texts.new(text_name)
        txt.clear()
        txt.write(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
        if unselectable:
            self.report({"WARNING"}, f"Objetos ocultos ou bloqueados ficaram fora da validação da seleção: {', '.join(unselectable)}")
        if report.ok:
            self.report({"INFO"}, f"Catalog Anchor OK — {report.summary()} (perfil {self.target})")
        else:
            self.report({"WARNING"}, f"Catalog Anchor encontrou erros — {report.summary()} (ver Text Editor)")
        return {"FINISHED"}
