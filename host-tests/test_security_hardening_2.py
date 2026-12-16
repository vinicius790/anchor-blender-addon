"""Regressões de robustez/segurança (2ª rodada): transporte, caminhos, restauração, ferramentas de linha de comando."""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from catalog_anchor.core.paths import confined_output_path
from catalog_anchor.integrations import (
    HttpRequest,
    IntegrationConfigError,
    IntegrationError,
    ResponseTooLargeError,
    TransportError,
    UrllibTransport,
    load_json_document,
    validate_endpoint_url,
)
from catalog_anchor.integrations import _read_limited, kitsu

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load_tool(name: str):
    module_name = f"tool_{name}_for_security_tests_2"
    spec = importlib.util.spec_from_file_location(module_name, TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _glb_bytes() -> bytes:
    body = json.dumps({"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0}).encode()
    body += b" " * (-len(body) % 4)
    return b"glTF" + struct.pack("<II", 2, 12 + 8 + len(body)) + struct.pack("<I4s", len(body), b"JSON") + body


def _lying_stat(monkeypatch, target_name: str, size: int = 1) -> None:
    """``Path.stat`` que declara ``size`` bytes para ``target_name`` (o arquivo cresceu depois da checagem)."""
    original = Path.stat

    def stat(self, *args, **kwargs):
        real = original(self, *args, **kwargs)
        if self.name != target_name:
            return real
        fields = list(tuple(real)[:10])
        fields[6] = size
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", stat)


# --------------------------------------------------------------------------- caminhos


def test_confined_output_path_rejects_nul_bytes(tmp_path):
    with pytest.raises(ValueError, match="nulo"):
        confined_output_path(tmp_path, "a\x00b.glb")
    with pytest.raises(ValueError, match="nulo"):
        confined_output_path(str(tmp_path) + "\x00", "a.glb")
    assert confined_output_path(tmp_path, "ok.glb") == (tmp_path / "ok.glb").resolve()


def test_unc_and_device_texture_paths_are_never_touched():
    from catalog_anchor.adapters.blender import scene_collector as collector

    for remote in (
        "\\\\servidor\\share\\a.png",
        "//servidor/share/a.png",
        "\\\\?\\UNC\\servidor\\share\\a.png",
        "\\\\.\\pipe\\x",
        "//tex.png",  # caminho relativo ao .blend de um arquivo ainda não salvo
    ):
        assert collector.is_remote_or_device_path(remote), remote
        assert collector._texture_file_exists(remote, tiled=False) is None, remote
        assert collector._texture_file_exists(remote + "<UDIM>", tiled=True) is None, remote
    assert not collector.is_remote_or_device_path("\\\\?\\C:\\textures\\a.png")
    assert not collector.is_remote_or_device_path("C:\\textures\\a.png")
    assert not collector.is_remote_or_device_path("relativo/a.png")


# --------------------------------------------------------------------------- integrações


def test_endpoint_url_blocks_trailing_dot_and_translated_ipv6_forms():
    for bad in (
        "https://169.254.169.254./latest",
        "https://[::ffff:a9fe:a9fe]/x",
        "https://[64:ff9b::a9fe:a9fe]/x",  # NAT64
        "https://[::a9fe:a9fe]/x",  # IPv4 compatível
        "https://[2002:a9fe:a9fe::1]/x",  # 6to4
        "https://2130706433./x",
    ):
        with pytest.raises(IntegrationConfigError) as caught:
            validate_endpoint_url(bad, purpose="Kitsu")
        assert caught.value.code == "URL_HOST_BLOCKED", bad
    assert validate_endpoint_url("https://kitsu.example.com./api").startswith("https://kitsu.example.com")
    assert validate_endpoint_url("https://[::1]:8443/api").startswith("https://[::1]")
    assert validate_endpoint_url("http://localhost./hook").startswith("http://localhost")


def test_urllib_transport_only_speaks_http_and_https(tmp_path):
    secret_file = tmp_path / "segredo.txt"
    secret_file.write_text("conteudo", encoding="utf-8")
    transport = UrllibTransport()
    for url in (secret_file.as_uri(), "ftp://example.com/x", "data:text/plain,abc", "gopher://example.com/"):
        with pytest.raises(IntegrationConfigError) as caught:
            transport(HttpRequest("GET", url))
        assert caught.value.code == "URL_SCHEME_BLOCKED", url


class _DripStream:
    """Servidor lento: entrega ``chunk`` bytes por leitura e avança o relógio falso a cada leitura."""

    def __init__(self, clock, step=1.0, chunk=1, total=10_000):
        self.clock, self.step, self.chunk, self.left = clock, step, chunk, total

    def read(self, size=-1):
        self.clock.now += self.step
        size = self.chunk if size is None or size < 0 else min(size, self.chunk)
        size = min(size, self.left)
        self.left -= size
        return b"x" * size


class _Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_response_body_has_a_total_deadline_not_only_per_read_timeout():
    clock = _Clock()
    with pytest.raises(TransportError) as caught:
        _read_limited(_DripStream(clock, step=1.0), 1_000_000, deadline_s=5.0, clock=clock)
    assert caught.value.code == "RESPONSE_TOO_SLOW"


def test_read_limited_keeps_size_limit_and_truncation_semantics():
    import io

    assert _read_limited(io.BytesIO(b"abc"), 10) == b"abc"
    assert _read_limited(io.BytesIO(b"x" * 300_000), 300_000) == b"x" * 300_000
    with pytest.raises(ResponseTooLargeError):
        _read_limited(io.BytesIO(b"x" * 300_001), 300_000)
    assert _read_limited(io.BytesIO(b"x" * 300_001), 300_000, truncate=True) == b"x" * 300_000
    assert _read_limited(None, 10) == b""


def test_json_loaders_read_at_most_the_limit_even_if_the_file_grows_after_stat(tmp_path, monkeypatch):
    big = tmp_path / "grande.json"
    big.write_text(json.dumps({"k": "x" * 2048}), encoding="utf-8")
    _lying_stat(monkeypatch, "grande.json", size=10)
    with pytest.raises(IntegrationError) as caught:
        load_json_document(big, max_bytes=256)
    assert caught.value.code == "INPUT_UNREADABLE"
    with pytest.raises(kitsu.KitsuManifestError):
        kitsu.load_manifest(big, max_bytes=256)


def test_config_reader_reads_at_most_the_limit_even_if_the_file_grows_after_stat(tmp_path, monkeypatch):
    from catalog_anchor.core import config

    toml = tmp_path / "catalog_anchor.toml"
    toml.write_text("[x]\nv = '" + "a" * 2048 + "'\n", encoding="utf-8")
    monkeypatch.setattr(config, "MAX_CONFIG_FILE_BYTES", 256)
    _lying_stat(monkeypatch, "catalog_anchor.toml", size=10)
    with pytest.raises(config.ConfigError):
        config._read_limited(toml, "teste")


# --------------------------------------------------------------------------- gltfpack


def test_restore_original_refuses_backup_and_target_being_the_same_file(tmp_path):
    from catalog_anchor.exporters import gltfpack

    glb = tmp_path / "a.glb"
    glb.write_bytes(_glb_bytes())
    with pytest.raises(gltfpack.GltfpackInputError):
        gltfpack.restore_original(glb, glb)  # sem ``keep_backup``: antes apagava a única cópia
    assert glb.read_bytes() == _glb_bytes()
    with pytest.raises(gltfpack.GltfpackInputError):
        gltfpack.restore_original(glb, tmp_path / "." / "a.glb", keep_backup=False)
    assert glb.is_file()
    backup = tmp_path / "a.original.glb"
    backup.write_bytes(_glb_bytes())
    glb.write_bytes(b"corrompido")
    assert gltfpack.restore_original(backup, glb) == glb.resolve()
    assert glb.read_bytes() == _glb_bytes() and not backup.exists()


# --------------------------------------------------------------------------- ferramentas


def test_validate_gltf_reports_with_the_same_file_name_do_not_overwrite_each_other(tmp_path, monkeypatch, capsys):
    tool = _load_tool("validate_gltf")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "x.glb").write_bytes(b"x" * 32)
    (tmp_path / "b" / "x.glb").write_bytes(b"x" * 32)
    validator = tmp_path / "gltf_validator"
    validator.write_bytes(b"")
    reports = tmp_path / "reports"

    def fake_run(command, **kwargs):
        failed = f"{os.sep}a{os.sep}" in command[-1]
        return subprocess.CompletedProcess(command, 1 if failed else 0, stdout="erro" if failed else "ok", stderr="")

    monkeypatch.setattr(tool.subprocess, "run", fake_run)
    assert tool.main([str(tmp_path / "a"), str(tmp_path / "b"), "--validator", str(validator), "--output-dir", str(reports)]) == 1
    capsys.readouterr()
    written = sorted(reports.glob("*.validation.json"))
    assert len(written) == 2, [item.name for item in written]
    codes = sorted(json.loads(item.read_text(encoding="utf-8"))["returncode"] for item in written)
    assert codes == [0, 1]  # o PASS posterior não apagou o FAIL
    assert not list(reports.glob(".*.tmp"))


def test_validate_gltf_failed_run_replaces_a_stale_passing_report(tmp_path, monkeypatch, capsys):
    tool = _load_tool("validate_gltf")
    glb = tmp_path / "a.glb"
    glb.write_bytes(b"x" * 32)
    validator = tmp_path / "gltf_validator"
    validator.write_bytes(b"")
    reports = tmp_path / "reports"
    reports.mkdir()
    stale = reports / "a.glb.validation.json"
    stale.write_text(json.dumps({"returncode": 0}), encoding="utf-8")

    def hang(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(tool.subprocess, "run", hang)
    assert tool.main([str(glb), "--validator", str(validator), "--output-dir", str(reports)]) == 1
    capsys.readouterr()
    assert json.loads(stale.read_text(encoding="utf-8"))["returncode"] is None


def test_blender_extension_tool_ignores_blender_planted_in_cwd(tmp_path, monkeypatch):
    tool = _load_tool("blender_extension")
    planted = tmp_path / ("blender.exe" if os.name == "nt" else "blender")
    planted.write_bytes(b"MZ")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path.parent / "elsewhere"))
    with pytest.raises(FileNotFoundError):
        tool.blender_command("blender")
    assert Path(tool.blender_command(str(planted))).resolve() == planted.resolve()  # caminho explícito é decisão do usuário


def test_release_tools_which_helper_rejects_binaries_planted_in_cwd(tmp_path, monkeypatch):
    planted = tmp_path / "gpg.exe"
    planted.write_bytes(b"MZ")
    monkeypatch.chdir(tmp_path)
    elsewhere = tmp_path.parent / "elsewhere"
    for name in ("check_release", "audit_research_archive"):
        tool = _load_tool(name)
        monkeypatch.setenv("PATH", str(elsewhere))
        assert tool._which_outside_cwd("gpg", lambda _name: str(planted)) is None
        monkeypatch.setenv("PATH", os.pathsep.join([str(elsewhere), str(tmp_path)]))
        assert tool._which_outside_cwd("gpg", lambda _name: str(planted)) == str(planted)
        assert tool._which_outside_cwd("gpg", lambda _name: str(elsewhere / "gpg.exe")) == str(elsewhere / "gpg.exe")
        assert tool._which_outside_cwd("gpg", lambda _name: None) is None
    audit = _load_tool("audit_research_archive")
    monkeypatch.setenv("PATH", str(elsewhere))
    assert audit.find_unrar(None, environ={}, which=lambda _name: str(planted)) is None


def test_package_project_skips_secrets_and_never_replaces_a_good_zip_with_a_bad_one(tmp_path, monkeypatch):
    tool = _load_tool("package_project")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ok.py").write_text("x = 1\n", encoding="utf-8")
    for secret in (".env", ".env.local", "server.pem", "deploy.key", "id_rsa", "credentials.json", ".netrc", ".pypirc"):
        (root / secret).write_text("segredo", encoding="utf-8")
    (root / "id_rsa.pub").write_text("publica", encoding="utf-8")
    monkeypatch.setattr(tool, "ROOT", root)
    out = tmp_path / "out" / "p.zip"
    _, digest, count = tool.build(out)
    with zipfile.ZipFile(out) as archive:
        names = sorted(name.split("/", 1)[1] for name in archive.namelist())
    assert names == ["id_rsa.pub", "ok.py"] and count == 2 and len(digest) == 64
    good = out.read_bytes()

    real_zipfile = zipfile.ZipFile

    class BadZip(real_zipfile):
        def testzip(self):
            return "ok.py"

    monkeypatch.setattr(tool.zipfile, "ZipFile", BadZip)
    with pytest.raises(RuntimeError, match="corrompido"):
        tool.build(out)
    assert out.read_bytes() == good  # o pacote anterior continua intacto
    assert not list(out.parent.glob("*.tmp"))  # e nenhum temporário ficou para trás


def test_optimize_glb_cli_rejects_inputs_that_would_share_one_output_file(tmp_path, capsys):
    tool = _load_tool("optimize_glb")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "x.glb").write_bytes(_glb_bytes())
    (tmp_path / "b" / "x.glb").write_bytes(_glb_bytes())
    out = tmp_path / "out"
    code = tool.main([str(tmp_path / "a"), str(tmp_path / "b"), "--output-dir", str(out), "--overwrite"])
    assert code == tool.EXIT_USAGE
    assert "mesmo arquivo de saída" in capsys.readouterr().err


# --------------------------------------------------------------------------- validador Khronos


def test_khronos_output_does_not_leak_the_temporary_stage_path(tmp_path, monkeypatch):
    import catalog_anchor.application.export_service as service

    stage = tmp_path / ".catalog-anchor-stage-abc123"
    stage.mkdir()
    glb = stage / "crate.glb"
    glb.write_bytes(b"x")
    echoed = json.dumps({"uri": str(glb), "issues": {"numErrors": 0}, "version": "2.1"}) + f"\nfile:{glb.as_posix()} dir:{stage}"

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=echoed, stderr=f"aviso em {glb}")

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    passed, _version, details = service._run_khronos("validator", glb)
    assert passed
    blob = details["stdout"] + details["stderr"]
    assert str(tmp_path) not in blob and tmp_path.as_posix() not in blob and "catalog-anchor-stage-abc123" not in blob
    assert "crate.glb" in blob and "<staging>" in blob
