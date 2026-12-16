"""Testes de ``tools/check_release.py``: auditoria de extensões Blender e wheels (P5-6, P8-8, P0-7)."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import stat
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cr = _load("check_release")

MIT_TEXT = (
    "MIT License\n\nCopyright (c) 2026 Maria\n\nPermission is hereby granted, free of charge, to any person "
    "obtaining a copy of this software and associated documentation files (the \"Software\"), to deal in the "
    "Software without restriction.\n"
)
GPL_TEXT = "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n\nGNU General Public License, version 3 ...\n"
MANIFEST = """schema_version = "1.0.0"
id = "demo_addon"
version = "1.0.0"
name = "Demo Addon"
tagline = "Demonstration add-on"
maintainer = "Maria"
type = "add-on"
tags = ["Import-Export"]
blender_version_min = "4.2.0"
license = ["SPDX:MIT"]
copyright = ["2026 Maria"]

[permissions]
files = "Write exported files"
"""
INIT_PY = "from pathlib import Path\n\n\ndef register():\n    Path('out.txt').write_text('1')\n"
ELF = b"\x7fELF" + b"\x00" * 64
RAR = b"Rar!\x1a\x07\x00" + b"\x00" * 16
ZIP_BYTES_HEAD = b"PK\x03\x04" + b"\x00" * 26
FIXED_DATE = (2026, 1, 1, 0, 0, 0)


def build_zip(path: Path, members, *, modes=None, compress=zipfile.ZIP_DEFLATED) -> Path:
    """Cria um ZIP determinístico; ``members`` é dict ou lista de pares (permite nomes duplicados)."""
    pairs = list(members.items()) if isinstance(members, dict) else list(members)
    modes = modes or {}
    with zipfile.ZipFile(path, "w", compress) as archive:
        for name, data in pairs:
            info = zipfile.ZipInfo("placeholder", date_time=FIXED_DATE)
            info.filename = name  # evita a normalização de separadores feita pelo construtor
            info.compress_type = compress
            info.create_system = 3
            info.external_attr = modes.get(name, 0o100644) << 16
            archive.writestr(info, data.encode("utf-8") if isinstance(data, str) else data)
    return path


def extension(tmp_path: Path, name="demo-1.0.0.zip", *, manifest=MANIFEST, extra=None, drop=(), replace=None, **kw) -> Path:
    members = {"blender_manifest.toml": manifest, "__init__.py": INIT_PY, "LICENSE": MIT_TEXT}
    members.update(replace or {})
    for item in drop:
        members.pop(item)
    pairs = list(members.items()) + list(extra or [])
    return build_zip(tmp_path / name, pairs, **kw)


def record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return f"{name},sha256={digest},{len(data)}"


def wheel(tmp_path: Path, name="demo_pkg-1.0.0-py3-none-any.whl", *, metadata=None, extra=(), drop=(), record_override=None) -> Path:
    dist = "demo_pkg-1.0.0.dist-info"
    files = {
        "demo_pkg/__init__.py": b"VALUE = 1\n",
        f"{dist}/METADATA": (metadata or "Metadata-Version: 2.1\nName: demo-pkg\nVersion: 1.0.0\nLicense-Expression: MIT\n"
                             "License-File: LICENSE\n").encode(),
        f"{dist}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist}/licenses/LICENSE": MIT_TEXT.encode(),
    }
    for key in drop:
        files.pop(key, None)
    listed = [record_line(member, data) for member, data in files.items()]
    if record_override:
        listed = record_override(listed)
    files[f"{dist}/RECORD"] = ("\n".join([*listed, f"{dist}/RECORD,,"]) + "\n").encode()
    if "RECORD" in drop:
        files.pop(f"{dist}/RECORD")
    return build_zip(tmp_path / name, [*files.items(), *extra])


def audit(path, **option_kwargs):
    option_kwargs.setdefault("verify_signatures", False)
    return cr.audit_artifact(path, cr.AuditOptions(**option_kwargs), display_root=None)


def codes(result) -> set[str]:
    return {issue.code for issue in result.issues}


def patch_zip(path: Path, *, flag_bits=None, method=None) -> None:
    """Altera flags/método nos cabeçalhos local e central (simula membro cifrado/compressão desconhecida)."""
    data = bytearray(path.read_bytes())
    for signature, flag_offset, method_offset in ((b"PK\x03\x04", 6, 8), (b"PK\x01\x02", 8, 10)):
        position = data.find(signature)
        while position != -1:
            if flag_bits is not None:
                data[position + flag_offset:position + flag_offset + 2] = flag_bits.to_bytes(2, "little")
            if method is not None:
                data[position + method_offset:position + method_offset + 2] = method.to_bytes(2, "little")
            position = data.find(signature, position + 4)
    path.write_bytes(bytes(data))


# ---------------------------------------------------------------------------
# Modelos e utilidades
# ---------------------------------------------------------------------------


def test_issue_catalog_is_consistent():
    assert cr.ISSUE_CATALOG
    for code, (severity, description) in cr.ISSUE_CATALOG.items():
        assert cr.ISSUE_CODE_RE.fullmatch(code)
        assert isinstance(severity, cr.Severity) and description.endswith(".")


def test_make_issue_uses_catalog_severity_and_allows_override():
    issue = cr.make_issue("SIGNATURE_MISSING", "sem assinatura", member="a.zip")
    assert issue.severity is cr.Severity.INFO
    assert cr.make_issue("SIGNATURE_MISSING", "x", severity=cr.Severity.ERROR).severity is cr.Severity.ERROR
    assert issue.to_dict() == {"code": "SIGNATURE_MISSING", "severity": "info", "message": "sem assinatura",
                               "member": "a.zip", "line": None}


def test_make_issue_rejects_unknown_codes_and_invalid_issue_objects():
    with pytest.raises(cr.AuditConfigurationError, match="fora do catálogo"):
        cr.make_issue("NAO_EXISTE", "x")
    with pytest.raises(cr.AuditConfigurationError, match="Código de issue inválido"):
        cr.ReleaseIssue("minusculo", cr.Severity.ERROR, "x")
    with pytest.raises(cr.AuditConfigurationError, match="Severidade inválida"):
        cr.ReleaseIssue("OK_CODE", "error", "x")


def test_sort_issues_deduplicates_and_orders_by_severity_then_code():
    warning = cr.make_issue("LARGE_MEMBER", "w", member="b")
    error_b = cr.make_issue("ZIP_SLIP", "e", member="b")
    error_a = cr.make_issue("BINARY_FILE", "e", member="a")
    ordered = cr.sort_issues([warning, error_b, error_a, error_a])
    assert ordered == (error_a, error_b, warning)
    assert cr.status_from_issues(ordered) == "failed"
    assert cr.status_from_issues([warning]) == "passed_with_warnings"
    assert cr.status_from_issues([]) == "passed"
    assert cr.status_from_issues([cr.make_issue("SIGNATURE_MISSING", "i")]) == "passed"


@pytest.mark.parametrize("field", [
    "max_archive_bytes", "max_member_bytes", "max_total_uncompressed_bytes", "max_members",
    "max_compression_ratio", "large_member_warning_bytes", "max_text_analysis_bytes",
])
@pytest.mark.parametrize("bad", [0, -1, True])
def test_audit_limits_reject_non_positive_values(field, bad):
    with pytest.raises(cr.AuditConfigurationError, match=field):
        cr.AuditLimits(**{field: bad})


def test_audit_limits_to_dict_roundtrip():
    limits = cr.AuditLimits(max_members=5)
    assert limits.to_dict()["max_members"] == 5
    assert set(limits.to_dict()) == {
        "max_archive_bytes", "max_member_bytes", "max_total_uncompressed_bytes", "max_members",
        "max_compression_ratio", "large_member_warning_bytes", "max_text_analysis_bytes",
    }


def test_audit_options_validate_timeout_and_normalize_fingerprints():
    with pytest.raises(cr.AuditConfigurationError, match="signature_timeout_s"):
        cr.AuditOptions(signature_timeout_s=0)
    with pytest.raises(cr.AuditConfigurationError, match="Impressão digital"):
        cr.AuditOptions(trusted_fingerprints=("xyz",))
    options = cr.AuditOptions(trusted_fingerprints=("ab cd ef 01 23 45 67 89 ab cd",))
    assert options.trusted_fingerprints == ("ABCDEF0123456789ABCD",)


@pytest.mark.parametrize("text,core,pre", [
    ("1.2.3", "1.2.3", ()), ("0.0.1-rc.1+build.5", "0.0.1", ("rc", "1")), ("10.20.30-alpha", "10.20.30", ("alpha",)),
])
def test_semantic_version_parse_valid(text, core, pre):
    version = cr.SemanticVersion.parse(text)
    assert version.core() == core and version.prerelease == pre and str(version) == text


@pytest.mark.parametrize("text", ["1.2", "01.2.3", "1.2.3-", "v1.2.3", "", "1.2.3.4"])
def test_semantic_version_parse_invalid(text):
    with pytest.raises(ValueError, match="SemVer inválida"):
        cr.SemanticVersion.parse(text)


def test_semantic_version_rejects_non_text_and_orders_by_precedence():
    with pytest.raises(ValueError, match="deve ser texto"):
        cr.SemanticVersion.parse(10)
    ordered = sorted(
        (cr.SemanticVersion.parse(v) for v in ["1.0.0", "1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0-rc.1", "0.9.9"]),
        key=cr.SemanticVersion.precedence_key,
    )
    assert [str(v) for v in ordered] == ["0.9.9", "1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0-rc.1", "1.0.0"]
    assert cr.SemanticVersion.parse("1.0.0+a").precedence_key() == cr.SemanticVersion.parse("1.0.0+b").precedence_key()


def test_utc_timestamp_honors_source_date_epoch_and_falls_back(monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "86400")
    assert cr.utc_timestamp() == "1970-01-02T00:00:00Z"
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "abc")
    assert cr.utc_timestamp().endswith("Z") and cr.utc_timestamp() != "1970-01-02T00:00:00Z"
    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    assert cr.utc_timestamp(datetime(2026, 5, 4, 3, 2, 1, 999)) == "2026-05-04T03:02:01Z"
    assert cr.utc_timestamp(datetime(2026, 5, 4, 3, 2, 1, tzinfo=timezone.utc)) == "2026-05-04T03:02:01Z"


def test_sha256_file_and_atomic_write(tmp_path):
    target = tmp_path / "sub" / "out.txt"
    cr.atomic_write_text(target, "olá\n")
    assert target.read_text(encoding="utf-8") == "olá\n"
    assert cr.sha256_file(target) == hashlib.sha256("olá\n".encode()).hexdigest()
    cr.atomic_write_bytes(target, b"novo")
    assert target.read_bytes() == b"novo"
    assert [p.name for p in target.parent.iterdir()] == ["out.txt"]


def test_atomic_write_failure_keeps_original_and_cleans_temporary(tmp_path, monkeypatch):
    target = tmp_path / "keep.txt"
    target.write_text("original", encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disco cheio")

    monkeypatch.setattr(cr.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disco cheio"):
        cr.atomic_write_text(target, "novo")
    assert target.read_text(encoding="utf-8") == "original"
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]


def test_display_path_never_leaks_absolute_paths(tmp_path):
    inside = tmp_path / "release" / "a.zip"
    assert cr.display_path(inside, tmp_path) == "release/a.zip"
    assert cr.display_path(inside, tmp_path / "other") == "a.zip"
    assert cr.display_path(inside, None) == "a.zip"


PE_HEAD = b"MZ" + b"\x00" * 0x3A + (0x40).to_bytes(4, "little") + b"PE\x00\x00" + b"\x00" * 64
TAR_HEAD = b"\x00" * 257 + b"ustar" + b"\x00" * 300


@pytest.mark.parametrize("head,label", [
    (b"PK\x03\x04abc", "zip"), (RAR, "rar"), (b"\x89PNG\r\n\x1a\n....", "png"), (ELF, "elf"), (PE_HEAD, "pe"),
    (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "webp"), (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"), (TAR_HEAD, "tar"),
    (b"BLENDER-v405", "blend"), (b"MZ" + b"\x00" * 100, None), (b"texto comum", None), (b"", None),
])
def test_detect_content_signature(head, label):
    assert cr.detect_content_signature(head) == label


def test_license_helpers():
    assert cr.normalize_distribution_name("Demo_Pkg.Name") == "demo-pkg-name"
    assert cr.license_family("GPL-3.0-or-later") == "GPL-3.0" and cr.license_family("Apache-2.0") == "Apache-2.0"
    assert cr.license_family("GPL-2.0+") == "GPL-2.0"
    assert cr.spdx_ids_from_expression("MIT OR (Apache-2.0 WITH LLVM-exception)") == ("MIT", "Apache-2.0", "LLVM-exception")
    assert cr.spdx_ids_from_expression("") == ()
    assert cr.manifest_declared_licenses({"license": ["SPDX:MIT", "outra", 3, "SPDX:"]}) == ("MIT",)
    assert cr.manifest_declared_licenses({"license": "MIT"}) == ()


@pytest.mark.parametrize("text,family", [
    (MIT_TEXT, "MIT"), (GPL_TEXT, "GPL-3.0"),
    ("Apache License, Version 2.0, January 2004", "Apache-2.0"),
    ("GNU Affero General Public License, version 3\n... GNU General Public License ...", "AGPL-3.0"),
    ("GNU Lesser General Public License, version 2.1", "LGPL-2.1"),
    ("Redistribution and use in source and binary forms, with or without modification ... Neither the name of", "BSD-3-Clause"),
    ("This is free and unencumbered software released into the public domain.", "Unlicense"),
    ("texto qualquer sem licença", None), ("", None),
])
def test_detect_license_text(text, family):
    assert cr.detect_license_text(text) == family


@pytest.mark.parametrize("value,problem", [
    ("Exporta FBX", None), ("Texto com (parênteses)", None), ("", "texto vazio"), (" x", "remova espaços"),
    ("termina com ponto.", "pontuação"), ("a" * 65, "no máximo"), ("com\x01controle", "controle"),
])
def test_check_terse_text(value, problem):
    result = cr.check_terse_text(value)
    assert (result is None) if problem is None else (problem in result)


@pytest.mark.parametrize("value,valid", [
    ("catalog_anchor", True), ("a1", True), ("1abc", False), ("a__b", False), ("_a", False), ("a_", False),
    ("ação", False), ("com-hifen", False),
])
def test_check_extension_identifier(value, valid):
    assert (cr.check_extension_identifier(value) is None) is valid


# ---------------------------------------------------------------------------
# Manifesto
# ---------------------------------------------------------------------------


def parsed(**changes):
    data = cr.parse_manifest_bytes(MANIFEST.encode())
    for key, value in changes.items():
        if value is ...:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def manifest_codes(manifest):
    return {issue.code for issue in cr.validate_extension_manifest(manifest)}


def test_valid_manifest_has_no_issues():
    assert cr.validate_extension_manifest(parsed()) == ()


def test_parse_manifest_bytes_reports_encoding_and_syntax_errors():
    with pytest.raises(cr.ManifestError, match="UTF-8"):
        cr.parse_manifest_bytes(b"\xff\xfe\x00")
    with pytest.raises(cr.ManifestError, match="TOML inválido"):
        cr.parse_manifest_bytes(b"id = ")
    assert cr.parse_manifest_bytes(b"\xef\xbb\xbfid = 'x'")["id"] == "x"


@pytest.mark.parametrize("changes,expected", [
    ({"id": ...}, "MANIFEST_FIELD_MISSING"),
    ({"tagline": 5}, "MANIFEST_FIELD_INVALID"),
    ({"id": "1_invalido"}, "MANIFEST_FIELD_INVALID"),
    ({"id": "a__b"}, "MANIFEST_FIELD_INVALID"),
    ({"version": "1.0"}, "MANIFEST_FIELD_INVALID"),
    ({"type": "plugin"}, "MANIFEST_FIELD_INVALID"),
    ({"tagline": "termina com ponto."}, "MANIFEST_FIELD_INVALID"),
    ({"blender_version_min": "4.2"}, "MANIFEST_FIELD_INVALID"),
    ({"permissions": ["files"]}, "MANIFEST_FIELD_INVALID"),
    ({"permissions": {"telepatia": "Ler mentes"}}, "MANIFEST_FIELD_INVALID"),
    ({"permissions": {"files": "Motivo com ponto."}}, "MANIFEST_FIELD_INVALID"),
    ({"unknown_key": 1}, "MANIFEST_UNKNOWN_FIELD"),
    ({"schema_version": "2.0.0"}, "MANIFEST_SCHEMA_UNSUPPORTED"),
    ({"schema_version": "x"}, "MANIFEST_FIELD_INVALID"),
    ({"tags": ["Inexistente"]}, "MANIFEST_TAG_UNKNOWN"),
    ({"platforms": ["amiga-m68k"]}, "MANIFEST_PLATFORM_UNKNOWN"),
    ({"license": ["SPDX:Nao-Existe-1.0"]}, "MANIFEST_LICENSE_UNRECOGNIZED"),
    ({"license": ["MIT"]}, "MANIFEST_FIELD_INVALID"),
    ({"wheels": ["../fora.whl"]}, "MANIFEST_FIELD_INVALID"),
    ({"build": {"paths": ["/../x"]}}, "MANIFEST_FIELD_INVALID"),
    ({"build": {"paths_exclude_pattern": "x"}}, "MANIFEST_FIELD_INVALID"),
])
def test_validate_extension_manifest_regression_per_code(changes, expected):
    assert expected in manifest_codes(parsed(**changes))


def test_validate_extension_manifest_rejects_non_table_and_wrong_blender_range():
    assert {i.code for i in cr.validate_extension_manifest([])} == {"MANIFEST_FIELD_INVALID"}
    issues = cr.validate_extension_manifest(parsed(blender_version_max="4.1.0"))
    assert any(i.severity is cr.Severity.ERROR for i in issues)


def test_read_extension_manifest_error_paths(tmp_path):
    with pytest.raises(cr.ArtifactError, match="não encontrado"):
        cr.read_extension_manifest(tmp_path / "nada.zip")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"isto nao e zip")
    with pytest.raises(cr.ArtifactError, match="ilegível"):
        cr.read_extension_manifest(bad)
    no_manifest = build_zip(tmp_path / "nomanifest.zip", {"a.py": "x"})
    with pytest.raises(cr.ManifestError, match="ausente da raiz"):
        cr.read_extension_manifest(no_manifest)
    huge = build_zip(tmp_path / "huge.zip", {"blender_manifest.toml": "#" * (cr.DEFAULT_MAX_TEXT_ANALYSIS_BYTES + 1)})
    with pytest.raises(cr.ManifestError, match="excede"):
        cr.read_extension_manifest(huge)
    assert cr.read_extension_manifest(extension(tmp_path))["id"] == "demo_addon"


# ---------------------------------------------------------------------------
# Análise estática de Python e permissões
# ---------------------------------------------------------------------------


def analysis(source: str):
    evidence, issues = cr.analyze_python_source(source.encode(), "mod.py")
    return {item.permission for item in evidence}, {issue.code for issue in issues}


@pytest.mark.parametrize("source,permission", [
    ("import socket", "network"), ("from urllib import request\nrequest.urlopen('x')", "network"),
    ("import requests", "network"), ("import http.client", "network"),
    ("open('x.txt', 'w')", "files"), ("import shutil\nshutil.copy('a','b')", "files"),
    ("from pathlib import Path\nPath('x').write_text('1')", "files"),
    ("import os\nos.makedirs('d')", "files"), ("import bpy\nbpy.ops.export_scene.fbx(filepath='x')", "files"),
    ("import bpy\nbpy.ops.wm.save_as_mainfile(filepath='x')", "files"),
    ("import pyperclip", "clipboard"), ("import bpy\nbpy.context.window_manager.clipboard = 'x'", "clipboard"),
    ("import pyaudio", "microphone"), ("import picamera", "camera"),
])
def test_analyze_python_source_detects_capabilities(source, permission):
    assert permission in analysis(source)[0]


@pytest.mark.parametrize("source,code", [
    ("import sys\nsys.path.append('x')", "SYS_PATH_MUTATION"),
    ("import sys\nsys.path.insert(0, 'x')", "SYS_PATH_MUTATION"),
    ("import os\nos.system('ls')", "SHELL_COMMAND_EXECUTION"),
    ("import subprocess\nsubprocess.run('ls', shell=True)", "SHELL_COMMAND_EXECUTION"),
    ("import subprocess\nsubprocess.getoutput('ls')", "SHELL_COMMAND_EXECUTION"),
    ("eval('1+1')", "DYNAMIC_CODE_EXECUTION"), ("exec('x=1')", "DYNAMIC_CODE_EXECUTION"),
    ("def (:", "PYTHON_SYNTAX_ERROR"),
])
def test_analyze_python_source_flags_forbidden_patterns(source, code):
    assert code in analysis(source)[1]


def test_analyze_python_source_clean_code_and_safe_subprocess():
    assert analysis("import subprocess\nsubprocess.run(['ls'], check=True)\nx = 1\n") == (set(), set())
    assert analysis("import math\nprint(math.pi)") == (set(), set())
    evidence, issues = cr.analyze_python_source(b"\xff\xfe\x00\x00bad", "x.py")
    assert evidence == () and issues[0].code == "PYTHON_SYNTAX_ERROR"


def test_compare_permissions_reports_undeclared_and_unused():
    evidence = {"network": (cr.PermissionEvidence("network", "a.py", 3, "socket"),), "files": ()}
    issues = cr.compare_permissions(["files", "clipboard"], evidence)
    by_code = {issue.code: issue for issue in issues}
    assert set(by_code) == {"PERMISSION_UNDECLARED", "PERMISSION_UNUSED"}
    assert "socket em a.py:3" in by_code["PERMISSION_UNDECLARED"].message
    assert cr.compare_permissions(["network"], evidence) == ()
    assert cr.compare_permissions([], {"network": ()}) == ()


# ---------------------------------------------------------------------------
# Auditoria de extensões
# ---------------------------------------------------------------------------


def test_clean_extension_passes_with_manifest_summary_and_permissions(tmp_path):
    result = audit(extension(tmp_path), expected_version="1.0.0")
    assert result.status == "passed" and result.issues == ()
    assert result.kind == cr.KIND_EXTENSION and result.member_count == 3
    assert result.manifest["id"] == "demo_addon" and result.declared_permissions == ("files",)
    assert "files" in result.detected_permissions
    payload = result.to_dict()
    assert payload["sha256"] == cr.sha256_file(tmp_path / "demo-1.0.0.zip")
    assert payload["permissions"]["detected_counts"]["files"] >= 1
    json.dumps(payload)


@pytest.mark.parametrize("name,data,expected", [
    ("__pycache__/mod.cpython-311.pyc", b"\x00" * 8, "PYTHON_CACHE_FILE"),
    ("mod.pyo", b"\x00" * 8, "PYTHON_CACHE_FILE"),
    ("lib/native.so", ELF, "BINARY_FILE"), ("lib/libx.so.1", ELF, "BINARY_FILE"), ("bin/tool.exe", PE_HEAD, "BINARY_FILE"),
    ("lib/x.dll", b"\x00" * 8, "BINARY_FILE"), ("lib/x.dylib", b"\x00" * 8, "BINARY_FILE"),
    ("hidden/data.dat", ELF, "EXECUTABLE_CONTENT"), ("hidden/data.bin", PE_HEAD, "EXECUTABLE_CONTENT"),
    ("assets/icon.png", RAR, "MEMBER_SIGNATURE_MISMATCH"), ("assets/photo.jpg", b"not a jpeg at all", "MEMBER_SIGNATURE_MISMATCH"),
    ("assets/nested.zip", ZIP_BYTES_HEAD, "NESTED_ARCHIVE"), ("assets/data.7z", b"7z\xbc\xaf\x27\x1c" + b"\x00" * 8, "NESTED_ARCHIVE"),
    ("notes.txt", b"\xff\xfe bad utf8 \x80", "TEXT_NOT_UTF8"),
    (".git/config", b"x", "DEV_ARTIFACT"), (".DS_Store", b"x", "DEV_ARTIFACT"), ("mod.py.bak", b"x", "DEV_ARTIFACT"),
    (".env", b"A=1", "SECRET_FILE"), ("keys/id_rsa", b"x", "SECRET_FILE"), ("certs/site.pem", b"x", "SECRET_FILE"),
    ("config.json", b'{"k": "-----BEGIN RSA PRIVATE KEY-----"}', "SECRET_CONTENT"),
    ("notes.md", b"token ghp_" + b"a" * 36, "SECRET_CONTENT"), ("aws.txt", b"AKIA" + b"A" * 16, "SECRET_CONTENT"),
    ("bad.py", b"def (:", "PYTHON_SYNTAX_ERROR"), ("net.py", b"import socket\n", "PERMISSION_UNDECLARED"),
    ("sp.py", b"import sys\nsys.path.append('x')\n", "SYS_PATH_MUTATION"),
    ("sh.py", b"import os\nos.system('ls')\n", "SHELL_COMMAND_EXECUTION"), ("ev.py", b"eval('1')\n", "DYNAMIC_CODE_EXECUTION"),
    ("CON.txt", b"x", "ZIP_NONPORTABLE_NAME"), ("dir/aux.py", b"x = 1\n", "ZIP_NONPORTABLE_NAME"),
])
def test_extension_audit_regression_per_code(tmp_path, name, data, expected):
    result = audit(extension(tmp_path, extra=[(name, data)]))
    assert expected in codes(result), result.issues


def test_secret_content_never_leaks_into_messages(tmp_path):
    secret = b"ghp_" + b"Z" * 36
    result = audit(extension(tmp_path, extra=[("notes.md", b"token " + secret)]))
    assert "SECRET_CONTENT" in codes(result)
    assert all(secret.decode() not in issue.message for issue in result.issues)


def test_allowed_binary_downgrades_to_info(tmp_path):
    path = extension(tmp_path, extra=[("lib/native.so", ELF)])
    plain = audit(path)
    allowed = audit(path, allow_binary_patterns=("lib/*.so",))
    assert "BINARY_FILE" in codes(plain) and "BINARY_FILE" not in codes(allowed)
    assert "BINARY_FILE_ALLOWED" in codes(allowed)
    assert not any(i.severity is cr.Severity.ERROR and i.code == "EXECUTABLE_CONTENT" for i in allowed.issues)


@pytest.mark.parametrize("name", ["../evil.py", "/abs/evil.py", "C:/evil.py", "a/../../evil.py"])
def test_zip_slip_variants(tmp_path, name):
    assert "ZIP_SLIP" in codes(audit(extension(tmp_path, extra=[(name, "x = 1\n")])))


def test_backslash_invalid_name_and_case_collision(tmp_path):
    assert [i.code for i in cr._member_name_issues("dir\\mod.py")] == ["ZIP_BACKSLASH_PATH"]  # zipfile normaliza '\\' no Windows
    assert "ZIP_INVALID_NAME" in codes(audit(extension(tmp_path, name="b.zip", extra=[("mod\x01.py", "x = 1\n")])))
    assert "ZIP_CASE_COLLISION" in codes(audit(extension(tmp_path, name="c.zip", extra=[("Mod.py", "x = 1\n"), ("mod.py", "x = 2\n")])))


def test_duplicate_entries(tmp_path):
    result = audit(extension(tmp_path, extra=[("dup.py", "x = 1\n"), ("dup.py", "x = 2\n")]))
    assert "ZIP_DUPLICATE_ENTRY" in codes(result)


@pytest.mark.parametrize("mode,expected", [
    (stat.S_IFLNK | 0o777, "ZIP_SYMLINK"), (stat.S_IFIFO | 0o644, "ZIP_SPECIAL_FILE"),
    (stat.S_IFSOCK | 0o644, "ZIP_SPECIAL_FILE"), (stat.S_IFREG | 0o4755, "ZIP_UNSAFE_PERMISSIONS"),
    (stat.S_IFREG | 0o2755, "ZIP_UNSAFE_PERMISSIONS"), (stat.S_IFREG | 0o666, "ZIP_UNSAFE_PERMISSIONS"),
])
def test_unix_mode_issues(tmp_path, mode, expected):
    path = extension(tmp_path, extra=[("special.dat", "alvo")], modes={"special.dat": mode})
    assert expected in codes(audit(path))


def test_encrypted_member_and_unsupported_compression(tmp_path):
    encrypted = extension(tmp_path, name="enc.zip")
    patch_zip(encrypted, flag_bits=0x1)
    assert "ZIP_ENCRYPTED_MEMBER" in codes(audit(encrypted))
    unsupported = extension(tmp_path, name="meth.zip")
    patch_zip(unsupported, method=99)
    assert "ZIP_UNSUPPORTED_COMPRESSION" in codes(audit(unsupported))


def test_corrupt_archives(tmp_path):
    stored = extension(tmp_path, name="crc.zip", compress=zipfile.ZIP_STORED)
    raw = bytearray(stored.read_bytes())
    marker = raw.find(b"Write exported files")
    raw[marker] ^= 0xFF
    stored.write_bytes(bytes(raw))
    assert "ARCHIVE_CORRUPT" in codes(audit(stored))
    truncated = extension(tmp_path, name="trunc.zip")
    truncated.write_bytes(truncated.read_bytes()[:-30])
    assert "ARCHIVE_CORRUPT" in codes(audit(truncated))
    fake = tmp_path / "fake.zip"
    fake.write_bytes(b"isto nao e um zip" * 4)
    assert "ARCHIVE_SIGNATURE_MISMATCH" in codes(audit(fake))


def test_artifact_level_errors(tmp_path):
    assert codes(audit(tmp_path / "ausente.zip")) == {"ARTIFACT_NOT_FOUND"}
    folder = tmp_path / "pasta.zip"
    folder.mkdir()
    assert codes(audit(folder)) == {"ARTIFACT_NOT_REGULAR_FILE"}
    empty = tmp_path / "vazio.zip"
    empty.write_bytes(b"")
    assert codes(audit(empty)) == {"ARTIFACT_EMPTY"}
    other = tmp_path / "pacote.rar"
    other.write_bytes(RAR)
    assert "ARTIFACT_KIND_UNKNOWN" in codes(audit(other))


def test_size_and_count_limits(tmp_path):
    path = extension(tmp_path, extra=[("assets/blob.bin", b"\x01" * 4096)])
    assert "ARCHIVE_TOO_LARGE" in codes(audit(path, limits=cr.AuditLimits(max_archive_bytes=100)))
    assert "ZIP_TOO_MANY_MEMBERS" in codes(audit(path, limits=cr.AuditLimits(max_members=2)))
    assert "MEMBER_TOO_LARGE" in codes(audit(path, limits=cr.AuditLimits(max_member_bytes=2048)))
    assert "LARGE_MEMBER" in codes(audit(path, limits=cr.AuditLimits(large_member_warning_bytes=2048)))
    assert "ZIP_TOTAL_UNCOMPRESSED_TOO_LARGE" in codes(audit(path, limits=cr.AuditLimits(max_total_uncompressed_bytes=2048)))


def test_zip_bomb_compression_ratio(tmp_path):
    path = extension(tmp_path, extra=[("assets/zeros.bin", b"\x00" * (3 * 1024 * 1024))])
    assert "ZIP_COMPRESSION_RATIO" in codes(audit(path))


def test_python_source_too_large_is_warning(tmp_path):
    path = extension(tmp_path, extra=[("big.py", "x = 1\n" * 200)])
    result = audit(path, limits=cr.AuditLimits(max_text_analysis_bytes=100))
    assert "PYTHON_SOURCE_TOO_LARGE" in codes(result)


def test_manifest_and_structure_issues(tmp_path):
    assert "MANIFEST_MISSING" in codes(audit(extension(tmp_path, drop=["blender_manifest.toml"])))
    nested = build_zip(tmp_path / "nested.zip", {"pkg/blender_manifest.toml": MANIFEST, "pkg/__init__.py": INIT_PY,
                                                  "pkg/LICENSE": MIT_TEXT})
    assert "MANIFEST_NOT_AT_ROOT" in codes(audit(nested))
    assert "MANIFEST_INVALID_TOML" in codes(audit(extension(tmp_path, name="t.zip", replace={"blender_manifest.toml": "id = ["})))
    assert "INIT_MISSING" in codes(audit(extension(tmp_path, name="i.zip", drop=["__init__.py"])))
    missing_wheel = MANIFEST.replace('type = "add-on"', 'type = "add-on"\nwheels = ["./wheels/dep-1.0-py3-none-any.whl"]')
    assert "MANIFEST_WHEEL_MISSING" in codes(audit(extension(tmp_path, name="w.zip", manifest=missing_wheel)))


def test_license_checks(tmp_path):
    assert "LICENSE_MISSING" in codes(audit(extension(tmp_path, drop=["LICENSE"])))
    assert "LICENSE_MISMATCH" in codes(audit(extension(tmp_path, name="m.zip", replace={"LICENSE": GPL_TEXT})))
    assert "LICENSE_UNRECOGNIZED" in codes(audit(extension(tmp_path, name="u.zip", replace={"LICENSE": "texto livre qualquer"})))
    nc = MANIFEST.replace("SPDX:MIT", "SPDX:CC-BY-NC-4.0")
    assert "LICENSE_NOT_GPL_COMPATIBLE" in codes(audit(extension(tmp_path, name="n.zip", manifest=nc)))


def test_permission_cross_checks(tmp_path):
    no_files = MANIFEST + 'network = "Baixar"\n'
    assert "PERMISSION_UNUSED" in codes(audit(extension(tmp_path, manifest=no_files)))
    undeclared = MANIFEST.replace('files = "Write exported files"', 'clipboard = "Copiar"')
    assert "PERMISSION_UNDECLARED" in codes(audit(extension(tmp_path, name="u.zip", manifest=undeclared)))


def test_version_checks(tmp_path):
    path = extension(tmp_path)
    assert "VERSION_MISMATCH" in codes(audit(path, expected_version="9.9.9"))
    assert "VERSION_MISMATCH" not in codes(audit(path, expected_version="1.0.0"))
    renamed = extension(tmp_path, name="demo-2.0.0.zip")
    assert "ARCHIVE_NAME_VERSION_MISMATCH" in codes(audit(renamed))


def test_audit_is_deterministic_and_never_extracts(tmp_path):
    path = extension(tmp_path, extra=[("lib/x.so", ELF), ("net.py", "import socket\n")])
    first, second = audit(path).to_dict(), audit(path).to_dict()
    assert first == second
    assert sorted(p.name for p in tmp_path.iterdir()) == ["demo-1.0.0.zip"]


# ---------------------------------------------------------------------------
# Wheels
# ---------------------------------------------------------------------------


def test_clean_wheel_passes_and_reports_metadata(tmp_path):
    result = audit(wheel(tmp_path), expected_version="1.0.0")
    assert result.kind == cr.KIND_WHEEL
    assert not any(i.severity is cr.Severity.ERROR for i in result.issues), result.issues
    assert result.wheel is not None


def test_wheel_regression_per_code(tmp_path):
    assert "WHEEL_FILENAME_INVALID" in codes(audit(wheel(tmp_path, name="invalido.whl")))
    assert "WHEEL_DIST_INFO_MISSING" in codes(audit(build_zip(tmp_path / "x-1.0-py3-none-any.whl", {"x/__init__.py": "x"})))
    assert "WHEEL_METADATA_MISSING" in codes(audit(wheel(tmp_path, name="demo_pkg-1.0.0-py3-none-any.whl", drop=("RECORD",))))
    bad_meta = wheel(tmp_path, name="demo_pkg-1.0.1-py3-none-any.whl", metadata="Metadata-Version: 2.1\nSummary: sem nome\n")
    assert "WHEEL_METADATA_INVALID" in codes(audit(bad_meta))
    other_name = wheel(tmp_path, name="outro_pkg-1.0.0-py3-none-any.whl")
    assert "WHEEL_NAME_MISMATCH" in codes(audit(other_name))
    other_version = wheel(tmp_path, name="demo_pkg-2.0.0-py3-none-any.whl")
    assert "WHEEL_VERSION_MISMATCH" in codes(audit(other_version))
    corrupted = wheel(tmp_path, name="demo_pkg-1.0.0-1-py3-none-any.whl",
                      record_override=lambda lines: [lines[0].rsplit(",", 2)[0] + ",sha256=AAAA," + lines[0].rsplit(",", 1)[1], *lines[1:]])
    assert "WHEEL_RECORD_MISMATCH" in codes(audit(corrupted))
    incomplete = wheel(tmp_path, name="demo_pkg-1.0.0-2-py3-none-any.whl", extra=[("demo_pkg/extra.py", "x = 1\n")])
    assert "WHEEL_RECORD_INCOMPLETE" in codes(audit(incomplete))


# ---------------------------------------------------------------------------
# Checksums, assinatura e relatório
# ---------------------------------------------------------------------------


def test_parse_checksum_file_formats_and_errors(tmp_path):
    digest = "a" * 64
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text(f"# comentário\n\n{digest}  a.zip\n{digest.upper()} *b/c.whl\nSHA256 (d.zip) = {digest}\n", encoding="utf-8")
    assert cr.parse_checksum_file(sums) == {"a.zip": digest, "b/c.whl": digest, "d.zip": digest}
    sums.write_text("lixo sem hash\n", encoding="utf-8")
    with pytest.raises(cr.ChecksumFileError, match="malformada"):
        cr.parse_checksum_file(sums)
    sums.write_text(f"{digest}  a.zip\n{'b' * 64}  a.zip\n", encoding="utf-8")
    with pytest.raises(cr.ChecksumFileError, match="hashes diferentes"):
        cr.parse_checksum_file(sums)
    sums.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(cr.ChecksumFileError, match="UTF-8"):
        cr.parse_checksum_file(sums)
    with pytest.raises(cr.ChecksumFileError, match="não encontrado"):
        cr.parse_checksum_file(tmp_path / "nao_existe.txt")
    sums.write_bytes(b"x" * (cr.MAX_CHECKSUM_FILE_BYTES + 1))
    with pytest.raises(cr.ChecksumFileError, match="excede"):
        cr.parse_checksum_file(sums)


def test_checksum_roundtrip_and_regressions(tmp_path):
    artifact = extension(tmp_path)
    sums = tmp_path / "SHA256SUMS.txt"
    cr.write_checksum_file([artifact], sums)
    assert sums.read_text(encoding="utf-8") == f"{cr.sha256_file(artifact)}  demo-1.0.0.zip\n"
    report = cr.audit_release([artifact], cr.AuditOptions(verify_signatures=False), checksum_file=sums, display_root=tmp_path)
    assert report.status == "passed" and report.exit_code() == 0
    sums.write_text(f"{'0' * 64}  demo-1.0.0.zip\n", encoding="utf-8")
    mismatch = cr.audit_release([artifact], cr.AuditOptions(verify_signatures=False), checksum_file=sums, display_root=tmp_path)
    assert "CHECKSUM_MISMATCH" in {i.code for i in mismatch.all_issues} and mismatch.exit_code() == 1
    sums.write_text(f"{'0' * 64}  outro.zip\n", encoding="utf-8")
    missing = cr.audit_release([artifact], cr.AuditOptions(verify_signatures=False), checksum_file=sums, display_root=tmp_path)
    assert "CHECKSUM_MISSING" in {i.code for i in missing.all_issues}
    assert missing.exit_code() == 0 and missing.exit_code(strict=True) == 1
    sums.write_text("malformado\n", encoding="utf-8")
    invalid = cr.audit_release([artifact], cr.AuditOptions(verify_signatures=False), checksum_file=sums, display_root=tmp_path)
    assert "CHECKSUM_FILE_INVALID" in {i.code for i in invalid.issues}


def completed(returncode=0, stdout=""):
    return subprocess.CompletedProcess([], returncode, stdout, "")


def sign_with(tmp_path, runner, **options):
    artifact = extension(tmp_path)
    (tmp_path / "demo-1.0.0.zip.asc").write_text("assinatura", encoding="utf-8")
    return audit(artifact, verify_signatures=True, gpg_binary="gpg-fake", signature_runner=runner, **options)


FPR = "A" * 40


@pytest.mark.parametrize("stdout,returncode,status,expected_code", [
    (f"[GNUPG:] VALIDSIG {FPR} 2026-01-01 1 0 4 0 1 10 00 {FPR}\n", 0, "verified", None),
    ("[GNUPG:] BADSIG X Y\n", 1, "invalid", "SIGNATURE_INVALID"),
    ("[GNUPG:] ERRSIG X\n", 2, "invalid", "SIGNATURE_INVALID"),
    ("[GNUPG:] NO_PUBKEY ABCD\n", 2, "not_verified", "SIGNATURE_NOT_VERIFIED"),
    (f"[GNUPG:] EXPKEYSIG X Y\n[GNUPG:] VALIDSIG {FPR} 1\n", 0, "untrusted", "SIGNATURE_UNTRUSTED_KEY"),
    ("", 0, "not_verified", "SIGNATURE_NOT_VERIFIED"),
])
def test_signature_statuses_map_to_issues(tmp_path, stdout, returncode, status, expected_code):
    result = sign_with(tmp_path, lambda command, timeout: completed(returncode, stdout))
    assert result.signature.status == status
    if expected_code:
        assert expected_code in codes(result)
    else:
        assert not codes(result) & {"SIGNATURE_MISSING", "SIGNATURE_INVALID", "SIGNATURE_NOT_VERIFIED"}


def test_signature_trusted_fingerprints_and_runner_failures(tmp_path):
    ok = f"[GNUPG:] VALIDSIG {FPR} 1\n"
    other = sign_with(tmp_path, lambda c, t: completed(0, ok), trusted_fingerprints=("B" * 40,))
    assert other.signature.status == "untrusted" and "SIGNATURE_UNTRUSTED_KEY" in codes(other)
    trusted = sign_with(tmp_path, lambda c, t: completed(0, ok), trusted_fingerprints=(FPR.lower(),))
    assert trusted.signature.status == "verified" and trusted.signature.fingerprint == FPR

    def times_out(command, timeout):
        raise subprocess.TimeoutExpired(command, timeout)

    def broken(command, timeout):
        raise FileNotFoundError(2, "gpg sumiu")

    assert sign_with(tmp_path, times_out).signature.status == "not_verified"
    assert "Falha ao executar" in sign_with(tmp_path, broken).signature.detail


def test_signature_missing_and_required(tmp_path, monkeypatch):
    artifact = extension(tmp_path)
    info = audit(artifact, verify_signatures=True)
    assert [i.severity for i in info.issues if i.code == "SIGNATURE_MISSING"] == [cr.Severity.INFO]
    required = audit(artifact, verify_signatures=True, require_signature=True)
    assert required.status == "failed"
    (tmp_path / "demo-1.0.0.zip.sig").write_text("x", encoding="utf-8")
    monkeypatch.setattr(cr.shutil, "which", lambda name: None)
    unverifiable = audit(artifact, verify_signatures=True, require_signature=True)
    assert unverifiable.signature.status == "not_verified" and unverifiable.status == "failed"
    assert cr.find_detached_signature(artifact).name == "demo-1.0.0.zip.sig"
    assert cr.verify_detached_signature(tmp_path / "nada.zip").status == "missing"
    disabled = audit(artifact, verify_signatures=False)
    assert "SIGNATURE_MISSING" not in codes(disabled)


def test_discover_artifacts_and_find_checksum_file(tmp_path):
    extension(tmp_path, name="b.zip")
    extension(tmp_path, name="a.zip")
    wheel(tmp_path)
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".hidden.zip").write_bytes(b"x")
    found = cr.discover_artifacts([tmp_path, tmp_path / "a.zip", tmp_path / "ausente.zip"])
    assert [p.name for p in found] == ["a.zip", "b.zip", "demo_pkg-1.0.0-py3-none-any.whl", "ausente.zip"]
    assert cr.find_checksum_file([tmp_path]) is None
    (tmp_path / "SHA256SUMS").write_text("", encoding="utf-8")
    assert cr.find_checksum_file([tmp_path / "a.zip"]).name == "SHA256SUMS"


def test_audit_release_without_artifacts_fails(tmp_path):
    report = cr.audit_release([], display_root=tmp_path)
    assert report.status == "failed" and report.exit_code() == 1
    assert report.to_dict()["issues"][0]["code"] == "ARTIFACT_NOT_FOUND"


def test_report_schema_and_hash_archive_members(tmp_path):
    path = extension(tmp_path)
    report = cr.audit_release([path], cr.AuditOptions(verify_signatures=False), display_root=tmp_path)
    payload = report.to_dict()
    assert payload["schema"] == "catalog-anchor.release-audit/v1" and payload["summary"]["artifacts"] == 1
    assert payload["artifacts"][0]["path"] == "demo-1.0.0.zip"
    digests = cr.hash_archive_members(path)
    assert [d.name for d in digests] == ["LICENSE", "__init__.py", "blender_manifest.toml"]
    assert digests[0].sha256 == hashlib.sha256(MIT_TEXT.encode()).hexdigest()
    assert set(digests[0].to_dict()) == {"name", "size", "compressed_size", "sha256"}


def test_hash_archive_members_errors(tmp_path):
    with pytest.raises(cr.ArtifactError, match="não encontrado"):
        cr.hash_archive_members(tmp_path / "x.zip")
    path = extension(tmp_path)
    with pytest.raises(cr.ArtifactError, match="excede"):
        cr.hash_archive_members(path, cr.AuditLimits(max_archive_bytes=10))
    unsafe = extension(tmp_path, name="unsafe.zip", extra=[("../x.py", "x")])
    with pytest.raises(cr.ArtifactError, match="ZIP_SLIP"):
        cr.hash_archive_members(unsafe)
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"PK\x03\x04 lixo")
    with pytest.raises(cr.ArtifactError, match="ilegível"):
        cr.hash_archive_members(bad)


def test_read_project_version(tmp_path):
    assert cr.read_project_version(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "3.4.5"\n', encoding="utf-8")
    assert cr.read_project_version(tmp_path) == "3.4.5"
    (tmp_path / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    assert cr.read_project_version(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    assert cr.read_project_version(tmp_path) is None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def run_cli(args, capsys):
    code = cr.main(args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_passes_on_clean_artifact_and_writes_reports(tmp_path, capsys):
    path = extension(tmp_path)
    output = tmp_path / "out" / "report.json"
    code, out, err = run_cli([str(path), "--no-version-check", "--no-signature-check", "--no-checksums",
                              "--json", "--output", str(output), "--write-checksums", str(tmp_path / "SUMS.txt")], capsys)
    assert code == 0
    assert json.loads(out)["status"] == "passed" and json.loads(output.read_text(encoding="utf-8"))["status"] == "passed"
    assert (tmp_path / "SUMS.txt").read_text(encoding="utf-8").endswith("demo-1.0.0.zip\n")
    assert "SHA256SUMS gravado" in err


def test_cli_human_output_and_failure_exit_code(tmp_path, capsys):
    path = extension(tmp_path, extra=[("lib/x.so", ELF)])
    code, out, err = run_cli([str(path), "--no-version-check", "--no-signature-check", "--no-checksums",
                              "--write-checksums", str(tmp_path / "SUMS.txt")], capsys)
    assert code == 1 and "BINARY_FILE" in out and "[ERROR]" in out
    assert "não gravado" in err and not (tmp_path / "SUMS.txt").exists()


def test_cli_strict_turns_warnings_into_failures(tmp_path, capsys):
    path = extension(tmp_path, extra=[("ev.py", "eval('1')\n")])
    args = [str(path), "--no-version-check", "--no-signature-check", "--no-checksums"]
    assert run_cli(args, capsys)[0] == 0
    assert run_cli([*args, "--strict"], capsys)[0] == 1


def test_cli_list_codes_text_and_json(capsys):
    code, out, _ = run_cli(["--list-codes"], capsys)
    assert code == 0 and "ZIP_SLIP" in out
    code, out, _ = run_cli(["--list-codes", "--json"], capsys)
    assert json.loads(out)["ZIP_SLIP"]["severity"] == "error"


def test_cli_usage_and_io_errors(tmp_path, capsys):
    code, _, err = run_cli([str(extension(tmp_path)), "--trusted-fingerprint", "xyz", "--no-version-check"], capsys)
    assert code == cr.EXIT_USAGE and "configuração" in err
    with pytest.raises(SystemExit) as exit_info:
        cr.main(["--max-members", "0"])
    assert exit_info.value.code == 2
    with pytest.raises(SystemExit):
        cr.main(["--max-compression-ratio", "abc"])
    with pytest.raises(SystemExit):
        cr.main(["--max-archive-mib", "x"])
    blocker = tmp_path / "arquivo"
    blocker.write_text("x", encoding="utf-8")
    code, _, err = run_cli([str(extension(tmp_path)), "--no-version-check", "--no-signature-check", "--no-checksums",
                            "--output", str(blocker / "sub" / "r.json")], capsys)
    assert code == cr.EXIT_IO_ERROR and "E/S" in err


def test_cli_missing_artifact_and_version_check(tmp_path, capsys):
    code, out, _ = run_cli([str(tmp_path / "nada.zip"), "--no-version-check", "--no-signature-check"], capsys)
    assert code == 1 and "ARTIFACT_NOT_FOUND" in out
    code, out, _ = run_cli([str(extension(tmp_path)), "--expected-version", "9.9.9", "--no-signature-check",
                            "--no-checksums"], capsys)
    assert code == 1 and "VERSION_MISMATCH" in out
