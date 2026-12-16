"""Suíte Blender real para a fixture de animação dos casters (P4-10).

Execute com::

    blender --background --factory-startup --python tests/blender/run_suite_animation_fixture.py

Confere, no Blender 5.3.1: (1) a fixture regenerada numa pasta temporária é idêntica ao JSON commitado (o gerador
é determinístico); (2) o ``.blend`` commitado abre e tem os objetos, a faixa de quadros e as curvas descritas no
JSON; (3) a exportação glTF/GLB da fixture leva os canais de animação ao arquivo (o contrato que a fixture serve).

Imprime ``CATALOG_ANCHOR_BLENDER_ANIMATION_FIXTURE_OK`` e sai com 0 somente se tudo passar; qualquer falha lista o
traceback e sai com 1. Nada do projeto é alterado: a regeneração grava numa pasta temporária.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import importlib.util
import json
import struct
import tempfile
import traceback
from pathlib import Path

import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = PROJECT_ROOT / "fixtures" / "animation"
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ca-anim-"))
FEATURES: list = []


def feature(function):
    FEATURES.append(function)
    return function


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def check_equal(actual, expected, label=""):
    if actual != expected:
        raise AssertionError(f"{label}: esperado {expected!r}, obtido {actual!r}")


def _load_generator():
    spec = importlib.util.spec_from_file_location("build_casters_fixture", FIXTURE_DIR / "build_casters_fixture.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _committed_summary() -> dict:
    return json.loads((FIXTURE_DIR / "casters_cart.expected.json").read_text(encoding="utf-8"))


@feature
def regenerated_fixture_matches_the_committed_expected_json():
    generator = _load_generator()
    out = TEMP_ROOT / "regen"
    generator.generate(out)
    regenerated = (out / "casters_cart.expected.json").read_bytes()
    committed = (FIXTURE_DIR / "casters_cart.expected.json").read_bytes()
    check_equal(regenerated, committed, "JSON regenerado")
    check((out / "casters_cart.blend").stat().st_size > 1000, "o .blend regenerado é pequeno demais")


@feature
def committed_blend_opens_with_the_described_objects_and_curves():
    bpy.ops.wm.open_mainfile(filepath=str(FIXTURE_DIR / "casters_cart.blend"), load_ui=False)
    summary = _committed_summary()
    scene = bpy.context.scene
    check_equal((scene.frame_start, scene.frame_end), (summary["frame_start"], summary["frame_end"]), "faixa de quadros")
    check_equal(scene.render.fps, summary["fps"], "fps")
    names = sorted(obj.name for obj in scene.objects)
    check_equal(names, sorted(summary["objects"]), "objetos da cena")
    for name, description in summary["objects"].items():
        obj = bpy.data.objects[name]
        check_equal(obj.type, description["type"], f"tipo de {name}")
        check_equal(obj.parent.name if obj.parent else None, description["parent"], f"pai de {name}")
        action = obj.animation_data.action if obj.animation_data else None
        check(action is not None, f"{name} sem ação de animação")
        curves = {(fc.data_path, fc.array_index): fc for fc in _fcurves(action)}
        for expected in description["fcurves"]:
            fcurve = curves.get((expected["data_path"], expected["index"]))
            check(fcurve is not None, f"curva ausente em {name}: {expected['data_path']}[{expected['index']}]")
            check_equal(len(fcurve.keyframe_points), expected["keyframes"], f"chaves de {name}")
            frames = [round(point.co[0], 3) for point in fcurve.keyframe_points]
            check_equal(frames, expected["frames"], f"quadros de {name}")


@feature
def gltf_export_carries_the_animation_channels():
    bpy.ops.wm.open_mainfile(filepath=str(FIXTURE_DIR / "casters_cart.blend"), load_ui=False)
    target = TEMP_ROOT / "casters_cart.glb"
    bpy.ops.export_scene.gltf(filepath=str(target), export_format="GLB", export_animations=True)
    document = _read_glb_json(target)
    animations = document.get("animations", [])
    check(len(animations) >= 1, "o GLB não tem animações")
    # O exportador grava uma animação por ação (uma por objeto): os canais são somados em todas elas.
    channels = [channel for animation in animations for channel in animation["channels"]]
    targets = sorted({(channel["target"]["node"], channel["target"]["path"]) for channel in channels})
    nodes = {document["nodes"][node]["name"] for node, _path in targets}
    expected_nodes = {name for name in _committed_summary()["objects"]}
    check(expected_nodes <= nodes, f"nós animados ausentes do GLB: {sorted(expected_nodes - nodes)}")
    paths = {path for _node, path in targets}
    check({"translation", "rotation"} <= paths, f"caminhos de animação no GLB: {sorted(paths)}")
    check(len(channels) >= 9, f"canais de animação insuficientes no GLB: {len(channels)}")


def _fcurves(action) -> list:
    legacy = getattr(action, "fcurves", None)
    if legacy is not None and len(legacy):
        return list(legacy)
    curves = []
    for layer in getattr(action, "layers", []):
        for strip in layer.strips:
            for channelbag in getattr(strip, "channelbags", []):
                curves.extend(channelbag.fcurves)
    return curves


def _read_glb_json(path: Path) -> dict:
    data = path.read_bytes()
    magic, version, _length = struct.unpack_from("<4sII", data, 0)
    check_equal(magic, b"glTF", "cabeçalho GLB")
    check_equal(version, 2, "versão GLB")
    chunk_length, chunk_type = struct.unpack_from("<I4s", data, 12)
    check_equal(chunk_type, b"JSON", "primeiro chunk GLB")
    return json.loads(data[20:20 + chunk_length].decode("utf-8"))


def run_all():
    failures = []
    for function in FEATURES:
        name = function.__name__
        try:
            function()
            print(f"OK   {name}")
        except Exception:  # noqa: BLE001 - a suíte lista todas as falhas, não só a primeira
            failures.append(name)
            print(f"FAIL {name}\n{traceback.format_exc()}")
    return failures


if __name__ == "__main__":
    failed = run_all()
    if failed:
        print(f"CATALOG_ANCHOR_BLENDER_ANIMATION_FIXTURE_FAILED: {', '.join(failed)}")
        sys.exit(1)
    print("CATALOG_ANCHOR_BLENDER_ANIMATION_FIXTURE_OK")
    sys.exit(0)
