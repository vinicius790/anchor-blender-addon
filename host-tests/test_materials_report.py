"""Testes do relatório de materiais (bloco ``materials`` do manifesto 3.1) — P2-15."""

from __future__ import annotations

import json
import math
import random

import pytest

from catalog_anchor.core import materials as mat
from catalog_anchor.core.models import MaterialFact, ModelValidationError, SceneFacts
from catalog_anchor.core.report import Issue, IssueLevel


def full_pbr(**overrides):
    values = {
        "base_color": (0.8, 0.2, 0.1, 1.0),
        "metallic": 0.25,
        "roughness": 0.5,
        "alpha": 1.0,
        "emission_color": (0.0, 0.0, 0.0, 1.0),
        "emission_strength": 0.0,
        "normal_strength": 1.0,
    }
    values.update(overrides)
    return values


def report_of(**kwargs):
    entries = mat.build_material_report([MaterialFact("Mat", principled_pbr=full_pbr(**kwargs))])
    assert len(entries) == 1
    return entries[0]


def codes(entry):
    return [text.split(":", 1)[0] for text in entry["warnings"]]


class FakeArray:
    """Imita ``bpy_prop_array``/``mathutils.Color``: iterável, não é list/tuple."""

    def __init__(self, *items):
        self._items = items

    def __iter__(self):
        return iter(self._items)


# --------------------------------------------------------------------------- formato


def test_constant_material_has_manifest_shape():
    entry = report_of()
    assert list(entry) == ["name", "values", "evaluation", "warnings"]
    assert entry["name"] == "Mat"
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT
    assert entry["warnings"] == []
    assert list(entry["values"]) == list(mat.CORE_CHANNELS)
    assert entry["values"]["base_color"] == [0.8, 0.2, 0.1, 1.0]
    assert entry["values"]["metallic"] == 0.25
    json.dumps(entry, allow_nan=False)  # estritamente serializável


def test_core_channels_are_always_present_even_when_not_collected():
    entry = mat.build_material_report([MaterialFact("OnlyRough", principled_pbr={"roughness": 0.3})])[0]
    assert set(entry["values"]) == set(mat.CORE_CHANNELS)
    assert entry["values"]["roughness"] == 0.3
    assert entry["values"]["metallic"] is None
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT


def test_extra_channels_published_only_when_collected():
    entry = report_of(ior=1.45, specular_ior_level=0.5)
    assert entry["values"]["ior"] == 1.45
    assert "transmission_weight" not in entry["values"]
    assert set(mat.EXTRA_CHANNELS) >= {"ior", "specular_ior_level", "transmission_weight", "coat_weight"}


def test_floats_rounded_and_negative_zero_normalized():
    entry = report_of(roughness=0.123456789, metallic=-0.0)
    assert entry["values"]["roughness"] == 0.123457
    assert math.copysign(1.0, entry["values"]["metallic"]) == 1.0


def test_rgb_color_gets_opaque_alpha():
    entry = report_of(base_color=(0.1, 0.2, 0.3))
    assert entry["values"]["base_color"] == [0.1, 0.2, 0.3, 1.0]


def test_array_like_inputs_are_accepted():
    entry = report_of(base_color=FakeArray(0.5, 0.5, 0.5, 1.0), roughness=FakeArray(0.4))
    assert entry["values"]["base_color"] == [0.5, 0.5, 0.5, 1.0]
    assert entry["values"]["roughness"] == 0.4
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT


def test_hdr_emission_color_and_strength_are_not_capped_to_one():
    entry = report_of(emission_color=(4.0, 2.0, 1.0, 1.0), emission_strength=25.0)
    assert entry["values"]["emission_color"] == [4.0, 2.0, 1.0, 1.0]
    assert entry["values"]["emission_strength"] == 25.0
    assert entry["warnings"] == []


# --------------------------------------------------------------------------- sockets ligados


def test_linked_socket_marks_not_evaluated_with_warning():
    entry = report_of(base_color={"is_linked": True, "default_value": (0.8, 0.8, 0.8, 1.0)})
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert entry["values"]["base_color"] is None  # nunca publica o padrão do socket como valor
    assert codes(entry) == [mat.W_CHANNEL_LINKED]
    assert "Base Color" in entry["warnings"][0]


