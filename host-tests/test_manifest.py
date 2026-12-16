"""Regressões do contrato versionado de manifesto."""

from catalog_anchor.core.manifest import build_export_manifest
from catalog_anchor.core.rules import ObjectFact, SceneFacts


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


def test_export_manifest_is_deterministic_for_same_inputs():
    scene = SceneFacts(objects=(ObjectFact(name="SM_Prop", object_type="MESH", has_uv_map=True, uv_count=1, collection_names=("Props",)),))
    left = build_export_manifest(scene, target="godot", asset_basename="props")
    right = build_export_manifest(scene, target="godot", asset_basename="props")
    assert left == right
    assert left["meshes"][0]["asset_id"] == right["meshes"][0]["asset_id"]


def test_manifest_does_not_assume_every_empty_is_socket():
    scene = SceneFacts(objects=(
        ObjectFact(name="SM_Box", object_type="MESH", has_uv_map=True, uv_count=1),
        ObjectFact(name="EmptyHelper", object_type="EMPTY"),
    ))
    manifest = build_export_manifest(scene, target="web")
    assert manifest["sockets"] == []


def test_manifest_validates_against_checked_in_json_schema():
    import json
    from pathlib import Path
    scene = SceneFacts(objects=(ObjectFact(name="SM_Prop", object_type="MESH", has_uv_map=True, uv_count=1, dimensions=(1, 1, 1)),))
    manifest = build_export_manifest(scene, target="godot")
    schema_path = Path(__file__).resolve().parents[1] / "catalog_anchor/schemas/catalog-anchor-manifest-v3.schema.json"
    validate(manifest, json.loads(schema_path.read_text(encoding="utf-8")))


def test_selection_manifest_contains_only_scope_material_textures_and_collections():
    from catalog_anchor.core.models import CollectionFact, MaterialFact, TextureFact
    from catalog_anchor.core.rules import ObjectFact, SceneFacts

    scene = SceneFacts(
        objects=(
            ObjectFact(name="SM_Selected", object_type="MESH", has_uv_map=True, uv_count=1,
                       material_names=("M_Selected",), collection_names=("Props",), is_selected=True),
            ObjectFact(name="SM_NotSelected", object_type="MESH", has_uv_map=True, uv_count=1,
                       material_names=("M_Other",), collection_names=("Other",), is_selected=False),
        ),
        materials=(
            MaterialFact(name="M_Selected", users=("SM_Selected",)),
            MaterialFact(name="M_Other", users=("SM_NotSelected",)),
        ),
        textures=(
            TextureFact(name="T_Selected", image_name="Selected.png", users_materials=("M_Selected",)),
            TextureFact(name="T_Other", image_name="Other.png", users_materials=("M_Other",)),
        ),
        collections=(
            CollectionFact(name="Scene Collection", child_names=("Props", "Other")),
            CollectionFact(name="Props", parent_name="Scene Collection", object_names=("SM_Selected", "SM_NotSelected")),
            CollectionFact(name="Other", parent_name="Scene Collection", object_names=("SM_NotSelected",)),
        ),
    )
    manifest = build_export_manifest(scene, target="godot", selection_only=True)
    assert [item["name"] for item in manifest["meshes"]] == ["SM_Selected"]
    assert [item["name"] for item in manifest["materials"]] == ["M_Selected"]
    assert [item["name"] for item in manifest["textures"]] == ["T_Selected"]
    assert {item["name"] for item in manifest["collections"]} == {"Scene Collection", "Props"}
    props = next(item for item in manifest["collections"] if item["name"] == "Props")
    assert props["objects"] == ["SM_Selected"]


def test_checked_in_current_manifest_example_validates():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "examples/expected_manifest_godot_v3.json").read_text(encoding="utf-8"))
    schema = json.loads((root / "catalog_anchor/schemas/catalog-anchor-manifest-v3.schema.json").read_text(encoding="utf-8"))
    validate(manifest, schema)
    assert manifest["export"]["status"] == "prepared"
    assert manifest["export"]["verification"]["level"] == "not_exported"
    assert manifest["meshes"] and manifest["sockets"] and manifest["collisions"]
