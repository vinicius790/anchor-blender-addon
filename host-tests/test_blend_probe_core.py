"""Sondagem de ``.blend`` malformado em subprocesso (item P8-5): lógica pura, sem Blender.

Os testes injetam o executor do subprocesso. Quem valida de verdade o worker dentro do Blender 5.3.1 é
``tests/blender/suite_blend_probe.py``; aqui ficam a montagem do comando, a classificação de cada falha, o
mascaramento de caminhos e a regra de que o core não importa ``bpy``.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess

import pytest

from catalog_anchor.core import blend_probe as probe

ROOT = Path(__file__).resolve().parents[1]
VALID_HEADER = b"BLENDER-v305" + b"\x00" * 16


def _blend(tmp_path: Path, name: str = "cena.blend", content: bytes = VALID_HEADER) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def _fake_blender(tmp_path: Path) -> Path:
    executable = tmp_path / "blender.exe"
    executable.write_bytes(b"MZ")
    return executable


def _writer(payload, returncode=0, stderr=""):
    """Executor falso: grava ``payload`` no JSON de saída (último argumento) e devolve ``returncode``."""
    calls: list[list[str]] = []

    def runner(command, timeout, environment):
        calls.append(list(command))
        if payload is not None:
            text = payload if isinstance(payload, str) else json.dumps(payload)
            Path(command[-1]).write_text(text, encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode, "", stderr)

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


OK_PAYLOAD = {
    "schema": probe.SCHEMA, "status": "ok", "blender_version": "5.3.1",
    "counts": {"objects": 4, "meshes": 2, "flag": True, "texto": "x"},
}


# --- comando e ambiente --------------------------------------------------------------------------------------


def test_command_isolates_blender_and_separates_worker_arguments(tmp_path):
    blender = _fake_blender(tmp_path)
    runner = _writer(OK_PAYLOAD)
    probe.probe_blend(_blend(tmp_path, "pasta com espaço.blend"), blender=blender, runner=runner,
                      user_resources=tmp_path / "usuario")
    command = runner.calls[0]
    assert command[0] == str(blender)
    for option in ("--background", "--factory-startup", "--python-exit-code", "1", "--python"):
        assert option in command
    separator = command.index("--")
    assert command[command.index("--python") + 1] == str(probe.worker_path())
    assert command[separator + 1].endswith("pasta com espaço.blend")
    assert command[-1].endswith("resultado.json") and separator < len(command) - 2


def test_environment_points_user_resources_to_an_isolated_folder(tmp_path):
    seen: dict[str, str] = {}

    def runner(command, timeout, environment):
        seen.update(environment)
        Path(command[-1]).write_text(json.dumps(OK_PAYLOAD), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), runner=runner,
                      user_resources=tmp_path / "usuario")
    assert seen["BLENDER_USER_RESOURCES"] == str(tmp_path / "usuario")
    assert seen["PYTHONDONTWRITEBYTECODE"] == "1"
    assert (tmp_path / "usuario").is_dir()


def test_build_command_never_uses_a_shell():
    command = probe.build_command("blender", "a b.blend", "out.json", worker="w.py")
    assert all(isinstance(part, str) for part in command)
    assert command[:2] == ["blender", "--background"]


# --- classificação --------------------------------------------------------------------------------------------


def test_valid_blend_reports_counts_and_drops_non_integer_values(tmp_path):
    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), runner=_writer(OK_PAYLOAD))
    assert result.ok and result.status == probe.STATUS_OK
    assert result.counts == {"objects": 4, "meshes": 2}
    assert result.blender_version == "5.3.1"
    data = result.to_dict()
    assert data["schema"] == probe.SCHEMA and data["blend"] == "cena.blend"
    assert "/" not in data["blend"] and "\\" not in data["blend"]


def test_worker_reported_malformed_file_keeps_the_reason_without_absolute_paths(tmp_path):
    blend = _blend(tmp_path)
    message = f'Error: Loading "{blend}" failed: Missing DNA block'
    payload = {"schema": probe.SCHEMA, "status": "malformed", "reason": message}
    result = probe.probe_blend(blend, blender=_fake_blender(tmp_path), runner=_writer(payload, returncode=0))
    assert result.status == probe.STATUS_MALFORMED
    assert "<arquivo>" in result.reason and str(tmp_path) not in result.reason
    assert "Missing DNA block" in result.reason


def test_timeout_is_reported_and_never_raised(tmp_path):
    def runner(command, timeout, environment):
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout, stderr=b"travou")

    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), timeout_s=2, runner=runner)
    assert result.status == probe.STATUS_TIMEOUT
    assert "2s" in result.reason and "travou" in result.stderr_tail


@pytest.mark.parametrize("returncode", [-11, -1073741819, 3221225477])
def test_fatal_exit_without_result_is_a_crash(tmp_path, returncode):
    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path),
                               runner=_writer(None, returncode=returncode))
    assert result.status == probe.STATUS_CRASHED and result.returncode == returncode


def test_missing_result_with_normal_exit_is_a_worker_error_with_sanitized_tail(tmp_path):
    blend = _blend(tmp_path)
    stderr = f"Traceback\nerro ao abrir {blend}\n"
    result = probe.probe_blend(blend, blender=_fake_blender(tmp_path), runner=_writer(None, 1, stderr))
    assert result.status == probe.STATUS_WORKER_ERROR
    assert str(tmp_path) not in result.stderr_tail and "<arquivo>" in result.stderr_tail


@pytest.mark.parametrize("payload", ["não é json", {"schema": "outro/v9", "status": "ok"}, [1, 2]])
def test_unreadable_or_foreign_result_is_a_worker_error(tmp_path, payload):
    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), runner=_writer(payload))
    assert result.status == probe.STATUS_WORKER_ERROR


def test_unknown_worker_status_is_not_trusted(tmp_path):
    payload = {"schema": probe.SCHEMA, "status": "talvez"}
    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), runner=_writer(payload))
    assert result.status == probe.STATUS_WORKER_ERROR


def test_os_error_when_starting_blender_is_reported(tmp_path):
    def runner(command, timeout, environment):
        raise OSError(13, "Permissão negada")

    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), runner=runner)
    assert result.status == probe.STATUS_BLENDER_NOT_FOUND and "Permissão negada" in result.reason


# --- checagens antes de iniciar o Blender -----------------------------------------------------------------------


def test_invalid_inputs_are_refused_before_starting_blender(tmp_path):
    calls: list[object] = []

    def runner(command, timeout, environment):  # pragma: no cover - não deve ser chamado
        calls.append(command)
        raise AssertionError("o Blender não devia ser iniciado")

    blender = _fake_blender(tmp_path)
    missing = probe.probe_blend(tmp_path / "nao_existe.blend", blender=blender, runner=runner)
    assert missing.status == probe.STATUS_INVALID_INPUT
    folder = probe.probe_blend(tmp_path, blender=blender, runner=runner)
    assert folder.status == probe.STATUS_INVALID_INPUT
    wrong_suffix = probe.probe_blend(_blend(tmp_path, "texto.txt"), blender=blender, runner=runner)
    assert wrong_suffix.status == probe.STATUS_INVALID_INPUT and "extensão" in wrong_suffix.reason
    assert calls == []


@pytest.mark.parametrize(
    ("content", "reason_part"),
    [(b"", "vazio"), (b"PK\x03\x04conteudo de zip", "cabeçalho"), (b"<html>", "cabeçalho")],
)
def test_wrong_header_is_malformed_without_starting_blender(tmp_path, content, reason_part):
    calls: list[object] = []

    def runner(command, timeout, environment):  # pragma: no cover - não deve ser chamado
        calls.append(command)
        raise AssertionError("cabeçalho inválido não deve iniciar o Blender")

    result = probe.probe_blend(_blend(tmp_path, content=content), blender=_fake_blender(tmp_path), runner=runner)
    assert result.status == probe.STATUS_MALFORMED and reason_part in result.reason
    assert calls == []


def test_compressed_blend_headers_are_accepted_by_the_precheck(tmp_path):
    assert probe.check_header(_blend(tmp_path, "gz.blend", b"\x1f\x8b\x08\x00")) is None
    assert probe.check_header(_blend(tmp_path, "zst.blend", b"\x28\xb5\x2f\xfd\x00")) is None
    assert probe.check_header(_blend(tmp_path, "ok.blend")) is None


def test_size_limit_refuses_large_files_before_reading_them(tmp_path):
    result = probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), max_bytes=8,
                               runner=_writer(OK_PAYLOAD))
    assert result.status == probe.STATUS_TOO_LARGE and "limite" in result.reason


def test_missing_blender_is_reported(tmp_path):
    result = probe.probe_blend(_blend(tmp_path), blender=tmp_path / "sem_blender.exe", runner=_writer(OK_PAYLOAD))
    assert result.status == probe.STATUS_BLENDER_NOT_FOUND


@pytest.mark.parametrize(("kwargs", "message"), [({"timeout_s": 0}, "timeout_s"), ({"max_bytes": 0}, "max_bytes")])
def test_non_positive_limits_are_programming_errors(tmp_path, kwargs, message):
    with pytest.raises(probe.BlendProbeError) as error:
        probe.probe_blend(_blend(tmp_path), blender=_fake_blender(tmp_path), runner=_writer(OK_PAYLOAD), **kwargs)
    assert message in str(error.value)


# --- mascaramento -----------------------------------------------------------------------------------------------


def test_sanitize_masks_paths_in_every_spelling_and_keeps_ordinary_slashes(tmp_path):
    blend = tmp_path / "x.blend"
    text = (f'Error: "{blend}" e {str(blend).replace(chr(92), "/")} e '
            f'{str(blend).replace(chr(92), chr(92) * 2)} e /usr/lib/outro.so; mantém and/or\x07')
    cleaned = probe.sanitize_text(text, blend)
    assert str(tmp_path) not in cleaned and "/usr/lib" not in cleaned
    assert "and/or" in cleaned and "\x07" not in cleaned
    assert len(probe.sanitize_text("x" * 1000)) <= probe.REASON_MAX_CHARS


# --- arquivos do add-on -----------------------------------------------------------------------------------------


def test_core_module_never_imports_bpy_and_the_worker_is_packaged_with_the_addon():
    source = (ROOT / "catalog_anchor/core/blend_probe.py").read_text(encoding="utf-8")
    assert "import bpy" not in source and "from bpy" not in source
    worker = ROOT / "catalog_anchor/adapters/blender/blend_probe_worker.py"
    assert worker.is_file() and probe.worker_path() == worker
    tree = ast.parse(worker.read_text(encoding="utf-8"))
    calls = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert "open_mainfile" in calls
    keywords = {kw.arg: ast.literal_eval(kw.value) for node in ast.walk(tree) if isinstance(node, ast.Call)
                for kw in node.keywords if kw.arg in {"use_scripts", "load_ui"}}
    assert keywords == {"use_scripts": False, "load_ui": False}
    worker_source = worker.read_text(encoding="utf-8")
    assert "import catalog_anchor" not in worker_source and "from catalog_anchor" not in worker_source


def test_blender_suite_for_this_module_exists_and_is_self_contained():
    suite = ROOT / "tests/blender/suite_blend_probe.py"
    assert suite.is_file()
    ast.parse(suite.read_text(encoding="utf-8"))