def test_linked_inputs_metadata_list_marks_channels():
    entry = report_of(linked_inputs=["Roughness", "Metallic"], roughness=0.9)
    assert entry["values"]["roughness"] is None
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert codes(entry).count(mat.W_CHANNEL_LINKED) == 2


def test_linked_metadata_with_unknown_entry_is_reported_as_ignored():
    entry = report_of(linked=["Roughness", "Subsurface Weight"])
    assert mat.W_CHANNEL_IGNORED in codes(entry)
    assert any("Subsurface Weight" in text for text in entry["warnings"])


def test_normal_socket_linked_without_strength_flags_normal_strength():
    pbr = full_pbr(normal=True)
    del pbr["normal_strength"]
    entry = mat.build_material_report([MaterialFact("N", principled_pbr=pbr)])[0]
    assert entry["values"]["normal_strength"] is None
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert codes(entry) == [mat.W_CHANNEL_LINKED]


def test_normal_socket_linked_with_collected_strength_keeps_value():
    entry = report_of(normal=True, normal_strength=0.7)
    assert entry["values"]["normal_strength"] == 0.7
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT


def test_mapping_form_with_value_and_not_linked_is_constant():
    entry = report_of(metallic={"value": 1.0, "is_linked": False})
    assert entry["values"]["metallic"] == 1.0
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT


def test_mapping_without_value_is_invalid():
    entry = report_of(metallic={"is_linked": False})
    assert entry["values"]["metallic"] is None
    assert mat.W_VALUE_INVALID in codes(entry)
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED


def test_non_boolean_link_flag_is_invalid():
    entry = report_of(metallic={"value": 0.5, "is_linked": "sim"})
    assert entry["values"]["metallic"] is None
    assert codes(entry) == [mat.W_VALUE_INVALID]


# --------------------------------------------------------------------------- nomes de socket


@pytest.mark.parametrize(
    "key, channel",
    [
        ("Base Color", "base_color"),
        ("base-color", "base_color"),
        ("Emission", "emission_color"),
        ("Emission Color", "emission_color"),
        ("Emission Strength", "emission_strength"),
        ("Specular", "specular_ior_level"),
        ("Specular IOR Level", "specular_ior_level"),
        ("Transmission", "transmission_weight"),
        ("Clearcoat", "coat_weight"),
        ("Coat", "coat_weight"),
        ("IOR", "ior"),
    ],
)
def test_socket_and_legacy_names_map_to_canonical_channel(key, channel):
    spec = mat.CHANNELS[channel]
    scalar = max(0.5, spec.minimum)
    value = (0.5, 0.5, 0.5, 1.0) if spec.kind == "color" else scalar
    entry = mat.build_material_report([MaterialFact("A", principled_pbr={"Roughness": 0.5, key: value})])[0]
    assert entry["values"][channel] == ([0.5, 0.5, 0.5, 1.0] if spec.kind == "color" else scalar)
    assert entry["warnings"] == []


def test_canonical_key_wins_over_alias_and_duplicates_are_reported():
    pbr = {"Emission": (1.0, 0.0, 0.0, 1.0), "emission_color": (0.0, 1.0, 0.0, 1.0), "roughness": 0.5}
    entry = mat.build_material_report([MaterialFact("A", principled_pbr=pbr)])[0]
    assert entry["values"]["emission_color"] == [0.0, 1.0, 0.0, 1.0]
    assert mat.W_CHANNEL_IGNORED in codes(entry)
    assert "Emission" in " ".join(entry["warnings"])


def test_unknown_keys_are_ignored_with_a_single_warning():
    entry = report_of(subsurface=0.3, anisotropic=0.1)
    ignored = [text for text in entry["warnings"] if text.startswith(mat.W_CHANNEL_IGNORED)]
    assert len(ignored) == 1
    assert "anisotropic" in ignored[0] and "subsurface" in ignored[0]
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT


# --------------------------------------------------------------------------- conversões seguras


