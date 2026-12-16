"""Regressões da auditoria de correção lógica (regras, materiais, nomes, manifesto, MCP)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

from catalog_anchor.core import naming_presets, rules
from catalog_anchor.core.dependencies import resolve_export_scope
from catalog_anchor.core.manifest import build_export_manifest, build_export_manifest_v31
from catalog_anchor.core.materials import W_ENGINE_REVIEW_REQUIRED, build_engine_material_document
from catalog_anchor.core.models import MaterialFact, ModifierFact, ObjectFact, RuleOptions, SceneFacts
from catalog_anchor.core.naming import collision_target_candidates
from catalog_anchor.core.profiles import GENERIC_PROFILE, TargetProfile
from catalog_anchor.core.rules_geometry import check_scene as check_geometry

ROOT = Path(__file__).resolve().parents[1]


def _mesh(name, **kwargs):
    base = dict(object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",), is_selected=True,
                collection_names=("Props",), vertex_count=8, polygon_count=6, triangle_count=12, material_slot_count=1)
    base.update(kwargs)
    return ObjectFact(name=name, **base)


def _codes(issues):
    return {issue.code for issue in issues}


# --- Shape keys: a Basis sozinha não é uma shape key ---------------------------------------------------------------


def test_basis_only_shape_key_block_raises_no_shape_key_issue():
    fact = _mesh("SM_Crate", shape_key_names=("Basis",), shape_key_count=0, modifiers=(ModifierFact("Sub", "SUBSURF"),))
    obj_options = RuleOptions(export_format="OBJ")
    assert not {c for c in _codes(check_geometry(SceneFacts(objects=(fact,)), GENERIC_PROFILE, obj_options)) if c.startswith("SHAPE_KEY")}


def test_real_shape_key_still_warns_with_topology_modifier():
    fact = _mesh("SM_Crate", shape_key_names=("Basis", "Smile"), shape_key_count=1, modifiers=(ModifierFact("Sub", "SUBSURF"),))
    codes = _codes(check_geometry(SceneFacts(objects=(fact,)), GENERIC_PROFILE, RuleOptions(export_format="OBJ")))
    assert {"SHAPE_KEYS_UNSUPPORTED", "SHAPE_KEYS_WITH_MODIFIERS"} <= codes


# --- Colisão: o índice final é opcional --------------------------------------------------------------------------


def test_collision_target_candidates_accept_name_with_or_without_index():
    assert collision_target_candidates("UCX_SM_Rock_01") == ("SM_Rock", "SM_Rock_01")
    assert collision_target_candidates("UBX_SM_Rock") == ("SM_Rock",)
    assert collision_target_candidates("SM_Rock_01") == ()
    assert collision_target_candidates("UCX_") == ()


def test_collision_without_index_matches_numbered_mesh_in_validation_manifest_and_scope():
    scene = SceneFacts(objects=(_mesh("SM_Rock_01"), _mesh("UCX_SM_Rock_01", material_names=())))
    report = rules.validate_scene_facts(scene)
    assert "COLLISION_TARGET_MISSING" not in {issue.code for issue in report.issues}
    manifest = build_export_manifest(scene, target="unreal")
    assert manifest["collisions"][0]["target_mesh"] == "SM_Rock_01"
    resolved = resolve_export_scope(scene.objects, ["SM_Rock_01"])
    assert resolved.auto_included_names == ("UCX_SM_Rock_01",)


def test_collision_with_index_still_targets_stripped_name_and_missing_target_is_reported():
    scene = SceneFacts(objects=(_mesh("SM_Rock"), _mesh("UCX_SM_Rock_01", material_names=())))
    assert build_export_manifest(scene, target="unreal")["collisions"][0]["target_mesh"] == "SM_Rock"
    orphan = SceneFacts(objects=(_mesh("UCX_SM_Ghost_01", material_names=()),))
    assert "COLLISION_TARGET_MISSING" in {issue.code for issue in rules.validate_scene_facts(orphan).issues}


# --- UV mínimo zero e rotação múltipla de 360° ----------------------------------------------------------------------


def test_profile_without_uv_requirement_does_not_flag_missing_uv_map():
    profile = TargetProfile("no_uv", "Sem UV", "GLB", ("GLB",), minimum_uv_layers=0)
    fact = _mesh("SM_Flat", has_uv_map=False, uv_count=0)
    assert "UV_MISSING" not in {issue.code for issue in rules.validate_object(fact, profile=profile)}
    assert "UV_MISSING" in {issue.code for issue in rules.validate_object(fact, profile=GENERIC_PROFILE)}


def test_full_turn_rotation_counts_as_applied():
    codes = lambda rotation: {i.code for i in rules.validate_object(_mesh("SM_Spin", rotation_euler_deg=rotation))}  # noqa: E731
    assert "ROTATION_NOT_APPLIED" not in codes((360.0, -720.0, 0.0))
    assert "ROTATION_NOT_APPLIED" not in codes((0.01, 0.0, 359.99))
    assert "ROTATION_NOT_APPLIED" in codes((90.0, 0.0, 0.0))
    assert "ROTATION_NOT_APPLIED" in codes((0.0, 180.0, 0.0))


# --- Materiais: socket ligado não pode ser preenchido com o valor neutro -----------------------------------------------


def _engine_entry(engine, pbr):
    document = build_engine_material_document([MaterialFact("M_Glass", principled_pbr=pbr)], engine)
    return document["materials"][0]


def test_linked_specular_level_makes_f0_indeterminate_and_requires_review():
    pbr = {"principled_found": True, "ior": 1.45, "specular_ior_level": {"is_linked": True}}
    unreal = _engine_entry("unreal", pbr)
    assert unreal["properties"]["Specular"] is None and "Specular" in unreal["review_required"]
    godot = _engine_entry("godot", pbr)
    assert godot["properties"]["metallic_specular"] is None and "metallic_specular" in godot["review_required"]
    assert any(text.startswith(W_ENGINE_REVIEW_REQUIRED) for text in unreal["warnings"])


def test_constant_ior_and_level_still_produce_specular():
    pbr = {"principled_found": True, "ior": 1.45, "specular_ior_level": 0.5}
    assert _engine_entry("unreal", pbr)["properties"]["Specular"] is not None


# --- Nomenclatura: sufixo de LOD absurdamente longo não derruba o preset ------------------------------------------------


def test_preset_name_with_huge_lod_digits_does_not_crash():
    name = "SM_Crate_LOD" + "9" * 5000
    parsed = naming_presets.parse_preset_name(name, "unreal")
    assert parsed.lod_index is None
    fact = ObjectFact(name, "MESH")
    assert isinstance(naming_presets.check_names([fact], "unreal"), list)


# --- MCP: manifestos v3.1 (o formato gravado pelas exportações) são validados, não "migrados" --------------------------


def _mcp_module():
    name = "mcp_server_tool_for_correctness_audit"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / "mcp_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_mcp_validate_manifest_accepts_current_v31_manifest(tmp_path):
    mcp = _mcp_module()
    scene = SceneFacts(objects=(_mesh("SM_Crate"),), scene_name="Scene")
    manifest = build_export_manifest_v31(scene, target="godot", asset_basename="crate")
    server = mcp.McpServer(mcp.ServerConfig(workspace_roots=(tmp_path,)), environ={})
    result = server._tool_validate_manifest({"manifest": manifest}).data
    codes = {item["code"] for item in result["issues"]}
    assert "MANIFEST_MIGRATION_FAILED" not in codes and "MANIFEST_SCHEMA_INVALID" not in codes, result["issues"]
    assert result["ok"] and result["migrated_from"] is None and result["manifest_schema"].endswith("/v3.1")


def test_mcp_validate_manifest_reports_schema_violations_of_v31(tmp_path):
    mcp = _mcp_module()
    scene = SceneFacts(objects=(_mesh("SM_Crate"),), scene_name="Scene")
    manifest = build_export_manifest_v31(scene, target="godot", asset_basename="crate")
    manifest["export"]["verification"]["khronos_validated"] = "yes"
    server = mcp.McpServer(mcp.ServerConfig(workspace_roots=(tmp_path,)), environ={})
    result = server._tool_validate_manifest({"manifest": manifest}).data
    assert not result["ok"] and "MANIFEST_SCHEMA_INVALID" in {item["code"] for item in result["issues"]}


# --- Códigos de issue de core.rules estão documentados no docstring do módulo -------------------------------------------


def test_every_core_rules_issue_code_is_documented_in_the_module_docstring():
    source = (ROOT / "catalog_anchor/core/rules.py").read_text(encoding="utf-8")
    emitted = set(re.findall(r'_issue\(\s*IssueLevel\.\w+,\s*"([A-Z][A-Z0-9_]+)"', source))
    assert emitted, "padrão de busca de códigos deixou de casar"
    undocumented = sorted(code for code in emitted if f"``{code}``" not in (rules.__doc__ or ""))
    assert not undocumented, f"Documente em core/rules.py: {undocumented}"
