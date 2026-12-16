"""Testes do resolvedor de escopo avançado (tag/collection/propriedade) — P3-8."""

from __future__ import annotations

import json

import pytest

from catalog_anchor.core import scope
from catalog_anchor.core.models import CollectionFact, ModelValidationError, ObjectFact, SceneFacts
from catalog_anchor.core.report import IssueLevel


def obj(name, **kwargs):
    kwargs.setdefault("object_type", "MESH")
    return ObjectFact(name, **kwargs)


def scene():
    objects = (
        obj("SM_Crate", tags=("prop", "hero"), collection_names=("Props",), custom_properties={"export": True, "lod": 2, "kind": "wood"}, is_selected=True,
            material_names=("M_Wood",)),
        obj("UCX_SM_Crate_01", collection_names=("Props",), parent_name="SM_Crate"),
        obj("SM_Crate_LOD0", tags=("prop",), collection_names=("Props",)),
        obj("SM_Barrel", tags=("prop",), collection_names=("Props.Small",), custom_properties={"export": False, "kind": ["wood", "metal"]}),
        obj("SM_Rock", collection_names=("Env",), custom_properties={"export": "yes", "nested": {"deep": {"flag": 1}}}, is_selected=True,
            hidden_render=True),
        obj("SOCKET_Muzzle", object_type="EMPTY", parent_name="SM_Crate", collection_names=("Props",)),
        obj("Cam", object_type="CAMERA", collection_names=("Env",), is_selected=True),
        obj("Orphan"),
    )
    collections = (
        CollectionFact("Scene", child_names=("Props", "Env")),
        CollectionFact("Props", parent_name="Scene", object_names=("SM_Crate", "UCX_SM_Crate_01", "SM_Crate_LOD0", "SOCKET_Muzzle"),
                       child_names=("Props.Small",)),
        CollectionFact("Props.Small", parent_name="Props", object_names=("SM_Barrel",)),
        CollectionFact("Env", parent_name="Scene", object_names=("SM_Rock", "Cam")),
    )
    return SceneFacts(objects=objects, collections=collections)


def names(selection):
    return list(selection.names)


# --------------------------------------------------------------------------- sem critérios


def test_no_criteria_returns_whole_scene_in_input_order():
    facts = scene()
    selection = scope.resolve_scope(facts)
    assert names(selection) == [item.name for item in facts.objects]
    assert selection.auto_included_names == ()
    assert set(selection.reasons.values()) == {(scope.REASON_ALL,)}
    assert selection.issues == ()
    assert len(selection) == len(facts.objects)


def test_plain_object_sequence_is_accepted():
    items = list(scene().objects)
    assert names(scope.resolve_scope(items, tags=["hero"])) == ["SM_Crate"]
    assert names(scope.resolve_scope(iter(items), tags="hero")) == ["SM_Crate"]


def test_empty_scene_with_criteria_has_no_issues_and_no_objects():
    selection = scope.resolve_scope([], tags=["x"])
    assert names(selection) == []
    assert [issue.code for issue in selection.issues] == [scope.SCOPE_TAG_UNMATCHED]


# --------------------------------------------------------------------------- tags


def test_tags_any_and_all_modes():
    facts = scene()
    assert names(scope.resolve_scope(facts, tags=["hero", "prop"])) == ["SM_Crate", "SM_Crate_LOD0", "SM_Barrel"]
    assert names(scope.resolve_scope(facts, tags=["hero", "prop"], tags_match="all")) == ["SM_Crate"]


def test_tag_patterns_use_wildcards():
    facts = scene()
    assert names(scope.resolve_scope(facts, tags=["pr*"])) == ["SM_Crate", "SM_Crate_LOD0", "SM_Barrel"]
    assert names(scope.resolve_scope(facts, tags=["her?"])) == ["SM_Crate"]
    assert names(scope.resolve_scope(facts, tags=["PROP"])) == []  # exato e sensível a maiúsculas


