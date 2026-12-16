"""Resolução explícita de dependências do escopo de exportação."""

from catalog_anchor.core.dependencies import resolve_export_scope
from catalog_anchor.core.models import ObjectFact


def test_selected_asset_includes_only_recognized_related_parts():
    facts = (
        ObjectFact(name="SM_Crate", object_type="MESH", parent_name="SKEL_Rig"),
        ObjectFact(name="SM_Crate_LOD1", object_type="MESH"),
        ObjectFact(name="UCX_SM_Crate_00", object_type="MESH"),
        ObjectFact(name="SOCKET_Grip", object_type="EMPTY", parent_name="SM_Crate"),
        ObjectFact(name="SKEL_Rig", object_type="ARMATURE"),
        ObjectFact(name="SM_Unrelated", object_type="MESH"),
        ObjectFact(name="Empty_Helper", object_type="EMPTY"),
    )
    result = resolve_export_scope(facts, ["SM_Crate"])
    assert result.requested_names == ("SM_Crate",)
    assert set(result.auto_included_names) == {
        "SM_Crate_LOD1", "UCX_SM_Crate_00", "SOCKET_Grip", "SKEL_Rig"
    }
    assert {item.name for item in result.objects}.isdisjoint({"SM_Unrelated", "Empty_Helper"})


def test_disabling_related_objects_preserves_exact_request():
    facts = (
        ObjectFact(name="SM_Crate", object_type="MESH"),
        ObjectFact(name="UCX_SM_Crate_00", object_type="MESH"),
    )
    result = resolve_export_scope(facts, ["SM_Crate"], include_related=False)
    assert [item.name for item in result.objects] == ["SM_Crate"]
    assert result.auto_included_names == ()


def test_selecting_socket_resolves_its_parent_asset():
    facts = (
        ObjectFact(name="SM_Crate", object_type="MESH"),
        ObjectFact(name="SOCKET_Grip", object_type="EMPTY", parent_name="SM_Crate"),
    )
    result = resolve_export_scope(facts, ["SOCKET_Grip"])
    assert {item.name for item in result.objects} == {"SM_Crate", "SOCKET_Grip"}


def test_selecting_socket_parented_to_armature_includes_the_armature():
    facts = (
        ObjectFact(name="SKEL_Rig", object_type="ARMATURE"),
        ObjectFact(name="SOCKET_Hand", object_type="EMPTY", parent_name="SKEL_Rig"),
    )
    result = resolve_export_scope(facts, ["SOCKET_Hand"])
    assert {item.name for item in result.objects} == {"SOCKET_Hand", "SKEL_Rig"}
