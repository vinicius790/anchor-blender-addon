"""Regressões de robustez/segurança: rollback de publicação, snapshots, integrações e executáveis externos."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

import catalog_anchor.application.export_service as service
from catalog_anchor.application.export_service import execute_export
from catalog_anchor.application.pre_export_snapshot import SnapshotError, create_pre_export_snapshot
from catalog_anchor.core.paths import find_executable
from catalog_anchor.core.results import ExportArtifact
from catalog_anchor.core.rules import ObjectFact, SceneFacts
from catalog_anchor.integrations import (
    HttpResponse,
    IntegrationConfigError,
    IntegrationError,
    SecretValue,
    load_json_document,
    validate_endpoint_url,
)
from catalog_anchor.integrations import kitsu, webhook


def _scene():
    return SceneFacts(objects=(ObjectFact(
        name="SM_Crate", object_type="MESH", has_uv_map=True, uv_count=1,
        material_names=("M_Wood",), collection_names=("Props",), is_selected=True),))


def _exporter(path, *, selected_only=True, export_format="GLB"):
    target = Path(path)
    target.write_bytes(b"NEW-GLB" + b"x" * 128)
    return ExportArtifact(path=str(target), format="glb", size_bytes=target.stat().st_size, sha256="a" * 64, exporter="fake")


# --------------------------------------------------------------------------- export_service


def _seed_previous(folder: Path) -> None:
    (folder / "crate.glb").write_bytes(b"previous-asset")
    (folder / "crate.godot.catalog.json").write_bytes(b"previous-manifest")


def test_failed_manifest_publication_restores_every_previous_file(tmp_path, monkeypatch):
    """O rollback interno + externo apagava os originais já restaurados (perda de dados)."""
    _seed_previous(tmp_path)
    real_replace = os.replace

    def flaky(src, dst):
        if Path(dst).parent == tmp_path and Path(src).name == "crate.godot.catalog.json" and ".backups" not in Path(src).parts:
            raise OSError("disco falhou na publicação do manifesto")
        return real_replace(src, dst)

    monkeypatch.setattr(service.os, "replace", flaky)
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_exporter, overwrite=True)
    monkeypatch.undo()
    assert not result.success
    assert (tmp_path / "crate.glb").read_bytes() == b"previous-asset"
    assert (tmp_path / "crate.godot.catalog.json").read_bytes() == b"previous-manifest"
    assert not list(tmp_path.glob(".catalog-anchor-stage-*"))


def test_unrestorable_backup_is_preserved_and_reported(tmp_path, monkeypatch):
    _seed_previous(tmp_path)
    real_replace = os.replace

    def flaky(src, dst):
        in_backups = ".backups" in Path(src).parts
        if Path(dst).parent == tmp_path and (Path(src).name == "crate.godot.catalog.json" or in_backups):
            raise OSError("falha persistente")
        return real_replace(src, dst)

    monkeypatch.setattr(service.os, "replace", flaky)
    result = execute_export(_scene(), target="godot", output_dir=tmp_path, basename="crate", exporter=_exporter, overwrite=True)
    monkeypatch.undo()
    assert not result.success
    assert ".backups" in result.message
    stages = list(tmp_path.glob(".catalog-anchor-stage-*"))
    assert stages and any(path.read_bytes() == b"previous-asset" for path in stages[0].rglob("crate.glb"))


def test_rollback_helper_is_idempotent(tmp_path):
    new = tmp_path / "a.glb"
    new.write_bytes(b"new")
    backup = tmp_path / "bak.glb"
    backup.write_bytes(b"old")
    published, backups = [new], {new: backup}
    assert service._rollback_publication(published, backups) == []
    assert new.read_bytes() == b"old" and not published and not backups
    assert service._rollback_publication(published, backups) == []
    assert new.read_bytes() == b"old"


def test_khronos_timeout_and_missing_binary_become_actionable_errors(monkeypatch):
    def timeout(*args, **kwargs):
        if "--version" in args[0]:
            return subprocess.CompletedProcess(args[0], 0, stdout="2.0.0\n", stderr="")
        raise subprocess.TimeoutExpired(args[0], 180)

    monkeypatch.setattr(service.subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="excedeu"):
        service._run_khronos("gltf_validator", Path("x.glb"))

    def missing(*args, **kwargs):
        raise FileNotFoundError("sem binário")

    monkeypatch.setattr(service.subprocess, "run", missing)
    with pytest.raises(RuntimeError, match="Khronos"):
        service._run_khronos("gltf_validator", Path("x.glb"))


# --------------------------------------------------------------------------- find_executable


def test_find_executable_ignores_binary_planted_in_cwd(tmp_path, monkeypatch):
    planted = tmp_path / "tool.exe"
    planted.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    elsewhere = tmp_path.parent / "bin"
    assert find_executable("tool", which=lambda name: str(planted), path_env=str(elsewhere)) is None
    assert find_executable("tool", which=lambda name: str(planted), path_env=os.pathsep.join([str(elsewhere), str(tmp_path)])) == str(planted)
    installed = str(elsewhere / "tool.exe")
    assert find_executable("tool", which=lambda name: installed, path_env=str(elsewhere)) == installed
    assert find_executable("tool", which=lambda name: None) is None


# --------------------------------------------------------------------------- pre_export_snapshot


def test_snapshot_numbering_survives_glob_metacharacters_in_name(tmp_path):
    blend = tmp_path / "scene[1].blend"
    blend.write_bytes(b"BLENDER-1")
    first = create_pre_export_snapshot(blend)
    blend.write_bytes(b"BLENDER-2")
    second = create_pre_export_snapshot(blend)
    assert first.path.name == "scene[1]_v001.blend" and second.path.name == "scene[1]_v002.blend"
    assert first.path.read_bytes() == b"BLENDER-1"  # nunca sobrescrito
    blend.write_bytes(b"BLENDER-3")
    assert create_pre_export_snapshot(blend).path.name == "scene[1]_v003.blend"


def test_snapshot_timestamp_collision_never_overwrites(tmp_path):
    blend = tmp_path / "scene.blend"
    moment = lambda: datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)  # noqa: E731
    blend.write_bytes(b"A")
    first = create_pre_export_snapshot(blend, mode="timestamp", now=moment)
    blend.write_bytes(b"B")
    second = create_pre_export_snapshot(blend, mode="timestamp", now=moment)
    assert first.path != second.path
    assert first.path.read_bytes() == b"A" and second.path.read_bytes() == b"B"


def test_snapshot_failure_leaves_no_staging_file(tmp_path):
    blend = tmp_path / "scene.blend"
    blend.write_bytes(b"A")

    def broken_save(staging: Path) -> None:
        staging.write_bytes(b"partial")
        raise OSError("disco cheio")

    with pytest.raises(SnapshotError):
        create_pre_export_snapshot(blend, save_copy=broken_save)
    assert not list((tmp_path / "_snapshots").glob(".*.tmp"))


# --------------------------------------------------------------------------- webhook


def test_verify_signature_never_raises_on_hostile_timestamps():
    secret = SecretValue("segredo-de-teste")
    body = b'{"x":1}'
    good = webhook.sign_body(secret, body, 1_700_000_000)
    assert webhook.verify_signature(secret, body, timestamp="1700000000", signature=good, now=1_700_000_010.0)
    for hostile in ("9" * 400, "1_700_000_000", "+1700000000", "\u0663\u0664", "1e9", "", "-5", "1700000000.5"):
        assert webhook.verify_signature(secret, body, timestamp=hostile, signature=good, now=1_700_000_010.0) is False
    assert webhook.verify_signature(secret, body, timestamp="1700000000", signature=good, now=1_700_000_010.0, tolerance_s=float("nan")) is False


# --------------------------------------------------------------------------- integrations (URL, JSON)


def test_endpoint_url_blocks_metadata_and_obfuscated_hosts():
    for bad in (
        "https://169.254.169.254/latest/meta-data",
        "https://[fe80::1]/x",
        "https://[::ffff:169.254.169.254]/x",
        "https://2130706433/x",
        "https://0x7f.1/x",
        "https://0.0.0.0/x",
        "https://224.0.0.1/x",
    ):
        with pytest.raises(IntegrationConfigError) as caught:
            validate_endpoint_url(bad, purpose="Kitsu")
        assert caught.value.code == "URL_HOST_BLOCKED", bad
    assert validate_endpoint_url("https://kitsu.example.com/api") == "https://kitsu.example.com/api"
    assert validate_endpoint_url("https://10.0.0.5:8443/api").startswith("https://10.0.0.5")
    assert validate_endpoint_url("http://127.0.0.1:8080/hook").startswith("http://127.0.0.1")


def test_deeply_nested_json_is_a_clean_integration_error(tmp_path):
    deep = b"[" * 200_000 + b"]" * 200_000
    with pytest.raises(IntegrationError):
        HttpResponse(200, {}, deep).json()
    path = tmp_path / "deep.json"
    path.write_bytes(deep)
    with pytest.raises(IntegrationError) as caught:
        load_json_document(path)
    assert caught.value.code == "INPUT_UNREADABLE"
    with pytest.raises(kitsu.KitsuManifestError):
        kitsu.load_manifest(path)


# --------------------------------------------------------------------------- kitsu


_TASK = "11111111-2222-3333-4444-555555555555"


def _manifest(**asset_extra):
    asset = {"id": "crate", "name": "SM_Crate", **asset_extra}
    return {"schema": kitsu.MANIFEST_SCHEMA_PREFIX + "3.1", "asset": asset,
            "export": {"status": "verified", "format": "GLB", "output_files": []}}


def test_kitsu_plan_refuses_overly_deep_manifest_instead_of_crashing(tmp_path):
    manifest = _manifest()
    node = manifest["asset"]
    for _ in range(200):
        node["x"] = {}
        node = node["x"]
    plan = kitsu.plan_publication(manifest, manifest_dir=tmp_path, options=kitsu.KitsuPublishOptions(task_id=_TASK))
    assert not plan.ok
    assert any(issue.code == "KITSU_MANIFEST_INVALID" for issue in plan.issues)


def test_kitsu_comment_never_leaks_absolute_windows_source_path(tmp_path):
    manifest = _manifest(source_blend="C:\\Users\\alice\\Secret Project\\crate.blend")
    plan = kitsu.plan_publication(manifest, manifest_dir=tmp_path, options=kitsu.KitsuPublishOptions(task_id=_TASK))
    assert plan.source_blend == "crate.blend"
    assert "alice" not in plan.comment and "Secret Project" not in plan.comment


def test_kitsu_unresolvable_output_path_is_an_issue_not_a_crash(tmp_path):
    manifest = _manifest()
    manifest["export"]["output_files"] = [{"path": "bad\x00name.glb", "size_bytes": 1, "sha256": "a" * 64}]
    plan = kitsu.plan_publication(manifest, manifest_dir=tmp_path, options=kitsu.KitsuPublishOptions(task_id=_TASK))
    assert not plan.ok


def test_kitsu_manifest_loader_rejects_nan_and_non_objects(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps([1, 2]), encoding="utf-8")
    with pytest.raises(kitsu.KitsuManifestError):
        kitsu.load_manifest(path)


# --------------------------------------------------------------------------- gltfpack


def test_gltfpack_summary_turns_hostile_documents_into_input_errors(tmp_path):
    from catalog_anchor.exporters import gltfpack

    for index, payload in enumerate((
        {"asset": {"version": "2.0"}, "accessors": 5},
        {"asset": {"version": "2.0"}, "images": 5},
        {"asset": {"version": "2.0"}, "meshes": 5},
        {"asset": {"version": "2.0"}, "nodes": 5},
        {"asset": {"version": "2.0"}, "images": [{"uri": "textures/a%00b.png"}]},
    )):
        path = tmp_path / f"hostile{index}.gltf"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(gltfpack.GltfpackInputError):
            gltfpack.summarize_gltf(path)
    deep = tmp_path / "deep.gltf"
    deep.write_text('{"asset": {"version": "2.0"}, "extras": ' + "[" * 100_000 + "]" * 100_000 + "}", encoding="utf-8")
    with pytest.raises(gltfpack.GltfpackInputError):
        gltfpack.summarize_gltf(deep)
    ok = tmp_path / "ok.gltf"
    ok.write_text(json.dumps({"asset": {"version": "2.0"}, "meshes": [{}], "nodes": [{"name": "n"}]}), encoding="utf-8")
    summary = gltfpack.summarize_gltf(ok)
    assert summary.mesh_count == 1 and summary.node_names == ("n",)


def test_gltfpack_gltf_size_limit(tmp_path, monkeypatch):
    from catalog_anchor.exporters import gltfpack

    monkeypatch.setattr(gltfpack, "MAX_JSON_CHUNK_BYTES", 16)
    path = tmp_path / "big.gltf"
    path.write_text(json.dumps({"asset": {"version": "2.0"}, "extras": "x" * 64}), encoding="utf-8")
    with pytest.raises(gltfpack.GltfpackInputError, match="limite"):
        gltfpack.summarize_gltf(path)


def test_find_gltfpack_ignores_binary_planted_in_cwd(tmp_path, monkeypatch):
    from catalog_anchor.exporters import gltfpack

    planted = tmp_path / "gltfpack.exe"
    planted.write_bytes(b"MZ")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    environ = {"PATH": str(tmp_path.parent / "elsewhere")}
    assert gltfpack.find_gltfpack(environ=environ, which=lambda name: str(planted)) is None
    assert gltfpack.find_gltfpack(environ={"PATH": str(tmp_path)}, which=lambda name: str(planted)) == planted.resolve()


# --------------------------------------------------------------------------- OBJ / USD


def test_obj_continuation_lines_are_capped_in_total(tmp_path, monkeypatch):
    from catalog_anchor.exporters import obj as obj_module

    monkeypatch.setattr(obj_module, "MAX_LINE_BYTES", 64)
    path = tmp_path / "m.obj"
    path.write_text("v 0 0 0\n" + "v 1 \\\n" * 40 + "2\nf 1 1 1\n", encoding="utf-8")
    with pytest.raises(obj_module.ObjValidationError) as caught:
        obj_module.validate_obj_file(path)
    assert caught.value.code == "OBJ_LINE_TOO_LONG"


def test_obj_mtllib_with_nul_or_invalid_names_is_a_validation_error(tmp_path):
    from catalog_anchor.exporters import obj as obj_module

    path = tmp_path / "m.obj"
    path.write_bytes(b"mtllib my lib\x00.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    with pytest.raises(obj_module.ObjValidationError):
        obj_module.validate_obj_file(path)


def test_usda_asset_path_and_asset_count_are_capped(tmp_path, monkeypatch):
    from catalog_anchor.exporters import usd as usd_module

    monkeypatch.setattr(usd_module, "MAX_ASSET_PATH_CHARS", 32)
    path = tmp_path / "huge.usda"
    path.write_text('#usda 1.0\ndef Xform "R"\n{\n    asset a = @@@' + "x" * 500 + "@@@\n}\n", encoding="utf-8")
    with pytest.raises(usd_module.UsdValidationError) as caught:
        usd_module.validate_usd_file(path)
    assert caught.value.code == "USDA_ASSET_PATH_INVALID"
    monkeypatch.setattr(usd_module, "MAX_ASSET_PATH_CHARS", 64 * 1024)
    monkeypatch.setattr(usd_module, "MAX_USDA_ASSETS", 3)
    path.write_text('#usda 1.0\ndef Xform "R"\n{\n' + "".join(f"    asset a{i} = @t{i}.png@\n" for i in range(10)) + "}\n", encoding="utf-8")
    with pytest.raises(usd_module.UsdValidationError) as caught:
        usd_module.validate_usd_file(path)
    assert caught.value.code == "USDA_TOO_MANY_ASSETS"


# --------------------------------------------------------------------------- parsers de entrada não confiável


def test_config_loaders_turn_deep_nesting_into_config_errors(tmp_path):
    from catalog_anchor.core.config import ConfigError, load_config_file, parse_override_assignments

    toml_path = tmp_path / "catalog_anchor.toml"
    toml_path.write_text("a = " + "[" * 100_000 + "]" * 100_000 + "\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config_file(toml_path)
    # ``--set chave=<json aninhado>`` cai para texto em vez de abortar a CLI
    assert parse_override_assignments(["budget.note=" + "[" * 100_000])["budget"]["note"].startswith("[[[")


def test_caption_json_deep_nesting_is_a_parse_error():
    from catalog_anchor.core.captions import CaptionParseError, parse_json_captions

    with pytest.raises(CaptionParseError):
        parse_json_captions("[" * 100_000 + "]" * 100_000)


def test_html_report_reader_rejects_deeply_nested_json(tmp_path):
    from catalog_anchor.core import report_html

    path = tmp_path / "m.json"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    with pytest.raises(report_html.HtmlReportError):
        report_html._read_json(path, "manifesto")


def _mcp_module():
    import importlib.util
    import sys

    name = "mcp_server_tool_for_tests"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / "tools" / "mcp_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_mcp_server_survives_deeply_nested_json_lines(tmp_path):
    mcp = _mcp_module()
    server = mcp.McpServer(mcp.ServerConfig(workspace_roots=(tmp_path,)), environ={})
    reply = json.loads(server.handle_line("[" * 200_000 + "]" * 200_000))
    assert reply["error"]["code"] == -32700
    assert mcp._parse_result_line(mcp.RESULT_PREFIX + "[" * 200_000) is None


def test_mcp_server_never_picks_a_blender_planted_in_the_workspace(tmp_path, monkeypatch):
    mcp = _mcp_module()
    planted = tmp_path / "blender"
    planted.write_bytes(b"#!/bin/sh\n")
    monkeypatch.chdir(tmp_path)
    server = mcp.McpServer(mcp.ServerConfig(workspace_roots=(tmp_path,)), which=lambda name: None, environ={"PATH": ""})
    with pytest.raises(mcp.ToolError) as caught:
        server.resolve_blender()
    assert caught.value.code == "BLENDER_NOT_CONFIGURED"
    explicit = mcp.McpServer(mcp.ServerConfig(workspace_roots=(tmp_path,), blender_executable=str(planted)), environ={})
    assert explicit.resolve_blender() == str(planted)


# --------------------------------------------------------------------------- ferramentas de linha de comando


def _load_tool(name: str):
    import importlib.util
    import sys

    module_name = f"tool_{name}_for_security_tests"
    spec = importlib.util.spec_from_file_location(module_name, Path(__file__).resolve().parents[1] / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_find_executable_accepts_explicit_paths_but_not_bare_names_from_cwd(tmp_path, monkeypatch):
    binary = tmp_path / "validator"
    binary.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    assert find_executable("validator", which=lambda name: None) is None  # nome simples: só o PATH vale
    assert find_executable(str(binary), which=lambda name: None) == str(binary.resolve())
    assert find_executable(str(tmp_path / "ausente"), which=lambda name: None) is None


def test_validate_gltf_tool_times_out_instead_of_hanging(tmp_path, monkeypatch, capsys):
    tool = _load_tool("validate_gltf")
    glb = tmp_path / "a.glb"
    glb.write_bytes(b"x" * 32)
    validator = tmp_path / "gltf_validator"
    validator.write_bytes(b"")
    seen: dict = {}

    def hang(command, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(tool.subprocess, "run", hang)
    code = tool.main([str(glb), "--validator", str(validator)])
    assert code == 1 and seen["timeout"] == tool.VALIDATOR_TIMEOUT_S and seen["stdin"] is subprocess.DEVNULL
    assert "excedeu" in capsys.readouterr().err


def test_blender_extension_tool_runs_commands_with_timeout(monkeypatch):
    tool = _load_tool("blender_extension")
    seen: dict = {}
    monkeypatch.setattr(tool.subprocess, "run", lambda command, **kwargs: seen.update(kwargs))
    tool.run(["blender", "--version"])
    assert seen["timeout"] == tool.COMMAND_TIMEOUT_S and seen["check"] is True and "shell" not in seen
