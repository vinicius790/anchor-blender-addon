"""P6-2: planejamento de marcas de asset, arquivo ``blender_assets.cats.txt`` e adaptador com ``bpy`` falso.

A aplicação real no Blender 5.3.1 é coberta por ``tests/blender/run_suite_integrations.py``.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalog_anchor.integrations import asset_browser as ab
from catalog_anchor.integrations import asset_browser_bpy as abb


def _manifest(status="verified", meshes=None, schema="catalog_anchor.export_manifest/v3.1", target="web", profile="web_product"):
    return {
        "schema": schema,
        "asset": {"name": "Cadeira"},
        "export": {"status": status, "target": target, "profile": profile, "format": "GLB"},
        "meshes": meshes if meshes is not None else [
            {"name": "SM_Chair", "kind": "static_mesh", "asset_id": "id-1"},
            {"name": "UCX_SM_Chair", "kind": "collision_convex", "asset_id": "id-2"},
            {"name": "SOCKET_Seat", "kind": "socket", "asset_id": "id-3"},
            {"name": "SM_Chair_LOD1", "kind": "lod_part", "asset_id": "id-4"},
        ],
    }


# ----------------------------------------------------------------------------- planejamento


def test_plan_refuses_exports_that_are_not_verified():
    for status in ("prepared", "failed", None):
        with pytest.raises(ab.AssetBrowserError) as error:
            ab.plan_asset_marks(_manifest(status=status))
        assert error.value.code == "EXPORT_NOT_VERIFIED"


def test_plan_marks_assets_and_skips_collision_and_socket_helpers():
    plan = ab.plan_asset_marks(_manifest())
    assert [mark.object_name for mark in plan.marks] == ["SM_Chair", "SM_Chair_LOD1"]
    assert [(item.object_name, item.reason) for item in plan.skipped] == [
        ("SOCKET_Seat", "tipo 'socket' é auxiliar de engine, não asset"),
        ("UCX_SM_Chair", "tipo 'collision_convex' é auxiliar de engine, não asset"),
    ]


def test_plan_tags_and_description_come_from_the_manifest():
    mark = ab.plan_asset_marks(_manifest()).marks[0]
    assert mark.tags == ("kind:static_mesh", "profile:web_product", "target:web")
    assert mark.description == "Cadeira · web/web_product · GLB"
    assert mark.asset_id == "id-1"
    assert mark.catalog_path == "Catalog Anchor/web/web_product"


def test_plan_rejects_unknown_schema_duplicates_and_missing_fields():
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.plan_asset_marks(_manifest(schema="outra_coisa/v1"))
    assert error.value.code == "MANIFEST_SCHEMA_UNKNOWN"
    duplicated = [
        {"name": "SM_A", "kind": "static_mesh", "asset_id": "1"},
        {"name": "SM_A", "kind": "static_mesh", "asset_id": "2"},
    ]
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.plan_asset_marks(_manifest(meshes=duplicated))
    assert error.value.code == "MESH_NAME_DUPLICATE"
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.plan_asset_marks(_manifest(meshes=[{"name": "SM_A", "kind": "static_mesh"}]))
    assert error.value.code == "MANIFEST_INVALID"


@pytest.mark.parametrize("target, profile", [("web/x", "p"), ("web", "a:b"), ("", "p"), ("web", "x" * 65), ("web", None)])
def test_catalog_segments_reject_separators_and_empty_or_long_values(target, profile):
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.catalog_path_for(target, profile)
    assert error.value.code == "CATALOG_SEGMENT_INVALID"


def test_catalog_uuid_is_deterministic_canonical_uuid5():
    first = ab.catalog_uuid("Catalog Anchor/web/web_product")
    assert first == ab.catalog_uuid("Catalog Anchor/web/web_product")
    assert first == str(uuid.uuid5(ab.CATALOG_NAMESPACE, "Catalog Anchor/web/web_product"))
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", first)
    assert ab.catalog_uuid("Catalog Anchor/web") != first


def test_catalogs_include_every_ancestor_in_order():
    entries = ab.build_catalogs("Catalog Anchor/unity/web_product")
    assert [entry.path for entry in entries] == ["Catalog Anchor", "Catalog Anchor/unity", "Catalog Anchor/unity/web_product"]
    assert [entry.simple_name for entry in entries] == ["Catalog Anchor", "unity", "web_product"]


# ----------------------------------------------------------------------------- arquivo de catálogos


def test_render_and_parse_round_trip_matches_blender_layout():
    catalogs = ab.build_catalogs("Catalog Anchor/godot/mobile")
    text = ab.render_catalog_file(catalogs)
    assert text.startswith("VERSION 1\n\n")
    assert text.endswith("\n")
    assert ab.parse_catalog_file(text) == tuple(sorted(catalogs, key=lambda entry: entry.path))


def test_parse_rejects_missing_header_malformed_lines_and_bad_uuid():
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.parse_catalog_file("VERSION 2\n\n")
    assert error.value.code == "CATALOG_FILE_INVALID"
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.parse_catalog_file("VERSION 1\n\nsem-separadores\n")
    assert error.value.code == "CATALOG_FILE_INVALID"
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.parse_catalog_file("VERSION 1\n\nNAO-E-UUID:Catalog Anchor:Catalog Anchor\n")
    assert error.value.code == "CATALOG_UUID_INVALID"


def test_parse_keeps_comments_and_blank_lines_out_of_the_catalog_list():
    text = "VERSION 1\n\n# comentário\n" + f"{ab.catalog_uuid('Catalog Anchor')}:Catalog Anchor:Catalog Anchor\n"
    assert [entry.path for entry in ab.parse_catalog_file(text)] == ["Catalog Anchor"]


def test_render_rejects_same_path_with_two_uuids_and_wrong_simple_name():
    first = ab.CatalogEntry("Catalog Anchor/web", ab.catalog_uuid("Catalog Anchor/web"), "web")
    other = ab.CatalogEntry("Catalog Anchor/web", "00000000-0000-4000-8000-000000000009", "web")
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.render_catalog_file([first, other])
    assert error.value.code == "CATALOG_CONFLICT"
    wrong = ab.CatalogEntry("Catalog Anchor/web", ab.catalog_uuid("Catalog Anchor/web"), "errado")
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.render_catalog_file([wrong])
    assert error.value.code == "CATALOG_SEGMENT_INVALID"


def test_merge_keeps_user_catalogs_and_refuses_conflicting_uuid():
    user = ab.CatalogEntry("Projeto/Props", "11111111-2222-4333-8444-555555555555", "Props")
    wanted = ab.build_catalogs("Catalog Anchor/web/web_product")
    merged = ab.merge_catalogs([user], wanted)
    assert "Projeto/Props" in {entry.path for entry in merged}
    assert len(merged) == 4
    clash = ab.CatalogEntry("Catalog Anchor/web", "00000000-0000-4000-8000-000000000001", "web")
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.merge_catalogs([clash], wanted)
    assert error.value.code == "CATALOG_CONFLICT"


def test_write_catalog_file_merges_existing_file_and_leaves_no_temporary(tmp_path: Path):
    library = tmp_path / "biblioteca"
    library.mkdir()
    (library / ab.CATALOG_FILE_NAME).write_text(
        "VERSION 1\n\n11111111-2222-4333-8444-555555555555:Projeto/Props:Props\n", encoding="utf-8",
    )
    target, final = ab.write_catalog_file(library, ab.build_catalogs("Catalog Anchor/web/web_product"))
    assert target == library / ab.CATALOG_FILE_NAME
    assert {entry.path for entry in final} == {
        "Projeto/Props", "Catalog Anchor", "Catalog Anchor/web", "Catalog Anchor/web/web_product",
    }
    text = target.read_text(encoding="utf-8")
    assert "\r" not in text
    assert {entry.path for entry in ab.parse_catalog_file(text)} == {entry.path for entry in final}
    assert not (library / (ab.CATALOG_FILE_NAME + ".tmp")).exists()


def test_write_catalog_file_refuses_a_file_as_library_directory(tmp_path: Path):
    not_a_dir = tmp_path / "arquivo.txt"
    not_a_dir.write_text("x", encoding="utf-8")
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.write_catalog_file(not_a_dir, ab.build_catalogs("Catalog Anchor/web"))
    assert error.value.code == "LIBRARY_NOT_DIRECTORY"


def test_write_catalog_file_reports_actionable_error_when_replace_fails(tmp_path: Path, monkeypatch):
    def refuse(src, dst):
        raise PermissionError(13, "Acesso negado")

    monkeypatch.setattr(ab.os, "replace", refuse)
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.write_catalog_file(tmp_path / "lib", ab.build_catalogs("Catalog Anchor/web"))
    assert error.value.code == "LIBRARY_WRITE_FAILED"
    assert "permissões" in str(error.value)
    assert not (tmp_path / "lib" / (ab.CATALOG_FILE_NAME + ".tmp")).exists()


def test_write_catalog_file_rejects_non_utf8_existing_file(tmp_path: Path):
    (tmp_path / ab.CATALOG_FILE_NAME).write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(ab.AssetBrowserError) as error:
        ab.write_catalog_file(tmp_path, ab.build_catalogs("Catalog Anchor/web"))
    assert error.value.code == "CATALOG_FILE_INVALID"


# ----------------------------------------------------------------------------- adaptador com bpy falso


class _Tags(list):
    def new(self, name, skip_if_exists=False):
        tag = SimpleNamespace(name=name)
        self.append(tag)
        return tag


class _AssetData:
    def __init__(self):
        self.catalog_id = ""
        self.description = ""
        self.tags = _Tags()


class _Preview:
    def __init__(self, size, pixels):
        self.image_size = size
        self.image_pixels_float = pixels


class _Object:
    def __init__(self, name, *, library=None, pixels=(0.2, 0.0, 0.0, 1.0), error=None):
        self.name = name
        self.library = library
        self.override_library = None
        self.asset_data = None
        self.preview = None
        self._pixels = list(pixels)
        self._error = error

    def asset_mark(self):
        self.asset_data = _AssetData()

    def asset_generate_preview(self):
        if self._error is not None:
            raise self._error
        self.preview = _Preview((128, 128), list(self._pixels))


class _Libraries:
    def __init__(self):
        self.calls = []

    def write(self, path, datablocks, fake_user=False):
        self.calls.append((path, sorted(obj.name for obj in datablocks), fake_user))
        Path(path).write_bytes(b"BLENDER-FAKE")


def _fake_bpy(*objects, filepath=""):
    return SimpleNamespace(data=SimpleNamespace(
        objects={obj.name: obj for obj in objects}, filepath=filepath, libraries=_Libraries(),
    ))


def _plan():
    return ab.plan_asset_marks(_manifest(meshes=[
        {"name": "SM_Chair", "kind": "static_mesh", "asset_id": "id-1"},
        {"name": "Missing", "kind": "static_mesh", "asset_id": "id-9"},
        {"name": "Linked", "kind": "static_mesh", "asset_id": "id-8"},
    ]))


def test_mark_assets_applies_metadata_catalog_and_skips_missing_and_linked(tmp_path: Path):
    chair = _Object("SM_Chair")
    bpy = _fake_bpy(chair, _Object("Linked", library=object()))
    result = abb.mark_assets(bpy, _plan(), library_dir=tmp_path / "lib", generate_previews=True)
    assert result.marked == ("SM_Chair",)
    assert result.missing == ("Missing",)
    assert result.linked == ("Linked",)
    assert chair.asset_data.catalog_id == ab.catalog_uuid("Catalog Anchor/web/web_product")
    assert chair.asset_data.description == "Cadeira · web/web_product · GLB"
    assert sorted(tag.name for tag in chair.asset_data.tags) == ["kind:static_mesh", "profile:web_product", "target:web"]
    assert result.previews == {"SM_Chair": abb.PREVIEW_GENERATED}
    assert result.catalog_file == tmp_path / "lib" / ab.CATALOG_FILE_NAME
    assert result.catalog_count == 3


def test_mark_assets_is_idempotent_and_does_not_duplicate_tags(tmp_path: Path):
    chair = _Object("SM_Chair")
    bpy = _fake_bpy(chair)
    plan = _plan()
    abb.mark_assets(bpy, plan, library_dir=None, generate_previews=False)
    abb.mark_assets(bpy, plan, library_dir=None, generate_previews=False)
    assert len(chair.asset_data.tags) == 3


def test_mark_assets_records_preview_failure_without_aborting():
    chair = _Object("SM_Chair", error=RuntimeError("sem GPU"))
    result = abb.mark_assets(_fake_bpy(chair), _plan(), library_dir=None, generate_previews=True)
    assert result.marked == ("SM_Chair",)
    assert result.previews["SM_Chair"] == "error: RuntimeError: sem GPU"
    assert result.catalog_file is None


def test_mark_assets_reports_black_preview_as_empty_and_skips_when_disabled():
    empty = _Object("SM_Chair", pixels=(0.0, 0.0, 0.0, 0.0))
    assert abb.mark_assets(_fake_bpy(empty), _plan(), generate_previews=True).previews["SM_Chair"] == abb.PREVIEW_EMPTY
    skipped = _Object("SM_Chair")
    assert abb.mark_assets(_fake_bpy(skipped), _plan(), generate_previews=False).previews["SM_Chair"] == abb.PREVIEW_SKIPPED
    assert skipped.preview is None


def test_write_asset_library_writes_only_marked_objects_with_fake_user(tmp_path: Path):
    chair = _Object("SM_Chair")
    chair.asset_mark()
    bpy = _fake_bpy(chair, _Object("Cenario"))
    target = abb.write_asset_library(bpy, ["SM_Chair", "Cenario", "Nao_existe"], tmp_path / "out" / "lib.blend")
    assert target.read_bytes() == b"BLENDER-FAKE"
    assert bpy.data.libraries.calls == [(str(tmp_path / "out" / "lib.blend"), ["SM_Chair"], True)]


def test_write_asset_library_refuses_to_overwrite_open_scene_and_empty_selection(tmp_path: Path):
    chair = _Object("SM_Chair")
    chair.asset_mark()
    target = tmp_path / "cena.blend"
    bpy = _fake_bpy(chair, filepath=str(target))
    with pytest.raises(ab.AssetBrowserError) as error:
        abb.write_asset_library(bpy, ["SM_Chair"], target)
    assert error.value.code == "LIBRARY_IS_OPEN_FILE"
    with pytest.raises(ab.AssetBrowserError) as error:
        abb.write_asset_library(_fake_bpy(_Object("Solto")), ["Solto"], tmp_path / "x.blend")
    assert error.value.code == "NOTHING_MARKED"
