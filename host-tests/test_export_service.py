"""Testes de transação, manifesto e sobrescrita do serviço de exportação."""

import json
from pathlib import Path

from catalog_anchor.core.results import ExportArtifact, ExportStatus
from catalog_anchor.core.rules import ObjectFact, SceneFacts
from catalog_anchor.application.export_service import execute_export


def _scene():
    return SceneFacts(objects=(ObjectFact(name="SM_Crate", object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",), collection_names=("Props",), is_selected=True),))


def _fake_glb_exporter(path, *, selected_only=True, export_format="GLB"):
    target = Path(path)
    target.write_bytes(b"CATALOG-ANCHOR-TEST-GLB" + b"x" * 128)
    return ExportArtifact(path=str(target), format="glb", size_bytes=target.stat().st_size, sha256="a" * 64, exporter="host-test-fake")


def test_export_service_publishes_asset_and_verified_manifest(tmp_path):
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake_glb_exporter)
    assert result.success
    assert result.status is ExportStatus.SUCCESS
    asset = tmp_path / "crate.glb"
    manifest = tmp_path / "crate.godot.catalog.json"
    assert asset.is_file() and asset.stat().st_size > 0
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["export"]["status"] == "verified"
    assert data["export"]["output_files"][0]["path"] == "crate.glb"
    assert not list(tmp_path.glob(".catalog-anchor-stage-*"))


def test_export_service_does_not_overwrite_without_permission(tmp_path):
    result1 = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake_glb_exporter)
    before = (tmp_path / "crate.glb").read_bytes()
    result2 = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake_glb_exporter)
    assert result1.success
    assert not result2.success
    assert result2.status is ExportStatus.BLOCKED
    assert (tmp_path / "crate.glb").read_bytes() == before


def test_export_service_blocks_invalid_scene(tmp_path):
    scene = SceneFacts(objects=(ObjectFact(name="WrongName", object_type="MESH", has_uv_map=True, uv_count=1, is_selected=True),))
    result = execute_export(scene, target="godot", output_dir=tmp_path, basename="invalid", exporter=_fake_glb_exporter)
    assert not result.success
    assert result.status is ExportStatus.BLOCKED
    assert not (tmp_path / "invalid.glb").exists()


def test_export_service_rejects_traversal(tmp_path):
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="../escape", exporter=_fake_glb_exporter)
    assert not result.success
    assert result.status is ExportStatus.BLOCKED
    assert not (tmp_path.parent / "escape.glb").exists()


def test_export_service_rolls_back_if_manifest_publication_fails(tmp_path, monkeypatch):
    target = tmp_path / "crate.glb"
    target.write_bytes(b"previous")
    def fail_manifest(*args, **kwargs):
        raise OSError("simulated manifest failure")
    import catalog_anchor.application.export_service as service
    # A falha ocorre antes do commit porque o manifesto é escrito no staging.
    monkeypatch.setattr(service, "write_manifest", fail_manifest)
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake_glb_exporter, overwrite=True)
    assert not result.success
    assert target.read_bytes() == b"previous"


def test_export_service_preserves_nested_gltf_dependencies(tmp_path):
    def fake_gltf_separate_exporter(path, *, selected_only=True, export_format="GLTF_SEPARATE"):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"asset":{"version":"2.0"},"images":[{"uri":"textures/albedo.png"}]}', encoding="utf-8")
        texture = target.parent / "textures" / "albedo.png"
        texture.parent.mkdir(parents=True, exist_ok=True)
        texture.write_bytes(b"fake-texture")
        return ExportArtifact(
            path=str(target),
            format="gltf",
            size_bytes=target.stat().st_size,
            sha256="c" * 64,
            auxiliary_files=(str(texture),),
            exporter="host-test-gltf-separate",
        )

    result = execute_export(
        _scene(),
        target="godot",
        output_dir=tmp_path,
        basename="crate_separate",
        export_format="GLTF",
        exporter=fake_gltf_separate_exporter,
    )
    assert result.success
    assert (tmp_path / "crate_separate.gltf").is_file()
    assert (tmp_path / "textures" / "albedo.png").read_bytes() == b"fake-texture"
    manifest = json.loads((tmp_path / "crate_separate.godot.catalog.json").read_text(encoding="utf-8"))
    output_paths = {item["path"] for item in manifest["export"]["output_files"]}
    assert output_paths == {"crate_separate.gltf", "textures/albedo.png"}
    assert str(tmp_path / "textures" / "albedo.png") in result.artifacts[0].auxiliary_files
