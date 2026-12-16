"""Manifesto v3.1: schema, migração v3→v3.1, custom_props, hash/versão do .blend e verificação externa."""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from catalog_anchor.core.manifest import (
    SCHEMA_V31,
    apply_external_verification,
    build_export_manifest,
    build_export_manifest_v31,
    compute_blend_sha256,
    parse_blend_header,
    read_blend_version,
)
from catalog_anchor.core.migrations import (
    migrate_manifest_to_latest,
    migrate_manifest_to_v31,
    migrate_manifest_v3_to_v31,
)
from catalog_anchor.core.models import MaterialFact, ObjectFact, SceneFacts

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "catalog_anchor/schemas/catalog-anchor-manifest-v3.1.schema.json").read_text(encoding="utf-8"))
V3 = json.loads((ROOT / "fixtures/manifest_v3_crate.json").read_text(encoding="utf-8"))
EXPECTED = json.loads((ROOT / "fixtures/manifest_v31_crate_expected.json").read_text(encoding="utf-8"))


def validate(instance, schema):
    """Valida com ``jsonschema`` (extra ``dev``) ou, sem ele, com o validador stdlib do projeto."""
    try:
        import jsonschema
    except ModuleNotFoundError:
        from catalog_anchor.integrations import validate_json_schema

        violations = validate_json_schema(instance, schema)
        assert not violations, "; ".join(str(item) for item in violations[:10])
    else:
        jsonschema.validate(instance, schema)


def _scene() -> SceneFacts:
    return SceneFacts(
        objects=(
            ObjectFact(name="SM_Crate", object_type="MESH", has_uv_map=True, uv_count=1, is_selected=True,
                       material_names=("M_Wood",), custom_properties={"lod_group": "crate", "weight": 2.5}),
            ObjectFact(name="SM_Other", object_type="MESH", has_uv_map=True, uv_count=1,
                       custom_properties={"secret": True}),
            ObjectFact(name="SM_Plain", object_type="MESH", has_uv_map=True, uv_count=1),
        ),
        materials=(MaterialFact(name="M_Wood", users=("SM_Crate",), use_nodes=True,
                                principled_pbr={"base_color": [0.5, 0.25, 0.1, 1.0], "metallic": 0.0, "roughness": 0.7}),),
    )


def _header(version: str) -> bytes:
    return b"BLENDER-v" + version.encode() + b"\x00" * 32


def test_fixture_migration_matches_expected_and_validates_schema():
    migrated = migrate_manifest_v3_to_v31(V3)
    assert migrated == EXPECTED
    validate(migrated, SCHEMA)
    assert migrated["schema"] == SCHEMA_V31 and migrated["schema_version"] == 3


def test_migration_does_not_mutate_input_and_is_idempotent_via_to_v31():
    before = copy.deepcopy(V3)
    migrated = migrate_manifest_v3_to_v31(V3)
    assert V3 == before
    assert migrate_manifest_to_v31(migrated) == migrated
    assert migrate_manifest_to_v31(migrated) is not migrated


def test_migration_never_invents_verification_or_blend_facts():
    migrated = migrate_manifest_v3_to_v31(V3)
    verification = migrated["export"]["verification"]
    assert verification["khronos_validated"] is None and verification["engine_import_verified"] is None
    assert verification["external"] == [] and verification["level"] == "local_structural"
    assert migrated["asset"]["source_blend_sha256"] is None and migrated["asset"]["source_blend_version"] is None
    assert migrated["custom_props"] == {}
    metal = next(item for item in migrated["materials"] if item["name"] == "M_Metal")
    assert metal["evaluation"] == "not_evaluated" and metal["warnings"]
    wood = next(item for item in migrated["materials"] if item["name"] == "M_Wood")
    assert wood["evaluation"] == "constant" and wood["values"]["roughness"] == 0.68


def test_migration_accepts_known_blend_facts_and_rejects_other_schemas():
    migrated = migrate_manifest_v3_to_v31(V3, blend_sha256="b" * 64, blend_version="4.5", custom_props={"A": {"k": 1}})
    assert migrated["asset"]["source_blend_sha256"] == "b" * 64 and migrated["asset"]["source_blend_version"] == "4.5"
    assert migrated["custom_props"] == {"A": {"k": 1}}
    validate(migrated, SCHEMA)
    with pytest.raises(ValueError, match="v3"):
        migrate_manifest_v3_to_v31({"schema": "catalog_anchor.export_manifest/v2"})
    with pytest.raises(ValueError):
        migrate_manifest_to_v31({"schema": "other"})


