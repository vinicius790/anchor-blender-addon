"""Contrato de exportação de animações explícita e não destrutiva."""

import json
from pathlib import Path

from catalog_anchor.application.export_service import execute_export
from catalog_anchor.core.results import ExportArtifact, ExportStatus
from catalog_anchor.core.rules import ObjectFact, SceneFacts


def _scene():
    return SceneFacts(objects=(
        ObjectFact(
            name="SKEL_Rig", object_type="ARMATURE", is_selected=True,
            collection_names=("Characters",),
        ),
        ObjectFact(
            name="SK_Character", object_type="MESH", is_selected=True,
            parent_name="SKEL_Rig", has_uv_map=True, uv_count=1,
            material_names=("M_Body",), collection_names=("Characters",),
        ),
    ))


def _exporter(path, *, selected_only=True, export_format="GLB", export_animations=False):
    output = Path(path)
    output.write_bytes(b"fake-animation-test-artifact" * 8)
    return ExportArtifact(
        path=str(output), format="glb", size_bytes=output.stat().st_size,
        sha256="d" * 64, exporter="animation-contract-test",
    )


def test_armature_warns_when_animation_is_disabled_and_manifest_records_setting(tmp_path):
    result = execute_export(
        _scene(), target="godot", output_dir=tmp_path, basename="character",
        exporter=_exporter, export_animations=False,
    )
    assert result.success
    assert result.status is ExportStatus.SUCCESS_WITH_WARNINGS
    assert any(item.code == "ANIMATIONS_NOT_EXPORTED" for item in result.warnings)
    manifest = json.loads((tmp_path / "character.godot.catalog.json").read_text(encoding="utf-8"))
    assert manifest["export"]["options"]["export_animations"] is False


def test_animation_enabled_is_forwarded_and_removes_omission_warning(tmp_path):
    observed = {}

    def exporter(path, *, selected_only=True, export_format="GLB", export_animations=False):
        observed["export_animations"] = export_animations
        return _exporter(path, selected_only=selected_only, export_format=export_format, export_animations=export_animations)

    result = execute_export(
        _scene(), target="godot", output_dir=tmp_path, basename="animated",
        exporter=exporter, export_animations=True,
    )
    assert result.success
    assert observed["export_animations"] is True
    assert not any(item.code == "ANIMATIONS_NOT_EXPORTED" for item in result.warnings)
    manifest = json.loads((tmp_path / "animated.godot.catalog.json").read_text(encoding="utf-8"))
    assert manifest["export"]["options"]["export_animations"] is True
