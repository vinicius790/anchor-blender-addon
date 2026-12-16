"""Testes dos exportadores reais com operadores Blender simulados por contrato."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from catalog_anchor.core.manifest import ExportTarget, build_export_manifest
from catalog_anchor.core.models import ObjectFact, SceneFacts, MaterialFact, TextureFact, CollectionFact
from catalog_anchor.exporters.fbx import ExportError as FbxExportError, FBX_BINARY_MAGIC, export_fbx
from catalog_anchor.exporters.gltf import ExportError as GltfExportError, export_gltf
from catalog_anchor.exporters.manifest_writer import write_manifest


def _glb_bytes(document=None):
    document = document or {"asset": {"version": "2.0", "generator": "test"}, "scene": 0, "scenes": [{"nodes": []}], "nodes": []}
    chunk = json.dumps(document, separators=(",", ":")).encode("utf-8")
    chunk += b" " * ((4 - len(chunk) % 4) % 4)
    total = 12 + 8 + len(chunk)
    return b"glTF" + (2).to_bytes(4, "little") + total.to_bytes(4, "little") + len(chunk).to_bytes(4, "little") + b"JSON" + chunk


class FakeGltfOperator:
    def __init__(self, status={"FINISHED"}, document=None):
        self.status = status
        self.document = document
        self.last_options = {}

    def __call__(self, **kwargs):
        self.last_options = dict(kwargs)
        path = Path(kwargs["filepath"])
        if self.status == {"FINISHED"}:
            path.parent.mkdir(parents=True, exist_ok=True)
            if kwargs.get("export_format") == "GLB":
                path.write_bytes(_glb_bytes(self.document))
            else:
                doc = self.document or {"asset": {"version": "2.0"}, "scenes": [], "nodes": []}
                path.write_text(json.dumps(doc), encoding="utf-8")
        return self.status


class FakeFbxOperator:
    def __init__(self, status={"FINISHED"}):
        self.status = status
        self.last_options = {}

    def __call__(self, **kwargs):
        self.last_options = dict(kwargs)
        path = Path(kwargs["filepath"])
        if self.status == {"FINISHED"}:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(FBX_BINARY_MAGIC + b"\x00" * 180)
        return self.status


def _fake_bpy(gltf=None, fbx=None):
    class SceneOps:
        pass
    class Ops:
        pass
    class Module:
        pass
    ops = Ops()
    ops.export_scene = SceneOps()
    ops.export_scene.gltf = gltf or FakeGltfOperator()
    ops.export_scene.fbx = fbx or FakeFbxOperator()
    module = Module()
    module.ops = ops
    return module


def test_gltf_glb_export_requires_finished_and_valid_header(tmp_path):
    path = tmp_path / "asset.glb"
    artifact = export_gltf(path, bpy_module=_fake_bpy())
    assert Path(artifact.path).is_file()
    assert artifact.format == "glb"
    assert artifact.size_bytes > 20
    assert artifact.sha256


def test_gltf_operator_cancelled_is_failure(tmp_path):
    with pytest.raises(GltfExportError, match="não concluiu"):
        export_gltf(tmp_path / "cancel.glb", bpy_module=_fake_bpy(gltf=FakeGltfOperator({"CANCELLED"})))


def test_gltf_invalid_glb_is_rejected(tmp_path):
    class BadOperator:
        def __call__(self, **kwargs):
            Path(kwargs["filepath"]).write_bytes(b"not a glb file" * 10)
            return {"FINISHED"}
    with pytest.raises(GltfExportError, match="Cabeçalho GLB inválido"):
        export_gltf(tmp_path / "bad.glb", bpy_module=_fake_bpy(gltf=BadOperator()))


def test_fbx_export_requires_valid_binary_header(tmp_path):
    artifact = export_fbx(tmp_path / "asset.fbx", bpy_module=_fake_bpy())
    assert Path(artifact.path).is_file()
    assert artifact.format == "fbx"
    assert artifact.size_bytes > 128
    assert len(artifact.sha256) == 64
    assert set(artifact.sha256) <= set("0123456789abcdef")


def test_fbx_cancelled_is_failure(tmp_path):
    with pytest.raises(FbxExportError, match="não concluiu"):
        export_fbx(tmp_path / "cancel.fbx", bpy_module=_fake_bpy(fbx=FakeFbxOperator({"CANCELLED"})))


def test_gltf_animation_flag_is_forwarded_to_blender_operator(tmp_path):
    operator = FakeGltfOperator()
    export_gltf(tmp_path / "animated.glb", bpy_module=_fake_bpy(gltf=operator), export_animations=True)
    assert operator.last_options["export_animations"] is True


def test_fbx_animation_flag_is_forwarded_to_blender_operator(tmp_path):
    from catalog_anchor.exporters.fbx import export_fbx
    operator = FakeFbxOperator()
    export_fbx(tmp_path / "animated.fbx", bpy_module=_fake_bpy(fbx=operator), operator_options={"bake_anim": True})
    assert operator.last_options["bake_anim"] is True


def test_manifest_v2_includes_mesh_and_socket_relationships():
    scene = SceneFacts(objects=(
        ObjectFact(name="SM_Crate", object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",), is_selected=True, world_location=(0.0, 0.0, 0.0), world_rotation_euler_deg=(0.0, 0.0, 0.0), world_scale=(1.0, 1.0, 1.0), data_name="CubeMesh"),
        ObjectFact(name="SOCKET_Grip", object_type="EMPTY", parent_name="SM_Crate", is_selected=True),
        ObjectFact(name="EmptyHelper", object_type="EMPTY", is_selected=True),
    ), materials=(MaterialFact(name="M_Wood", users=("SM_Crate",), diffuse_color=(0.8, 0.7, 0.5, 1.0), use_nodes=True, principled_pbr={"roughness": 0.6}),), textures=(TextureFact(name="WoodColor", image_name="WoodColor", path_hint="wood.png", packed=False, file_exists=True, users_materials=("M_Wood",), color_space="sRGB"),), collections=(CollectionFact(name="Props", object_names=("SM_Crate",)),))
    manifest = build_export_manifest(scene, target=ExportTarget.GODOT, asset_basename="crate", selection_only=True)
    assert manifest["schema"] == "catalog_anchor.export_manifest/v3"
    assert manifest["schema_version"] == 3
    assert manifest["export"]["target"] == "godot"
    assert manifest["export"]["format"] == "GLB"
    assert len(manifest["meshes"]) == 1
    assert manifest["meshes"][0]["name"] == "SM_Crate"
    assert manifest["materials"][0]["name"] == "M_Wood"
    assert [socket["name"] for socket in manifest["sockets"]] == ["SOCKET_Grip"]
    assert manifest["sockets"][0]["parent"] == "SM_Crate"
    assert manifest["materials"][0]["principled_pbr"]["roughness"] == 0.6
    assert manifest["textures"][0]["path_hint"] == "wood.png"
    assert manifest["collections"][0]["name"] == "Props"
    assert manifest["meshes"][0]["data_name"] == "CubeMesh"


def test_manifest_unreal_selects_fbx():
    manifest = build_export_manifest(SceneFacts(), target=ExportTarget.UNREAL)
    assert manifest["export"]["format"] == "FBX"


def test_manifest_writer_is_json_roundtrip(tmp_path):
    manifest = build_export_manifest(SceneFacts(), target="web")
    path = write_manifest(tmp_path / "asset.catalog.json", manifest)
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == 3