@pytest.mark.parametrize(
    "channel, raw, expected",
    [
        ("metallic", 1.7, 1.0),
        ("metallic", -0.4, 0.0),
        ("roughness", 3, 1.0),
        ("alpha", 2.0, 1.0),
        ("emission_strength", -5.0, 0.0),
        ("normal_strength", 99.0, 10.0),
    ],
)
def test_out_of_range_scalars_are_clamped_with_warning(channel, raw, expected):
    entry = report_of(**{channel: raw})
    assert entry["values"][channel] == expected
    assert codes(entry) == [mat.W_VALUE_CLAMPED]
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT


def test_color_components_clamped_and_alpha_limited():
    entry = report_of(base_color=(1.4, -0.2, 0.5, 3.0))
    assert entry["values"]["base_color"] == [1.0, 0.0, 0.5, 1.0]
    assert codes(entry) == [mat.W_VALUE_CLAMPED]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_scalar_is_not_evaluated(bad):
    entry = report_of(roughness=bad)
    assert entry["values"]["roughness"] is None
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert codes(entry) == [mat.W_VALUE_NON_FINITE]
    json.dumps(entry, allow_nan=False)


def test_non_finite_color_component_is_not_evaluated():
    entry = report_of(base_color=(math.nan, 0.0, 0.0, 1.0))
    assert entry["values"]["base_color"] is None
    assert codes(entry) == [mat.W_VALUE_NON_FINITE]


@pytest.mark.parametrize(
    "channel, raw",
    [
        ("roughness", "0.5"),
        ("roughness", True),
        ("roughness", None),
        ("roughness", (0.1, 0.2)),
        ("roughness", {"x": 1}),
        ("base_color", 0.5),
        ("base_color", (0.1, 0.2)),
        ("base_color", (0.1, 0.2, 0.3, 0.4, 0.5)),
        ("base_color", ("a", "b", "c")),
        ("base_color", "red"),
    ],
)
def test_invalid_types_never_crash_and_are_not_evaluated(channel, raw):
    entry = report_of(**{channel: raw})
    assert entry["values"][channel] is None
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert codes(entry) == [mat.W_VALUE_INVALID]


def test_one_item_sequence_is_accepted_for_scalars():
    entry = report_of(roughness=[0.25])
    assert entry["values"]["roughness"] == 0.25


# --------------------------------------------------------------------------- materiais sem Principled


def test_material_without_nodes_uses_viewport_color():
    fact = MaterialFact("Plain", use_nodes=False, diffuse_color=(0.5, 0.4, 0.3, 1.0))
    entry = mat.build_material_report([fact])[0]
    assert entry["values"]["base_color"] == [0.5, 0.4, 0.3, 1.0]
    assert entry["values"]["roughness"] is None
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT
    assert codes(entry) == [mat.W_NO_NODES]


def test_material_with_nodes_but_no_principled_is_not_evaluated():
    fact = MaterialFact("Emit", use_nodes=True, node_types=("EMISSION", "OUTPUT_MATERIAL"))
    entry = mat.build_material_report([fact])[0]
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert codes(entry) == [mat.W_PRINCIPLED_MISSING]
    assert all(value is None for value in entry["values"].values())


def test_explicit_principled_not_found_discards_values():
    entry = mat.build_material_report([MaterialFact("X", use_nodes=True, principled_pbr={"principled_found": False, "roughness": 0.4})])[0]
    assert entry["values"]["roughness"] is None
    assert mat.W_PRINCIPLED_MISSING in codes(entry)
    assert mat.W_CHANNEL_IGNORED in codes(entry)


def test_explicit_principled_found_with_no_values_is_constant():
    entry = mat.build_material_report([MaterialFact("X", use_nodes=True, principled_pbr={"principled_found": True})])[0]
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT
    assert entry["warnings"] == []


def test_invalid_diffuse_fallback_stays_not_evaluated():
    fact = MaterialFact("Bad", use_nodes=False, diffuse_color=(math.nan, 0.0, 0.0, 1.0))
    entry = mat.build_material_report([fact])[0]
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert mat.W_VALUE_NON_FINITE in codes(entry)


