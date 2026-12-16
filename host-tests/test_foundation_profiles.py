"""Fundação do núcleo: perfis de destino, orçamentos de referência e convenções de eixos."""

import dataclasses
import json
import types

import pytest

from catalog_anchor.core import models, profiles
from catalog_anchor.core.models import KNOWN_EXPORT_FORMATS, Budget, BudgetError
from catalog_anchor.core.profiles import (
    GENERIC_PROFILE,
    GLTF_FORMATS,
    MOBILE_BUDGET,
    PROFILES,
    USD_FORMATS,
    WEB_PRODUCT_BUDGET,
    ProfileError,
    TargetProfile,
    UnknownProfileError,
    available_profiles,
    get_profile,
)


def _profile(**overrides):
    values = dict(id="custom", label="Custom", default_format="GLB", supported_formats=("GLB", "FBX"))
    values.update(overrides)
    return TargetProfile(**values)


def _is_power_of_two(value):
    return value > 0 and value & (value - 1) == 0


# ---------------------------------------------------------------------------
# Registro de perfis
# ---------------------------------------------------------------------------


def test_registry_contains_engine_and_platform_profiles():
    assert set(PROFILES) == {"unreal", "unity", "godot", "web", "mobile", "web_product"}
    assert available_profiles() == tuple(sorted(PROFILES))
    assert "generic" not in PROFILES  # neutro, nunca selecionável pela UI


@pytest.mark.parametrize("key", sorted(PROFILES))
def test_every_registered_profile_is_consistent(key):
    profile = PROFILES[key]
    assert profile.id == key and profile.label.strip()
    assert set(profile.supported_formats) <= set(KNOWN_EXPORT_FORMATS)
    assert profile.default_format in profile.supported_formats
    assert profile.notes and all(note.strip() for note in profile.notes)
    assert get_profile(key) is profile
    for fmt in profile.supported_formats:
        forward, up = profile.axes_for_format(fmt)
        assert forward.lstrip("+-") != up.lstrip("+-")
    payload = profile.to_dict()
    assert json.loads(json.dumps(payload)) == payload
    assert payload["id"] == key and payload["default_format"] == profile.default_format


def test_get_profile_accepts_ids_case_insensitively_and_enum_like_values():
    assert get_profile("GODOT") is PROFILES["godot"]
    assert get_profile("  unity ") is PROFILES["unity"]
    assert get_profile(types.SimpleNamespace(value="Unreal")) is PROFILES["unreal"]


@pytest.mark.parametrize("target", ["", "blender", None, 3, "web product"])
def test_get_profile_unknown_is_actionable(target):
    with pytest.raises(UnknownProfileError, match="Destino não suportado") as info:
        get_profile(target)
    assert "válidos: godot, mobile, unity, unreal, web, web_product" in str(info.value)
    assert isinstance(info.value, ValueError) and isinstance(info.value, ProfileError)


def test_budget_types_are_reexported_not_copied():
    assert profiles.Budget is models.Budget and profiles.RuleOptions is models.RuleOptions
    assert profiles.RULE_GROUPS is models.RULE_GROUPS


# ---------------------------------------------------------------------------
# Perfis mobile e web_product
# ---------------------------------------------------------------------------


def test_mobile_profile_has_conservative_budget_and_technical_notes():
    mobile = get_profile("mobile")
    assert mobile.budget is MOBILE_BUDGET
    assert mobile.default_format == "GLB" and set(mobile.supported_formats) == {"GLB", "GLTF", "FBX"}
    budget = mobile.budget
    assert budget.max_triangles <= 20_000 and budget.max_materials <= 4
    assert budget.max_texture_size_px <= 1024 and _is_power_of_two(budget.max_texture_size_px)
    assert budget.max_file_size_mb <= 10 and budget.max_lod_ratio <= 0.5
    assert 0 < budget.min_texel_density_px_per_m < budget.max_texel_density_px_per_m
    text = " ".join(mobile.notes)
    for term in ("65.535", "ASTC", "KTX2", "KHR_texture_basisu", "draco", "meshopt", "draw call", "4 influências"):
        assert term in text, term
    assert "nunca os embute" in text  # compressão é opcional e externa


def test_web_product_profile_is_single_glb_without_game_features():
    web = get_profile("web_product")
    assert web.budget is WEB_PRODUCT_BUDGET
    assert web.supported_formats == ("GLB",) and web.default_format == "GLB"
    assert not (web.supports_sockets or web.supports_collisions or web.supports_lods)
    assert web.budget.max_triangles == 100_000 and web.budget.max_texture_size_px == 2048
    assert web.budget.max_file_size_mb == 15.0 and web.budget.max_lod_ratio is None
    text = " ".join(web.notes)
    for term in ("KHR_materials_", "KHR_materials_variants", "Draco", "meshopt", "KTX2", "glTF Validator", "extensionsRequired"):
        assert term in text, term


