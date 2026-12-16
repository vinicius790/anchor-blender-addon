"""P2-10: planejamento e guardas da expansão de node groups (árvores falsas; a expansão real está no Blender)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catalog_anchor.application.material_expand import (
    MAX_GROUP_DEPTH,
    MaterialExpandError,
    apply_node_group_expansion,
    plan_node_group_expansion,
    undo_node_group_expansion,
)
from catalog_anchor.core.rules_data import GLTF_INCOMPATIBLE_NODE_TYPES


def _node(kind, *, group=None):
    bl_idname = {"GROUP": "ShaderNodeGroup", "GROUP_INPUT": "NodeGroupInput", "GROUP_OUTPUT": "NodeGroupOutput"}.get(kind, kind)
    return SimpleNamespace(type="GROUP" if kind == "GROUP" else kind, bl_idname=bl_idname, node_tree=group)


def _tree(name, *nodes):
    return SimpleNamespace(name=name, nodes=list(nodes))


def _bpy(*materials):
    by_name = {material.name: material for material in materials}
    return SimpleNamespace(data=SimpleNamespace(materials=_Materials(by_name)), ops=SimpleNamespace(), context=None)


class _Materials(dict):
    """Coleção de materiais com ``get`` e iteração por objeto (como ``bpy.data.materials``)."""

    def __init__(self, by_name):
        super().__init__(by_name)

    def __iter__(self):
        return iter(self.values())


def _material(name, tree):
    return SimpleNamespace(name=name, node_tree=tree, users=1)


def test_plan_lists_direct_and_nested_groups_with_estimates():
    inner = _tree("NG_Inner", _node("GROUP_INPUT"), _node("BSDF_PRINCIPLED"), _node("GROUP_OUTPUT"))
    outer = _tree("NG_Outer", _node("GROUP_INPUT"), _node("GROUP", group=inner), _node("GROUP_OUTPUT"))
    material = _material("M_Hero", _tree("M_Hero.tree", _node("GROUP", group=outer), _node("OUTPUT_MATERIAL")))
    plan = plan_node_group_expansion(["M_Hero"], bpy_module=_bpy(material))
    assert len(plan) == 1
    action = plan[0]
    assert action.applicable and action.reason == ""
    assert action.groups == ("NG_Inner", "NG_Outer")
    assert action.estimated_nodes == 2  # NG_Outer: um nó de grupo aninhado; NG_Inner: o Principled


def test_plan_reports_nodes_without_gltf_equivalent_but_does_not_block_the_material():
    assert "TEX_NOISE" in GLTF_INCOMPATIBLE_NODE_TYPES
    group = _tree("NG_Noise", _node("GROUP_INPUT"), _node("TEX_NOISE"), _node("GROUP_OUTPUT"))
    material = _material("M_Noise", _tree("t", _node("GROUP", group=group)))
    action = plan_node_group_expansion(["M_Noise"], bpy_module=_bpy(material))[0]
    assert action.applicable
    assert action.blocked_types == ("TEX_NOISE",)


def test_materials_without_groups_or_trees_are_not_applicable_with_reasons():
    plain = _material("M_Plain", _tree("t", _node("BSDF_PRINCIPLED")))
    no_tree = _material("M_NoTree", None)
    bpy_api = _bpy(plain, no_tree)
    by_name = {item.material_name: item for item in plan_node_group_expansion(["M_Plain", "M_NoTree", "M_Missing"], bpy_module=bpy_api)}
    assert by_name["M_Plain"].reason == "sem node groups" and not by_name["M_Plain"].applicable
    assert by_name["M_NoTree"].reason == "material sem árvore de nós"
    assert by_name["M_Missing"].reason == "material inexistente"


def test_plan_without_names_covers_every_material_in_name_order():
    group = _tree("NG_A", _node("GROUP_INPUT"), _node("BSDF_PRINCIPLED"), _node("GROUP_OUTPUT"))
    grouped = _material("M_Z", _tree("t", _node("GROUP", group=group)))
    plain = _material("M_A", _tree("t", _node("BSDF_PRINCIPLED")))
    plan = plan_node_group_expansion(bpy_module=_bpy(grouped, plain))
    assert [item.material_name for item in plan] == ["M_A", "M_Z"]
    assert plan[1].applicable


def test_dry_run_is_the_default_and_leaves_the_tree_untouched():
    group = _tree("NG_B", _node("GROUP_INPUT"), _node("BSDF_PRINCIPLED"), _node("GROUP_OUTPUT"))
    tree = _tree("t", _node("GROUP", group=group))
    material = _material("M_B", tree)
    session = apply_node_group_expansion(["M_B"], bpy_module=_bpy(material))
    assert session.dry_run and session.expanded == [] and session.backups == {}
    assert [node.type for node in tree.nodes] == ["GROUP"]


def test_real_execution_requires_explicit_opt_in():
    group = _tree("NG_C", _node("GROUP_INPUT"), _node("BSDF_PRINCIPLED"), _node("GROUP_OUTPUT"))
    tree = _tree("t", _node("GROUP", group=group))
    with pytest.raises(MaterialExpandError, match="opt-in"):
        apply_node_group_expansion(["M_C"], enabled=False, dry_run=False, bpy_module=_bpy(_material("M_C", tree)))
    assert [node.type for node in tree.nodes] == ["GROUP"]


@pytest.mark.parametrize("depth", [0, -1, True, 1.5])
def test_max_depth_must_be_a_positive_integer(depth):
    with pytest.raises(MaterialExpandError, match="max_depth"):
        apply_node_group_expansion([], max_depth=depth, bpy_module=_bpy())


def test_default_depth_limit_is_documented_and_positive():
    assert MAX_GROUP_DEPTH >= 2


def test_undo_without_a_session_backup_is_a_no_op():
    session = apply_node_group_expansion([], bpy_module=_bpy())
    assert undo_node_group_expansion(session, bpy_module=_bpy()) == 0
    assert session.undone is True
    assert undo_node_group_expansion(session, bpy_module=_bpy()) == 0