def test_tag_reasons_are_recorded():
    selection = scope.resolve_scope(scene(), tags=["hero", "prop"])
    assert selection.reasons["SM_Crate"] == ("tag:hero", "tag:prop")
    assert selection.reasons["SM_Barrel"] == ("tag:prop",)


def test_unmatched_tag_is_reported_as_info():
    selection = scope.resolve_scope(scene(), tags=["hero", "ghost"])
    assert [(i.code, i.level) for i in selection.issues] == [(scope.SCOPE_TAG_UNMATCHED, IssueLevel.INFO)]
    assert "ghost" in selection.issues[0].message


# --------------------------------------------------------------------------- collections


def test_collection_includes_subcollections_when_hierarchy_is_known():
    selection = scope.resolve_scope(scene(), collections=["Props"])
    assert names(selection) == ["SM_Crate", "UCX_SM_Crate_01", "SM_Crate_LOD0", "SM_Barrel", "SOCKET_Muzzle"]
    assert selection.reasons["SM_Barrel"] == ("collection:Props",)


def test_collection_without_hierarchy_matches_direct_membership_only():
    selection = scope.resolve_scope(list(scene().objects), collections=["Props"])
    assert "SM_Barrel" not in names(selection)
    assert "SM_Crate" in names(selection)


def test_collection_membership_via_collection_fact_object_names():
    objects = (obj("A"), obj("B"))
    facts = SceneFacts(objects=objects, collections=(CollectionFact("C", object_names=("B",)),))
    assert names(scope.resolve_scope(facts, collections=["C"])) == ["B"]


def test_collection_wildcards_and_multiple_collections():
    facts = scene()
    assert names(scope.resolve_scope(facts, collections=["Pro*"])) == names(scope.resolve_scope(facts, collections=["Props"]))
    union = scope.resolve_scope(facts, collections=["Env", "Props.Small"])
    assert names(union) == ["SM_Barrel", "SM_Rock", "Cam"]


def test_unknown_collection_is_a_warning_and_empty_scope_is_reported():
    selection = scope.resolve_scope(scene(), collections=["Nope"])
    assert names(selection) == []
    assert {(i.code, i.level) for i in selection.issues} == {
        (scope.SCOPE_COLLECTION_UNKNOWN, IssueLevel.WARNING),
        (scope.SCOPE_EMPTY, IssueLevel.WARNING),
    }


def test_known_but_filtered_out_collection_is_info():
    selection = scope.resolve_scope(scene(), collections=["Env"], tags=["prop"])
    assert names(selection) == []
    codes = {issue.code for issue in selection.issues}
    assert scope.SCOPE_COLLECTION_EMPTY in codes and scope.SCOPE_EMPTY in codes


def test_cyclic_collection_hierarchy_terminates():
    facts = SceneFacts(
        objects=(obj("A", collection_names=("Y",)),),
        collections=(CollectionFact("X", child_names=("Y",)), CollectionFact("Y", child_names=("X",))),
    )
    assert names(scope.resolve_scope(facts, collections=["X"])) == ["A"]


# --------------------------------------------------------------------------- propriedades customizadas


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("export", ["SM_Crate", "SM_Rock"]),  # presente e verdadeiro ("yes" conta; False não)
        ("export=true", ["SM_Crate"]),
        ("export=false", ["SM_Barrel"]),
        ("export=yes", ["SM_Crate", "SM_Rock"]),  # True casa com "yes"; "yes" casa por texto
        ("export!=true", ["UCX_SM_Crate_01", "SM_Crate_LOD0", "SM_Barrel", "SM_Rock", "SOCKET_Muzzle", "Cam", "Orphan"]),
        ("lod=2", ["SM_Crate"]),
        ("lod=2.0", ["SM_Crate"]),
        ("lod=3", []),
        ("kind=wood", ["SM_Crate", "SM_Barrel"]),  # lista casa por pertinência
        ("kind=metal", ["SM_Barrel"]),
        ("kind='wood'", ["SM_Crate", "SM_Barrel"]),
        ("nested.deep.flag=1", ["SM_Rock"]),
        ("nested.deep.flag", ["SM_Rock"]),
        ("missing", []),
        (("kind", "metal"), ["SM_Barrel"]),
        ({"lod": 2}, ["SM_Crate"]),
        ({"export": True}, ["SM_Crate"]),
        (scope.CustomPropertyMatch("lod", "!=", 2), [n for n in
         ["UCX_SM_Crate_01", "SM_Crate_LOD0", "SM_Barrel", "SM_Rock", "SOCKET_Muzzle", "Cam", "Orphan"]]),
    ],
)
def test_custom_property_specs(spec, expected):
    assert names(scope.resolve_scope(scene(), custom_property=spec)) == expected


