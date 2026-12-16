"""P6-5: validação local de assets importados (nada é enviado) e exposição pela ferramenta MCP.

Os arquivos são sintetizados em bytes; a validação com exportações reais do Blender 5.3.1 está em
``tests/blender/run_suite_integrations.py``.
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import struct
import sys
import zipfile
from pathlib import Path

import pytest

from catalog_anchor.integrations import imported_assets as ia

_MODULE_PATH = Path(ia.__file__).resolve()
_GLB_JSON = 0x4E4F534A
_GLB_BIN = 0x004E4942


def _glb(doc, *, bin_chunk=None, declared=None, version=2, magic=b"glTF", json_type=_GLB_JSON, raw_json=None):
    body = raw_json if raw_json is not None else json.dumps(doc, separators=(",", ":")).encode("utf-8")
    body += b" " * (-len(body) % 4)
    chunks = struct.pack("<II", len(body), json_type) + body
    if bin_chunk is not None:
        padded = bin_chunk + b"\x00" * (-len(bin_chunk) % 4)
        chunks += struct.pack("<II", len(padded), _GLB_BIN) + padded
    total = 12 + len(chunks)
    return struct.pack("<4sII", magic, version, total if declared is None else declared) + chunks


def _write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def _codes(report) -> set[str]:
    return {finding.code for finding in report.findings}


def _check(tmp_path: Path, name: str, data: bytes | str, **policy_kwargs):
    root = tmp_path / "assets"
    root.mkdir(exist_ok=True)
    _write(root / name, data)
    return ia.validate_imported_asset(name, root=root, policy=ia.ImportPolicy(**policy_kwargs) if policy_kwargs else None)


# ----------------------------------------------------------------------------- GLB e glTF


def test_valid_glb_passes_and_reports_structure(tmp_path):
    doc = {"asset": {"version": "2.0"}, "meshes": [{}], "buffers": [{"byteLength": 3}], "nodes": [{}]}
    report = _check(tmp_path, "ok.glb", _glb(doc, bin_chunk=b"\x01\x02\x03"))
    assert report.ok, report.findings
    assert report.format == "GLB"
    assert report.stats["meshes"] == 1 and report.stats["bin_chunks"] == 1 and report.stats["buffers"] == 1
    assert len(report.sha256) == 64


@pytest.mark.parametrize("kwargs, code", [
    ({"magic": b"GLTF"}, "GLB_MAGIC"),
    ({"version": 1}, "GLB_VERSION_UNSUPPORTED"),
    ({"declared": 9999}, "GLB_LENGTH_MISMATCH"),
    ({"json_type": 0x1234}, "GLB_JSON_CHUNK_MISSING"),
    ({"raw_json": b"{nao-fecha"}, "GLTF_JSON_INVALID"),
])
def test_glb_structural_errors_are_reported_with_stable_codes(tmp_path, kwargs, code):
    doc = {"asset": {"version": "2.0"}}
    data = _glb(doc, **kwargs)
    report = _check(tmp_path, "bad.glb", data)
    assert not report.ok
    assert code in _codes(report), report.findings


def test_glb_too_short_is_truncated(tmp_path):
    assert "GLB_TRUNCATED" in _codes(_check(tmp_path, "short.glb", b"glTF\x02\x00\x00\x00"))


def test_glb_must_be_self_contained(tmp_path):
    doc = {"asset": {"version": "2.0"}, "buffers": [{"uri": "externo.bin", "byteLength": 4}]}
    assert "GLB_EXTERNAL_URI" in _codes(_check(tmp_path, "ext.glb", _glb(doc)))


def test_gltf_with_data_uri_and_existing_sibling_file_passes(tmp_path):
    root = tmp_path / "assets"
    _write(root / "tex.png", b"\x89PNG-fake")
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"uri": "data:application/octet-stream;base64,AAAA", "byteLength": 3}],
        "images": [{"uri": "tex.png"}],
    }
    _write(root / "cena.gltf", json.dumps(doc))
    report = ia.validate_imported_asset("cena.gltf", root=root)
    assert report.ok, report.findings
    assert report.stats["external_files_found"] == 1


def test_gltf_remote_outside_absolute_and_missing_references_are_rejected(tmp_path):
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"uri": "https://exemplo.invalid/x.bin", "byteLength": 4}],
        "images": [{"uri": "../fora.png"}, {"uri": "C:/x/y.png"}, {"uri": "faltando.png"}],
    }
    report = _check(tmp_path, "hostil.gltf", json.dumps(doc))
    assert not report.ok
    assert {"REMOTE_URI", "PATH_OUTSIDE_ROOT", "ABSOLUTE_PATH", "EXTERNAL_FILE_MISSING"} <= _codes(report)
    assert "exemplo.invalid" not in json.dumps(report.to_dict()).replace("https://...", "")


@pytest.mark.parametrize("text, code", [
    ('{"asset": {"version": "1.0"}}', "GLTF_VERSION_UNSUPPORTED"),
    ("[1, 2]", "GLTF_NOT_OBJECT"),
    ("{nao json", "GLTF_JSON_INVALID"),
])
def test_gltf_document_errors(tmp_path, text, code):
    assert code in _codes(_check(tmp_path, "x.gltf", text))


def test_gltf_required_extension_is_only_a_warning(tmp_path):
    doc = {"asset": {"version": "2.0"}, "extensionsRequired": ["KHR_draco_mesh_compression"]}
    report = _check(tmp_path, "draco.gltf", json.dumps(doc))
    assert report.ok
    assert [f.severity for f in report.findings if f.code == "GLTF_EXTENSION_REQUIRED"] == ["warning"]


# ----------------------------------------------------------------------------- OBJ, FBX e USD


def test_obj_with_present_mtl_is_clean_and_missing_mtl_is_warning(tmp_path):
    root = tmp_path / "assets"
    _write(root / "material.mtl", "newmtl x\n")
    _write(root / "ok.obj", "mtllib material.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    report = ia.validate_imported_asset("ok.obj", root=root)
    assert report.ok and report.findings == () and report.stats["faces"] == 1
    _write(root / "semmtl.obj", "mtllib sumiu.mtl\nv 0 0 0\n")
    report = ia.validate_imported_asset("semmtl.obj", root=root)
    assert report.ok
    assert [f.severity for f in report.findings] == ["warning"] and report.findings[0].code == "MTL_MISSING"


def test_obj_errors_for_binary_content_and_missing_geometry(tmp_path):
    assert "OBJ_NOT_TEXT" in _codes(_check(tmp_path, "bin.obj", b"\xff\xfe\x00\x01"))
    assert "OBJ_NO_VERTICES" in _codes(_check(tmp_path, "vazio.obj", "# so comentario\n"))


def test_fbx_accepts_binary_and_ascii_headers_and_rejects_other_bytes(tmp_path):
    assert _check(tmp_path, "a.fbx", b"Kaydara FBX Binary  \x00" + b"\x00" * 16).ok
    assert _check(tmp_path, "b.fbx", "; FBX 7.4.0 project file\n").ok
    assert "FBX_SIGNATURE" in _codes(_check(tmp_path, "c.fbx", b"lixo qualquer"))


def test_usd_signatures_for_crate_ascii_and_invalid(tmp_path):
    assert _check(tmp_path, "a.usdc", b"PXR-USDC" + b"\x00" * 8).ok
    assert _check(tmp_path, "b.usda", "#usda 1.0\n").ok
    assert _check(tmp_path, "c.usd", "#usda 1.0\n").ok
    assert "USD_SIGNATURE" in _codes(_check(tmp_path, "d.usda", "texto solto"))


def _zip_bytes(entries):
    import io as _io
    buffer = _io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in entries:
            archive.writestr(name, b"x")
    return buffer.getvalue()


def test_usdz_rejects_unsafe_entries_and_broken_containers(tmp_path):
    assert _check(tmp_path, "ok.usdz", _zip_bytes(["cena.usda", "tex/a.png"])).ok
    assert "ZIP_UNSAFE_ENTRY" in _codes(_check(tmp_path, "trav.usdz", _zip_bytes(["../fora.usda"])))
    assert "ZIP_UNSAFE_ENTRY" in _codes(_check(tmp_path, "abs.usdz", _zip_bytes(["/etc/passwd"])))
    assert "ZIP_INVALID" in _codes(_check(tmp_path, "quebrado.usdz", b"PK\x03\x04" + b"\x00" * 30))


# ----------------------------------------------------------------------------- política e confinamento


def test_extension_format_size_and_empty_policy(tmp_path):
    assert "FORMAT_UNSUPPORTED" in _codes(_check(tmp_path, "foto.png", b"\x89PNG"))
    assert "FORMAT_NOT_ALLOWED" in _codes(_check(tmp_path, "cena.glb", _glb({"asset": {"version": "2.0"}}), allowed_formats=frozenset({"OBJ"})))
    assert "FILE_TOO_LARGE" in _codes(_check(tmp_path, "grande.obj", "v 0 0 0\n" * 20, max_bytes=10))
    assert "FILE_EMPTY" in _codes(_check(tmp_path, "vazio.glb", b""))


def test_policy_rejects_nonsense_values():
    with pytest.raises(ia.ImportValidationError) as error:
        ia.ImportPolicy(max_bytes=0)
    assert error.value.code == "POLICY_INVALID"
    with pytest.raises(ia.ImportValidationError) as error:
        ia.ImportPolicy(allowed_formats=frozenset({"PNG"}))
    assert error.value.code == "POLICY_INVALID"


def test_missing_file_and_invalid_root(tmp_path):
    root = tmp_path / "assets"
    root.mkdir()
    assert "FILE_NOT_FOUND" in _codes(ia.validate_imported_asset("nao_existe.glb", root=root))
    with pytest.raises(ia.ImportValidationError) as error:
        ia.validate_imported_asset("a.glb", root=tmp_path / "ausente")
    assert error.value.code == "ROOT_INVALID"


def test_file_outside_root_is_not_read_and_its_path_is_not_reported(tmp_path):
    root = tmp_path / "assets"
    root.mkdir()
    outside = _write(tmp_path / "segredo_local" / "fora.glb", b"conteudo que nao deve ser lido")
    report = ia.validate_imported_asset(outside, root=root)
    assert _codes(report) == {"PATH_OUTSIDE_ROOT"}
    assert report.sha256 is None and report.size_bytes == 0
    dumped = json.dumps(report.to_dict(), ensure_ascii=False)
    assert str(tmp_path) not in dumped and "segredo_local" not in dumped


def test_symlink_pointing_outside_the_root_is_blocked(tmp_path):
    root = tmp_path / "assets"
    root.mkdir()
    target = _write(tmp_path / "externo.glb", _glb({"asset": {"version": "2.0"}}))
    link = root / "atalho.glb"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("sem permissão para criar link simbólico neste sistema")
    assert "PATH_OUTSIDE_ROOT" in _codes(ia.validate_imported_asset("atalho.glb", root=root))


def test_batch_report_carries_policy_hashes_and_overall_verdict(tmp_path):
    root = tmp_path / "assets"
    _write(root / "ok.obj", "v 0 0 0\n")
    _write(root / "ruim.fbx", b"nada")
    report = ia.validate_imported_assets(["ok.obj", "ruim.fbx"], root=root)
    dumped = report.to_dict()
    assert dumped["ok"] is False
    assert dumped["privacy"] == dict(ia.PRIVACY_POLICY)
    assert dumped["privacy"]["network"] == "none" and dumped["privacy"]["uploads"] == 0
    assert [item["ok"] for item in dumped["assets"]] == [True, False]
    assert all(len(item["sha256"] or "") in (0, 64) for item in dumped["assets"])
    assert "conteudo" not in json.dumps(dumped)


def test_privacy_module_imports_no_network_or_process_modules():
    tree = ast.parse(_MODULE_PATH.read_text(encoding="utf-8"))
    forbidden = {"socket", "ssl", "http", "urllib", "requests", "subprocess", "ftplib", "smtplib", "xmlrpc", "asyncio", "multiprocessing"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not (imported & forbidden), imported & forbidden
    assert "bpy" not in imported


def test_cli_exit_codes_text_and_json(tmp_path):
    root = tmp_path / "assets"
    _write(root / "ok.obj", "v 0 0 0\n")
    _write(root / "ruim.fbx", b"nada")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        assert ia.main(["--root", str(root), "ok.obj"]) == 0
        assert ia.main(["--root", str(root), "ruim.fbx"]) == 1
        assert ia.main(["--root", str(tmp_path / "nao_existe"), "ok.obj"]) == 2
        assert ia.main(["--root", str(root), "--json", "ok.obj"]) == 0
    text = out.getvalue()
    assert "[OK] ok.obj" in text and "[REPROVADO] ruim.fbx" in text and "nada foi enviado" in text
    assert "erro (ROOT_INVALID)" in err.getvalue()
    payload = json.loads(text[text.index("{"):])
    assert payload["ok"] is True


def _load_mcp():
    name = "mcp_server_for_p6_5_tests"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _MODULE_PATH.parents[2] / "tools" / "mcp_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_mcp_tool_validates_only_inside_the_workspace(tmp_path):
    mcp = _load_mcp()
    _write(tmp_path / "ok.obj", "v 0 0 0\n")
    server = mcp.McpServer(mcp.ServerConfig(workspace_roots=(tmp_path,)), environ={})
    spec = server.tools["validate_imported_assets"]
    assert spec.read_only is True and spec.requires_write is False
    result = spec.handler({"files": ["ok.obj", "ausente.glb"]})
    assert result.is_error is False
    assert result.data["ok"] is False
    assert [asset["path"] for asset in result.data["assets"]] == ["ok.obj", "ausente.glb"]
    assert result.data["privacy"]["network"] == "none"
    with pytest.raises(mcp.ToolError) as error:
        spec.handler({"files": ["../fora.glb"]})
    assert error.value.code == "PATH_OUTSIDE_WORKSPACE"
    with pytest.raises(mcp.ToolError) as error:
        spec.handler({"files": []})
    assert error.value.code == "ARGUMENTS_INVALID"
