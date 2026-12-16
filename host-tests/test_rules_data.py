"""Regras de dados (rules_data): nomes objeto-dados, collections, node groups e propriedades customizadas."""

from __future__ import annotations

import pytest

from catalog_anchor.core import rules
from catalog_anchor.core.models import CollectionFact, MaterialFact, ObjectFact, RuleOptions, SceneFacts
from catalog_anchor.core.profiles import GENERIC_PROFILE
from catalog_anchor.core.report import IssueLevel
from catalog_anchor.core.rules_data import (
    MAX_COLLECTION_DEPTH, MAX_CUSTOM_PROPERTY_BYTES, MAX_CUSTOM_PROPERTY_COUNT, check_scene,
)


def _obj(name="SM_Crate", **kwargs):
    base = dict(object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",))
    base.update(kwargs)
    return ObjectFact(name=name, **base)


def _run(objects=(), *, options=None, profile=GENERIC_PROFILE, **scene_kwargs):
    return check_scene(SceneFacts(objects=tuple(objects), **scene_kwargs), profile, options or RuleOptions())


def _codes(issues):
    return {issue.code for issue in issues}


def _only(issues, code):
    found = [issue for issue in issues if issue.code == code]
    assert len(found) == 1, found
    return found[0]


def test_empty_scene_is_clean():
    assert _run() == []
    assert _run([_obj(data_name="SM_Crate")]) == []


# --- NAME_DATA_MISMATCH (P2-5) ----------------------------------------------


def test_name_data_mismatch_for_mesh_and_armature():
    issues = _run([_obj(data_name="Cube.001"), ObjectFact("SK_Hero", "ARMATURE", data_name="Armature")])
    paths = sorted(issue.path for issue in issues if issue.code == "NAME_DATA_MISMATCH")
    assert paths == ["SK_Hero", "SM_Crate"]
    assert all(issue.level is IssueLevel.WARNING for issue in issues)
    assert "'SM_Crate'" in next(i for i in issues if i.path == "SM_Crate").message  # sugestão (dry-run)


def test_name_data_ignored_when_unknown_or_other_types():
    assert _run([_obj()]) == []
    assert _run([ObjectFact("Light", "LIGHT", data_name="Point")]) == []


def test_name_data_shared_between_linked_duplicates():
    matching = _run([_obj("SM_A", data_name="SM_A"), _obj("SM_B", data_name="SM_A")])
    assert matching == []
    stray = _run([_obj("SM_B", data_name="Cube"), _obj("SM_A", data_name="Cube")])
    issue = _only(stray, "NAME_DATA_MISMATCH")
    assert issue.path == "SM_A" and "SM_B" in issue.message


# --- Collections (P2-9) ------------------------------------------------------


def _tree(*pairs):
    """pairs: (nome, pai) -> CollectionFacts coerentes."""
    children: dict[str, list[str]] = {}
    for name, parent in pairs:
        children.setdefault(parent, []).append(name)
    return tuple(CollectionFact(name, parent, child_names=tuple(children.get(name, ()))) for name, parent in pairs)


def test_valid_nested_hierarchy_has_no_issues():
    collections = _tree(("Props", None), ("Crates", "Props"), ("Barrels", "Props"))
    assert _run([_obj(collection_names=("Crates",))], collections=collections) == []
    assert _run([_obj(collection_names=("Crates",))]) == []  # sem dados de collections


def test_missing_parent_and_inconsistent_children_are_errors():
    collections = (
        CollectionFact("Orphan", "Gone"),
        CollectionFact("Root", None, child_names=("Ghost", "Other")),
        CollectionFact("Other", "Elsewhere"),
        CollectionFact("Elsewhere", None, child_names=()),
    )
    issues = _run(collections=collections)
    assert _only(issues, "COLLECTION_PARENT_MISSING").path == "Orphan"
    inconsistent = [i for i in issues if i.code == "COLLECTION_HIERARCHY_INCONSISTENT"]
    assert {i.path for i in inconsistent} == {"Root", "Other"}
    assert all(i.level is IssueLevel.ERROR for i in issues)


def test_cycle_is_reported_once():
    collections = (
        CollectionFact("A", "B", child_names=("B",)),
        CollectionFact("B", "A", child_names=("A",)),
        CollectionFact("Tail", "A"),
    )
    issue = _only(_run(collections=collections), "COLLECTION_CYCLE")
    assert issue.level is IssueLevel.ERROR and issue.path == "A"


def test_depth_limit_and_case_collision():
    pairs = [("L1", None)] + [(f"L{i}", f"L{i - 1}") for i in range(2, MAX_COLLECTION_DEPTH + 2)]
    issues = _run(collections=_tree(*pairs))
    assert [i.path for i in issues if i.code == "COLLECTION_TOO_DEEP"] == [f"L{MAX_COLLECTION_DEPTH + 1}"]
    collision = _run(collections=(CollectionFact("Props"), CollectionFact("props")))
    assert _only(collision, "COLLECTION_NAME_CASE_COLLISION").path == "props"


def test_object_membership_rules():
    collections = _tree(("Props", None), ("Crates", "Props"))
    issues = _run(
        [_obj("SM_A", collection_names=("Props", "Crates")), _obj("SM_B", collection_names=("Missing",))],
        collections=collections,
    )
    assert _only(issues, "COLLECTION_MULTIPLE_MEMBERSHIP").path == "SM_A"
    assert _only(issues, "COLLECTION_UNKNOWN").path == "SM_B"


# --- Node groups (P2-10) -----------------------------------------------------


def _material(name="M_Wood", **kwargs):
    return MaterialFact(name=name, use_nodes=True, **kwargs)


def test_node_group_is_reported_for_gltf_only():
    material = _material(node_group_names=("Wood.Group",), node_types=("BSDF_PRINCIPLED", "TEX_NOISE"))
    issues = _run([_obj()], materials=(material,))
    assert _only(issues, "NODE_GROUP_NOT_EXPORTABLE").path == "M_Wood"
    assert "TEX_NOISE" in _only(issues, "MATERIAL_NODE_NOT_EXPORTABLE").message
    assert _run([_obj()], materials=(material,), options=RuleOptions(export_format="FBX")) == []
    assert _codes(_run([_obj()], materials=(material,), options=RuleOptions(export_format="GLTF_SEPARATE"))) != set()


def test_materials_outside_scope_or_clean_are_ignored():
    unused = _material("M_Unused", node_group_names=("G",))
    clean = _material(node_types=("BSDF_PRINCIPLED", "TEX_IMAGE"))
    assert _run([_obj()], materials=(unused, clean)) == []
    by_users = _material("M_Other", users=("SM_Crate",), node_group_names=("G",))
    assert "NODE_GROUP_NOT_EXPORTABLE" in _codes(_run([_obj()], materials=(by_users,)))


# --- Custom props (P2-6) -----------------------------------------------------


def test_unserializable_custom_properties_are_reported():
    fact = _obj(custom_properties={"ok": 1, "ptr": object()})
    issue = _only(_run([fact]), "CUSTOM_PROP_NOT_SERIALIZABLE")
    assert "ptr" in issue.message and issue.level is IssueLevel.WARNING
    assert _run([_obj(custom_properties={"ok": 1, "nested": {"a": [1, 2]}})]) == []


def test_custom_property_limits():
    many = _obj(custom_properties={f"k{i}": i for i in range(MAX_CUSTOM_PROPERTY_COUNT + 1)})
    assert "CUSTOM_PROP_TOO_MANY" in _codes(_run([many]))
    large = _obj(custom_properties={"blob": "x" * (MAX_CUSTOM_PROPERTY_BYTES + 1)})
    assert _codes(_run([large])) == {"CUSTOM_PROP_TOO_LARGE"}


def test_custom_property_reserved_and_case_collision_are_info():
    issues = _run([_obj(custom_properties={"_RNA_UI": {}, "Tag": 1, "tag": 2})])
    assert _only(issues, "CUSTOM_PROP_RESERVED_KEY").level is IssueLevel.INFO
    assert _only(issues, "CUSTOM_PROP_KEY_CASE_COLLISION").level is IssueLevel.INFO


# --- Grupos e integração -----------------------------------------------------


@pytest.mark.parametrize(("group", "kwargs", "code"), [
    ("naming", dict(objects=[_obj(data_name="Cube")]), "NAME_DATA_MISMATCH"),
    ("collections", dict(collections=(CollectionFact("A", "B"),)), "COLLECTION_PARENT_MISSING"),
    ("materials", dict(objects=[_obj()], materials=(_material(node_group_names=("G",)),)), "NODE_GROUP_NOT_EXPORTABLE"),
    ("custom_props", dict(objects=[_obj(custom_properties={"p": object()})]), "CUSTOM_PROP_NOT_SERIALIZABLE"),
])
def test_disabled_groups_silence_their_rules(group, kwargs, code):
    assert code in _codes(_run(**kwargs))
    assert code not in _codes(_run(options=RuleOptions().with_groups(disable=[group]), **kwargs))


def test_validate_scene_facts_runs_module_and_is_read_only():
    scene = SceneFacts(
        objects=(_obj(data_name="Cube", is_selected=True),),
        materials=(_material(node_group_names=("G",)),),
    )
    snapshot = repr(scene)
    report = rules.validate_scene_facts(scene)
    assert report.has_code("NAME_DATA_MISMATCH") and report.has_code("NODE_GROUP_NOT_EXPORTABLE")
    assert not report.has_code(rules.CODE_RULE_MODULE_FAILED)
    assert repr(scene) == snapshot