def test_custom_property_literal_dotted_key_wins_over_path():
    items = [obj("A", custom_properties={"a.b": 1, "a": {"b": 2}}), obj("B", custom_properties={"a": {"b": 2}})]
    assert names(scope.resolve_scope(items, custom_property="a.b=1")) == ["A"]
    assert names(scope.resolve_scope(items, custom_property="a.b=2")) == ["B"]


def test_property_reason_and_unmatched_hints():
    selection = scope.resolve_scope(scene(), custom_property="lod=2")
    assert selection.reasons["SM_Crate"] == ("custom_property:lod=2",)
    missing = scope.resolve_scope(scene(), custom_property="ghost=1")
    issue = next(item for item in missing.issues if item.code == scope.SCOPE_PROPERTY_UNMATCHED)
    assert "Nenhum objeto possui a propriedade 'ghost'" in issue.message
    present = scope.resolve_scope(scene(), custom_property="lod=99")
    issue = next(item for item in present.issues if item.code == scope.SCOPE_PROPERTY_UNMATCHED)
    assert "Nenhum objeto possui" not in issue.message


@pytest.mark.parametrize(
    "spec, message",
    [
        ("", "chave"),
        ("=1", "chave"),
        (42, "custom_property deve ser texto"),
        ({"a": 1, "b": 2}, "exatamente um item"),
        (("a",), "custom_property deve ser texto"),
        ({"a": [1]}, "escalar"),
        (scope.CustomPropertyMatch, "custom_property deve ser texto"),
    ],
)
def test_invalid_custom_property_specs_raise(spec, message):
    with pytest.raises(scope.ScopeError, match=message):
        scope.resolve_scope(scene(), custom_property=spec)


def test_custom_property_match_validation_and_describe():
    with pytest.raises(scope.ScopeError, match="Operador de propriedade desconhecido"):
        scope.CustomPropertyMatch("a", "<", 1)
    assert scope.parse_custom_property(" a != b ").describe() == "a!=b"
    assert scope.parse_custom_property("flag").describe() == "flag"
    match = scope.parse_custom_property("on=TRUE")
    assert match.matches({"on": True}) and match.matches({"on": "true"}) and not match.matches({"on": False})
    assert scope.parse_custom_property("x=none").matches({"x": None})
    assert not scope.parse_custom_property("x=1").matches({"x": {"nested": 1}})
    assert scope.parse_custom_property("x=1").matches({"x": True}) is True  # True == "1"
    assert scope.parse_custom_property(("x", True)).matches({"x": 1})
    assert not scope.parse_custom_property(("x", True)).matches({"x": 2})
    assert not scope.parse_custom_property(("x", 1)).matches({"x": True})  # bool não é número aqui
    assert not scope.parse_custom_property("x=abc").matches({"x": 1})


# --------------------------------------------------------------------------- seleção, tipos e visibilidade


def test_selected_only_is_a_restriction():
    facts = scene()
    assert names(scope.resolve_scope(facts, selected_only=True)) == ["SM_Crate", "SM_Rock", "Cam"]
    assert names(scope.resolve_scope(facts, selected_only=True, tags=["prop"])) == ["SM_Crate"]


