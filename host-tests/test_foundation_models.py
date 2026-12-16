"""Fundação do núcleo: DTOs de fatos, Budget e RuleOptions (contratos, bordas e erros)."""

import dataclasses
import json
import math

import pytest

from catalog_anchor.core import models
from catalog_anchor.core.models import (
    BUDGET_FIELD_SPECS,
    KNOWN_EXPORT_FORMATS,
    MAX_FILE_SIZE_MB_LIMIT,
    MAX_INT32,
    MAX_MATERIAL_SLOTS,
    MAX_TEXEL_DENSITY_LIMIT,
    MAX_TEXTURE_SIZE_PX_LIMIT,
    NAMING_PRESETS,
    RULE_GROUP_DESCRIPTIONS,
    RULE_GROUPS,
    UNSERIALIZABLE_MARKER_PREFIX,
    Budget,
    BudgetError,
    BudgetFieldSpec,
    CollectionFact,
    CustomPropertyError,
    MaterialFact,
    ModelValidationError,
    ModifierFact,
    ObjectFact,
    RuleOptions,
    RuleOptionsError,
    SceneFacts,
    TextureFact,
    UVFacts,
    is_identifier,
    normalize_custom_properties,
    partition_custom_properties,
    sanitize_custom_properties,
)


class FakeIDGroup:
    """Imita IDPropertyGroup: não é Mapping, mas expõe ``to_dict``."""

    def __init__(self, data):
        self._data = data

    def to_dict(self):
        return dict(self._data)


class FakeIDArray:
    """Imita IDPropertyArray: não é lista, mas expõe ``to_list``."""

    def __init__(self, data):
        self._data = data

    def to_list(self):
        return list(self._data)


def _nested(levels):
    value = "folha"
    for _ in range(levels):
        value = {"n": value}
    return value


# ---------------------------------------------------------------------------
# Constantes e hierarquia de erros
# ---------------------------------------------------------------------------


def test_rule_group_constants_are_consistent():
    declared = {
        value for name, value in vars(models).items()
        if name.startswith("RULE_GROUP_") and name not in {"RULE_GROUP_DESCRIPTIONS"} and isinstance(value, str)
    }
    assert declared == set(RULE_GROUPS) == set(RULE_GROUP_DESCRIPTIONS)
    assert len(RULE_GROUPS) == 14
    assert all(text.strip().endswith(".") for text in RULE_GROUP_DESCRIPTIONS.values())
    assert list(RULE_GROUP_DESCRIPTIONS) == sorted(RULE_GROUP_DESCRIPTIONS)
    with pytest.raises(TypeError):
        RULE_GROUP_DESCRIPTIONS["x"] = "y"  # Mapping somente leitura


def test_named_limits_and_formats():
    assert MAX_INT32 == 2**31 - 1 and MAX_MATERIAL_SLOTS == 2**15 - 1
    assert KNOWN_EXPORT_FORMATS == ("FBX", "GLB", "GLTF", "GLTF_SEPARATE", "OBJ", "USD", "USDZ")
    assert NAMING_PRESETS == ("godot", "unity", "unreal")


def test_error_hierarchy_and_messages():
    for cls in (BudgetError, RuleOptionsError, CustomPropertyError):
        assert issubclass(cls, ModelValidationError) and issubclass(cls, ValueError)
    error = BudgetError(["a falhou", "b falhou"])
    assert error.errors == ("a falhou", "b falhou")
    assert str(error) == "Orçamento inválido: a falhou; b falhou"
    assert str(RuleOptionsError(["x"])).startswith("Opções de regras inválidas: ")
    assert str(CustomPropertyError(["x"])).startswith("Propriedade customizada inválida: ")
    assert str(ModelValidationError(["x"])).startswith("Modelo inválido: ")


@pytest.mark.parametrize("value,expected", [
    ("snake_case", True), ("a", True), ("a1_b2", True), ("", False), ("1a", False), ("Abc", False),
    ("a-b", False), ("ação", False), (None, False), (3, False), ("a b", False),
])
def test_is_identifier(value, expected):
    assert is_identifier(value) is expected