def test_web_profile_has_no_budget_and_engine_profiles_declare_versions():
    assert get_profile("web").budget is None
    for key in ("unreal", "unity", "godot"):
        assert PROFILES[key].engine_versions and PROFILES[key].budget is None


def test_reference_budgets_are_ordered_realistically():
    assert MOBILE_BUDGET.max_triangles < WEB_PRODUCT_BUDGET.max_triangles
    assert MOBILE_BUDGET.max_texture_size_px < WEB_PRODUCT_BUDGET.max_texture_size_px
    assert MOBILE_BUDGET.max_file_size_mb < WEB_PRODUCT_BUDGET.max_file_size_mb
    assert MOBILE_BUDGET.max_materials < WEB_PRODUCT_BUDGET.max_materials


# ---------------------------------------------------------------------------
# Validação do construtor
# ---------------------------------------------------------------------------


def test_minimal_profile_defaults():
    profile = _profile()
    assert profile.fbx_axis_forward == "-Z" and profile.fbx_axis_up == "Y"
    assert profile.gltf_axis_forward == "+Z" and profile.gltf_axis_up == "+Y"
    assert profile.budget is None and profile.engine_versions == () and profile.notes == ()
    assert profile.supports_sockets and profile.supports_collisions and profile.supports_lods and profile.supports_animations
    assert profile.minimum_uv_layers == 1 and profile.unit_name == "meter"
    with pytest.raises(dataclasses.FrozenInstanceError):
        profile.label = "x"  # type: ignore[misc]
    hash(profile)


def test_formats_are_normalized_to_uppercase():
    profile = _profile(supported_formats=["glb", " fbx "], default_format="  fbx ")
    assert profile.supported_formats == ("GLB", "FBX") and profile.default_format == "FBX"
    assert profile.supports_format("glb") and profile.supports_format(" FBX ") and not profile.supports_format("obj")


@pytest.mark.parametrize("overrides,fragment", [
    ({"id": "Custom"}, "id deve ser snake_case"),
    ({"id": ""}, "id deve ser snake_case"),
    ({"id": "1abc"}, "id deve ser snake_case"),
    ({"label": "  "}, "label deve ser um texto não vazio"),
    ({"label": 3}, "label deve ser um texto não vazio"),
    ({"supported_formats": "GLB"}, "não um texto isolado"),
    ({"supported_formats": ()}, "não pode ser vazio"),
    ({"supported_formats": ("GLB", "STL")}, "formatos desconhecidos: STL"),
    ({"supported_formats": ("GLB", "glb")}, "formatos repetidos"),
    ({"default_format": "OBJ"}, "default_format 'OBJ' não está em supported_formats"),
    ({"fbx_axis_forward": "W"}, "FBX forward deve ser um eixo"),
    ({"fbx_axis_up": 3}, "FBX up deve ser um eixo"),
    ({"fbx_axis_forward": "-Z", "fbx_axis_up": "Z"}, "forward \\(-Z\\) e up \\(Z\\) não podem usar o mesmo eixo"),
    ({"gltf_axis_forward": "+Y", "gltf_axis_up": "-Y"}, "glTF: forward"),
    ({"obj_axis_forward": "Q"}, "OBJ forward"),
    ({"usd_axis_up": "-Y"}, "USD: forward"),
    ({"supports_sockets": 1}, "supports_sockets deve ser booleano"),
    ({"supports_collisions": None}, "supports_collisions deve ser booleano"),
    ({"supports_lods": "sim"}, "supports_lods deve ser booleano"),
    ({"supports_animations": 0}, "supports_animations deve ser booleano"),
    ({"minimum_uv_layers": -1}, r"minimum_uv_layers deve ser um inteiro em \[0, 8\]"),
    ({"minimum_uv_layers": 9}, "minimum_uv_layers"),
    ({"minimum_uv_layers": True}, "minimum_uv_layers"),
    ({"minimum_uv_layers": 1.0}, "minimum_uv_layers"),
    ({"notes": "texto"}, "notes deve ser uma tupla de textos"),
    ({"notes": ("ok", " ")}, "notes contém itens vazios ou não textuais"),
    ({"engine_dependencies": (1,)}, "engine_dependencies contém itens"),
    ({"engine_versions": ("5.x",)}, "engine_versions deve conter versões numéricas"),
    ({"engine_versions": ("",)}, "engine_versions contém itens"),
    ({"budget": {"max_triangles": 1}}, "budget deve ser Budget ou None"),
])
def test_profile_constructor_rejects_invalid_values(overrides, fragment):
    with pytest.raises(ProfileError, match=fragment) as info:
        _profile(**overrides)
    assert isinstance(info.value, ValueError) and info.value.errors


def test_profile_constructor_reports_every_problem_at_once():
    with pytest.raises(ProfileError) as info:
        _profile(id="Bad", label="", supported_formats=("XYZ",), minimum_uv_layers=99, engine_versions=("a",))
    assert len(info.value.errors) >= 5


