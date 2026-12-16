"""Registro de exportadores (P3-1): descoberta, opções, extensões e equivalência com as funções export_*."""

from __future__ import annotations

import inspect
import json
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalog_anchor import exporters
from catalog_anchor.core.results import ExportArtifact
from catalog_anchor.exporters import fbx, gltf, gltfpack, obj, registry, usd
from catalog_anchor.exporters.registry import (
    REGISTRY,
    ExportOption,
    Exporter,
    ExporterOptionError,
    ExporterRegistry,
    ExporterRegistryError,
    exporter_for_path,
    get_exporter,
    list_exporters,
    register_exporter,
)

OBJ_TEXT = "o Tri\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
USDA_TEXT = '#usda 1.0\n(\n    defaultPrim = "Root"\n)\n\ndef Xform "Root"\n{\n}\n'


def glb_bytes() -> bytes:
    body = json.dumps({"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0}).encode()
    body += b" " * (-len(body) % 4)
    return b"glTF" + struct.pack("<II", 2, 12 + 8 + len(body)) + struct.pack("<I4s", len(body), b"JSON") + body


class FakeOperator:
    """Operador de exportação que grava ``payload`` e registra as chamadas."""

    def __init__(self, payload: bytes, status=frozenset({"FINISHED"})):
        self.payload, self.status, self.calls = payload, status, []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        path = Path(kwargs["filepath"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.payload)
        return self.status


def fake_bpy(**operators):
    namespaces: dict[str, SimpleNamespace] = {}
    for dotted, operator in operators.items():
        category, name = dotted.split("__")
        namespaces.setdefault(category, SimpleNamespace()).__dict__[name] = operator
    return SimpleNamespace(ops=SimpleNamespace(**namespaces))


def test_default_registry_has_all_native_exporters_in_order():
    assert REGISTRY.ids() == ("fbx", "gltf", "obj", "usd", "gltfpack")
    assert [item.id for item in list_exporters()] == list(REGISTRY.ids())
    assert len(REGISTRY) == 5 and "fbx" in REGISTRY and "FBX" in REGISTRY and "dxf" not in REGISTRY
    assert exporters.REGISTRY is REGISTRY and exporters.get_exporter("gltf") is get_exporter("gltf")


def test_extensions_and_path_resolution():
    assert get_exporter("fbx").extensions == (".fbx",)
    assert get_exporter("gltf").extensions == (".glb", ".gltf")
    assert get_exporter("usd").extensions == (".usd", ".usda", ".usdc", ".usdz")
    assert REGISTRY.extensions() == (".fbx", ".glb", ".gltf", ".obj", ".usd", ".usda", ".usdc", ".usdz")
    assert exporter_for_path("a/b/Crate.GLB").id == "gltf"
    assert [item.id for item in REGISTRY.for_path("x.glb", include_postprocess=True)] == ["gltf", "gltfpack"]
    assert [item.id for item in REGISTRY.for_path("x.glb")] == ["gltf"]
    assert exporter_for_path("x.usdz").id == "usd" and exporter_for_path("x.obj").id == "obj"
    with pytest.raises(ExporterRegistryError, match="Nenhum exportador"):
        exporter_for_path("x.dxf")
    with pytest.raises(ExporterRegistryError, match="disponíveis: fbx"):
        get_exporter("dxf")


def test_every_exporter_function_keeps_the_fbx_signature():
    reference = inspect.signature(fbx.export_fbx)
    for item in list_exporters():
        signature = inspect.signature(item.export_fn)
        for name in ("filepath", "selected_only", "bpy_module", "operator_options"):
            assert name in signature.parameters, (item.id, name)
        assert signature.parameters["filepath"].kind == reference.parameters["filepath"].kind
        for name in ("selected_only", "bpy_module", "operator_options"):
            assert signature.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY


def test_describe_is_json_serializable_and_complete():
    for item in list_exporters():
        document = json.loads(json.dumps(item.describe()))
        assert document["id"] == item.id and document["extensions"] == list(item.extensions)
    assert get_exporter("gltfpack").describe()["postprocess"] is True
    assert {"axis_forward", "use_custom_props"} <= {option["name"] for option in get_exporter("fbx").describe()["options"]}


def test_option_validation_types_ranges_and_choices():
    fbx_exporter = get_exporter("fbx")
    clean = fbx_exporter.validate_options({"axis_forward": "-Z", "global_scale": 2, "object_types": ["MESH"], "bake_anim": True, "custom": 1})
    assert clean == {"axis_forward": "-Z", "global_scale": 2.0, "object_types": {"MESH"}, "bake_anim": True, "custom": 1}
    assert fbx_exporter.validate_options(None) == {}
    for bad in ({"axis_up": "W"}, {"global_scale": 0}, {"global_scale": True}, {"bake_anim": 1}, {"object_types": {"BOGUS"}},
                {"object_types": "MESH"}, {"global_scale": float("nan")}):
        with pytest.raises(ExporterOptionError):
            fbx_exporter.validate_options(bad)
    with pytest.raises(ExporterOptionError, match="mapeamento"):
        fbx_exporter.validate_options([("a", 1)])


def test_reserved_options_are_rejected_per_exporter():
    for exporter_id, key in (("fbx", "use_selection"), ("fbx", "filepath"), ("gltf", "export_format"),
                             ("obj", "export_selected_objects"), ("usd", "selected_objects_only")):
        with pytest.raises(ExporterOptionError, match="controladas"):
            get_exporter(exporter_id).validate_options({key: True})


def test_gltfpack_options_are_strict():
    pack = get_exporter("gltfpack")
    assert pack.validate_options({"compression": "meshopt"}) == {"compression": "meshopt"}
    with pytest.raises(ValueError):
        pack.validate_options({"nao_existe": 1})
    with pytest.raises(ValueError):
        pack.validate_options({"compression": "draco"})
    names = {option.name for option in pack.options}
    assert {"compression", "keep_nodes", "simplify_ratio"} <= names


def test_path_validation_rejects_wrong_extension_before_calling_blender():
    operator = FakeOperator(b"")
    with pytest.raises(ExporterRegistryError, match=r"\.fbx"):
        get_exporter("fbx").export("model.glb", bpy_module=fake_bpy(export_scene__fbx=operator))
    assert operator.calls == []
    assert get_exporter("fbx").supports("A.FBX") and not get_exporter("fbx").supports("a")


def test_fbx_through_registry_matches_direct_call(tmp_path):
    payload = fbx.FBX_BINARY_MAGIC + b"\x00" * 200
    direct_op, registry_op = FakeOperator(payload), FakeOperator(payload)
    direct = fbx.export_fbx(tmp_path / "direct.fbx", bpy_module=fake_bpy(export_scene__fbx=direct_op),
                            operator_options={"global_scale": 2.0})
    via = get_exporter("fbx").export(tmp_path / "via.fbx", bpy_module=fake_bpy(export_scene__fbx=registry_op),
                                     operator_options={"global_scale": 2})
    assert isinstance(via, ExportArtifact) and via.format == "fbx" == direct.format and via.sha256 == direct.sha256
    expected = dict(direct_op.calls[0], filepath=registry_op.calls[0]["filepath"])
    assert registry_op.calls[0] == expected
    assert get_exporter("fbx").validate_file(tmp_path / "via.fbx") == (tmp_path / "via.fbx").resolve()


def test_gltf_through_registry_derives_format_from_extension(tmp_path):
    operator = FakeOperator(glb_bytes())
    artifact = get_exporter("gltf").export(tmp_path / "m.glb", selected_only=False,
                                            bpy_module=fake_bpy(export_scene__gltf=operator),
                                            operator_options={"export_animations": True})
    assert artifact.format == "glb"
    call = operator.calls[0]
    assert call["export_format"] == "GLB" and call["use_selection"] is False and call["export_animations"] is True
    assert get_exporter("gltf").validate_file(artifact.path) == ()


def test_obj_through_registry(tmp_path):
    operator = FakeOperator(OBJ_TEXT.encode())
    artifact = get_exporter("obj").export(tmp_path / "m.obj", bpy_module=fake_bpy(wm__obj_export=operator),
                                           operator_options={"global_scale": 0.5, "path_mode": "COPY"})
    assert artifact.format == "obj" and operator.calls[0]["global_scale"] == 0.5
    assert get_exporter("obj").validate_file(artifact.path).vertex_count == 3
    with pytest.raises(ExporterOptionError):
        get_exporter("obj").export(tmp_path / "x.obj", bpy_module=fake_bpy(wm__obj_export=operator),
                                   operator_options={"path_mode": "MAGIC"})


def test_usd_through_registry(tmp_path):
    operator = FakeOperator(USDA_TEXT.encode())
    artifact = get_exporter("usd").export(tmp_path / "m.usda", bpy_module=fake_bpy(wm__usd_export=operator))
    assert artifact.format == "usda"
    assert get_exporter("usd").validate_file(artifact.path) is not None


def test_failures_keep_native_exception_types(tmp_path):
    failing = FakeOperator(b"", status={"CANCELLED"})
    with pytest.raises(fbx.ExportError):
        get_exporter("fbx").export(tmp_path / "m.fbx", bpy_module=fake_bpy(export_scene__fbx=failing))
    with pytest.raises(obj.ExportError):
        get_exporter("obj").export(tmp_path / "m.obj", bpy_module=SimpleNamespace(ops=SimpleNamespace(wm=SimpleNamespace())))


def test_gltfpack_chain_exports_then_optimizes_and_cleans_staging(tmp_path, monkeypatch):
    seen = {}

    def fake_export_gltf(path, *, selected_only=True, export_format=None, bpy_module=None, **_):
        seen["staged"], seen["export_format"], seen["selected_only"] = Path(path), export_format, selected_only
        Path(path).write_bytes(glb_bytes())
        return ExportArtifact(path=str(path), format="glb", size_bytes=1)

    def fake_optimize(source, destination, *, options=None, overwrite=False, **_):
        seen["options"], seen["overwrite"], seen["source"] = options, overwrite, Path(source)
        Path(destination).write_bytes(b"optimized")
        return SimpleNamespace(artifact=ExportArtifact(path=str(destination), format="glb", size_bytes=9, exporter="gltfpack"))

    monkeypatch.setattr(gltf, "export_gltf", fake_export_gltf)
    monkeypatch.setattr(gltfpack, "optimize_glb", fake_optimize)
    target = tmp_path / "out" / "m.glb"
    artifact = get_exporter("gltfpack").export(target, selected_only=False, operator_options={"compression": "meshopt"})
    assert artifact.exporter == "gltfpack" and target.read_bytes() == b"optimized"
    assert seen["export_format"] == "GLB" and seen["selected_only"] is False and seen["overwrite"] is True
    assert seen["options"].compression == "meshopt" and seen["source"] == seen["staged"]
    assert seen["staged"].parent != target.parent and not seen["staged"].exists()
    assert sorted(path.name for path in target.parent.iterdir()) == ["m.glb"]


def test_gltfpack_rejects_non_glb_and_bad_options(tmp_path):
    with pytest.raises(ExporterRegistryError):
        get_exporter("gltfpack").export(tmp_path / "m.gltf")
    with pytest.raises(ValueError):
        get_exporter("gltfpack").export(tmp_path / "m.glb", operator_options={"bogus": 1})


def test_custom_registry_register_replace_and_unregister(tmp_path):
    def make(exporter_id: str) -> Exporter:
        return Exporter(id=exporter_id, label="Custom", extensions=(".xyz",),
                        export_fn=lambda filepath, *, selected_only=True, bpy_module=None, operator_options=None:
                        ExportArtifact(path=str(filepath), format="xyz", size_bytes=1, exporter=str(operator_options)),
                        validate_fn=lambda path: path,
                        options=(ExportOption("level", "int", 1, minimum=0, maximum=3),))

    local = ExporterRegistry([make("custom")])
    assert local.resolve("a.XYZ").id == "custom"
    with pytest.raises(ExporterRegistryError, match="replace=True"):
        local.register(make("custom"))
    replacement = local.register(make("custom"), replace=True)
    assert local.get("custom") is replacement
    assert local.get("custom").export("a.xyz", operator_options={"level": 2}).exporter == "{'level': 2}"
    with pytest.raises(ExporterOptionError):
        local.get("custom").export("a.xyz", operator_options={"level": 9})
    with pytest.raises(ExporterOptionError):
        local.get("custom").export("a.xyz", operator_options={"level": True})
    assert local.unregister("custom") is replacement and len(local) == 0
    with pytest.raises(ExporterRegistryError):
        local.unregister("custom")
    with pytest.raises(ExporterRegistryError):
        local.register("nao-e-exportador")  # type: ignore[arg-type]
    assert len(REGISTRY) == 5


def test_exporter_definition_is_validated():
    def call(filepath, *, selected_only=True, bpy_module=None, operator_options=None):
        raise AssertionError

    for kwargs in ({"id": "Bad"}, {"id": ""}, {"extensions": ("xyz",)}, {"extensions": ()}, {"extensions": (".XYZ",)},
                   {"options": (ExportOption("a"), ExportOption("a"))},
                   {"options": (ExportOption("a"),), "reserved_options": frozenset({"a"})}):
        base = {"id": "ok", "label": "L", "extensions": (".xyz",), "export_fn": call, "validate_fn": call}
        base.update(kwargs)
        with pytest.raises(ExporterRegistryError):
            Exporter(**base)
    with pytest.raises(ExporterRegistryError):
        ExportOption("a", "enum")
    with pytest.raises(ExporterRegistryError):
        ExportOption("a", "mystery")
    with pytest.raises(ExporterRegistryError):
        ExportOption("")


def test_register_exporter_helper_uses_default_registry():
    sample = Exporter(id="zz_tmp", label="Z", extensions=(".zzz",), export_fn=lambda *a, **k: None, validate_fn=lambda p: p)
    try:
        assert register_exporter(sample) is sample and exporter_for_path("a.zzz") is sample
    finally:
        REGISTRY.unregister("zz_tmp")
    assert "zz_tmp" not in REGISTRY