def test_v2_manifest_migrates_all_the_way_to_v31():
    source = json.loads((ROOT / "examples/expected_manifest_godot.json").read_text(encoding="utf-8"))
    migrated = migrate_manifest_to_v31(source)
    validate(migrated, SCHEMA)
    assert migrated["schema"] == SCHEMA_V31


def test_latest_migration_is_still_v3():
    assert migrate_manifest_to_latest(V3)["schema"] == "catalog_anchor.export_manifest/v3"


def test_build_v31_collects_custom_props_scoped_and_validates():
    manifest = build_export_manifest_v31(_scene(), target="godot", selection_only=True)
    validate(manifest, SCHEMA)
    assert manifest["custom_props"] == {"SM_Crate": {"lod_group": "crate", "weight": 2.5}}
    full = build_export_manifest_v31(_scene(), target="godot")
    assert sorted(full["custom_props"]) == ["SM_Crate", "SM_Other"]
    wood = full["materials"][0]
    assert wood["name"] == "M_Wood" and wood["evaluation"] == "constant" and wood["values"]["metallic"] == 0.0
    assert build_export_manifest(_scene(), target="godot")["schema"].endswith("/v3")


def test_build_v31_records_blend_hash_and_version(tmp_path):
    blend = tmp_path / "scene.blend"
    blend.write_bytes(_header("405"))
    manifest = build_export_manifest_v31(_scene(), target="godot", blend_path=blend, source_blend=str(blend))
    assert manifest["asset"]["source_blend_sha256"] == hashlib.sha256(blend.read_bytes()).hexdigest()
    assert manifest["asset"]["source_blend_version"] == "4.5"
    assert manifest["asset"]["source_blend"] == "scene.blend"
    validate(manifest, SCHEMA)
    missing = build_export_manifest_v31(_scene(), target="godot", blend_path=tmp_path / "nope.blend")
    assert missing["asset"]["source_blend_sha256"] is None and missing["asset"]["source_blend_version"] is None


def test_blend_header_parsing_and_reading(tmp_path):
    assert parse_blend_header(b"BLENDER-v293") == "2.93"
    assert parse_blend_header(b"BLENDER_V402") == "4.2"
    assert parse_blend_header(b"BLENDER17-01v0500") == "5.0"
    assert parse_blend_header(b"NOTABLEND") is None
    plain = tmp_path / "a.blend"
    plain.write_bytes(_header("402"))
    packed = tmp_path / "b.blend"
    packed.write_bytes(gzip.compress(_header("293")))
    bogus = tmp_path / "c.blend"
    bogus.write_bytes(b"garbage garbage garbage")
    assert read_blend_version(plain) == "4.2"
    assert read_blend_version(packed) == "2.93"
    assert read_blend_version(bogus) is None
    assert read_blend_version(tmp_path / "missing.blend") is None
    with pytest.raises(FileNotFoundError):
        compute_blend_sha256(tmp_path / "missing.blend")


def test_apply_external_verification_khronos_pass_upgrades_level():
    result = apply_external_verification(V3, "gltf_validator", "gltf-validator", "2.0.0-dev.3.10", True, {"errors": 0})
    validate(result, SCHEMA)
    verification = result["export"]["verification"]
    assert verification["khronos_validated"] is True and verification["engine_import_verified"] is None
    assert verification["level"] == "external_specification" and verification["external_validator"] == "gltf-validator"
    assert verification["external"] == [{"kind": "gltf_validator", "tool": "gltf-validator",
                                          "version": "2.0.0-dev.3.10", "passed": True, "details": {"errors": 0}}]
    assert V3["export"]["verification"]["level"] == "local_structural"


def test_apply_external_verification_failure_and_rerun_replace_entry():
    failed = apply_external_verification(V3, "gltf_validator", "gltf-validator", "2.0", False, "2 erros")
    assert failed["export"]["verification"]["khronos_validated"] is False
    assert failed["export"]["verification"]["level"] == "local_structural"
    rerun = apply_external_verification(failed, "gltf_validator", "gltf-validator", "2.1", True)
    verification = rerun["export"]["verification"]
    assert len(verification["external"]) == 1 and verification["khronos_validated"] is True
    assert verification["level"] == "external_specification"
    again = apply_external_verification(rerun, "gltf_validator", "gltf-validator", "2.1", False)
    assert again["export"]["verification"]["level"] == "local_structural"


