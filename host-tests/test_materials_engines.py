"""Testes do JSON de materiais por engine (Unreal/Unity/Godot) — P2-15."""

from __future__ import annotations

import json
import math
import os
from enum import Enum

import pytest

from catalog_anchor.core import materials as mat
from catalog_anchor.core.models import MaterialFact

FULL = {
    "base_color": (0.8, 0.2, 0.1, 1.0),
    "metallic": 0.25,
    "roughness": 0.5,
    "alpha": 1.0,
    "emission_color": (1.0, 0.5, 0.0, 1.0),
    "emission_strength": 2.0,
    "normal_strength": 1.0,
}
GLASS = {**FULL, "alpha": 0.5, "transmission_weight": 0.8, "coat_weight": 0.4, "ior": 1.45, "specular_ior_level": 0.7}
LINKED = {
    "roughness": {"is_linked": True},
    "base_color": {"is_linked": True},
    "alpha": 0.4,
    "emission_color": (1.0, 0.0, 0.0, 1.0),
    "emission_strength": {"is_linked": True},
}
SCENE = [
    MaterialFact("Solid", principled_pbr=FULL),
    MaterialFact("Glass", principled_pbr=GLASS),
    MaterialFact("Linked", principled_pbr=LINKED),
]


def entry(document, name):
    return next(item for item in document["materials"] if item["name"] == name)


def warning_codes(item):
    return [text.split(":", 1)[0] for text in item["warnings"]]


# --------------------------------------------------------------------------- fotometria


@pytest.mark.parametrize(
    "linear, srgb",
    [(0.0, 0.0), (-1.0, 0.0), (0.0031308, 0.040448), (0.5, 0.735357), (1.0, 1.0), (4.0, 1.8248)],
)
def test_linear_to_srgb_reference_values(linear, srgb):
    assert mat.linear_to_srgb(linear) == pytest.approx(srgb, abs=1e-4)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_linear_to_srgb_rejects_non_finite(bad):
    with pytest.raises(ValueError, match="não finito"):
        mat.linear_to_srgb(bad)


def test_linear_to_srgb_is_monotonic():
    values = [mat.linear_to_srgb(i / 100) for i in range(0, 301)]
    assert values == sorted(values)


def test_dielectric_f0_neutral_and_scaled():
    assert mat.dielectric_f0() == pytest.approx(0.04)
    assert mat.dielectric_f0(1.5, 1.0) == pytest.approx(0.08)
    assert mat.dielectric_f0(1.5, 0.0) == 0.0
    assert mat.dielectric_f0(1000.0, 1.0) <= 1.0


@pytest.mark.parametrize("ior, level", [(0.9, 0.5), (math.nan, 0.5), (1.5, -0.1), (1.5, 1.1), (1.5, math.inf)])
def test_dielectric_f0_validates_arguments(ior, level):
    with pytest.raises(ValueError):
        mat.dielectric_f0(ior, level)


# --------------------------------------------------------------------------- perfis


def test_engine_list_matches_registered_profiles_and_models():
    from catalog_anchor.core.models import NAMING_PRESETS

    assert mat.MATERIAL_ENGINES == tuple(sorted(mat.ENGINE_MATERIAL_PROFILES))
    assert set(mat.MATERIAL_ENGINES) == set(NAMING_PRESETS)


@pytest.mark.parametrize("engine", mat.MATERIAL_ENGINES)
def test_documented_mapping_matches_published_keys(engine):
    document = mat.build_engine_material_document(SCENE, engine)
    documented = [item["property"] for item in document["mapping"]]
    assert len(documented) == len(set(documented))
    for item in document["materials"]:
        assert sorted(set(item["properties"]) | set(item["settings"])) == sorted(documented)
        assert not set(item["properties"]) & set(item["settings"])
    kinds = {item["property"]: item["kind"] for item in document["mapping"]}
    for item in document["materials"]:
        assert all(kinds[name] == "property" for name in item["properties"])
        assert all(kinds[name] == "setting" for name in item["settings"])


