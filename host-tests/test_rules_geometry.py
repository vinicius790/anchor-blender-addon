"""Regras de geometria (rules_geometry): UV, colisão, LOD, modifiers, shape keys, topologia, orçamento e CAD."""

from __future__ import annotations

import pytest

from catalog_anchor.core import rules
from catalog_anchor.core.models import Budget, ModifierFact, ObjectFact, RuleOptions, SceneFacts, UVFacts
from catalog_anchor.core.profiles import GENERIC_PROFILE, get_profile
from catalog_anchor.core.report import IssueLevel
from catalog_anchor.core.rules_geometry import check_scene


def _mesh(name="SM_Crate", **kwargs):
    base = dict(object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",), is_selected=True)
    base.update(kwargs)
    return ObjectFact(name=name, **base)


def _run(objects, *, options=None, profile=GENERIC_PROFILE, **scene_kwargs):
    return check_scene(SceneFacts(objects=tuple(objects), **scene_kwargs), profile, options or RuleOptions())


def _codes(issues):
    return {issue.code for issue in issues}


def _only(issues, code):
    found = [issue for issue in issues if issue.code == code]
    assert len(found) == 1, found
    return found[0]


def test_empty_scene_and_clean_mesh_have_no_issues():
    assert _run([]) == []
    assert _run([_mesh(triangle_count=100, polygon_count=50, vertex_count=60)]) == []


# --- UV (P2-1 / P2-2) --------------------------------------------------------


def _uv(**kwargs):
    return _mesh(uv_metrics=(UVFacts(layer_name="UVMap", **kwargs),))


def test_texel_density_against_budget():
    options = RuleOptions(budget=Budget(min_texel_density_px_per_m=128, max_texel_density_px_per_m=1024))
    assert "UV_TEXEL_DENSITY_LOW" in _codes(_run([_uv(texel_density_px_per_m=64)], options=options))
    assert "UV_TEXEL_DENSITY_HIGH" in _codes(_run([_uv(texel_density_px_per_m=2048)], options=options))
    assert _run([_uv(texel_density_px_per_m=512)], options=options) == []
    assert _run([_uv(texel_density_px_per_m=64)]) == []  # sem limite definido


def test_uv_overlap_uses_budget_and_lightmap_is_stricter():
    options = RuleOptions(budget=Budget(max_uv_overlap_ratio=0.05))
    assert "UV_OVERLAP" in _codes(_run([_uv(overlap_ratio=0.2)], options=options))
    assert "UV_OVERLAP" not in _codes(_run([_uv(overlap_ratio=0.04)], options=options))
    lightmap = _mesh(uv_metrics=(UVFacts(layer_name="LightmapUV", overlap_ratio=0.01, out_of_bounds_ratio=0.5),))
    codes = _codes(_run([lightmap]))
    assert {"UV_LIGHTMAP_OVERLAP", "UV_OUT_OF_BOUNDS"} <= codes
    assert _only(_run([lightmap]), "UV_OUT_OF_BOUNDS").level is IssueLevel.WARNING
    assert _only(_run([_uv(out_of_bounds_ratio=0.5)]), "UV_OUT_OF_BOUNDS").level is IssueLevel.INFO


def test_uv_distortion_is_opt_in():
    fact = _uv(distortion_ratio=0.8)
    assert "UV_DISTORTION" not in _codes(_run([fact]))
    assert "UV_DISTORTION" in _codes(_run([fact], options=RuleOptions(uv_distortion_check=True)))
    assert "UV_DISTORTION" not in _codes(_run([_uv(distortion_ratio=0.1)], options=RuleOptions(uv_distortion_check=True)))


def test_invalid_uv_metrics_are_errors_and_none_is_ignored():
    issue = _only(_run([_uv(overlap_ratio=2.0, texel_density_px_per_m=float("nan"))]), "UV_METRIC_INVALID")
    assert issue.level is IssueLevel.ERROR and "overlap_ratio" in issue.message
    assert _run([_uv()]) == []


def test_texel_density_inconsistency_across_objects():
    objects = [
        _mesh("SM_A", uv_metrics=(UVFacts("UVMap", texel_density_px_per_m=100),)),
        _mesh("SM_B", uv_metrics=(UVFacts("UVMap", texel_density_px_per_m=500),)),
    ]
    assert _only(_run(objects), "UV_TEXEL_DENSITY_INCONSISTENT").path == "<scene>"


def test_collision_meshes_skip_uv_rules():
    options = RuleOptions(budget=Budget(max_uv_overlap_ratio=0.0))
    objects = [_mesh("UCX_SM_Crate_01", is_convex=True, uv_metrics=(UVFacts("UVMap", overlap_ratio=0.9),))]
    assert _run(objects, options=options) == []


# --- Colisão (P2-3) ----------------------------------------------------------


def test_non_convex_collision_is_error_and_unknown_is_info():
    issues = _run([_mesh("UCX_SM_Crate_01", is_convex=False), _mesh("UCX_SM_Crate_02"), _mesh("UBX_SM_Crate_01")])
    assert _only([i for i in issues if i.path == "UCX_SM_Crate_01"], "COLLISION_NOT_CONVEX").level is IssueLevel.ERROR
    assert _only(issues, "COLLISION_CONVEXITY_UNKNOWN").path == "UCX_SM_Crate_02"
    assert not any(i.path == "UCX_SM_Crate_01" and i.code == "COLLISION_CONVEXITY_UNKNOWN" for i in issues)
    assert _run([_mesh("UCX_SM_Crate_01", is_convex=True)]) == []
    assert _run([_mesh("SM_Crate", is_convex=False)]) == []  # só colisões


# --- LOD (P2-4) --------------------------------------------------------------


def _lods(*triangles, **extra):
    names = ["SM_Rock", *(f"SM_Rock_LOD{i}" for i in range(1, len(triangles)))]
    return [_mesh(name, triangle_count=count, **extra) for name, count in zip(names, triangles)]


def test_lod_ratio_checks_each_level():
    options = RuleOptions(budget=Budget(max_lod_ratio=0.5))
    issues = _run(_lods(1000, 600, 100), options=options)
    assert _only(issues, "LOD_RATIO_EXCEEDED").path == "SM_Rock_LOD1"
    assert _run(_lods(1000, 500, 200), options=options) == []
    assert _run(_lods(1000, 900)) == []  # sem limite


def test_lod_ratio_does_not_duplicate_not_reduced_and_handles_zero_base():
    options = RuleOptions(budget=Budget(max_lod_ratio=0.5))
    assert _run(_lods(100, 150), options=options) == []
    assert _run(_lods(0, 0), options=options) == []


def test_lod_materials_pivot_and_dimensions():
    base = _mesh("SM_Rock", triangle_count=100, dimensions=(2.0, 2.0, 2.0), world_location=(0.0, 0.0, 0.0))
    lod = _mesh(
        "SM_Rock_LOD1", triangle_count=50, material_names=("M_A", "M_B"), dimensions=(2.0, 2.0, 1.0),
        world_location=(1.0, 0.0, 0.0),
    )
    codes = _codes(_run([base, lod]))
    assert {"LOD_MATERIALS_INCREASE", "LOD_PIVOT_MISALIGNED", "LOD_DIMENSIONS_MISMATCH"} <= codes
    aligned = _mesh("SM_Rock_LOD1", triangle_count=50, dimensions=(2.0, 2.0, 1.95), world_location=(0.0, 0.0, 0.0))
    assert _run([base, aligned]) == []


def test_lod_without_base_is_left_to_core_rules():
    assert _run([_mesh("SM_Rock_LOD1", triangle_count=10)]) == []


# --- Modifiers (P2-7) --------------------------------------------------------


def test_modifier_visibility_mismatch_and_evaluated_info():
    fact = _mesh(modifiers=(ModifierFact("Mirror", "MIRROR", show_viewport=True, show_render=False),
                            ModifierFact("Arm", "ARMATURE")))
    issues = _run([fact])
    assert "'Mirror'" in _only(issues, "MODIFIER_VISIBILITY_MISMATCH").message
    assert _only(issues, "MODIFIERS_EVALUATED_ON_EXPORT").level is IssueLevel.INFO
    assert _run([_mesh(modifiers=(ModifierFact("Arm", "ARMATURE"),))]) == []


def test_modifiers_on_linked_duplicates():
    mods = (ModifierFact("Sub", "SUBSURF"),)
    explicit = _run([_mesh(modifiers=mods, is_linked_duplicate=True)])
    assert "MODIFIER_LINKED_DUPLICATE" in _codes(explicit)
    shared = _run([_mesh("SM_A", modifiers=mods, data_name="Shared"), _mesh("SM_B", data_name="Shared")])
    assert [i.path for i in shared if i.code == "MODIFIER_LINKED_DUPLICATE"] == ["SM_A"]
    assert "MODIFIER_LINKED_DUPLICATE" not in _codes(_run([_mesh(is_linked_duplicate=True)]))


def test_legacy_modifier_names_are_still_analyzed():
    assert "MODIFIERS_EVALUATED_ON_EXPORT" in _codes(_run([_mesh(modifier_names=("Bevel",))]))


# --- Shape keys (P2-8) -------------------------------------------------------


def test_shape_keys_per_format():
    fact = _mesh(shape_key_count=2, shape_key_names=("Basis", "Smile"))
    assert _run([fact]) == []
    assert "SHAPE_KEYS_UNSUPPORTED" in _codes(_run([fact], options=RuleOptions(export_format="OBJ")))
    assert "SHAPE_KEYS_UNSUPPORTED" not in _codes(_run([fact], options=RuleOptions(export_format="FBX")))


def test_shape_key_inbetweens_and_orphans():
    fact = _mesh(shape_key_count=3, shape_key_names=("Basis", "Smile", "Smile@0.5"))
    issues = _run([fact])
    assert "SHAPE_KEY_INBETWEEN_UNSUPPORTED" in _codes(issues) and "SHAPE_KEY_INBETWEEN_ORPHAN" not in _codes(issues)
    orphan = _mesh(shape_key_count=2, shape_key_names=("Basis", "Frown@0.3"))
    assert "SHAPE_KEY_INBETWEEN_ORPHAN" in _codes(_run([orphan]))


def test_shape_keys_with_topology_modifiers_and_inconsistent_count():
    fact = _mesh(shape_key_count=2, shape_key_names=("Basis", "A"), modifiers=(ModifierFact("Sub", "SUBSURF"),))
    assert "glTF" in _only(_run([fact]), "SHAPE_KEYS_WITH_MODIFIERS").message
    assert _only(_run([_mesh(shape_key_count=5, shape_key_names=("Basis",))]), "SHAPE_KEY_COUNT_INCONSISTENT").level is IssueLevel.ERROR
    armature_only = _mesh(shape_key_count=2, modifiers=(ModifierFact("Arm", "ARMATURE"),))
    assert "SHAPE_KEYS_WITH_MODIFIERS" not in _codes(_run([armature_only]))


# --- Topologia (P2-12) -------------------------------------------------------


def test_topology_ratios_and_ngons():
    fact = _mesh(
        polygon_count=100, triangle_count=300, edge_count=200, non_manifold_edge_count=40, degenerate_face_count=5,
    )
    assert {"TOPOLOGY_NON_MANIFOLD_HIGH", "TOPOLOGY_DEGENERATE_HIGH", "TOPOLOGY_NGONS_LIKELY"} <= _codes(_run([fact]))
    ok = _mesh(polygon_count=100, triangle_count=200, edge_count=200, non_manifold_edge_count=2, degenerate_face_count=0)
    assert _run([ok]) == []


def test_topology_limit_skips_and_zero_disables():
    big = _mesh(polygon_count=1000, triangle_count=2000, edge_count=2000, non_manifold_edge_count=1000)
    skipped = _run([big], options=RuleOptions(deep_topology_limit=500))
    assert _codes(skipped) == {"TOPOLOGY_ANALYSIS_SKIPPED"}
    assert _run([big], options=RuleOptions(deep_topology_limit=0)) == []
    assert "TOPOLOGY_NON_MANIFOLD_HIGH" in _codes(_run([big]))  # padrão cobre 1000 faces


# --- Orçamentos --------------------------------------------------------------


def test_budget_triangles_materials_and_texture_size():
    options = RuleOptions(budget=Budget(max_triangles=100, max_materials=1, max_texture_size_px=1024))
    fact = _mesh(
        triangle_count=500, material_names=("M_A", "M_B"),
        uv_metrics=(UVFacts("UVMap", texture_size_px=2048), UVFacts("Other", texture_size_px=512)),
    )
    assert {"BUDGET_TRIANGLES", "BUDGET_MATERIALS", "BUDGET_TEXTURE_SIZE"} <= _codes(_run([fact], options=options))
    within = _mesh(triangle_count=100, uv_metrics=(UVFacts("UVMap", texture_size_px=1024),))
    assert _run([within], options=options) == []


def test_budget_ignores_lods_and_collisions_and_uses_slot_fallback():
    options = RuleOptions(budget=Budget(max_triangles=100, max_materials=1))
    objects = [
        _mesh("SM_A", triangle_count=50),
        _mesh("SM_A_LOD1", triangle_count=40),
        _mesh("UCX_SM_A_01", triangle_count=9999, is_convex=True),
    ]
    assert _run(objects, options=options) == []
    slots = _mesh(material_names=(), material_slot_count=3, empty_material_slots=1)
    assert "BUDGET_MATERIALS" in _codes(_run([slots], options=options))


def test_budget_file_size_is_scene_level_estimate():
    heavy = _mesh(vertex_count=1_000_000, triangle_count=2_000_000)
    issue = _only(_run([heavy], options=RuleOptions(budget=Budget(max_file_size_mb=10))), "BUDGET_FILE_SIZE")
    assert issue.path == "<scene>"
    assert _run([_mesh(vertex_count=100, triangle_count=100)], options=RuleOptions(budget=Budget(max_file_size_mb=10))) == []


def test_profile_budget_is_inherited_and_overridden():
    fact = _mesh(triangle_count=20_000)
    mobile = get_profile("mobile")
    assert "BUDGET_TRIANGLES" in _codes(_run([fact], profile=mobile))
    assert "BUDGET_TRIANGLES" not in _codes(_run([fact], profile=mobile, options=RuleOptions(budget=Budget(max_triangles=50_000))))
    assert "BUDGET_TRIANGLES" not in _codes(_run([fact], profile=mobile, options=RuleOptions(inherit_profile_budget=False)))


# --- CAD (P3-7) --------------------------------------------------------------


def test_cad_rules_only_run_for_cad_sources():
    huge = _mesh(dimensions=(5000.0, 10.0, 10.0), triangle_count=400_000)
    assert _codes(_run([huge], unit_scale=0.001)) == set()
    cad = RuleOptions(cad_source=True)
    codes = _codes(_run([huge], options=cad))
    assert {"CAD_SCALE", "CAD_MESH_DENSITY"} <= codes


def test_cad_scale_unit_and_size_plausibility():
    cad = RuleOptions(cad_source=True)
    assert _only(_run([], options=cad, unit_scale=0.001), "CAD_SCALE").path == "<scene>"
    assert _only(_run([], options=cad, system="IMPERIAL"), "CAD_SCALE").path == "<scene>"
    tiny = _mesh(dimensions=(0.0001, 0.0001, 0.0001))
    assert "CAD_SCALE" in _codes(_run([tiny], options=cad))
    assert _run([_mesh(dimensions=(2.0, 1.0, 1.0), triangle_count=1000)], options=cad) == []
    # 0.001 de unit_scale aplicado: 5000 unidades = 5 m, plausível
    assert [i for i in _run([_mesh(dimensions=(5000.0, 1.0, 1.0))], options=cad, unit_scale=0.001) if i.path != "<scene>"] == []


# --- Grupos e integração -----------------------------------------------------


@pytest.mark.parametrize(("group", "fact", "options", "code"), [
    ("uv", _uv(distortion_ratio=0.9), dict(uv_distortion_check=True), "UV_DISTORTION"),
    ("collision", _mesh("UCX_SM_Crate_01", is_convex=False), {}, "COLLISION_NOT_CONVEX"),
    ("modifiers", _mesh(modifiers=(ModifierFact("M", "MIRROR", True, False),)), {}, "MODIFIER_VISIBILITY_MISMATCH"),
    ("shape_keys", _mesh(shape_key_count=1), dict(export_format="OBJ"), "SHAPE_KEYS_UNSUPPORTED"),
    ("topology", _mesh(polygon_count=1, triangle_count=9), {}, "TOPOLOGY_NGONS_LIKELY"),
    ("budget", _mesh(triangle_count=10), dict(budget=Budget(max_triangles=1)), "BUDGET_TRIANGLES"),
    ("cad", _mesh(dimensions=(9999.0, 1.0, 1.0)), dict(cad_source=True), "CAD_SCALE"),
])
def test_disabled_groups_silence_their_rules(group, fact, options, code):
    enabled = RuleOptions(**options)
    assert code in _codes(_run([fact], options=enabled))
    assert code not in _codes(_run([fact], options=enabled.with_groups(disable=[group])))


def test_lod_group_can_be_disabled():
    options = RuleOptions(budget=Budget(max_lod_ratio=0.1))
    assert "LOD_RATIO_EXCEEDED" in _codes(_run(_lods(100, 60), options=options))
    assert "LOD_RATIO_EXCEEDED" not in _codes(_run(_lods(100, 60), options=options.with_groups(disable=["lod"])))


def test_validate_scene_facts_runs_module_without_mutating_scene():
    scene = SceneFacts(objects=(_mesh("UCX_SM_Crate_01", is_convex=False), _mesh("SM_Crate")))
    snapshot = repr(scene)
    report = rules.validate_scene_facts(scene)
    assert report.has_code("COLLISION_NOT_CONVEX") and not report.has_code(rules.CODE_RULE_MODULE_FAILED)
    assert repr(scene) == snapshot


def test_results_are_deterministic_and_unique():
    objects = [_mesh("UCX_SM_B_01", is_convex=False), _mesh("UCX_SM_A_01", is_convex=False)]
    first, second = _run(objects), _run(list(reversed(objects)))
    assert sorted(i.sort_key() for i in first) == sorted(i.sort_key() for i in second)
    assert len(rules.run_rule_modules(SceneFacts(objects=tuple(objects)), modules=("catalog_anchor.core.rules_geometry",))) == 2


def test_shape_key_count_accepts_collector_convention_without_false_error():
    # O coletor grava ``shape_key_count`` sem a Basis (len(nomes) - 1) e ``shape_key_names`` com ela.
    collector_style = _mesh(shape_key_count=1, shape_key_names=("Basis", "Smile"))
    assert "SHAPE_KEY_COUNT_INCONSISTENT" not in _codes(_run([collector_style]))
    with_basis = _mesh(shape_key_count=2, shape_key_names=("Basis", "Smile"))
    assert "SHAPE_KEY_COUNT_INCONSISTENT" not in _codes(_run([with_basis]))
    broken = _mesh(shape_key_count=7, shape_key_names=("Basis", "Smile"))
    assert _only(_run([broken]), "SHAPE_KEY_COUNT_INCONSISTENT").level is IssueLevel.ERROR


def test_lod_pivot_compares_a_single_reference_frame():
    # Só a base tem posição mundial: comparar mundo x local geraria um desvio falso; usa-se o local de ambos.
    base = _mesh("SM_Rock", triangle_count=100, location=(5.0, 5.0, 5.0), world_location=(5.0, 5.0, 5.0))
    lod = _mesh("SM_Rock_LOD1", triangle_count=50, location=(5.0, 5.0, 5.0))
    assert "LOD_PIVOT_MISALIGNED" not in _codes(_run([base, lod]))
    moved = _mesh("SM_Rock_LOD1", triangle_count=50, location=(9.0, 5.0, 5.0))
    assert "LOD_PIVOT_MISALIGNED" in _codes(_run([base, moved]))
    mismatched_lengths = _mesh("SM_Rock_LOD1", triangle_count=50, location=(5.0, 5.0, 5.0), world_location=(5.0, 5.0))
    assert "RULE_MODULE_FAILED" not in _codes(_run([base, mismatched_lengths]))
