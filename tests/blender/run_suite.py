"""Suíte de integração real. Execute com: blender --background --factory-startup --python tests/blender/run_suite.py"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import catalog_anchor
from catalog_anchor.adapters.blender.scene_collector import collect_scene_facts
from catalog_anchor.application.export_service import execute_export
from catalog_anchor.core.profiles import get_profile
from catalog_anchor.core.rules import validate_scene_facts


def assert_true(condition, message):
    if not condition:
        raise AssertionError(message)


def create_fixture():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    mesh = bpy.context.object
    mesh.name = "SM_CatalogAnchorFixture"
    if not mesh.data.uv_layers:
        mesh.data.uv_layers.new(name="UVMap")
    material = bpy.data.materials.new("M_CatalogAnchorFixture")
    mesh.data.materials.append(material)
    socket = bpy.data.objects.new("SOCKET_Grip", None)
    bpy.context.scene.collection.objects.link(socket)
    socket.parent = mesh
    socket.location = (0.25, 0.0, 0.25)
    bpy.ops.object.select_all(action="DESELECT")
    mesh.select_set(True)
    socket.select_set(True)
    bpy.context.view_layer.objects.active = mesh
    return mesh, socket


def _glb_document(path: Path):
    import struct
    import json as json_module

    with path.open("rb") as stream:
        header = stream.read(12)
        assert_true(header[:4] == b"glTF", f"GLB inválido: {path}")
        chunk_header = stream.read(8)
        chunk_length, chunk_type = struct.unpack("<I4s", chunk_header)
        assert_true(chunk_type == b"JSON", "GLB sem chunk JSON inicial")
        return json_module.loads(stream.read(chunk_length).decode("utf-8").rstrip("\x00 \t\r\n"))


def _create_collection_mesh(name: str, collection):
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    obj = bpy.context.object
    obj.name = name
    if not obj.data.uv_layers:
        obj.data.uv_layers.new(name="UVMap")
    for linked in tuple(obj.users_collection):
        linked.objects.unlink(obj)
    collection.objects.link(obj)
    obj.select_set(False)
    return obj


def _verify_batch_collection_scope(output_dir: Path):
    scene = bpy.context.scene
    # Retira os objetos da fixture unitária das Collections de usuário para que
    # somente os dois grupos de batch abaixo sejam unidades exportáveis.
    for obj in tuple(scene.objects):
        for linked in tuple(obj.users_collection):
            if linked != scene.collection:
                linked.objects.unlink(obj)
                scene.collection.objects.link(obj)
    # Nomes que colidem após sanitização devem gerar basenames distintos.
    collection_a = bpy.data.collections.new("Batch A")
    collection_b = bpy.data.collections.new("Batch_A")
    scene.collection.children.link(collection_a)
    scene.collection.children.link(collection_b)
    _create_collection_mesh("SM_Batch_A", collection_a)
    _create_collection_mesh("SM_Batch_B", collection_b)
    bpy.ops.object.select_all(action="DESELECT")

    status = bpy.ops.catalog_anchor.export_collections(
        "EXEC_DEFAULT",
        target="GODOT",
        directory=str(output_dir),
        require_valid=True,
        overwrite=False,
    )
    assert_true("FINISHED" in status, f"Operador batch falhou: {status}")
    payload = json.loads(bpy.data.texts["CatalogAnchor_LastBatchExport"].as_string())
    assert_true(payload["succeeded"] == 2 and payload["failed"] == 0, f"Batch inválido: {payload}")
    output_names = {Path(entry["output_files"][0]).name for entry in payload["results"]}
    assert_true(len(output_names) == 2, f"Basenames de Collections colidiram: {output_names}")
    for entry in payload["results"]:
        manifest = json.loads(Path(entry["manifest_path"]).read_text(encoding="utf-8"))
        mesh_names = {mesh["name"] for mesh in manifest["meshes"]}
        assert_true(len(mesh_names) == 1, f"Manifesto do batch contém escopo inesperado: {mesh_names}")
        artifact_path = Path(entry["output_files"][0])
        nodes = {item.get("name") for item in _glb_document(artifact_path).get("nodes", [])}
        assert_true(mesh_names.issubset(nodes), f"Nós exportados não correspondem ao manifesto: {mesh_names} != {nodes}")
        assert_true(nodes.isdisjoint({"SM_Batch_A", "SM_Batch_B"} - mesh_names), f"Arquivo de Collection contém objeto de outra Collection: {nodes}")


EXPECTED_OPERATORS = (
    "validate_scene", "export_selection", "export_collections", "open_report", "prepare_assets", "undo_preparation",
)


def _select_only(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _verify_registered_surface(i18n):
    """Todas as classes registradas, painel presente e registro idempotente."""
    for name in EXPECTED_OPERATORS:
        assert_true(hasattr(bpy.ops.catalog_anchor, name), f"Operador catalog_anchor.{name} não registrado.")
    assert_true(hasattr(bpy.types, "CATALOG_PT_main_panel"), "Painel CATALOG_PT_main_panel não registrado.")
    assert_true(hasattr(bpy.types.WindowManager, "catalog_anchor_last_report_html"), "Propriedade do último relatório HTML ausente.")
    # register() engole falhas de tradução (são opcionais); aqui o registro real no Blender é exigido.
    assert_true("catalog_anchor" in i18n._REGISTERED, "Traduções pt_BR/en_US não foram registradas no Blender.")
    catalog_anchor.register()  # um segundo register() não pode falhar nem duplicar classes
    assert_true("catalog_anchor" in i18n._REGISTERED, "Traduções perdidas após um segundo register().")


def _call_operator(call, **kwargs):
    """Chama um operador devolvendo ``(status, mensagem de erro)``; relatórios ERROR viram RuntimeError no Blender."""
    try:
        return set(call("EXEC_DEFAULT", **kwargs)), ""
    except RuntimeError as exc:
        return {"CANCELLED"}, str(exc)


def _verify_assisted_preparation():
    """Dry-run não altera a cena; execução exige confirmação; undo restaura transformações."""
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 3.0))
    obj = bpy.context.object
    obj.name = "SM_PrepFixture"
    obj.scale = (2.0, 2.0, 2.0)
    _select_only(obj)
    steps = {"apply_transforms", "ground_z0"}

    status, error = _call_operator(bpy.ops.catalog_anchor.prepare_assets, steps=steps, dry_run=True)
    assert_true("FINISHED" in status, f"Dry-run da preparação falhou: {error}")
    assert_true(tuple(obj.scale) == (2.0, 2.0, 2.0) and obj.location.z == 3.0, "Dry-run alterou a cena.")
    preview = json.loads(bpy.data.texts["CatalogAnchor_LastPrep"].as_string())
    assert_true(preview["dry_run"] is True and preview["applied"] == 0 and len(preview["actions"]) == 2, f"Preview inesperado: {preview}")

    status, _ = _call_operator(bpy.ops.catalog_anchor.prepare_assets, steps=steps, dry_run=False, confirm_apply=False)
    assert_true("CANCELLED" in status and tuple(obj.scale) == (2.0, 2.0, 2.0), "Execução sem confirmação deveria ser recusada.")

    status, error = _call_operator(bpy.ops.catalog_anchor.prepare_assets, steps=steps, dry_run=False, confirm_apply=True)
    assert_true("FINISHED" in status, f"Preparação confirmada falhou: {error}")
    assert_true(tuple(obj.scale) == (1.0, 1.0, 1.0), f"Escala não aplicada: {tuple(obj.scale)}")
    assert_true(abs(obj.location.z) < 1e-6, f"Objeto não apoiado em Z=0: {obj.location.z}")

    status, error = _call_operator(bpy.ops.catalog_anchor.undo_preparation)
    assert_true("FINISHED" in status, f"Undo da preparação falhou: {error}")
    assert_true(tuple(obj.scale) == (2.0, 2.0, 2.0) and abs(obj.location.z - 3.0) < 1e-6, "Undo não restaurou escala/posição.")
    status, _ = _call_operator(bpy.ops.catalog_anchor.undo_preparation)
    assert_true("CANCELLED" in status, "Um segundo undo não deveria ter o que reverter.")
    bpy.data.objects.remove(obj, do_unlink=True)


def _verify_integration_exports(root: Path, mesh):
    """Presets, exportadores do registro (OBJ/USD/gltfpack), sidecar de materiais e relatório HTML."""
    def export(name, **kwargs):
        _select_only(mesh)
        status, error = _call_operator(
            bpy.ops.catalog_anchor.export_selection,
            directory=str(root / name), basename=name, overwrite=True, **kwargs,
        )
        return status, error

    status, error = export("integration_glb", target="GODOT", report_html=True, material_sidecar=True)
    assert_true("FINISHED" in status, f"Export GLB com sidecar/relatório falhou: {error}")
    data = json.loads(bpy.data.texts["CatalogAnchor_LastExport"].as_string())
    names = {Path(item).name for item in data["output_files"]}
    assert_true("integration_glb.glb" in names and "integration_glb.godot.materials.json" in names, f"Arquivos inesperados: {names}")
    report = Path(data["report_html"])
    assert_true(report.is_file() and "<html" in report.read_text(encoding="utf-8").lower(), "Relatório HTML ausente ou inválido.")
    assert_true(bpy.context.window_manager.catalog_anchor_last_report_html == str(report), "Último relatório HTML não foi lembrado.")
    manifest = json.loads(Path(data["manifest_path"]).read_text(encoding="utf-8"))
    assert_true(manifest["schema"].startswith("catalog_anchor.export_manifest/v3"), f"Schema de manifesto inesperado: {manifest['schema']}")
    assert_true(manifest["export"]["status"] == "verified", "Manifesto GLB não registrou status verificado.")

    status, error = export("integration_mobile", target="GODOT", preset="MOBILE")
    assert_true("FINISHED" in status, f"Export com preset mobile falhou: {error}")
    data = json.loads(bpy.data.texts["CatalogAnchor_LastExport"].as_string())
    assert_true(data["config"]["preset"] == "mobile", f"Preset não aplicado: {data['config']}")

    for exporter, expected in (("OBJ", {".obj", ".mtl"}), ("USD", {".usd"})):
        status, error = export(f"integration_{exporter.lower()}", target="GODOT", exporter=exporter)
        assert_true("FINISHED" in status, f"Export {exporter} falhou: {error}")
        data = json.loads(bpy.data.texts["CatalogAnchor_LastExport"].as_string())
        produced = {Path(item).suffix.lower() for item in data["output_files"]}
        assert_true(expected <= produced, f"{exporter}: extensões {produced} não cobrem {expected}")
        for item in data["output_files"]:
            assert_true(Path(item).is_file() and Path(item).stat().st_size > 0, f"{exporter}: arquivo vazio {item}")

    if shutil.which("gltfpack") is None:
        status, error = export("integration_gltfpack", target="WEB", exporter="GLTFPACK")
        assert_true("CANCELLED" in status and "GLTFPACK_TOOL_NOT_FOUND" in error, f"Ausência do gltfpack deveria falhar de forma explícita: {status} {error}")
    else:
        print("INFO: gltfpack presente; o caso de ausência não foi exercitado.")


def main():
    from catalog_anchor import i18n

    catalog_anchor.register()
    mesh, socket = create_fixture()
    _verify_registered_surface(i18n)
    facts = collect_scene_facts(bpy.context)
    report = validate_scene_facts(facts, selection_only=True, profile=get_profile("godot"))
    assert_true(report.ok, f"Fixture deveria passar: {report.to_dict()}")
    assert_true(any(obj.name == mesh.name and obj.world_location is not None for obj in facts.objects), "Snapshot não registrou transform mundial.")
    assert_true(any(obj.name == socket.name and obj.parent_name == mesh.name for obj in facts.objects), "Snapshot não registrou socket/pai.")

    # Prefixo curto: o Windows limita caminhos a 260 caracteres e os arquivos temporários de staging são longos.
    with tempfile.TemporaryDirectory(prefix="ca-bl-") as temp:
        root = Path(temp)
        for target, expected_ext in (("godot", ".glb"), ("unreal", ".fbx")):
            result = execute_export(
                facts,
                target=target,
                output_dir=root / target,
                basename="integration_fixture",
                selected_only=True,
                require_valid=True,
                overwrite=True,
                source_blend=bpy.data.filepath,
            )
            assert_true(result.success, f"Export {target} falhou: {json.dumps(result.to_dict(), ensure_ascii=False)}")
            artifact = Path(result.output_files[0])
            assert_true(artifact.suffix.lower() == expected_ext, f"Extensão inesperada: {artifact}")
            assert_true(artifact.is_file() and artifact.stat().st_size > 128, f"Arquivo exportado inválido: {artifact}")
            manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
            assert_true(manifest["export"]["status"] == "verified", "Manifesto não registrou status verificado.")
            assert_true(manifest["meshes"], "Manifesto sem mesh exportado.")
        _verify_integration_exports(root / "integration", mesh)
        _verify_assisted_preparation()
        _verify_batch_collection_scope(root / "batch")

    catalog_anchor.unregister()
    assert_true(not hasattr(bpy.types, "CATALOG_PT_main_panel"), "unregister() não removeu o painel.")
    assert_true("catalog_anchor" not in i18n._REGISTERED, "unregister() não removeu as traduções.")
    print("CATALOG_ANCHOR_BLENDER_INTEGRATION_OK")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        try:
            catalog_anchor.unregister()
        except Exception:
            pass
        raise