def test_nothing_selected_warning():
    selection = scope.resolve_scope([obj("A"), obj("B")], selected_only=True)
    codes = [issue.code for issue in selection.issues]
    assert codes == sorted(codes) and set(codes) == {scope.SCOPE_NOTHING_SELECTED, scope.SCOPE_EMPTY}


def test_object_types_and_hidden_restrictions():
    facts = scene()
    assert names(scope.resolve_scope(facts, object_types=["empty", "camera"])) == ["SOCKET_Muzzle", "Cam"]
    assert "SM_Rock" not in names(scope.resolve_scope(facts, include_hidden=False))
    assert "SM_Rock" in names(scope.resolve_scope(facts))


# --------------------------------------------------------------------------- combinação


def test_combine_all_is_intersection_and_any_is_union():
    facts = scene()
    both = scope.resolve_scope(facts, tags=["prop"], custom_property="export=true")
    assert names(both) == ["SM_Crate"]
    either = scope.resolve_scope(facts, tags=["prop"], custom_property="export=true", combine="any")
    assert names(either) == ["SM_Crate", "SM_Crate_LOD0", "SM_Barrel"]
    assert either.reasons["SM_Crate"] == ("tag:prop", "custom_property:export=true")
    assert either.reasons["SM_Barrel"] == ("tag:prop",)


def test_restrictions_apply_after_union():
    selection = scope.resolve_scope(scene(), tags=["prop"], collections=["Env"], combine="any", selected_only=True)
    assert names(selection) == ["SM_Crate", "SM_Rock", "Cam"]


# --------------------------------------------------------------------------- filhos e relacionados


def test_include_children_adds_descendants():
    facts = scene()
    selection = scope.resolve_scope(facts, tags=["hero"], include_children=True)
    assert names(selection) == ["SM_Crate", "UCX_SM_Crate_01", "SOCKET_Muzzle"]
    assert selection.matched_names == ("SM_Crate",)
    assert selection.auto_included_names == ("SOCKET_Muzzle", "UCX_SM_Crate_01")
    assert selection.reasons["SOCKET_Muzzle"] == ("child",)


def test_include_children_is_transitive_and_cycle_safe():
    items = [obj("R"), obj("A", parent_name="R"), obj("B", parent_name="A"), obj("X", parent_name="Y"), obj("Y", parent_name="X")]
    assert names(scope.resolve_scope(items, custom_property={"zz": 1}, include_children=True)) == []
    items[0] = obj("R", tags=("t",))
    assert names(scope.resolve_scope(items, tags=["t"], include_children=True)) == ["R", "A", "B"]
    items[3] = obj("X", parent_name="Y", tags=("t",))
    cyc = scope.resolve_scope(items, tags=["t"], include_children=True)
    assert set(names(cyc)) == {"R", "A", "B", "X", "Y"}


def test_include_related_adds_collision_lods_and_sockets_by_convention():
    facts = scene()
    selection = scope.resolve_scope(facts, tags=["hero"], include_related=True)
    assert "UCX_SM_Crate_01" in names(selection) and "SOCKET_Muzzle" in names(selection)
    assert set(selection.auto_included_names) >= {"UCX_SM_Crate_01", "SOCKET_Muzzle"}
    assert selection.reasons["UCX_SM_Crate_01"] == ("related",)
    assert "SM_Barrel" not in names(selection)


def test_related_without_matches_adds_nothing():
    selection = scope.resolve_scope(scene(), tags=["ghost"], include_related=True)
    assert names(selection) == [] and selection.auto_included_names == ()


# --------------------------------------------------------------------------- predicados


@pytest.fixture
def clean_registry():
    before = set(scope.registered_scope_predicates())
    yield
    for name in set(scope.registered_scope_predicates()) - before:
        scope.unregister_scope_predicate(name)