def test_apply_external_verification_engine_import_and_optimization():
    step = apply_external_verification(V3, "engine_import", "godot", "4.3", True)
    step = apply_external_verification(step, "engine_import", "unity", "6000", False)
    step = apply_external_verification(step, "gltf_optimization", "gltfpack", "1.0", True, {"size_ratio": 0.4})
    validate(step, SCHEMA)
    verification = step["export"]["verification"]
    assert verification["engine_import_verified"] is False and verification["khronos_validated"] is None
    assert verification["level"] == "local_structural" and len(verification["external"]) == 3


def test_apply_external_verification_accepts_gltfpack_result_dict_and_old_manifest():
    kwargs = {"kind": "gltf_optimization", "tool": "gltfpack", "version": "0.22", "passed": True, "details": {"a": [1]}}
    result = apply_external_verification(json.loads((ROOT / "examples/expected_manifest_godot.json").read_text(encoding="utf-8")), **kwargs)
    validate(result, SCHEMA)


@pytest.mark.parametrize("kwargs", [
    {"kind": "Bad Kind"}, {"kind": ""}, {"tool": " "}, {"version": ""}, {"passed": 1}, {"passed": "yes"},
    {"details": float("nan")}, {"details": object()},
])
def test_apply_external_verification_rejects_invalid_arguments(kwargs):
    args = {"kind": "engine_import", "tool": "godot", "version": "4.3", "passed": True, "details": None}
    args.update(kwargs)
    with pytest.raises(ValueError):
        apply_external_verification(V3, **args)


def test_apply_external_verification_rejects_unknown_schema():
    with pytest.raises(ValueError):
        apply_external_verification({"schema": "x"}, "engine_import", "godot", "4", True)


def test_selection_manifest_does_not_leak_unselected_material_users():
    scene = SceneFacts(
        objects=(
            ObjectFact(name="SM_A", object_type="MESH", has_uv_map=True, uv_count=1, is_selected=True, material_names=("M_X",)),
            ObjectFact(name="SM_B", object_type="MESH", has_uv_map=True, uv_count=1, is_selected=False, material_names=("M_X",)),
        ),
        materials=(MaterialFact(name="M_X", users=("SM_A", "SM_B")),),
    )
    scoped = build_export_manifest(scene, target="godot", selection_only=True)
    assert [m["used_by"] for m in scoped["materials"]] == [["SM_A"]]
    everything = build_export_manifest(scene, target="godot", selection_only=False)
    assert [m["used_by"] for m in everything["materials"]] == [["SM_A", "SM_B"]]
    v31 = build_export_manifest_v31(scene, target="godot", selection_only=True)
    assert [m["used_by"] for m in v31["materials"]] == [["SM_A"]]


def test_apply_external_verification_tolerates_manifest_without_external_list():
    manifest = copy.deepcopy(EXPECTED)
    del manifest["export"]["verification"]["external"]
    result = apply_external_verification(manifest, "gltf_validator", "gltf-validator", "2.0", True, {"errors": 0})
    assert [item["kind"] for item in result["export"]["verification"]["external"]] == ["gltf_validator"]
    assert result["export"]["verification"]["khronos_validated"] is True
    assert "external" not in manifest["export"]["verification"]  # entrada intacta
    manifest["export"]["verification"]["external"] = None
    again = apply_external_verification(manifest, "engine_import", "godot", "4.3", False)
    assert again["export"]["verification"]["engine_import_verified"] is False


def test_read_blend_version_returns_none_for_corrupt_compressed_files(tmp_path):
    corrupt_gzip = tmp_path / "corrupt_gzip.blend"
    corrupt_gzip.write_bytes(b"\x1f\x8b\x08\x00" + b"\xff" * 40)
    corrupt_zstd = tmp_path / "corrupt_zstd.blend"
    corrupt_zstd.write_bytes(b"\x28\xb5\x2f\xfd" + b"\xff" * 40)
    truncated = tmp_path / "truncated.blend"
    truncated.write_bytes(gzip.compress(_header("402"))[:12])
    for path in (corrupt_gzip, corrupt_zstd, truncated):
        assert read_blend_version(path) is None, path.name


def test_manifest_with_non_finite_fact_fails_with_actionable_location():
    scene = SceneFacts(objects=(
        ObjectFact(name="SM_A", object_type="MESH", has_uv_map=True, uv_count=1, dimensions=(1.0, float("nan"), 1.0)),
    ))
    with pytest.raises(ValueError) as caught:
        build_export_manifest(scene, target="godot")
    assert "$.meshes[0].dimensions[1]" in str(caught.value)