@pytest.mark.parametrize("engine", mat.MATERIAL_ENGINES)
def test_every_mapping_channel_is_a_known_channel(engine):
    for item in mat.get_engine_material_profile(engine).mappings:
        assert set(item.channels) <= set(mat.CHANNELS)
        assert item.conversion


@pytest.mark.parametrize("engine", mat.MATERIAL_ENGINES)
def test_document_header_and_summary(engine):
    document = mat.build_engine_material_document(SCENE, engine, blender_version="4.2.3")
    assert document["schema"] == mat.MATERIAL_MAPPING_SCHEMA
    assert document["schema_version"] == mat.MATERIAL_MAPPING_SCHEMA_VERSION
    assert document["engine"]["id"] == engine
    assert document["source"] == {"application": "Blender", "color_space": "linear", "blender_version": "4.2.3"}
    assert document["notes"]
    assert [item["name"] for item in document["materials"]] == ["Glass", "Linked", "Solid"]
    assert document["summary"]["materials"] == 3
    assert document["summary"]["constant"] == 2
    assert document["summary"]["not_evaluated"] == 1
    assert document["summary"]["review_required"] == 1
    assert document["summary"]["warnings"] == sum(len(item["warnings"]) for item in document["materials"])
    json.dumps(document, allow_nan=False)


# --------------------------------------------------------------------------- Unreal


def test_unreal_values_are_linear_and_documented():
    document = mat.build_engine_material_document(SCENE, "unreal")
    solid = entry(document, "Solid")
    assert document["engine"]["color_space"] == "linear"
    assert solid["properties"]["BaseColor"] == [0.8, 0.2, 0.1]
    assert solid["properties"]["Metallic"] == 0.25
    assert solid["properties"]["Roughness"] == 0.5
    assert solid["properties"]["EmissiveColor"] == [2.0, 1.0, 0.0]
    assert solid["properties"]["Opacity"] == 1.0
    assert solid["properties"]["Specular"] is None  # padrão da engine (0,5) equivale ao neutro do Blender
    assert solid["settings"] == {"BlendMode": "Opaque", "ShadingModel": "DefaultLit"}
    assert solid["warnings"] == [] and solid["review_required"] == []


def test_unreal_specular_from_ior_and_level():
    glass = entry(mat.build_engine_material_document(SCENE, "unreal"), "Glass")
    f0 = mat.dielectric_f0(1.45, 0.7)
    assert glass["properties"]["Specular"] == pytest.approx(f0 / mat.UNREAL_SPECULAR_F0_SCALE, abs=1e-6)
    assert glass["settings"]["BlendMode"] == "Translucent"
    assert warning_codes(glass) == [mat.W_ENGINE_TRANSPARENCY, mat.W_ENGINE_CHANNEL_UNSUPPORTED, mat.W_ENGINE_CHANNEL_UNSUPPORTED]


def test_unreal_neutral_ior_and_level_give_specular_half():
    material = MaterialFact("N", principled_pbr={**FULL, "ior": 1.5, "specular_ior_level": 0.5})
    assert entry(mat.build_engine_material_document([material], "unreal"), "N")["properties"]["Specular"] == 0.5


def test_unreal_black_or_zero_emission_is_black_even_when_linked():
    black = MaterialFact("B", principled_pbr={**FULL, "emission_color": (0, 0, 0, 1), "emission_strength": {"is_linked": True}})
    zero = MaterialFact("Z", principled_pbr={**FULL, "emission_strength": 0.0, "emission_color": {"is_linked": True}})
    document = mat.build_engine_material_document([black, zero], "unreal")
    assert entry(document, "B")["properties"]["EmissiveColor"] == [0.0, 0.0, 0.0]
    assert entry(document, "Z")["properties"]["EmissiveColor"] == [0.0, 0.0, 0.0]


# --------------------------------------------------------------------------- Unity


