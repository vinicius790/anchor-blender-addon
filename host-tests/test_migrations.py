"""Compatibilidade de leitura para manifestos v1 legados."""

import pytest

from catalog_anchor.core.migrations import migrate_manifest_v1_to_v2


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


def test_v1_manifest_migrates_without_inventing_world_data():
    old = {
        "schema": "catalog_anchor.export_manifest/v1",
        "target": "godot",
        "format": "gltf",
        "source_blend": "/private/work/scene.blend",
        "asset_basename": "crate",
        "units": {"system": "METRIC", "scale": 1.0, "forward": "-Y", "up": "Z"},
        "meshes": [{"name": "SM_Crate", "kind": "static_mesh", "lod_index": None, "materials": ["M_Wood"], "collections": ["Props"]}],
        "sockets": [{"name": "SOCKET_Grip", "parent": "SM_Crate", "location": [0, 0, 0], "rotation_euler_deg": [0, 0, 0]}],
        "materials": [{"name": "M_Wood", "used_by": ["SM_Crate"]}],
    }
    migrated = migrate_manifest_v1_to_v2(old)
    assert migrated["schema_version"] == 2
    assert migrated["export"]["status"] == "prepared"
    assert migrated["asset"]["source_blend"] == "scene.blend"
    assert migrated["meshes"][0]["location_local"] is None
    assert migrated["meshes"][0]["scale_local"] is None
    assert migrated["meshes"][0]["location_world"] is None
    assert migrated["textures"] == []
    import json
    from pathlib import Path
    schema_path = Path(__file__).resolve().parents[1] / "catalog_anchor/schemas/catalog-anchor-manifest-v2.schema.json"
    validate(migrated, json.loads(schema_path.read_text(encoding="utf-8")))
    assert "migrado de v1" in migrated["notes"][0]


def test_migration_rejects_unknown_schema():
    with pytest.raises(ValueError):
        migrate_manifest_v1_to_v2({"schema": "unknown"})


def test_v1_to_latest_migration_validates_against_v3_schema():
    import json
    from pathlib import Path
    from catalog_anchor.core.migrations import migrate_manifest_to_latest

    root = Path(__file__).resolve().parents[1]
    source = json.loads((root / "examples/expected_manifest_godot.json").read_text(encoding="utf-8"))
    migrated = migrate_manifest_to_latest(source)
    schema = json.loads((root / "catalog_anchor/schemas/catalog-anchor-manifest-v3.schema.json").read_text(encoding="utf-8"))
    validate(migrated, schema)
    assert migrated["schema_version"] == 3
    assert migrated["meshes"][0]["vertex_count"] is None
    assert migrated["export"]["output_files"] == []
    assert migrated["coordinate_system"]["file_forward_axis"] == "+Z"
    assert migrated["coordinate_system"]["file_up_axis"] == "+Y"


def test_latest_migration_rejects_unknown_version_without_mutating_input():
    import copy
    from catalog_anchor.core.migrations import migrate_manifest_to_latest

    source = {"schema": "catalog_anchor.export_manifest/v2", "export": {"target": "godot"}, "notes": []}
    before = copy.deepcopy(source)
    migrated = migrate_manifest_to_latest(source)
    assert migrated["schema_version"] == 3
    assert source == before


def test_v2_fbx_migration_does_not_invent_file_units_or_handedness():
    from catalog_anchor.core.migrations import migrate_manifest_v2_to_v3

    old = {
        "schema": "catalog_anchor.export_manifest/v2",
        "schema_version": 2,
        "asset": {"id": "legacy", "name": "Crate", "source_blend": "", "source_scene": ""},
        "export": {
            "status": "prepared", "target": "unreal", "profile": "unreal", "format": "FBX",
            "options": {}, "addon_version": "legacy", "blender_version": "", "output_files": [],
        },
        "coordinate_system": {
            "unit_system": "METRIC", "unit_scale": 1.0, "unit_name": "meter",
            "scene_forward_axis": "-Y", "scene_up_axis": "Z",
            "target_forward_axis": "-Z", "target_up_axis": "Y",
        },
        "meshes": [], "collisions": [], "sockets": [], "materials": [],
        "textures": [], "collections": [],
        "capabilities": {"supports_sockets": True, "supports_collisions": True, "supports_lods": True},
        "notes": [],
    }
    migrated = migrate_manifest_v2_to_v3(old)
    coordinate = migrated["coordinate_system"]
    assert coordinate["file_forward_axis"] == "-Z"
    assert coordinate["file_up_axis"] == "Y"
    assert coordinate["file_handedness"] == "unknown"
    assert coordinate["file_units"] == "unknown"
    assert migrated["capabilities"]["supports_animations"] is True