# ---------------------------------------------------------------------------
# Fatos: UVFacts / ModifierFact
# ---------------------------------------------------------------------------


def test_uv_facts_defaults_and_has_metrics():
    uv = UVFacts("UVMap")
    assert all(getattr(uv, f.name) is None for f in dataclasses.fields(uv) if f.name != "layer_name")
    assert uv.has_metrics is False
    assert UVFacts("UVMap", island_count=0).has_metrics is True  # zero medido != não calculado
    assert UVFacts("UVMap", texel_density_px_per_m=512.0, overlap_ratio=0.0).has_metrics is True
    assert [f.name for f in dataclasses.fields(UVFacts)] == [
        "layer_name", "texel_density_px_per_m", "overlap_ratio", "out_of_bounds_ratio", "island_count",
        "texture_size_px", "distortion_ratio",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        uv.layer_name = "x"  # type: ignore[misc]


def test_uv_facts_do_not_validate_domain_values():
    weird = UVFacts("UV", texel_density_px_per_m=-1.0, overlap_ratio=7.0, distortion_ratio=math.nan)
    assert weird.overlap_ratio == 7.0 and math.isnan(weird.distortion_ratio)
    hash(UVFacts("UV", 1.0))


def test_modifier_fact_defaults_and_visibility_mismatch():
    assert ModifierFact("Bevel", "BEVEL") == ModifierFact("Bevel", "BEVEL", True, True)
    assert ModifierFact("Bevel", "BEVEL").visibility_mismatch is False
    assert ModifierFact("Mirror", "MIRROR", show_viewport=True, show_render=False).visibility_mismatch is True
    assert ModifierFact("Mirror", "MIRROR", show_viewport=False, show_render=True).visibility_mismatch is True
    assert ModifierFact("Mirror", "MIRROR", False, False).visibility_mismatch is False


# ---------------------------------------------------------------------------
# Fatos: ObjectFact
# ---------------------------------------------------------------------------


def test_object_fact_new_fields_have_backward_compatible_defaults():
    fact = ObjectFact(name="SM_A", object_type="MESH")
    assert fact.custom_properties == {} and fact.uv_metrics == () and fact.is_convex is None
    assert fact.modifiers == () and fact.shape_key_names == () and fact.tags == ()
    assert fact.is_linked_duplicate is False and fact.rejected_custom_properties == ()
    # construção posicional antiga continua válida
    legacy = ObjectFact("SM_B", "MESH", (1.0, 2.0, 3.0))
    assert legacy.location == (1.0, 2.0, 3.0) and legacy.scale == (1.0, 1.0, 1.0)


def test_object_fact_field_order_keeps_planned_api_names():
    names = [f.name for f in dataclasses.fields(ObjectFact)]
    for planned in ("custom_properties", "uv_metrics", "is_convex", "modifiers", "shape_key_names",
                    "is_linked_duplicate", "tags"):
        assert planned in names
    # novos campos ficam depois dos antigos: nenhum campo antigo mudou de posição
    assert names.index("hidden_render") < names.index("custom_properties") < names.index("tags")
    assert names[-1] == "rejected_custom_properties"
    assert all(f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING
               for f in dataclasses.fields(ObjectFact) if f.name not in {"name", "object_type"})


def test_object_fact_hashable_and_equal_by_value():
    kwargs = dict(name="SM_A", object_type="MESH", custom_properties={"sku": "A-1"},
                  uv_metrics=(UVFacts("UVMap", 512.0),), modifiers=(ModifierFact("M", "MIRROR"),),
                  tags=("prop",), shape_key_names=("Basis",))
    a, b = ObjectFact(**kwargs), ObjectFact(**kwargs)
    assert a == b and hash(a) == hash(b) and len({a, b}) == 1
    assert a != ObjectFact(**{**kwargs, "custom_properties": {"sku": "B"}})
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.name = "x"  # type: ignore[misc]


def test_object_fact_normalizes_sequences_to_tuples():
    fact = ObjectFact(name="SM_A", object_type="MESH", tags=["b", "a"], shape_key_names=["Basis"],
                      uv_metrics=[UVFacts("UVMap")], modifiers=[ModifierFact("M", "BEVEL")])
    assert fact.tags == ("b", "a") and fact.shape_key_names == ("Basis",)
    assert isinstance(fact.uv_metrics, tuple) and isinstance(fact.modifiers, tuple)
    hash(fact)


@pytest.mark.parametrize("field_name,value", [
    ("tags", "abc"), ("tags", 5), ("tags", (1,)), ("shape_key_names", (None,)),
    ("uv_metrics", ("UVMap",)), ("uv_metrics", ModifierFact("M", "X")), ("modifiers", (UVFacts("UV"),)),
    ("rejected_custom_properties", (3,)),
])
def test_object_fact_rejects_wrong_sequence_types(field_name, value):
    with pytest.raises(TypeError, match=field_name):
        ObjectFact(name="SM_A", object_type="MESH", **{field_name: value})


def test_object_fact_uv_metrics_for():
    fact = ObjectFact(name="SM_A", object_type="MESH", uv_metrics=(UVFacts("UVMap", 1.0), UVFacts("Lightmap", 2.0)))
    assert fact.uv_metrics_for("Lightmap").texel_density_px_per_m == 2.0
    assert fact.uv_metrics_for("Outra") is None
    assert ObjectFact(name="SM_B", object_type="MESH").uv_metrics_for("UVMap") is None


def test_object_fact_custom_properties_are_normalized_copied_and_sorted():
    source = {"b": (1, 2), "a": {"z": 1, "y": [True, None]}, "c": FakeIDGroup({"k": FakeIDArray((1.5, 2.5))})}
    fact = ObjectFact(name="SM_A", object_type="MESH", custom_properties=source)
    assert list(fact.custom_properties) == ["a", "b", "c"]
    assert fact.custom_properties["b"] == [1, 2]
    assert fact.custom_properties["c"] == {"k": [1.5, 2.5]}
    assert list(fact.custom_properties["a"]) == ["y", "z"]
    assert fact.rejected_custom_properties == ()
    source["a"]["z"] = 99  # cópia defensiva
    assert fact.custom_properties["a"]["z"] == 1
    assert json.loads(json.dumps(fact.custom_properties)) == fact.custom_properties


def test_object_fact_unserializable_properties_never_break_collection():
    class DatablockPointer:  # imita um ponteiro para ID do Blender
        pass

    fact = ObjectFact(
        name="SM_A", object_type="MESH",
        custom_properties={"ok": 1, "ptr": DatablockPointer(), "nan": math.nan, "inf": [math.inf], "deep": _nested(30),
                           "bytes": b"x", "": "vazio", 7: "num"},
    )
    assert fact.custom_properties["ok"] == 1
    assert fact.custom_properties["ptr"] == f"{UNSERIALIZABLE_MARKER_PREFIX}DatablockPointer>"
    assert fact.custom_properties["nan"] == f"{UNSERIALIZABLE_MARKER_PREFIX}float>"
    assert fact.custom_properties["inf"].startswith(UNSERIALIZABLE_MARKER_PREFIX)
    assert fact.custom_properties["deep"].startswith(UNSERIALIZABLE_MARKER_PREFIX)
    assert "" not in fact.custom_properties and 7 not in fact.custom_properties
    assert fact.rejected_custom_properties == tuple(sorted(
        ["bytes", "deep", "inf", "nan", "ptr", "<chave inválida: ''>", "<chave inválida: 7>"]))
    json.dumps(fact.custom_properties)  # tudo continua serializável


def test_object_fact_replace_preserves_rejections():
    fact = ObjectFact(name="SM_A", object_type="MESH", custom_properties={"ptr": object()})
    updated = dataclasses.replace(fact, tags=("novo",))
    assert updated.rejected_custom_properties == ("ptr",) and updated.tags == ("novo",)
    both = dataclasses.replace(updated, custom_properties={**updated.custom_properties, "nan": math.nan})
    assert both.rejected_custom_properties == ("nan", "ptr")


def test_object_fact_non_mapping_custom_properties_raise():
    with pytest.raises(CustomPropertyError, match="deve ser um dicionário"):
        ObjectFact(name="SM_A", object_type="MESH", custom_properties=[("a", 1)])  # type: ignore[arg-type]


def test_object_fact_none_custom_properties_equals_empty():
    assert ObjectFact(name="SM_A", object_type="MESH", custom_properties=None).custom_properties == {}  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Propriedades customizadas: funções públicas
# ---------------------------------------------------------------------------


def test_normalize_custom_properties_converts_blender_containers():
    result = normalize_custom_properties({"g": FakeIDGroup({"a": 1}), "arr": FakeIDArray([1, 2]), "t": (1, (2, 3))})
    assert result == {"arr": [1, 2], "g": {"a": 1}, "t": [1, [2, 3]]}
    assert normalize_custom_properties(None) == {} and normalize_custom_properties({}) == {}
    assert isinstance(normalize_custom_properties({"flag": True})["flag"], bool)


@pytest.mark.parametrize("values,fragment", [
    ({"x": object()}, "custom_properties.x"),
    ({"x": math.nan}, "NaN"),
    ({"x": [1, math.inf]}, r"custom_properties.x\[1\]"),
    ({"x": {"y": {1, 2}}}, "custom_properties.x.y"),
    ({1: "a"}, "chaves devem ser textos"),
    ({"": "a"}, "chaves devem ser textos"),
])
def test_normalize_custom_properties_strict_errors(values, fragment):
    with pytest.raises(CustomPropertyError, match=fragment):
        normalize_custom_properties(values)


def test_normalize_custom_properties_depth_limit_and_type():
    with pytest.raises(CustomPropertyError, match="excede 16 níveis"):
        normalize_custom_properties({"a": _nested(20)})
    assert normalize_custom_properties({"a": _nested(20)}, max_depth=64)["a"]["n"]["n"]
    with pytest.raises(CustomPropertyError, match="deve ser um dicionário"):
        normalize_custom_properties([1])  # type: ignore[arg-type]


def test_partition_custom_properties_reports_rejections():
    accepted, rejected = partition_custom_properties({"b": 1, "a": "x", "bad": object(), "nan": math.nan, 3: "n"})
    assert accepted == {"a": "x", "b": 1} and rejected == ("3", "bad", "nan")
    assert partition_custom_properties(None) == ({}, ())
    with pytest.raises(CustomPropertyError):
        partition_custom_properties("texto")  # type: ignore[arg-type]


def test_sanitize_custom_properties_contract():
    assert sanitize_custom_properties(None) == ({}, ())
    values, rejected = sanitize_custom_properties({"k": {1, 2}, "n": 1})
    assert values == {"k": f"{UNSERIALIZABLE_MARKER_PREFIX}set>", "n": 1} and rejected == ("k",)
    with pytest.raises(CustomPropertyError):
        sanitize_custom_properties(3)  # type: ignore[arg-type]
    shallow, rejected = sanitize_custom_properties({"a": _nested(3)}, max_depth=2)
    assert rejected == ("a",) and shallow["a"].startswith(UNSERIALIZABLE_MARKER_PREFIX)


# ---------------------------------------------------------------------------
# Fatos: material, textura, coleção e cena
# ---------------------------------------------------------------------------


def test_material_fact_defaults_copy_and_hash():
    pbr = {"metallic": 0.5}
    material = MaterialFact(name="M_A", principled_pbr=pbr, node_group_names=["Grupo"])
    pbr["metallic"] = 1.0
    assert material.principled_pbr == {"metallic": 0.5} and material.node_group_names == ("Grupo",)
    hash(material)
    assert MaterialFact(name="M_B").node_group_names == () and MaterialFact(name="M_B").node_types == ()


@pytest.mark.parametrize("kwargs,fragment", [
    ({"principled_pbr": [("a", 1)]}, "principled_pbr deve ser um dicionário"),
    ({"node_group_names": "Grupo"}, "node_group_names deve ser uma sequência"),
    ({"node_group_names": (1,)}, r"node_group_names\[0\] deve ser str"),
])
def test_material_fact_type_errors(kwargs, fragment):
    with pytest.raises(TypeError, match=fragment):
        MaterialFact(name="M_A", **kwargs)


def test_scene_facts_defaults_hash_and_source_path():
    scene = SceneFacts()
    assert scene.source_blend_path == "" and scene.objects == () and scene.unit_scale == 1.0
    full = SceneFacts(
        objects=(ObjectFact(name="SM_A", object_type="MESH"),), materials=(MaterialFact(name="M_A"),),
        textures=(TextureFact(name="T", image_name="t.png"),), collections=(CollectionFact(name="Assets"),),
        source_blend_path="C:/p/cena.blend",
    )
    hash(full)
    assert dataclasses.replace(full, objects=()).source_blend_path == "C:/p/cena.blend"
    assert [f.name for f in dataclasses.fields(SceneFacts)][-1] == "source_blend_path"


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


def test_budget_default_is_empty_and_field_names_follow_specs():
    assert Budget().is_empty and Budget().to_dict() == {}
    assert Budget.field_names() == tuple(BUDGET_FIELD_SPECS) == tuple(f.name for f in dataclasses.fields(Budget))
    assert Budget.field_names() == (
        "max_triangles", "max_materials", "max_texture_size_px", "max_file_size_mb", "max_uv_overlap_ratio",
        "min_texel_density_px_per_m", "max_texel_density_px_per_m", "max_lod_ratio",
    )
    assert not Budget(max_lod_ratio=0.5).is_empty


@pytest.mark.parametrize("field_name,value", [
    ("max_triangles", 1), ("max_triangles", MAX_INT32), ("max_materials", 1), ("max_materials", MAX_MATERIAL_SLOTS),
    ("max_texture_size_px", 1), ("max_texture_size_px", MAX_TEXTURE_SIZE_PX_LIMIT),
    ("max_file_size_mb", 0.001), ("max_file_size_mb", MAX_FILE_SIZE_MB_LIMIT), ("max_file_size_mb", 5),
    ("max_uv_overlap_ratio", 0), ("max_uv_overlap_ratio", 1), ("max_uv_overlap_ratio", 0.5),
    ("min_texel_density_px_per_m", 1e-6), ("max_texel_density_px_per_m", MAX_TEXEL_DENSITY_LIMIT),
    ("max_lod_ratio", 1), ("max_lod_ratio", 0.01),
])
def test_budget_accepts_boundary_values(field_name, value):
    budget = Budget(**{field_name: value})
    assert getattr(budget, field_name) == value
    assert budget.to_dict() == {field_name: getattr(budget, field_name)}
    json.dumps(budget.to_dict())


@pytest.mark.parametrize("field_name,value,fragment", [
    ("max_triangles", 0, "deve estar em"), ("max_triangles", -5, "deve estar em"),
    ("max_triangles", MAX_INT32 + 1, "deve estar em"), ("max_triangles", 1.5, "um inteiro"),
    ("max_triangles", 100.0, "um inteiro"), ("max_triangles", "100", "um inteiro"), ("max_triangles", True, "um inteiro"),
    ("max_materials", 0, "deve estar em"), ("max_materials", MAX_MATERIAL_SLOTS + 1, "deve estar em"),
    ("max_texture_size_px", 0, "deve estar em"), ("max_texture_size_px", MAX_TEXTURE_SIZE_PX_LIMIT + 1, "deve estar em"),
    ("max_file_size_mb", 0, "deve estar em"), ("max_file_size_mb", -1.0, "deve estar em"),
    ("max_file_size_mb", math.nan, "finito"), ("max_file_size_mb", math.inf, "finito"),
    ("max_file_size_mb", "5", "um número"), ("max_file_size_mb", False, "um número"),
    ("max_uv_overlap_ratio", -0.1, "deve estar em"), ("max_uv_overlap_ratio", 1.01, "deve estar em"),
    ("min_texel_density_px_per_m", 0, "deve estar em"), ("max_texel_density_px_per_m", MAX_TEXEL_DENSITY_LIMIT * 2, "deve estar em"),
    ("max_lod_ratio", 0.0, "deve estar em"), ("max_lod_ratio", 1.5, "deve estar em"),
])
def test_budget_rejects_invalid_values_with_actionable_message(field_name, value, fragment):
    with pytest.raises(BudgetError, match=fragment) as info:
        Budget(**{field_name: value})
    assert field_name in str(info.value) and info.value.errors


def test_budget_collects_all_errors_at_once():
    with pytest.raises(BudgetError) as info:
        Budget(max_triangles=0, max_materials=-1, max_lod_ratio=3.0)
    assert len(info.value.errors) == 3


def test_budget_texel_density_ordering_is_enforced():
    Budget(min_texel_density_px_per_m=10.0, max_texel_density_px_per_m=10.0)
    with pytest.raises(BudgetError, match="min_texel_density_px_per_m .* maior que"):
        Budget(min_texel_density_px_per_m=10.0, max_texel_density_px_per_m=5.0)
    Budget(min_texel_density_px_per_m=10.0)  # sozinho não conflita
    Budget(max_texel_density_px_per_m=5.0)


def test_budget_float_fields_are_normalized_and_deterministic():
    budget = Budget(max_file_size_mb=5, max_uv_overlap_ratio=1, max_lod_ratio=1, max_triangles=7)
    assert type(budget.max_file_size_mb) is float and type(budget.max_uv_overlap_ratio) is float
    assert type(budget.max_triangles) is int
    assert json.dumps(budget.to_dict()) == '{"max_triangles": 7, "max_file_size_mb": 5.0, "max_uv_overlap_ratio": 1.0, "max_lod_ratio": 1.0}'
    assert Budget(max_file_size_mb=5) == Budget(max_file_size_mb=5.0) and hash(Budget(max_file_size_mb=5)) == hash(Budget(max_file_size_mb=5.0))


def test_budget_merged_without_and_from_mapping():
    base = Budget(max_triangles=1000, max_materials=2)
    merged = base.merged(Budget(max_materials=4, max_lod_ratio=0.5))
    assert merged.to_dict() == {"max_triangles": 1000, "max_materials": 4, "max_lod_ratio": 0.5}
    assert base.merged(None) is base and base.merged(Budget()) == base
    assert base.without(["max_materials"]).to_dict() == {"max_triangles": 1000}
    assert base.without(()) == base
    with pytest.raises(BudgetError, match="desconhecidos: nada"):
        base.without(["nada"])
    assert Budget.from_mapping({"max_file_size_mb": 5}).max_file_size_mb == 5.0
    assert Budget.from_mapping({}) == Budget()
    with pytest.raises(BudgetError, match="desconhecidos: max_tris"):
        Budget.from_mapping({"max_tris": 1})
    with pytest.raises(BudgetError, match="max_triangles"):
        Budget.from_mapping({"max_triangles": 0})


def test_budget_merged_detects_inconsistent_combination():
    low = Budget(min_texel_density_px_per_m=500.0)
    with pytest.raises(BudgetError, match="maior que"):
        low.merged(Budget(max_texel_density_px_per_m=100.0))


def test_budget_validation_errors_prefix_unknown_and_none_values():
    errors = Budget.validation_errors({"max_triangles": 0, "zzz": 1, "aaa": 2, "max_materials": None}, prefix="budget.")
    assert errors[0].startswith("budget.aaa não é um campo de orçamento reconhecido")
    assert errors[1].startswith("budget.zzz")
    assert any(item.startswith("budget.max_triangles deve estar em [1,") for item in errors)
    assert not any(item.startswith("budget.max_materials") for item in errors)
    assert Budget.validation_errors({}) == []
    both = Budget.validation_errors({"min_texel_density_px_per_m": 9, "max_texel_density_px_per_m": 1}, prefix="b.")
    assert both == ["b.min_texel_density_px_per_m (9) é maior que b.max_texel_density_px_per_m (1)."]
    assert Budget.validation_errors({"min_texel_density_px_per_m": "x", "max_texel_density_px_per_m": 1})  # sem TypeError


def test_budget_field_specs_are_complete_and_documented():
    assert all(isinstance(spec, BudgetFieldSpec) and spec.description.endswith(".") for spec in BUDGET_FIELD_SPECS.values())
    assert BUDGET_FIELD_SPECS["max_triangles"].range_text() == f"[1, {MAX_INT32}]"
    assert BUDGET_FIELD_SPECS["max_file_size_mb"].range_text() == "(0, 1048576]"
    assert BUDGET_FIELD_SPECS["max_uv_overlap_ratio"].range_text() == "[0, 1]"
    assert BUDGET_FIELD_SPECS["max_lod_ratio"].range_text() == "(0, 1]"
    spec = BUDGET_FIELD_SPECS["max_triangles"]
    assert spec.error_for(10) is None and spec.error_for(0, "rótulo").startswith("rótulo deve estar em")
    with pytest.raises(TypeError):
        BUDGET_FIELD_SPECS["novo"] = spec  # type: ignore[index]


def test_budget_is_frozen_and_hashable():
    budget = Budget(max_triangles=10)
    with pytest.raises(dataclasses.FrozenInstanceError):
        budget.max_triangles = 5  # type: ignore[misc]
    assert {budget, Budget(max_triangles=10)} == {budget}


# ---------------------------------------------------------------------------
# RuleOptions
# ---------------------------------------------------------------------------


def test_rule_options_defaults():
    options = RuleOptions()
    assert options.budget is None and options.enabled_groups == RULE_GROUPS
    assert options.uv_distortion_check is False and options.cad_source is False
    assert options.deep_topology_limit is None and options.export_format is None and options.naming_preset is None
    assert options.inherit_profile_budget is True and options.disabled_groups == frozenset()
    assert [f.name for f in dataclasses.fields(RuleOptions)][:7] == [
        "budget", "enabled_groups", "uv_distortion_check", "deep_topology_limit", "export_format", "cad_source",
        "naming_preset",
    ]
    hash(options)
    with pytest.raises(dataclasses.FrozenInstanceError):
        options.cad_source = True  # type: ignore[misc]


def test_rule_options_group_normalization():
    custom = RuleOptions(enabled_groups=["uv", "budget", "uv"])
    assert custom.enabled_groups == frozenset({"uv", "budget"}) and isinstance(custom.enabled_groups, frozenset)
    assert RuleOptions(enabled_groups=("lod",)).enabled_groups == frozenset({"lod"})
    assert RuleOptions(enabled_groups=()).enabled_groups == frozenset()
    assert RuleOptions(enabled_groups=custom.enabled_groups).disabled_groups == RULE_GROUPS - {"uv", "budget"}
    assert custom.is_group_enabled("uv") and not custom.is_group_enabled("lod")


@pytest.mark.parametrize("groups,fragment", [
    ("uv", "não um texto isolado"), (b"uv", "não um texto isolado"), (5, "não um texto isolado"),
    (["uv", "xyz"], "grupos desconhecidos: xyz"), ([1, "uv"], "itens não textuais"), ([None], "itens não textuais"),
])
def test_rule_options_rejects_invalid_groups(groups, fragment):
    with pytest.raises(RuleOptionsError, match=fragment):
        RuleOptions(enabled_groups=groups)


@pytest.mark.parametrize("field_name", ["uv_distortion_check", "cad_source", "inherit_profile_budget"])
@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_rule_options_booleans_must_be_bool(field_name, value):
    with pytest.raises(RuleOptionsError, match=f"{field_name} deve ser booleano"):
        RuleOptions(**{field_name: value})


@pytest.mark.parametrize("limit", [0, 1, 200_000, MAX_INT32, None])
def test_rule_options_deep_topology_limit_accepts(limit):
    assert RuleOptions(deep_topology_limit=limit).deep_topology_limit == limit


@pytest.mark.parametrize("limit", [-1, MAX_INT32 + 1, 1.5, "10", True])
def test_rule_options_deep_topology_limit_rejects(limit):
    with pytest.raises(RuleOptionsError, match="deep_topology_limit"):
        RuleOptions(deep_topology_limit=limit)


@pytest.mark.parametrize("raw,expected", [(" glb ", "GLB"), ("fbx", "FBX"), ("Gltf_Separate", "GLTF_SEPARATE"), ("", None), ("  ", None), (None, None)])
def test_rule_options_export_format_normalization(raw, expected):
    assert RuleOptions(export_format=raw).export_format == expected


@pytest.mark.parametrize("raw", ["stl", "FBX2", 5, ["GLB"]])
def test_rule_options_export_format_rejects(raw):
    with pytest.raises(RuleOptionsError, match="export_format"):
        RuleOptions(export_format=raw)


@pytest.mark.parametrize("raw,expected", [("Godot", "godot"), (" UNREAL ", "unreal"), ("", None), (None, None), ("unity", "unity")])
def test_rule_options_naming_preset_normalization(raw, expected):
    assert RuleOptions(naming_preset=raw).naming_preset == expected


@pytest.mark.parametrize("raw", ["cryengine", 3])
def test_rule_options_naming_preset_rejects(raw):
    with pytest.raises(RuleOptionsError, match="naming_preset"):
        RuleOptions(naming_preset=raw)


def test_rule_options_budget_type_and_error_aggregation():
    with pytest.raises(RuleOptionsError, match="budget deve ser Budget ou None"):
        RuleOptions(budget={"max_triangles": 1})  # type: ignore[arg-type]
    with pytest.raises(RuleOptionsError) as info:
        RuleOptions(budget=3, enabled_groups=["zzz"], cad_source="x", deep_topology_limit=-3,  # type: ignore[arg-type]
                    export_format="stl", naming_preset="x")
    assert len(info.value.errors) == 6
    assert RuleOptions(budget=Budget(max_triangles=5)).budget.max_triangles == 5


def test_rule_options_is_group_enabled_rejects_typos():
    with pytest.raises(RuleOptionsError, match="Grupo de regras desconhecido: 'uvs'"):
        RuleOptions().is_group_enabled("uvs")


def test_rule_options_with_groups():
    base = RuleOptions(enabled_groups=["uv"])
    assert base.with_groups(enable=["lod"]).enabled_groups == frozenset({"uv", "lod"})
    assert base.with_groups(enable="lod").enabled_groups == frozenset({"uv", "lod"})
    assert base.with_groups(disable=["uv"]).enabled_groups == frozenset()
    assert base.with_groups(disable="uv").enabled_groups == frozenset()
    assert base.with_groups(enable=["lod"], disable=["lod"]).enabled_groups == frozenset({"uv"})  # disable vence
    assert base.with_groups() == base and base.enabled_groups == frozenset({"uv"})  # original intacto
    with pytest.raises(RuleOptionsError, match="desconhecidos: abc"):
        base.with_groups(enable=["abc"])


def test_rule_options_dict_round_trip_is_json_safe():
    options = RuleOptions(
        budget=Budget(max_triangles=5000, max_file_size_mb=3, min_texel_density_px_per_m=64.0),
        enabled_groups=["uv", "budget"], uv_distortion_check=True, deep_topology_limit=0, export_format="glb",
        cad_source=True, naming_preset="unreal", inherit_profile_budget=False,
    )
    payload = options.to_dict()
    assert payload["enabled_groups"] == ["budget", "uv"]
    assert json.loads(json.dumps(payload)) == payload
    assert RuleOptions.from_dict(payload) == options
    assert RuleOptions.from_dict(json.loads(json.dumps(payload))) == options
    assert RuleOptions().to_dict()["budget"] is None
    assert RuleOptions.from_dict({}) == RuleOptions()
    assert RuleOptions.from_dict({"enabled_groups": ("uv",)}).enabled_groups == frozenset({"uv"})


@pytest.mark.parametrize("data,exception,fragment", [
    ([("budget", None)], RuleOptionsError, "Esperado um dicionário"),
    ({"budgett": None}, RuleOptionsError, "Chaves desconhecidas: budgett"),
    ({"budget": {"max_tris": 1}}, BudgetError, "desconhecidos"),
    ({"enabled_groups": ["nada"]}, RuleOptionsError, "grupos desconhecidos"),
    ({"export_format": "stl"}, RuleOptionsError, "export_format"),
])
def test_rule_options_from_dict_errors(data, exception, fragment):
    with pytest.raises(exception, match=fragment):
        RuleOptions.from_dict(data)
