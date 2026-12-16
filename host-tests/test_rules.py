"""Regras de domínio puros sobre ObjectFact/SceneFacts."""

from catalog_anchor.core.naming import classify_name
from catalog_anchor.core.profiles import get_profile
from catalog_anchor.core.report import IssueLevel
from catalog_anchor.core.rules import ObjectFact, SceneFacts, validate_object, validate_scene_facts


def _mesh(**kwargs):
    base = dict(name="SM_Crate", object_type="MESH", scale=(1.0, 1.0, 1.0), rotation_euler_deg=(0.0, 0.0, 0.0), has_uv_map=True, uv_count=1, material_names=("M_Wood",), is_selected=True)
    base.update(kwargs)
    return ObjectFact(**base)


def test_valid_static_mesh_passes():
    assert not [issue for issue in validate_object(_mesh()) if issue.level is IssueLevel.ERROR]


def test_scale_not_applied_is_error():
    assert any(issue.code == "SCALE_NOT_APPLIED" for issue in validate_object(_mesh(scale=(2.0, 1.0, 1.0))))


def test_missing_uv_is_error_for_render_mesh():
    assert any(issue.code == "UV_MISSING" for issue in validate_object(_mesh(has_uv_map=False, uv_count=0)))


def test_collision_mesh_skips_uv_requirement_but_requires_render_mesh():
    report = validate_scene_facts(SceneFacts(objects=(
        _mesh(name="SM_Crate"),
        _mesh(name="UCX_SM_Crate", has_uv_map=False, uv_count=0, material_names=()),
    )))
    issue_codes = {issue.code for issue in report.issues}
    assert "UV_MISSING" not in issue_codes
    assert "COLLISION_TARGET_MISSING" not in issue_codes


def test_unmatched_collision_is_error():
    report = validate_scene_facts(SceneFacts(objects=(_mesh(name="UCX_SM_Missing", has_uv_map=False, uv_count=0, material_names=()),)))
    assert any(issue.code == "COLLISION_TARGET_MISSING" for issue in report.errors)


def test_lod_requires_base_mesh():
    report = validate_scene_facts(SceneFacts(objects=(_mesh(name="SM_Crate_LOD1"),)))
    assert any(issue.code == "LOD_BASE_MISSING" for issue in report.errors)


def test_socket_must_reference_exported_parent():
    report = validate_scene_facts(SceneFacts(objects=(ObjectFact(name="SOCKET_Grip", object_type="EMPTY", parent_name="SM_Missing"),)))
    assert any(issue.code == "SOCKET_PARENT_MISSING" for issue in report.errors)


def test_scene_selection_and_units():
    scene = SceneFacts(objects=(_mesh(name="SM_A", is_selected=True), _mesh(name="SM_B", is_selected=False)), unit_scale=0.01, system="METRIC")
    report = validate_scene_facts(scene, selection_only=True)
    assert report.checked == 1
    assert any(issue.code == "UNIT_SCALE_NON_METER" for issue in report.warnings)


def test_armature_requires_skeleton_prefix():
    assert any(issue.code == "NAME_MISSING_PREFIX" for issue in validate_object(ObjectFact(name="Armature", object_type="ARMATURE")))


def test_scene_profile_reports_file_coordinates_without_mislabeling_scene_axes():
    report = validate_scene_facts(SceneFacts(objects=(_mesh(),)), profile=get_profile("godot"))
    issue = next(issue for issue in report.infos if issue.code == "PROFILE_OUTPUT_COORDINATES")
    assert "forward=+Z" in issue.message and "up=+Y" in issue.message
    assert not any(issue.code == "AXIS_PROFILE_DIFFERENCE" for issue in report.issues)


def test_inconsistent_mesh_metrics_are_reported_as_errors():
    fact = _mesh(
        vertex_count=-1,
        polygon_count=8,
        triangle_count=3,
        edge_count=4,
        non_manifold_edge_count=5,
        material_slot_count=0,
        material_names=("M_Wood",),
    )
    codes = {issue.code for issue in validate_object(fact)}
    assert "MESH_METRIC_INVALID" in codes
    assert "TRIANGLE_COUNT_INCONSISTENT" in codes
    assert "TOPOLOGY_COUNT_INCONSISTENT" in codes
    assert "MATERIAL_SLOT_COUNT_INCONSISTENT" in codes


def test_scene_coordinate_axes_must_be_valid_and_orthogonal():
    invalid = validate_scene_facts(SceneFacts(objects=(_mesh(),), forward_axis="Q", up_axis="Z"))
    conflict = validate_scene_facts(SceneFacts(objects=(_mesh(),), forward_axis="-Z", up_axis="Z"))
    assert any(issue.code == "SCENE_AXIS_INVALID" for issue in invalid.errors)
    assert any(issue.code == "SCENE_AXIS_CONFLICT" for issue in conflict.errors)


def test_lod_chain_with_huge_index_does_not_crash_and_lod0_start_is_not_a_gap():
    def mesh(name):
        return ObjectFact(name=name, object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_A",), is_selected=True)

    huge = SceneFacts(objects=(mesh("SM_A"), mesh("SM_A_LOD1"), mesh("SM_A_LOD" + "9" * 30)))
    report = validate_scene_facts(huge)
    codes = {issue.code for issue in report.issues}
    assert "RULE_MODULE_FAILED" not in codes and "LOD_SEQUENCE_GAP" in codes
    zero_based = SceneFacts(objects=(mesh("SM_A"), mesh("SM_A_LOD0"), mesh("SM_A_LOD1"), mesh("SM_A_LOD2")))
    codes = {issue.code for issue in validate_scene_facts(zero_based).issues}
    assert "LOD_SEQUENCE_START" in codes and "LOD_SEQUENCE_GAP" not in codes
    gapped = SceneFacts(objects=(mesh("SM_A"), mesh("SM_A_LOD1"), mesh("SM_A_LOD3")))
    assert "LOD_SEQUENCE_GAP" in {issue.code for issue in validate_scene_facts(gapped).issues}
    assert classify_name("SM_A_LOD" + "9" * 5000).lod_index is None