@pytest.mark.parametrize(
    "kwargs",
    [{"node_group_names": ("Wear",)}, {"node_types": ("BSDF_PRINCIPLED", "GROUP")}],
)
def test_node_groups_are_reported(kwargs):
    fact = MaterialFact("G", principled_pbr=full_pbr(), **kwargs)
    entry = mat.build_material_report([fact])[0]
    assert mat.W_NODE_GROUPS in codes(entry)
    assert entry["evaluation"] == mat.EVALUATION_CONSTANT  # só informa; não invalida constantes


def test_dict_with_non_mapping_principled_is_flagged_not_crashing():
    entry = mat.build_material_report([{"name": "Weird", "principled_pbr": [1, 2, 3]}])[0]
    assert entry["evaluation"] == mat.EVALUATION_NOT_EVALUATED
    assert mat.W_VALUE_INVALID in codes(entry)


# --------------------------------------------------------------------------- entradas e ordenação


def test_scene_facts_dicts_and_objects_are_equivalent_inputs():
    fact = MaterialFact("Mat", principled_pbr=full_pbr(), users=("B", "A"))
    as_dict = {"name": "Mat", "principled_pbr": full_pbr(), "used_by": ["A", "B"]}
    from_scene = mat.build_material_report(SceneFacts(materials=(fact,)))
    assert from_scene == mat.build_material_report([fact]) == mat.build_material_report([as_dict])
    assert mat.analyze_material(fact).users == ("A", "B")
    assert mat.analyze_material(as_dict).users == ("A", "B")


def test_empty_input_returns_empty_list():
    assert mat.build_material_report([]) == []
    assert mat.build_material_report(SceneFacts()) == []
    assert mat.material_report_issues([]) == []


@pytest.mark.parametrize("bad", [None, "Mat", 42, {"name": "x"}, b"x"])
def test_invalid_collection_raises_actionable_error(bad):
    with pytest.raises(mat.MaterialReportError, match="materials deve ser"):
        mat.build_material_report(bad)


@pytest.mark.parametrize("item", [42, "Mat", None, {"principled_pbr": {}}, {"name": ""}, {"name": "  "}, {"name": 3}])
def test_invalid_item_raises_error_with_index(item):
    with pytest.raises(mat.MaterialReportError, match=r"materials\[1\]"):
        mat.build_material_report([MaterialFact("Ok"), item])


def test_material_report_error_is_a_model_validation_error():
    assert issubclass(mat.MaterialReportError, ModelValidationError)
    assert issubclass(mat.MaterialExportError, OSError)


def test_order_is_stable_casefold_and_independent_of_input_order():
    names = ["zeta", "Alpha", "alpha", "Beta", "_x", "Éclair"]
    facts = [MaterialFact(name, principled_pbr=full_pbr()) for name in names]
    baseline = [entry["name"] for entry in mat.build_material_report(facts)]
    assert baseline == sorted(names, key=lambda n: (n.casefold(), n))
    rng = random.Random(7)
    for _ in range(10):
        shuffled = facts[:]
        rng.shuffle(shuffled)
        assert [entry["name"] for entry in mat.build_material_report(shuffled)] == baseline


def test_duplicate_names_keep_first_and_warn():
    first = MaterialFact("Dup", principled_pbr=full_pbr(roughness=0.1))
    second = MaterialFact("Dup", principled_pbr=full_pbr(roughness=0.9))
    entries = mat.build_material_report([first, second])
    assert len(entries) == 1
    assert entries[0]["values"]["roughness"] == 0.1
    assert entries[0]["warnings"][0].startswith(mat.W_DUPLICATE_NAME)
    assert "2 entradas" in entries[0]["warnings"][0]


def test_report_is_deterministic_and_does_not_mutate_input():
    pbr = full_pbr(base_color=[0.1, 0.2, 0.3, 1.0], subsurface=0.1)
    snapshot = json.dumps(pbr, sort_keys=True)
    fact = MaterialFact("Mat", principled_pbr=pbr)
    first = mat.build_material_report([fact])
    second = mat.build_material_report([fact])
    assert first == second
    first[0]["values"]["base_color"].append(9)  # mutação do resultado não vaza
    assert mat.build_material_report([fact])[0]["values"]["base_color"] == [0.1, 0.2, 0.3, 1.0]
    assert json.dumps(pbr, sort_keys=True) == snapshot


