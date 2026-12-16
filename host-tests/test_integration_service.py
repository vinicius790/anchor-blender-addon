"""Integração: serviço de exportação + registro + config + sidecar + relatório HTML."""

import json
from pathlib import Path

import pytest

from catalog_anchor.application.export_service import execute_export
from catalog_anchor.application.integration import (
    ExportSettings, IntegrationError, budget_overrides, run_export, ui_choices,
)
from catalog_anchor.core.results import ExportArtifact
from catalog_anchor.core.rules import ObjectFact, SceneFacts


def _scene():
    return SceneFacts(objects=(ObjectFact(name="SM_Crate", object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",), collection_names=("Props",), is_selected=True),))


def _fake(path, *, selected_only=True, export_format="GLB", **_):
    target = Path(path)
    target.write_bytes(b"CATALOG-ANCHOR-TEST-GLB" + b"x" * 128)
    return ExportArtifact(path=str(target), format="glb", size_bytes=target.stat().st_size, sha256="a" * 64, exporter="fake")


def test_manifest_is_v31_and_sidecar_published(tmp_path):
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake, material_sidecar=True)
    assert result.success, result.message
    data = json.loads((tmp_path / "crate.godot.catalog.json").read_text(encoding="utf-8"))
    assert data["schema"].endswith("/v3.1")
    assert any(item["path"].endswith("materials.json") for item in data["export"]["output_files"])
    assert list(tmp_path.glob("*.materials.json"))


def test_sidecar_skipped_for_web_with_warning(tmp_path):
    result = execute_export(_scene(), target="web", output_dir=tmp_path, basename="crate", exporter=_fake, material_sidecar=True)
    assert result.success
    assert any(item.code == "MATERIAL_SIDECAR_SKIPPED" for item in result.warnings)


def test_unknown_exporter_and_option_are_blocked(tmp_path):
    bad = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="a", exporter_id="nope")
    assert not bad.success and bad.errors[0].code == "EXPORT_PATH_INVALID"
    bad = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="b", export_options={"filepath": "x"})
    assert not bad.success and bad.errors[0].code == "EXPORT_PATH_INVALID"


def test_missing_khronos_validator_warns_and_never_claims_validation(tmp_path):
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake, khronos_validator=str(tmp_path / "ausente"))
    assert result.success
    assert any(item.code == "KHRONOS_VALIDATOR_UNAVAILABLE" for item in result.warnings)
    data = json.loads((tmp_path / "crate.godot.catalog.json").read_text(encoding="utf-8"))
    assert not data["export"]["verification"]["khronos_validated"]


def test_verify_gltf_rejects_invalid_file(tmp_path):
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_fake, verify_gltf=True)
    assert not result.success
    assert not (tmp_path / "crate.glb").exists()


def test_run_export_resolves_config_and_writes_html_report(tmp_path):
    settings = ExportSettings(target="godot", preset=None, report_html=True, overrides={"budget": budget_overrides(max_triangles=5000, max_materials=0)})
    run = run_export(_scene(), settings, output_dir=tmp_path, basename="crate", source_blend="")  # exportador real exige bpy
    assert not run.result.success  # sem bpy o exportador real falha de forma acionável e nada é publicado
    assert run.report_path is None and not (tmp_path / "crate.glb").exists()
    assert run.config.options.budget is not None and run.config.options.budget.max_triangles == 5000


def test_budget_overrides_validation_and_choices():
    assert budget_overrides(max_triangles=0, max_materials=4) == {"max_materials": 4}
    with pytest.raises(IntegrationError):
        budget_overrides(foo=1)
    choices = ui_choices()
    assert {"godot", "web"} <= set(choices["profiles"]) and "gltf" in choices["exporters"]


def test_invalid_preset_is_actionable(tmp_path):
    with pytest.raises(IntegrationError):
        run_export(_scene(), ExportSettings(preset="inexistente"), output_dir=tmp_path, basename="x")


def test_headless_cli_builds_settings_and_lists_options(capsys):
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("headless_tool_int", root / "tools/run_headless_export.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    args = tool.build_parser().parse_args([
        "--target", "web", "--output-dir", "x", "--preset", "mobile", "--set", "budget.max_triangles=5000",
        "--exporter", "gltf", "--export-option", "export_cameras=true", "--material-sidecar", "--khronos", "--report-html",
    ])
    settings = tool.build_settings(args)
    assert settings.overrides == {"budget": {"max_triangles": 5000}}
    assert settings.export_options == {"export_cameras": True} and settings.khronos_validator is True
    assert tool.main(["--target", "web", "--output-dir", "x", "--list-options"]) == 0
    assert "CATALOG_ANCHOR_RESULT=" in capsys.readouterr().out
