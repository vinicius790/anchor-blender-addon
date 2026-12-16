"""P4-10 e P7-8: contrato dos fixtures de animação e do catálogo de cenas de estresse, lido sem Blender.

A geração real é verificada no Blender por ``tests/blender/run_suite_animation_fixture.py`` e
``tests/blender/run_suite_showcase.py``; aqui só se confere o que está commitado.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANIMATION = ROOT / "fixtures" / "animation"
SHOWCASE = ROOT / "docs" / "showcase"


def _showcase_module():
    spec = importlib.util.spec_from_file_location("showcase_contract", ROOT / "tools" / "showcase.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_animation_expected_json_describes_the_caster_cart():
    data = json.loads((ANIMATION / "casters_cart.expected.json").read_text(encoding="utf-8"))
    assert data["format"] == "catalog-anchor-animation-fixture"
    assert data["version"] == 1
    assert (data["frame_start"], data["frame_end"], data["fps"]) == (1, 96, 24)
    objects = data["objects"]
    assert len(objects) == 9
    assert objects["Cart_Body"]["parent"] is None
    body_paths = {(curve["data_path"], curve["index"]) for curve in objects["Cart_Body"]["fcurves"]}
    assert body_paths == {("location", 0), ("location", 1), ("location", 2)}
    for label in ("FL", "FR", "RL", "RR"):
        swivel = objects[f"Caster_{label}_Swivel"]
        wheel = objects[f"Caster_{label}_Wheel"]
        assert swivel["parent"] == "Cart_Body" and swivel["type"] == "EMPTY"
        assert wheel["parent"] == f"Caster_{label}_Swivel" and wheel["type"] == "MESH"
        (swivel_curve,) = swivel["fcurves"]
        assert (swivel_curve["data_path"], swivel_curve["index"], swivel_curve["frames"]) == (
            "rotation_euler", 2, [1.0, 48.0, 96.0])
        (wheel_curve,) = wheel["fcurves"]
        assert (wheel_curve["data_path"], wheel_curve["index"]) == ("rotation_euler", 0)
        assert wheel_curve["frames"] == [1.0, 96.0]


def test_animation_blend_is_a_real_blender_file_and_the_generator_is_committed():
    blend = ANIMATION / "casters_cart.blend"
    header = blend.read_bytes()[:7]
    # Blender 5.x grava zstd por padrão (magic 28 B5 2F FD); arquivos sem compressão começam com "BLENDER".
    assert header == b"BLENDER" or header[:4] == b"\x28\xb5\x2f\xfd", "cabeçalho do .blend"
    assert 10_000 < blend.stat().st_size < 1_000_000
    generator = (ANIMATION / "build_casters_fixture.py").read_text(encoding="utf-8")
    assert "casters_cart.expected.json" in generator and "FRAME_END = 96" in generator


def test_stress_catalog_matches_the_generator_constants():
    showcase = _showcase_module()
    catalog = json.loads((SHOWCASE / "stress_catalog.json").read_text(encoding="utf-8"))
    assert catalog["format"] == showcase.STRESS_CATALOG_FORMAT
    assert catalog["seed"] == showcase.STRESS_SEED
    assert set(catalog["scenes"]) == set(showcase.STRESS_SCENES)
    for kind, entry in catalog["scenes"].items():
        assert entry["description"] == showcase.STRESS_SCENES[kind]
        assert entry["file"] == f"stress_{kind}.blend"
        assert isinstance(entry["objects"], int) and entry["objects"] >= 8
        assert isinstance(entry["triangles"], int) and entry["triangles"] >= 100


def test_showcase_documentation_lists_every_stress_scene_and_the_render_commands():
    showcase = _showcase_module()
    readme = (SHOWCASE / "README.md").read_text(encoding="utf-8")
    for kind in showcase.STRESS_SCENES:
        assert f"`{kind}`" in readme, f"cena {kind} não está documentada em docs/showcase/README.md"
    for command in ("reveal", "pair", "turntable", "template", "end-card", "stress", "transcribe"):
        assert f"`{command}`" in readme, f"comando {command} não está em docs/showcase/README.md"
    assert "tools/showcase.py" in readme