def test_builtin_predicates():
    facts = scene()
    assert names(scope.resolve_scope(facts, predicates=["meshes", "has_materials"])) == ["SM_Crate"]
    assert names(scope.resolve_scope(facts, predicates="unparented", object_types=["EMPTY", "CAMERA"])) == ["Cam"]
    assert {"meshes", "visible", "has_materials", "has_uv", "has_modifiers", "has_shape_keys", "unparented"} <= set(
        scope.registered_scope_predicates()
    )


def test_callable_predicate_receives_context(clean_registry):
    seen = []

    def in_props(item, context):
        seen.append(len(context.objects))
        return "Props" in context.collection_closure("Scene") or item.name.startswith("SM_")

    selection = scope.resolve_scope(scene(), predicates=[in_props])
    assert selection.criteria.predicates == ("in_props",)
    assert seen and set(seen) == {8}
    assert selection.reasons["SM_Crate"] == ("predicate:in_props",)


def test_register_and_use_named_predicate(clean_registry):
    scope.register_scope_predicate("big_lod", lambda item, ctx: item.name.endswith("LOD0"))
    assert names(scope.resolve_scope(scene(), predicates=["big_lod"])) == ["SM_Crate_LOD0"]
    with pytest.raises(scope.ScopeError, match="já está registrado"):
        scope.register_scope_predicate("big_lod", lambda item, ctx: True)
    scope.register_scope_predicate("big_lod", lambda item, ctx: item.name == "Cam", replace=True)
    assert names(scope.resolve_scope(scene(), predicates=["big_lod"])) == ["Cam"]
    assert scope.unregister_scope_predicate("big_lod") is True
    assert scope.unregister_scope_predicate("big_lod") is False
    with pytest.raises(scope.ScopeError, match="desconhecido"):
        scope.resolve_scope(scene(), predicates=["big_lod"])


@pytest.mark.parametrize("name", ["", "Upper", "1abc", "with-dash", None, 3])
def test_register_rejects_invalid_names(name):
    with pytest.raises(scope.ScopeError, match="Nome de predicado inválido"):
        scope.register_scope_predicate(name, lambda item, ctx: True)


def test_register_rejects_non_callable_and_protects_builtins():
    with pytest.raises(scope.ScopeError, match="chamável"):
        scope.register_scope_predicate("ok_name", "nope")
    with pytest.raises(scope.ScopeError, match="embutido"):
        scope.register_scope_predicate("meshes", lambda item, ctx: True, replace=True)
    with pytest.raises(scope.ScopeError, match="embutido"):
        scope.unregister_scope_predicate("meshes")


def test_failing_predicate_is_wrapped_with_object_name():
    def boom(item, ctx):
        raise RuntimeError("falhou")

    with pytest.raises(scope.ScopeError, match="'boom' falhou no objeto 'SM_Crate': falhou") as excinfo:
        scope.resolve_scope(scene(), predicates=[boom])
    assert isinstance(excinfo.value.__cause__, RuntimeError)


@pytest.mark.parametrize("bad", [3, object(), {"a": 1}])
def test_invalid_predicate_items(bad):
    with pytest.raises(scope.ScopeError):
        scope.resolve_scope(scene(), predicates=[bad] if not isinstance(bad, dict) else bad)


# --------------------------------------------------------------------------- validação de argumentos


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"tags_match": "some"}, "tags_match inválido"),
        ({"combine": "xor"}, "combine inválido"),
        ({"selected_only": 1}, "selected_only deve ser booleano"),
        ({"include_hidden": "no"}, "include_hidden deve ser booleano"),
        ({"include_children": None}, "include_children deve ser booleano"),
        ({"include_related": 0}, "include_related deve ser booleano"),
        ({"tags": [3]}, "tags contém item inválido"),
        ({"tags": [" "]}, "tags contém item inválido"),
        ({"tags": 3}, "tags deve ser texto ou sequência"),
        ({"collections": {"a": 1}}, "collections deve ser texto ou sequência"),
        ({"object_types": [None]}, "object_types contém item inválido"),
    ],
)
def test_invalid_arguments_raise_scope_error(kwargs, message):
    with pytest.raises(scope.ScopeError, match=message):
        scope.resolve_scope(scene(), **kwargs)


