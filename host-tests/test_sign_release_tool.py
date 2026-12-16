"""Ferramenta de checksums e assinatura OpenPGP dos artefatos (``tools/sign_release.py``, item P5-2).

Os testes não usam chave real nem o ``gpg`` do sistema: o executor do gpg é injetado e devolve a saída
``[GNUPG:]`` que o gpg produziria. Assim o caminho de assinatura, de verificação e de erro é coberto sem rede.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
FPR = "0123456789ABCDEF0123456789ABCDEF01234567"
OTHER_FPR = "FEDCBA9876543210FEDCBA9876543210FEDCBA98"


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"sign_release_test_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sign = _load_tool("sign_release")


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _release_dir(tmp_path: Path) -> Path:
    release = tmp_path / "release"
    release.mkdir()
    (release / "catalog_anchor-9.9.9-extension.zip").write_bytes(b"PK-extension")
    (release / "catalog_anchor_blender-9.9.9-py3-none-any.whl").write_bytes(b"PK-wheel")
    (release / "notes.txt").write_text("não é artefato", encoding="utf-8")
    return release


# --- chave e nomes ---------------------------------------------------------------------------------------------


def test_key_id_accepts_fingerprint_with_spaces_and_user_id():
    assert sign.normalize_key_id("0123 4567 89ab cdef 0123 4567 89ab cdef 0123 4567") == FPR.upper()
    assert sign.normalize_key_id("  mantenedor@example.org ") == "mantenedor@example.org"


@pytest.mark.parametrize("value", ["", "   ", "-batch", "a; rm -rf /", "$(whoami)", "ABC"])
def test_key_id_rejects_empty_options_and_shell_metacharacters(value):
    with pytest.raises(sign.SigningError):
        sign.normalize_key_id(value)


def test_missing_key_message_states_that_the_tool_never_creates_keys():
    with pytest.raises(sign.SigningError) as error:
        sign.normalize_key_id("")
    assert "não cria chaves" in str(error.value)


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("catalog_anchor-1.2.0-extension.zip", True),
        ("sub/dir/artefato.whl", True),
        ("../escape.zip", False),
        ("sub/../../escape.zip", False),
        ("/etc/passwd", False),
        ("\\\\server\\share\\x.zip", False),
        ("C:evil.zip", False),
        ("", False),
        ("nul\x00byte.zip", False),
    ],
)
def test_checksum_names_must_stay_inside_the_checksum_directory(name, safe):
    assert sign.is_safe_checksum_name(name) is safe


# --- SHA256SUMS ------------------------------------------------------------------------------------------------


def test_checksums_roundtrip_and_detect_tampering_missing_and_unsafe_entries(tmp_path):
    release = _release_dir(tmp_path)
    sums = release / "SHA256SUMS.txt"
    artifacts = sorted(p for p in release.iterdir() if p.suffix in {".zip", ".whl"})
    sign.write_checksums(artifacts, sums)
    report = sign.verify_checksum_file(sums)
    assert report.ok and report.checked == 2

    (release / "catalog_anchor-9.9.9-extension.zip").write_bytes(b"alterado")
    report = sign.verify_checksum_file(sums)
    assert [item.status for item in report.problems] == ["mismatch"]

    (release / "catalog_anchor_blender-9.9.9-py3-none-any.whl").unlink()
    statuses = sorted(item.status for item in sign.verify_checksum_file(sums).problems)
    assert statuses == ["mismatch", "missing"]

    sums.write_text(f"{'0' * 64}  ../fora.zip\n", encoding="utf-8")
    assert [item.status for item in sign.verify_checksum_file(sums).problems] == ["unsafe"]


def test_checksums_cli_writes_only_release_artifacts_and_verifies_them(tmp_path, capsys):
    release = _release_dir(tmp_path)
    assert sign.main(["checksums", str(release)]) == sign.EXIT_OK
    lines = (release / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert [line.split("  ", 1)[1] for line in lines] == [
        "catalog_anchor-9.9.9-extension.zip", "catalog_anchor_blender-9.9.9-py3-none-any.whl",
    ]
    capsys.readouterr()
    assert sign.main(["--json", "verify-checksums", str(release / "SHA256SUMS.txt")]) == sign.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["checked"] == 2

    (release / "notes.txt").write_text("qualquer coisa", encoding="utf-8")
    assert sign.main(["verify-checksums", str(release / "SHA256SUMS.txt")]) == sign.EXIT_OK
    (release / "catalog_anchor-9.9.9-extension.zip").write_bytes(b"x")
    assert sign.main(["verify-checksums", str(release / "SHA256SUMS.txt")]) == sign.EXIT_FAILED


def test_checksums_refuses_empty_input_with_usage_exit(tmp_path):
    empty = tmp_path / "vazio"
    empty.mkdir()
    assert sign.main(["checksums", str(empty)]) == sign.EXIT_USAGE


# --- assinatura -----------------------------------------------------------------------------------------------


def test_sign_builds_a_detach_sign_command_without_key_management_flags(tmp_path):
    target = tmp_path / "SHA256SUMS.txt"
    target.write_text("x\n", encoding="utf-8")
    seen: list[list[str]] = []

    def runner(command, timeout):
        seen.append(list(command))
        output = Path(command[command.index("--output") + 1])
        output.write_text("-----BEGIN PGP SIGNATURE-----\n", encoding="utf-8")
        return _completed(0)

    signature = sign.sign_file(target, FPR, gpg_binary="/opt/gpg", runner=runner)
    assert signature == tmp_path / "SHA256SUMS.txt.asc" and signature.read_text(encoding="utf-8").startswith("-----")
    command = seen[0]
    assert command[0] == "/opt/gpg" and "--detach-sign" in command and "--armor" in command
    assert command[command.index("--local-user") + 1] == FPR
    assert command[-1] == str(target) and command[-2] == "--"
    for forbidden in ("--gen-key", "--gen-revoke", "--import", "--passphrase", "--delete-keys", "--export-secret-keys"):
        assert forbidden not in command
    assert not list(tmp_path.glob("*.tmp"))


def test_failed_signing_keeps_previous_signature_and_removes_partial_output(tmp_path):
    target = tmp_path / "a.zip"
    target.write_bytes(b"conteudo")
    old = tmp_path / "a.zip.asc"
    old.write_text("assinatura antiga", encoding="utf-8")

    def runner(command, timeout):
        Path(command[command.index("--output") + 1]).write_text("parcial", encoding="utf-8")
        return _completed(2, stderr="gpg: No secret key")

    with pytest.raises(sign.SigningError) as error:
        sign.sign_file(target, FPR, gpg_binary="gpg", runner=runner)
    assert "chaveiro" in str(error.value)
    assert old.read_text(encoding="utf-8") == "assinatura antiga"
    assert not list(tmp_path.glob("*.tmp"))


def test_signing_timeout_is_reported_as_actionable_failure(tmp_path):
    target = tmp_path / "a.zip"
    target.write_bytes(b"x")

    def runner(command, timeout):
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)

    with pytest.raises(sign.SigningError) as error:
        sign.sign_file(target, FPR, gpg_binary="gpg", timeout_s=3, runner=runner)
    assert "gpg-agent" in str(error.value) and error.value.exit_code == sign.EXIT_FAILED


def test_sign_requires_an_existing_file_and_a_key(tmp_path):
    with pytest.raises(sign.SigningError):
        sign.sign_file(tmp_path / "nao_existe.zip", FPR, gpg_binary="gpg")
    with pytest.raises(SystemExit) as error:  # --key-id é obrigatório para o argparse
        sign.main(["sign", str(tmp_path)])
    assert error.value.code == 2


# --- verificação ----------------------------------------------------------------------------------------------


def _gnupg_output(fingerprint: str) -> str:
    return "\n".join([
        "[GNUPG:] NEWSIG",
        "[GNUPG:] GOODSIG 1111222233334444 Mantenedor",
        f"[GNUPG:] VALIDSIG {fingerprint} 2026-12-15 1786000000 0 4 0 1 8 00 {fingerprint}",
        "[GNUPG:] TRUST_ULTIMATE",
    ])


def _signed(tmp_path: Path) -> Path:
    artifact = tmp_path / "catalog_anchor-9.9.9-extension.zip"
    artifact.write_bytes(b"conteudo")
    (tmp_path / "catalog_anchor-9.9.9-extension.zip.asc").write_text("-----BEGIN PGP SIGNATURE-----\n", encoding="utf-8")
    return artifact


def test_verify_reports_valid_signature_and_respects_trusted_fingerprints(tmp_path):
    artifact = _signed(tmp_path)
    gpg = sys.executable  # executável que existe; o runner injetado é quem responde como gpg
    result = sign.verify_signature(artifact, gpg_binary=gpg,
                                   runner=lambda command, timeout: _completed(0, _gnupg_output(FPR)))
    assert result.status == "verified" and result.fingerprint == FPR

    result = sign.verify_signature(artifact, gpg_binary=gpg, trusted_fingerprints=[OTHER_FPR],
                                   runner=lambda command, timeout: _completed(0, _gnupg_output(FPR)))
    assert result.status == "untrusted"

    result = sign.verify_signature(artifact, gpg_binary=gpg, trusted_fingerprints=[FPR.lower()],
                                   runner=lambda command, timeout: _completed(0, _gnupg_output(FPR)))
    assert result.status == "verified"


def test_verify_reports_bad_signature_as_failure(tmp_path):
    artifact = _signed(tmp_path)

    def runner(command, timeout):
        return _completed(1, "[GNUPG:] BADSIG 1111222233334444 Mantenedor")

    result = sign.verify_signature(artifact, gpg_binary=sys.executable, runner=runner)
    assert result.status == "invalid"


def test_verify_cli_without_gpg_exits_with_unavailable_code(tmp_path, monkeypatch, capsys):
    artifact = _signed(tmp_path)
    monkeypatch.setattr(sign.cr, "_which_outside_cwd", lambda name, which=None: None)
    assert sign.main(["verify", str(artifact)]) == sign.EXIT_GPG_UNAVAILABLE
    assert "gpg não encontrado" in capsys.readouterr().err


def test_verify_cli_without_signature_file_is_a_failure(tmp_path, capsys):
    artifact = tmp_path / "sem_assinatura.zip"
    artifact.write_bytes(b"x")
    assert sign.main(["verify", str(artifact), "--gpg", sys.executable]) == sign.EXIT_FAILED


def test_explicit_gpg_path_must_exist(tmp_path):
    with pytest.raises(sign.SigningError) as error:
        sign.locate_gpg(str(tmp_path / "gpg-inexistente.exe"))
    assert error.value.exit_code == sign.EXIT_GPG_UNAVAILABLE


def test_tool_only_calls_gpg_without_shell_or_network():
    source = (ROOT / "tools/sign_release.py").read_text(encoding="utf-8")
    assert "shell=True" not in source and "os.system" not in source
    assert "import requests" not in source and "urllib" not in source and "socket" not in source