# ---------------------------------------------------------------------------
# Consultas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fmt,expected", [
    ("FBX", ("-Z", "Y")), ("fbx", ("-Z", "Y")), ("GLB", ("+Z", "+Y")), ("GLTF", ("+Z", "+Y")),
    ("GLTF_SEPARATE", ("+Z", "+Y")), (" glb ", ("+Z", "+Y")), ("OBJ", ("-Z", "Y")), ("USD", ("-Y", "Z")),
    ("USDZ", ("-Y", "Z")),
])
def test_axes_for_format_defaults(fmt, expected):
    assert GENERIC_PROFILE.axes_for_format(fmt) == expected


def test_axes_for_format_uses_profile_overrides_per_family():
    profile = _profile(fbx_axis_forward="Y", fbx_axis_up="Z", obj_axis_forward="Z", obj_axis_up="-Y",
                       usd_axis_forward="X", usd_axis_up="Y", gltf_axis_forward="-Z", gltf_axis_up="Y")
    assert profile.axes_for_format("FBX") == ("Y", "Z")
    assert profile.axes_for_format("OBJ") == ("Z", "-Y")
    assert profile.axes_for_format("USDZ") == ("X", "Y")
    assert profile.axes_for_format("GLTF_SEPARATE") == ("-Z", "Y")
    assert (profile.forward_axis, profile.up_axis) == ("Y", "Z")  # aliases legados significam FBX


def test_axes_family_sets_cover_every_known_format():
    covered = {"FBX", "OBJ"} | set(GLTF_FORMATS) | set(USD_FORMATS)
    assert covered == set(KNOWN_EXPORT_FORMATS)


@pytest.mark.parametrize("fmt", ["USDA", "usdc", " USDC "])
def test_axes_for_usd_encodings_follow_usd_family(fmt):
    """Regressão (Blender real): ``exporter_id='usd'`` com USDA/USDC falhava em ``axes_for_format``."""
    assert GENERIC_PROFILE.axes_for_format(fmt) == GENERIC_PROFILE.axes_for_format("USD")
    profile = _profile(usd_axis_forward="X", usd_axis_up="Y")
    assert profile.axes_for_format(fmt) == ("X", "Y")


@pytest.mark.parametrize("fmt", ["STL", "", "3DS", None])
def test_axes_for_unknown_format_raises(fmt):
    with pytest.raises(ProfileError, match="Formato sem convenção de eixos definida"):
        GENERIC_PROFILE.axes_for_format(fmt)


@pytest.mark.parametrize("version,expected", [
    ("4.3", True), ("4.3.1", True), ("v4.3.1", True), (" V4.4 ", True), ("4.30", False), ("4.2", True),
    ("3.5", False), ("4", False), ("", False), ("4.3beta", False),
])
def test_supports_engine_version_matches_by_component_prefix(version, expected):
    assert get_profile("godot").supports_engine_version(version) is expected


def test_supports_engine_version_unity_style_and_undeclared():
    unity = get_profile("unity")
    assert unity.supports_engine_version("2022.3.10f1") is True
    assert unity.supports_engine_version("6000.0.23f1") is True
    assert unity.supports_engine_version("2022.31") is False
    assert unity.supports_engine_version("2021.3") is False
    assert get_profile("web").supports_engine_version("1.0") is None


def test_with_budget_returns_new_profile_without_mutating_registry():
    original = get_profile("mobile")
    stripped = original.with_budget(None)
    assert stripped.budget is None and original.budget is MOBILE_BUDGET and stripped.id == "mobile"
    custom = original.with_budget(Budget(max_triangles=1))
    assert custom.budget.max_triangles == 1 and PROFILES["mobile"].budget is MOBILE_BUDGET
    with pytest.raises(ProfileError, match="budget deve ser Budget"):
        original.with_budget("x")  # type: ignore[arg-type]


def test_to_dict_contents_are_stable_and_complete():
    payload = get_profile("mobile").to_dict()
    assert list(payload["axes"]) == ["FBX", "GLB", "OBJ", "USD"]
    assert payload["budget"] == MOBILE_BUDGET.to_dict() and payload["supported_formats"] == ["GLB", "GLTF", "FBX"]
    assert get_profile("web").to_dict()["budget"] is None
    assert payload["engine_versions"] == [] and get_profile("unreal").to_dict()["engine_versions"] == ["5.3", "5.4", "5.5"]


def test_reference_budget_objects_are_valid_budgets():
    for budget in (MOBILE_BUDGET, WEB_PRODUCT_BUDGET):
        assert Budget.from_mapping(budget.to_dict()) == budget
    with pytest.raises(BudgetError):
        MOBILE_BUDGET.merged(Budget(max_texel_density_px_per_m=1.0))