def test_mixed_key_types_do_not_break_sorting():
    entry = mat.build_material_report([{"name": "K", "principled_pbr": {1: "x", None: "y", "roughness": 0.5}}])[0]
    assert entry["values"]["roughness"] == 0.5
    assert mat.W_CHANNEL_IGNORED in codes(entry)


# --------------------------------------------------------------------------- análise e avisos


def test_analysis_exposes_channels_and_helpers():
    analysis = mat.analyze_material(MaterialFact("A", principled_pbr=full_pbr(roughness={"is_linked": True})))
    assert analysis.reading("roughness").linked is True
    assert analysis.reading("roughness").socket_default is None
    assert analysis.not_evaluated_channels == ("roughness",)
    assert analysis.linked_channels == ("roughness",)
    assert analysis.value("metallic") == 0.25
    with pytest.raises(mat.MaterialReportError, match="Canal desconhecido"):
        analysis.reading("sheen")


def test_linked_socket_default_is_informative_only():
    analysis = mat.analyze_material(MaterialFact("A", principled_pbr={"roughness": {"is_linked": True, "default_value": 0.5}}))
    reading = analysis.reading("roughness")
    assert reading.socket_default == 0.5 and reading.value is None and not reading.is_constant


def test_warning_text_roundtrip_and_validation():
    warning = mat.MaterialWarning(mat.W_VALUE_CLAMPED, "mensagem: com dois pontos", "roughness")
    again = mat.MaterialWarning.from_text(warning.to_text())
    assert (again.code, again.message) == (warning.code, warning.message)
    for bad in ("sem codigo", "lower: x", "", None):
        with pytest.raises(mat.MaterialReportError, match="fora do formato"):
            mat.MaterialWarning.from_text(bad)


def test_every_emitted_warning_code_is_documented():
    samples = [
        report_of(base_color={"is_linked": True}, roughness="x", metallic=9, alpha=math.nan, foo=1),
        mat.build_material_report([MaterialFact("Plain", use_nodes=False, diffuse_color=(0, 0, 0, 1))])[0],
        mat.build_material_report([MaterialFact("N", use_nodes=True, node_types=("GROUP",))])[0],
    ]
    seen = {code for entry in samples for code in codes(entry)}
    assert seen and seen <= mat.MATERIAL_WARNING_CODES
    assert set(mat.MATERIAL_ISSUE_LEVELS) == mat.MATERIAL_WARNING_CODES


# --------------------------------------------------------------------------- issues de validação


def test_issues_levels_paths_and_ordering():
    facts = [
        MaterialFact("B", principled_pbr=full_pbr(roughness={"is_linked": True})),
        MaterialFact("A", principled_pbr=full_pbr(metallic=2.0)),
        MaterialFact("C", use_nodes=True),
    ]
    issues = mat.material_report_issues(facts)
    assert all(isinstance(issue, Issue) for issue in issues)
    assert [(i.path, i.code, i.level) for i in issues] == [
        ("A", mat.W_VALUE_CLAMPED, IssueLevel.WARNING),
        ("B", mat.W_CHANNEL_LINKED, IssueLevel.INFO),
        ("C", mat.W_PRINCIPLED_MISSING, IssueLevel.WARNING),
    ]
    assert issues == sorted(issues, key=Issue.sort_key)


def test_issues_accept_precomputed_analyses_and_scene_facts():
    facts = [MaterialFact("B", principled_pbr={"roughness": {"is_linked": True}})]
    analyses = mat.analyze_materials(facts)
    assert mat.material_report_issues(analyses) == mat.material_report_issues(facts)
    assert mat.material_report_issues(SceneFacts(materials=tuple(facts))) == mat.material_report_issues(facts)


def test_issues_for_clean_scene_are_empty():
    assert mat.material_report_issues([MaterialFact("Clean", principled_pbr=full_pbr())]) == []


@pytest.mark.parametrize("code", sorted(mat.MATERIAL_WARNING_CODES))
def test_warning_codes_follow_issue_code_contract(code):
    Issue(mat.MATERIAL_ISSUE_LEVELS[code], code, "x", "m")  # não lança InvalidIssueError