@pytest.mark.parametrize("facts", [None, "scene", 7, {"a": 1}, [object()], [scene().objects[0], "x"]])
def test_invalid_facts_raise(facts):
    with pytest.raises(scope.ScopeError, match="facts"):
        scope.resolve_scope(facts)


def test_scope_error_is_model_validation_error():
    assert issubclass(scope.ScopeError, ModelValidationError)


# --------------------------------------------------------------------------- serialização e determinismo


def test_selection_is_deterministic_and_json_serializable():
    facts = scene()
    kwargs = dict(tags=["prop"], collections=["Env"], custom_property="export", combine="any", include_children=True)
    first = scope.resolve_scope(facts, **kwargs)
    second = scope.resolve_scope(facts, **kwargs)
    assert first.to_dict() == second.to_dict()
    payload = json.loads(json.dumps(first.to_dict(), sort_keys=True))
    assert payload["names"] == names(first)
    assert payload["criteria"]["combine"] == "any"
    assert payload["criteria"]["custom_property"] == "export"
    assert set(payload["reasons"]) == set(names(first))


def test_criteria_normalization_deduplicates_and_uppercases_types():
    selection = scope.resolve_scope(scene(), tags=["a", "a", " b "], object_types=("mesh", "MESH"))
    assert selection.criteria.tags == ("a", "b")
    assert selection.criteria.object_types == ("MESH",)
    assert selection.criteria.has_selectors is True
    assert scope.ScopeCriteria().has_selectors is False


def test_facts_are_never_mutated():
    facts = scene()
    before = [(item.name, item.tags, dict(item.custom_properties), item.is_selected) for item in facts.objects]
    scope.resolve_scope(facts, tags=["prop"], custom_property="export", include_children=True, include_related=True)
    after = [(item.name, item.tags, dict(item.custom_properties), item.is_selected) for item in facts.objects]
    assert before == after


def test_large_scene_resolves_quickly_and_correctly():
    items = [obj(f"O{i:05d}", tags=("even",) if i % 2 == 0 else (), custom_properties={"n": i}) for i in range(5000)]
    selection = scope.resolve_scope(items, tags=["even"], custom_property="n!=0")
    assert len(selection) == 2499
    assert selection.names[0] == "O00002"


def test_custom_property_operator_is_the_first_equals_sign():
    equal = scope.parse_custom_property("note=x!=y")
    assert (equal.key, equal.operator, equal.expected) == ("note", scope.OP_EQUALS, "x!=y")
    different = scope.parse_custom_property("note!=x=y")
    assert (different.key, different.operator, different.expected) == ("note", scope.OP_NOT_EQUALS, "x=y")
    quoted = scope.parse_custom_property("note='a=b'")
    assert (quoted.key, quoted.operator, quoted.expected) == ("note", scope.OP_EQUALS, "a=b")
    assert scope.parse_custom_property("flag").operator == scope.OP_TRUTHY
    with pytest.raises(ModelValidationError):
        scope.parse_custom_property("!=x")
    items = [obj("A", custom_properties={"note": "x!=y"}), obj("B", custom_properties={"note": "x"})]
    assert scope.resolve_scope(items, custom_property="note=x!=y").names == ("A",)


def test_custom_property_comparison_survives_integers_too_large_for_float():
    huge = 10 ** 400
    items = [obj("Big", custom_properties={"n": huge}), obj("Small", custom_properties={"n": 3})]
    assert scope.resolve_scope(items, custom_property="n=3").names == ("Small",)
    assert scope.resolve_scope(items, custom_property=("n", huge)).names == ("Big",)
    assert scope.resolve_scope(items, custom_property=("n", 3)).names == ("Small",)
    assert scope.resolve_scope(items, custom_property=f"n={huge}").names == ("Big",)
    assert scope.resolve_scope(items, custom_property="n!=3").names == ("Big",)