def test_unity_colors_are_srgb_and_smoothness_inverted():
    document = mat.build_engine_material_document(SCENE, "unity")
    solid = entry(document, "Solid")
    expected = [round(mat.linear_to_srgb(v), 6) for v in (0.8, 0.2, 0.1)] + [1.0]
    assert document["engine"]["color_space"] == "sRGB"
    assert solid["properties"]["_BaseColor"] == expected
    assert solid["properties"]["_Smoothness"] == 0.5
    assert solid["properties"]["_Metallic"] == 0.25
    assert solid["properties"]["_BumpScale"] == 1.0
    assert solid["properties"]["_Surface"] == 0.0
    assert solid["settings"] == {"shader": "Universal Render Pipeline/Lit", "keywords": ["_EMISSION"]}
    emission = solid["properties"]["_EmissionColor"]
    assert emission[0] == round(mat.linear_to_srgb(0.8 * 0 + 1.0 * 2.0), 6) and emission[2] == 0.0


def test_unity_transparent_material_sets_surface_and_keywords():
    glass = entry(mat.build_engine_material_document(SCENE, "unity"), "Glass")
    assert glass["properties"]["_BaseColor"][3] == 0.5
    assert glass["properties"]["_Surface"] == 1.0
    assert glass["settings"]["keywords"] == ["_EMISSION", "_SURFACE_TYPE_TRANSPARENT"]
    unsupported = [text for text in glass["warnings"] if text.startswith(mat.W_ENGINE_CHANNEL_UNSUPPORTED)]
    assert len(unsupported) == 4  # ior, specular_ior_level, transmission_weight, coat_weight


def test_unity_neutral_ior_and_level_are_not_reported_as_unsupported():
    material = MaterialFact("N", principled_pbr={**FULL, "ior": 1.5, "specular_ior_level": 0.5})
    assert entry(mat.build_engine_material_document([material], "unity"), "N")["warnings"] == []


def test_unity_keywords_empty_for_opaque_non_emissive():
    material = MaterialFact("Plain", principled_pbr={**FULL, "emission_strength": 0.0})
    assert entry(mat.build_engine_material_document([material], "unity"), "Plain")["settings"]["keywords"] == []


# --------------------------------------------------------------------------- Godot


def test_godot_mapping_values():
    document = mat.build_engine_material_document(SCENE, "godot")
    solid, glass = entry(document, "Solid"), entry(document, "Glass")
    assert solid["properties"]["albedo_color"][:3] == [round(mat.linear_to_srgb(v), 6) for v in (0.8, 0.2, 0.1)]
    assert solid["properties"]["emission"] == [1.0, round(mat.linear_to_srgb(0.5), 6), 0.0]
    assert solid["properties"]["emission_energy_multiplier"] == 2.0
    assert solid["properties"]["normal_scale"] == 1.0
    assert solid["properties"]["clearcoat"] is None
    assert solid["settings"] == {"transparency": "DISABLED", "emission_enabled": True, "clearcoat_enabled": None}
    assert glass["settings"] == {"transparency": "ALPHA", "emission_enabled": True, "clearcoat_enabled": True}
    assert glass["properties"]["clearcoat"] == 0.4
    expected = math.sqrt(mat.dielectric_f0(1.45, 0.7) / mat.GODOT_SPECULAR_F0_SCALE)
    assert glass["properties"]["metallic_specular"] == pytest.approx(expected, abs=1e-6)
    assert warning_codes(glass) == [mat.W_ENGINE_TRANSPARENCY, mat.W_ENGINE_CHANNEL_UNSUPPORTED]


def test_godot_neutral_specular_is_half():
    material = MaterialFact("N", principled_pbr={**FULL, "ior": 1.5, "specular_ior_level": 0.5})
    assert entry(mat.build_engine_material_document([material], "godot"), "N")["properties"]["metallic_specular"] == 0.5


