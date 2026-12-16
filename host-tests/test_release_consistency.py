"""Consistência de release: versão única, empacotamento reprodutível, wheel stdlib, permissões e quality gate."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
from pathlib import Path
import sys
import tomllib
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))["version"]


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"release_test_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pack_extension = _load_tool("pack_extension")
build_wheel = _load_tool("build_wheel")
quality_gate = _load_tool("quality_gate")
check_release = _load_tool("check_release")


def _fake_addon(base: Path) -> Path:
    addon = base / "addon"
    (addon / "core").mkdir(parents=True)
    (addon / "presets").mkdir()
    (addon / "__pycache__").mkdir()
    (addon / "__init__.py").write_text('bl_info = {"version": (9, 9, 9)}\n', encoding="utf-8")
    (addon / "blender_manifest.toml").write_text('id = "demo"\nversion = "9.9.9"\n', encoding="utf-8")
    (addon / "core" / "__init__.py").write_text("", encoding="utf-8")
    (addon / "core" / "rules.py").write_text("X = 1\n", encoding="utf-8")
    (addon / "presets" / "mobile.json").write_text("{}\n", encoding="utf-8")
    (addon / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (addon / "__pycache__" / "__init__.cpython-311.pyc").write_bytes(b"\x00junk")
    (addon / "core" / "stale.pyc").write_bytes(b"\x00junk")
    (addon / "Thumbs.db").write_bytes(b"junk")
    return addon


# --- versão ---------------------------------------------------------------------------------------------


def test_project_version_is_consistent_everywhere():
    status, detail = quality_gate.check_version_consistency(ROOT)
    assert status == quality_gate.STATUS_PASSED, detail


def test_version_check_reports_divergent_changelog_and_hardcoded_defaults(tmp_path):
    for relative in ("catalog_anchor/blender_manifest.toml", "pyproject.toml", "catalog_anchor/__init__.py"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((ROOT / relative).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## 1.1.0 — antigo\n", encoding="utf-8")
    panel = tmp_path / "catalog_anchor/ui/panel.py"
    panel.parent.mkdir(parents=True)
    panel.write_text('layout.label(text=f"Catalog Anchor 0.9.0 · Scene: {x}")\n', encoding="utf-8")
    (tmp_path / "release").mkdir()
    (tmp_path / "release/catalog_anchor-0.9.0-extension.zip").write_bytes(b"")
    with pytest.raises(ValueError) as error:
        quality_gate.check_version_consistency(tmp_path)
    message = str(error.value)
    assert "CHANGELOG.md" in message and "1.1.0" in message
    assert "catalog_anchor/ui/panel.py" in message and "0.9.0" in message
    assert "release/catalog_anchor-0.9.0-extension.zip" in message


# --- empacotamento da extensão ----------------------------------------------------------------------------


def test_pack_extension_is_reproducible_safe_and_complete(tmp_path, monkeypatch):
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)  # o gate/CI pode exportá-la para fixar as datas do release
    addon = _fake_addon(tmp_path)
    first = pack_extension.pack(tmp_path / "a.zip", addon=addon)
    second = pack_extension.pack(tmp_path / "b.zip", addon=addon)
    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        names = archive.namelist()
        assert names == sorted(names)
        assert set(names) == {"LICENSE", "__init__.py", "blender_manifest.toml", "core/__init__.py", "core/rules.py", "presets/mobile.json"}
        for info in archive.infolist():
            assert (info.external_attr >> 16) & 0o777 == 0o644, info.filename
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
        assert archive.testzip() is None


def test_pack_extension_honours_source_date_epoch(tmp_path, monkeypatch):
    addon = _fake_addon(tmp_path)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1767225600")  # 2026-01-01T00:00:00Z
    packed = pack_extension.pack(tmp_path / "dated.zip", addon=addon)
    with zipfile.ZipFile(packed) as archive:
        assert {info.date_time[:3] for info in archive.infolist()} == {(2026, 1, 1)}


def test_pack_extension_refuses_directory_without_manifest(tmp_path):
    (tmp_path / "not_an_addon").mkdir()
    (tmp_path / "not_an_addon" / "__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        pack_extension.pack(tmp_path / "x.zip", addon=tmp_path / "not_an_addon")
    assert not (tmp_path / "x.zip").exists() and not (tmp_path / "x.zip.tmp").exists()


def test_pack_extension_default_name_follows_manifest_version():
    assert pack_extension.default_output().name == f"catalog_anchor-{VERSION}-extension.zip"


def test_real_extension_package_has_presets_schemas_license_and_passes_release_audit(tmp_path):
    packed = pack_extension.pack(tmp_path / "release" / f"catalog_anchor-{VERSION}-extension.zip")
    with zipfile.ZipFile(packed) as archive:
        names = set(archive.namelist())
    on_disk = {path.name for path in (ROOT / "catalog_anchor/presets").glob("*.json")}
    assert on_disk and {f"presets/{name}" for name in on_disk} <= names
    schemas = {path.name for path in (ROOT / "catalog_anchor/schemas").glob("*.json")}
    assert {"catalog-anchor-config-v1.schema.json", "catalog-anchor-manifest-v3.1.schema.json"} <= schemas
    assert {f"schemas/{name}" for name in schemas} <= names
    assert {"LICENSE", "blender_manifest.toml", "__init__.py", "integrations/kitsu.py", "exporters/registry.py"} <= names
    options = check_release.AuditOptions(expected_version=check_release.read_project_version(ROOT))
    report = check_release.audit_release([packed], options, checksum_file=None, display_root=tmp_path)
    errors = [f"{issue.code}: {issue.message}" for issue in report.all_issues if issue.severity is check_release.Severity.ERROR]
    assert not errors, errors  # inclui PERMISSION_UNDECLARED: rede/arquivos usados precisam constar em [permissions]


def test_manifest_declares_network_permission_for_optional_integrations():
    manifest = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))
    assert {"files", "network"} <= set(manifest["permissions"])
    for reason in manifest["permissions"].values():
        assert check_release.check_terse_text(reason) is None, reason


# --- wheel stdlib -----------------------------------------------------------------------------------------


def _record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def test_stdlib_wheel_matches_package_contents_and_record(tmp_path):
    wheel = build_wheel.build_wheel(tmp_path)
    again = build_wheel.build_wheel(tmp_path / "second")
    assert wheel.read_bytes() == again.read_bytes()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert wheel.name == f"catalog_anchor_blender-{version}-py3-none-any.whl"
    dist_info = f"catalog_anchor_blender-{version}.dist-info"
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        assert {f"{dist_info}/METADATA", f"{dist_info}/WHEEL", f"{dist_info}/RECORD", f"{dist_info}/licenses/LICENSE"} <= names
        assert not any("__pycache__" in name or name.endswith(".pyc") for name in names)
        for relative in ("catalog_anchor/presets/mobile.json", "catalog_anchor/schemas/catalog-anchor-config-v1.schema.json",
                         "catalog_anchor/integrations/webhook.py", "catalog_anchor/exporters/gltfpack.py",
                         "catalog_anchor/blender_manifest.toml", "catalog_anchor/LICENSE"):
            assert relative in names, relative
        metadata = archive.read(f"{dist_info}/METADATA").decode("utf-8")
        assert f"Name: catalog-anchor-blender\nVersion: {version}\n" in metadata
        assert "Requires-Python: >=3.11" in metadata and "Provides-Extra: dev" in metadata
        records = {}
        for line in archive.read(f"{dist_info}/RECORD").decode("utf-8").splitlines():
            path, digest, size = line.rsplit(",", 2)
            records[path] = (digest, size)
        assert set(records) == names
        for name in names - {f"{dist_info}/RECORD"}:
            data = archive.read(name)
            assert records[name] == (_record_hash(data), str(len(data))), name
        assert records[f"{dist_info}/RECORD"] == ("", "")
    options = check_release.AuditOptions(expected_version=version)
    report = check_release.audit_release([wheel], options, checksum_file=None, display_root=tmp_path)
    errors = [f"{issue.code}: {issue.message}" for issue in report.all_issues if issue.severity is check_release.Severity.ERROR]
    assert not errors, errors


def test_stdlib_wheel_includes_every_declared_package_data_file():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    files = dict(build_wheel.collect_package_files(ROOT, project))
    declared = set(project["tool"]["setuptools"]["package-data"]["catalog_anchor"])
    assert declared == {"LICENSE", "blender_manifest.toml", "schemas/*.json", "presets/*.json", "locales/*.json"}
    for pattern in declared:
        assert any(path.startswith("catalog_anchor/") and (ROOT / "catalog_anchor").glob(pattern) for path in files)
    addon_py = {path.relative_to(ROOT).as_posix() for path in (ROOT / "catalog_anchor").rglob("*.py") if "__pycache__" not in path.parts}
    assert addon_py <= set(files)


# --- quality gate -----------------------------------------------------------------------------------------


def test_gate_reports_missing_pytest_as_not_available_not_failed(monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *args, **kwargs: None if name == "pytest" else real(name, *args, **kwargs))
    status, detail = quality_gate.check_host_tests(ROOT)
    assert status == quality_gate.STATUS_NOT_AVAILABLE and "pytest" in detail


def test_gate_runs_custom_test_command_and_records_runner():
    ok = [sys.executable, "-B", "-c", "print('RESULT passed=7 failed=0 skipped=2 xfailed=0')"]
    status, detail = quality_gate.check_host_tests(ROOT, command=ok)
    assert status == quality_gate.STATUS_PASSED
    assert "7 passed, 0 failed, 2 skipped" in detail and "comando personalizado" in detail
    bad = [sys.executable, "-B", "-c", "import sys; print('RESULT passed=1 failed=1 skipped=0'); sys.exit(1)"]
    assert quality_gate.check_host_tests(ROOT, command=bad)[0] == quality_gate.STATUS_FAILED


def test_gate_payload_marks_unavailable_tools_as_pending_not_passed():
    checks = [{"name": "a", "status": "passed", "detail": ""}, {"name": "b", "status": "not_available", "detail": "x"}]
    payload = quality_gate.build_payload(checks)
    assert payload["overall"] == "passed_with_external_checks_pending" and payload["failure_count"] == 0
    failing = quality_gate.build_payload([*checks, {"name": "c", "status": "failed", "detail": ""}])
    assert failing["overall"] == "failed" and failing["failure_count"] == 1
    assert quality_gate.build_payload(checks[:1])["overall"] == "passed"


def test_gate_schema_check_validates_v31_config_and_presets():
    status, detail = quality_gate.check_manifest_schema(ROOT)
    assert status == quality_gate.STATUS_PASSED
    assert "v3.1" in detail and "preset" in detail


def test_release_freshness_detects_stale_missing_and_extra_files(tmp_path):
    release = tmp_path / "release"
    assert quality_gate.check_release_freshness(release, ROOT)[0] == quality_gate.STATUS_NOT_RUN
    release.mkdir()
    assert quality_gate.check_release_freshness(release, ROOT)[0] == quality_gate.STATUS_NOT_RUN
    packed = pack_extension.pack(release / f"catalog_anchor-{VERSION}-extension.zip")
    wheel = build_wheel.build_wheel(release)
    status, detail = quality_gate.check_release_freshness(release, ROOT)
    assert status == quality_gate.STATUS_PASSED, detail
    # Um ZIP com um módulo a menos, um alterado e um arquivo a mais deve reprovar.
    names = {}
    with zipfile.ZipFile(packed) as archive:
        for info in archive.infolist():
            names[info.filename] = archive.read(info)
    names.pop("integrations/kitsu.py")
    names["core/rules.py"] = names["core/rules.py"] + b"\n# adulterado\n"
    names["modulo_removido.py"] = b"x = 1\n"
    with zipfile.ZipFile(packed, "w") as archive:
        for name, data in names.items():
            archive.writestr(name, data)
    status, detail = quality_gate.check_release_freshness(release, ROOT)
    assert status == quality_gate.STATUS_FAILED
    assert "1 alterado(s), 1 ausente(s), 1 a mais" in detail
    wheel.unlink()
