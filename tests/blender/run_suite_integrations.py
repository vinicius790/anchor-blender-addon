"""Suíte de integrações com Blender real: Asset Browser (P6-2), assets importados (P6-5) e menu radial (P6-7).

Execute com::

    blender --background --factory-startup --python tests/blender/run_suite_integrations.py

Exercita de verdade, no Blender instalado: ``asset_mark`` e catálogos gravados em disco, miniaturas
(``asset_generate_preview``), biblioteca ``.blend`` gravada e lida de volta com ``bpy.data.libraries.load``,
validação de GLB/glTF/OBJ/USDC/USDZ exportados pelo próprio Blender (e de um glTF hostil), e registro do
menu pie com seu atalho (criação idempotente, remoção limpa).

Cada funcionalidade roda numa cena vazia nova. Imprime ``CATALOG_ANCHOR_BLENDER_INTEGRATIONS_OK`` e sai
com código 0 somente se todas passarem; qualquer falha lista o traceback e sai com código 1.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import json
import shutil
import tempfile
import traceback
from pathlib import Path

import bmesh
import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import catalog_anchor  # noqa: E402
from catalog_anchor.integrations import asset_browser as ab  # noqa: E402
from catalog_anchor.integrations import asset_browser_bpy as abb  # noqa: E402
from catalog_anchor.integrations import imported_assets as ia  # noqa: E402
from catalog_anchor.integrations import radial_menu as rm  # noqa: E402

TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ca_integrations_"))


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def fresh_scene():
    """Cena vazia com um cubo de 2 m criado a partir de malha (sem operadores de primitiva)."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new("CubeMesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2.0)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("Cube", mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj


def manifest(status="verified", meshes=None):
    return {
        "schema": "catalog_anchor.export_manifest/v3.1",
        "asset": {"name": "Cube Integration"},
        "export": {"status": status, "target": "web", "profile": "web_product", "format": "GLB"},
        "meshes": meshes if meshes is not None else [
            {"name": "Cube", "kind": "static_mesh", "asset_id": "a1"},
            {"name": "UCX_Cube", "kind": "collision_box", "asset_id": "a2"},
        ],
    }


def feature_asset_marks_and_catalog_file():
    obj = fresh_scene()
    library = TEMP_ROOT / "lib_marks"
    library.mkdir(parents=True, exist_ok=True)
    # Biblioteca com catálogo do usuário que não pode ser perdido.
    (library / ab.CATALOG_FILE_NAME).write_text(
        "VERSION 1\n\n11111111-2222-4333-8444-555555555555:Projeto/Props:Props\n", encoding="utf-8",
    )
    plan = ab.plan_asset_marks(manifest())
    check([m.object_name for m in plan.marks] == ["Cube"], f"plano inesperado: {plan.marks}")
    check([s.object_name for s in plan.skipped] == ["UCX_Cube"], "colisão deveria ficar de fora dos assets")
    result = abb.mark_assets(bpy, plan, library_dir=library, generate_previews=True)
    check(result.marked == ("Cube",), f"marcados: {result.marked}")
    check(result.previews.get("Cube") in {abb.PREVIEW_GENERATED, abb.PREVIEW_EMPTY}
          or str(result.previews.get("Cube", "")).startswith("error:"), f"prévia: {result.previews}")
    data = obj.asset_data
    check(data is not None, "objeto não foi marcado como asset")
    check(data.catalog_id == plan.marks[0].catalog_uuid, "catalog_id diferente do UUID planejado")
    check(data.description == "Cube Integration · web/web_product · GLB", f"descrição: {data.description!r}")
    check(sorted(t.name for t in data.tags) == ["kind:static_mesh", "profile:web_product", "target:web"], "tags incorretas")
    text = (library / ab.CATALOG_FILE_NAME).read_text(encoding="utf-8")
    entries = {entry.path: entry for entry in ab.parse_catalog_file(text)}
    check("Projeto/Props" in entries, "catálogo do usuário foi perdido na gravação")
    check("Catalog Anchor/web/web_product" in entries, "catálogo do perfil não foi gravado")
    check(entries["Catalog Anchor/web/web_product"].uuid == data.catalog_id, "UUID do arquivo diverge do asset")
    # Reexecução: sem tags duplicadas e sem catálogos duplicados.
    abb.mark_assets(bpy, plan, library_dir=library, generate_previews=False)
    check(len(obj.asset_data.tags) == 3, f"tags duplicadas após reexecução: {[t.name for t in obj.asset_data.tags]}")
    check(len(ab.parse_catalog_file((library / ab.CATALOG_FILE_NAME).read_text(encoding="utf-8"))) == 4,
          "catálogos duplicados após reexecução")
    # Conflito real: mesmo caminho com outro UUID não sobrescreve.
    (library / ab.CATALOG_FILE_NAME).write_text(
        "VERSION 1\n\n00000000-0000-4000-8000-000000000001:Catalog Anchor/web/web_product:web_product\n", encoding="utf-8",
    )
    try:
        abb.mark_assets(bpy, plan, library_dir=library, generate_previews=False)
    except ab.AssetBrowserError as exc:
        check(exc.code == "CATALOG_CONFLICT", f"código: {exc.code}")
    else:
        raise AssertionError("conflito de UUID de catálogo não foi detectado")


def feature_asset_library_blend_roundtrip():
    obj = fresh_scene()
    library = TEMP_ROOT / "lib_blend"
    library.mkdir(parents=True, exist_ok=True)
    plan = ab.plan_asset_marks(manifest(meshes=[{"name": "Cube", "kind": "static_mesh", "asset_id": "a1"}]))
    abb.mark_assets(bpy, plan, library_dir=None, generate_previews=False)
    check(obj.asset_data is not None, "marca não aplicada antes de gravar a biblioteca")
    target = abb.write_asset_library(bpy, ["Cube", "Inexistente"], library / "cube_lib.blend")
    check(target.is_file() and target.stat().st_size > 0, "biblioteca .blend não foi gravada")
    scene_objects = {o.name for o in bpy.data.objects}
    with bpy.data.libraries.load(str(target), link=False, assets_only=True) as (data_from, data_to):
        check("Cube" in data_from.objects, f"asset ausente na biblioteca: {list(data_from.objects)}")
        data_to.objects = ["Cube"]
    loaded = [o for o in data_to.objects if o is not None]
    check(len(loaded) == 1, "asset não foi carregado de volta")
    check(loaded[0].asset_data is not None and loaded[0].asset_data.catalog_id == plan.marks[0].catalog_uuid,
          "catalog_id não sobreviveu ao round-trip da biblioteca")
    check(loaded[0].use_fake_user, "asset gravado na biblioteca deveria ter fake user")
    check({o.name for o in bpy.data.objects} >= scene_objects, "cena aberta foi alterada pela gravação")


def feature_imported_assets_validate_blender_exports():
    obj = fresh_scene()
    folder = TEMP_ROOT / "imported"
    folder.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(filepath=str(folder / "cube.glb"), export_format="GLB", use_selection=True)
    bpy.ops.export_scene.gltf(filepath=str(folder / "cube_sep.gltf"), export_format="GLTF_SEPARATE", use_selection=True)
    bpy.ops.wm.obj_export(filepath=str(folder / "cube.obj"), export_selected_objects=True)
    bpy.ops.wm.usd_export(filepath=str(folder / "cube.usdc"), selected_objects_only=True)
    bpy.ops.wm.usd_export(filepath=str(folder / "cube.usdz"), selected_objects_only=True)
    (folder / "hostil.gltf").write_text(
        json.dumps({"asset": {"version": "2.0"}, "buffers": [{"uri": "https://example.invalid/x.bin", "byteLength": 4}]}),
        encoding="utf-8",
    )
    names = ["cube.glb", "cube_sep.gltf", "cube.obj", "cube.usdc", "cube.usdz", "hostil.gltf"]
    report = ia.validate_imported_assets(names, root=folder)
    verdict = {asset.path: asset.ok for asset in report.assets}
    for name in names[:-1]:
        check(verdict[name], f"export real do Blender reprovado: {name} -> {report.assets[names.index(name)].findings}")
    check(not verdict["hostil.gltf"], "glTF com URI remota foi aprovado")
    codes = [finding.code for finding in report.assets[-1].findings]
    check("REMOTE_URI" in codes, f"código de URI remota ausente: {codes}")
    check(report.to_dict()["privacy"]["network"] == "none", "política de privacidade ausente no relatório")


def feature_radial_menu_registration_roundtrip():
    catalog_anchor.register()
    try:
        rm.register()
        rm.register()  # idempotente
        check(hasattr(bpy.types, rm.PIE_MENU_ID), "menu pie não foi registrado")
        addon = bpy.context.window_manager.keyconfigs.addon
        check(addon is not None, "keyconfig de add-on indisponível")
        hotkeys = [
            (item.idname, item.type, item.shift, item.alt, item.properties.name)
            for km in addon.keymaps if km.name == rm.KEYMAP_NAME
            for item in km.keymap_items if item.idname == "wm.call_menu_pie"
        ]
        check(hotkeys.count(("wm.call_menu_pie", "C", True, True, rm.PIE_MENU_ID)) == 1,
              f"atalho duplicado ou ausente: {hotkeys}")
        icons = set(bpy.types.UILayout.bl_rna.functions["operator"].parameters["icon"].enum_items.keys())
        check(all(icon in icons for _, _, icon in rm.PIE_ACTIONS), "ícone de ação do pie inválido na versão do Blender")
        rm.unregister()
        check(not hasattr(bpy.types, rm.PIE_MENU_ID), "menu pie permaneceu após unregister()")
        remaining = [
            item.idname for km in addon.keymaps if km.name == rm.KEYMAP_NAME
            for item in km.keymap_items if item.idname == "wm.call_menu_pie" and item.properties.name == rm.PIE_MENU_ID
        ]
        check(not remaining, f"atalho permaneceu após unregister(): {remaining}")
        rm.unregister()  # idempotente
    finally:
        rm.unregister()
        catalog_anchor.unregister()


FEATURES = (
    feature_asset_marks_and_catalog_file,
    feature_asset_library_blend_roundtrip,
    feature_imported_assets_validate_blender_exports,
    feature_radial_menu_registration_roundtrip,
)


def run_feature(function):
    function()


def main():
    failures = []
    for function in FEATURES:
        try:
            run_feature(function)
        except Exception:  # noqa: BLE001 - toda falha deve ser listada com traceback
            failures.append(function.__name__)
            print(f"FAIL {function.__name__}\n{traceback.format_exc()}", flush=True)
        else:
            print(f"PASS {function.__name__}", flush=True)
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)
    if failures:
        print(f"CATALOG_ANCHOR_BLENDER_INTEGRATIONS_FAILED {len(failures)}/{len(FEATURES)}: {', '.join(failures)}", flush=True)
        sys.exit(1)
    print("CATALOG_ANCHOR_BLENDER_INTEGRATIONS_OK", flush=True)


main()