def test_godot_emission_disabled_when_strength_zero():
    material = MaterialFact("Dark", principled_pbr={**FULL, "emission_strength": 0.0})
    assert entry(mat.build_engine_material_document([material], "godot"), "Dark")["settings"]["emission_enabled"] is False


# --------------------------------------------------------------------------- ligados e revisão


@pytest.mark.parametrize("engine", mat.MATERIAL_ENGINES)
def test_linked_channels_become_null_and_require_review(engine):
    document = mat.build_engine_material_document(SCENE, engine)
    linked = entry(document, "Linked")
    assert linked["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert linked["review_required"]
    assert warning_codes(linked)[-1] == mat.W_ENGINE_REVIEW_REQUIRED
    assert mat.W_CHANNEL_LINKED in warning_codes(linked)
    for name in linked["review_required"]:
        assert linked["properties"].get(name, linked["settings"].get(name)) is None or name == "keywords"
    # canais constantes continuam publicados mesmo com outros ligados
    assert any(value is not None for value in linked["properties"].values())


def test_unreal_linked_review_list_and_known_values():
    linked = entry(mat.build_engine_material_document(SCENE, "unreal"), "Linked")
    assert linked["review_required"] == ["BaseColor", "Roughness", "EmissiveColor"]
    assert linked["properties"]["Opacity"] == 0.4
    assert linked["settings"]["BlendMode"] == "Translucent"


def test_unity_linked_alpha_makes_surface_indeterminate_and_flags_keywords():
    material = MaterialFact("A", principled_pbr={**FULL, "alpha": {"is_linked": True}})
    item = entry(mat.build_engine_material_document([material], "unity"), "A")
    assert item["properties"]["_Surface"] is None
    assert "_Surface" in item["review_required"] and "keywords" in item["review_required"]


def test_godot_linked_base_color_flags_albedo_only_once():
    material = MaterialFact("A", principled_pbr={**FULL, "base_color": {"is_linked": True}})
    item = entry(mat.build_engine_material_document([material], "godot"), "A")
    assert item["properties"]["albedo_color"] is None
    assert item["review_required"] == ["albedo_color"]


def test_material_without_principled_yields_all_null_and_review_free_defaults():
    item = entry(mat.build_engine_material_document([MaterialFact("Empty", use_nodes=True)], "unreal"), "Empty")
    assert item["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert item["properties"]["BaseColor"] is None
    assert item["review_required"] == []  # nada está ligado: apenas ausente → padrão da engine
    assert mat.W_PRINCIPLED_MISSING in warning_codes(item)


# --------------------------------------------------------------------------- engine e serialização


class EngineEnum(str, Enum):
    UNREAL = "Unreal"


def test_engine_name_is_case_insensitive_and_accepts_enum():
    assert mat.get_engine_material_profile(" UNITY ").id == "unity"
    assert mat.get_engine_material_profile(EngineEnum.UNREAL).id == "unreal"


@pytest.mark.parametrize("engine", ["cryengine", "", None, 3])
def test_unknown_engine_raises_actionable_error(engine):
    with pytest.raises(mat.MaterialReportError, match="válidas: godot, unity, unreal"):
        mat.build_engine_material_document(SCENE, engine)


def test_blender_version_must_be_text():
    with pytest.raises(mat.MaterialReportError, match="blender_version"):
        mat.build_engine_material_document(SCENE, "unity", blender_version=4.2)


@pytest.mark.parametrize("engine", mat.MATERIAL_ENGINES)
def test_rendered_json_is_deterministic_utf8_and_strict(engine):
    first = mat.render_engine_material_json(SCENE, engine)
    second = mat.render_engine_material_json(list(reversed(SCENE)), engine)
    assert first == second
    assert first.endswith("\n") and not first.endswith("\n\n")
    assert "\r" not in first
    assert json.loads(first) == mat.build_engine_material_document(SCENE, engine)


def test_non_finite_input_never_leaks_into_json():
    material = MaterialFact("Bad", principled_pbr={"base_color": (math.nan, 0, 0, 1), "roughness": math.inf})
    text = mat.render_engine_material_json([material], "unity")

    def reject(constant):
        raise AssertionError(f"constante não finita no JSON: {constant}")

    document = json.loads(text, parse_constant=reject)  # NaN/Infinity literais falhariam aqui
    assert document["materials"][0]["evaluation"] == mat.EVALUATION_NOT_EVALUATED


def test_empty_scene_document():
    document = mat.build_engine_material_document([], "godot")
    assert document["materials"] == []
    assert document["summary"] == {"materials": 0, "constant": 0, "not_evaluated": 0, "review_required": 0, "warnings": 0}


def test_large_scene_is_handled():
    facts = [MaterialFact(f"M{i:04d}", principled_pbr={**FULL, "roughness": (i % 100) / 100}) for i in range(1500)]
    document = mat.build_engine_material_document(facts, "unreal")
    assert document["summary"]["materials"] == 1500
    assert document["materials"][0]["name"] == "M0000"


# --------------------------------------------------------------------------- escrita


def test_engine_material_filename():
    assert mat.engine_material_filename("Crate", "unity") == "Crate.unity.materials.json"
    assert mat.engine_material_filename("my crate!", "GODOT") == "my_crate.godot.materials.json"
    with pytest.raises(mat.MaterialReportError, match="basename inválido"):
        mat.engine_material_filename("../x", "unity")
    with pytest.raises(mat.MaterialReportError, match="Engine sem mapeamento"):
        mat.engine_material_filename("x", "other")


def test_write_creates_file_atomically_and_returns_path(tmp_path):
    target = tmp_path / "out" / "nested" / "crate.unreal.materials.json"
    written = mat.write_engine_material_json(SCENE, "unreal", target, blender_version="4.2")
    assert written == target.resolve()
    assert json.loads(target.read_text(encoding="utf-8"))["engine"]["id"] == "unreal"
    assert [item.name for item in target.parent.iterdir()] == [target.name]  # sem temporários


def test_write_overwrites_existing_file(tmp_path):
    target = tmp_path / "m.json"
    target.write_text("antigo", encoding="utf-8")
    mat.write_engine_material_json(SCENE, "godot", target)
    assert json.loads(target.read_text(encoding="utf-8"))["engine"]["id"] == "godot"


def test_write_requires_json_extension(tmp_path):
    with pytest.raises(mat.MaterialReportError, match="extensão .json"):
        mat.write_engine_material_json(SCENE, "unity", tmp_path / "m.txt")
    assert list(tmp_path.iterdir()) == []


def test_write_confines_output_to_root_dir(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = mat.write_engine_material_json(SCENE, "unity", "sub/m.json", root_dir=root)
    assert inside == (root / "sub" / "m.json").resolve()
    with pytest.raises(mat.MaterialReportError, match="escaparia"):
        mat.write_engine_material_json(SCENE, "unity", "../escape.json", root_dir=root)
    assert not (tmp_path / "escape.json").exists()


def test_write_invalid_engine_does_not_touch_disk(tmp_path):
    target = tmp_path / "m.json"
    with pytest.raises(mat.MaterialReportError):
        mat.write_engine_material_json(SCENE, "nope", target)
    assert not target.exists()


def test_write_failure_keeps_previous_file_and_cleans_temp(tmp_path, monkeypatch):
    target = tmp_path / "m.json"
    target.write_text("original", encoding="utf-8")

    def broken_replace(src, dst):
        raise PermissionError(13, "negado")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(mat.MaterialExportError, match="Não foi possível gravar"):
        mat.write_engine_material_json(SCENE, "unity", target)
    assert target.read_text(encoding="utf-8") == "original"
    assert [item.name for item in tmp_path.iterdir()] == ["m.json"]


def test_write_failure_when_directory_cannot_be_created(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(mat.MaterialExportError, match="Verifique permissões"):
        mat.write_engine_material_json(SCENE, "unity", blocker / "m.json")
