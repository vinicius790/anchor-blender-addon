"""Localização do Blender (P1-3): precedência, origens e instalações padrão, sem executar o Blender.

Os testes usam arquivos temporários e um ``find_executable`` injetado; nunca dependem de um Blender instalado nesta máquina.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_locator():
    name = "blender_extension_locator_under_test"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools/blender_extension.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tool = _load_locator()


def _fake_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    return path


_REAL_FIND_EXECUTABLE = tool.find_executable


def _no_path(monkeypatch) -> None:
    """Faz o ``PATH`` parecer vazio para nomes simples (o teste não deve achar um Blender real); caminhos explícitos seguem reais."""

    def fake(name, **kwargs):
        return _REAL_FIND_EXECUTABLE(name, **kwargs) if ("/" in name or "\\" in name) else None

    monkeypatch.setattr(tool, "find_executable", fake)


def test_explicit_argument_is_the_only_criterion(tmp_path, monkeypatch):
    _no_path(monkeypatch)
    exe = _fake_executable(tmp_path / "bin" / "blender-custom")
    environ = {"BLENDER_EXE": str(_fake_executable(tmp_path / "bin" / "other"))}

    found = tool.locate_blender(str(exe), environ=environ, platform="linux")

    assert found.source == "argumento --blender"
    assert Path(found.path).resolve() == exe.resolve()


def test_explicit_argument_that_does_not_exist_never_falls_back(tmp_path, monkeypatch):
    _no_path(monkeypatch)
    environ = {"BLENDER_EXE": str(_fake_executable(tmp_path / "blender"))}

    with pytest.raises(tool.BlenderNotFoundError, match="argumento --blender"):
        tool.locate_blender(str(tmp_path / "nao-existe" / "blender.exe"), environ=environ, platform="linux")


def test_environment_variables_follow_precedence_and_stale_values_are_errors(tmp_path, monkeypatch):
    _no_path(monkeypatch)
    primary = _fake_executable(tmp_path / "primary" / "blender")
    legacy = _fake_executable(tmp_path / "legacy" / "blender")

    both = tool.locate_blender(environ={"BLENDER_EXE": str(primary), "BLENDER_BIN": str(legacy)}, platform="linux")
    assert both.source == "BLENDER_EXE"

    only_legacy = tool.locate_blender(environ={"BLENDER_BIN": str(legacy)}, platform="linux")
    assert only_legacy.source == "BLENDER_BIN"

    with pytest.raises(tool.BlenderNotFoundError, match="BLENDER_EXE aponta para um arquivo inexistente"):
        tool.locate_blender(environ={"BLENDER_EXE": str(tmp_path / "sumiu" / "blender")}, platform="linux")


def test_path_is_searched_before_default_installations(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "find_executable", lambda name, **_: "/usr/bin/blender" if name == "blender" else None)
    environ = {"HOME": str(tmp_path), "ProgramFiles(x86)": str(tmp_path / "pf86")}
    _fake_executable(tmp_path / "pf86" / "Steam" / "steamapps" / "common" / "Blender" / "blender.exe")

    found = tool.locate_blender(environ=environ, platform="win32")

    assert (found.path, found.source) == ("/usr/bin/blender", "PATH")


def test_steam_library_folders_from_libraryfolders_vdf_are_searched(tmp_path, monkeypatch):
    _no_path(monkeypatch)
    steam = tmp_path / "pf86" / "Steam"
    secondary = tmp_path / "games" / "SteamLibrary"
    manifest = steam / "steamapps" / "libraryfolders.vdf"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    escaped = str(secondary).replace("\\", "\\\\")
    manifest.write_text(f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{escaped}"\n\t}}\n}}\n', encoding="utf-8")
    exe = _fake_executable(secondary / "steamapps" / "common" / "Blender" / "blender.exe")

    found = tool.locate_blender(environ={"ProgramFiles(x86)": str(tmp_path / "pf86")}, platform="win32")

    assert found.source == "biblioteca Steam"
    assert Path(found.path).resolve() == exe.resolve()


def test_blender_foundation_installations_are_tried_newest_first(tmp_path):
    foundation = tmp_path / "Program Files" / "Blender Foundation"
    for version in ("Blender 4.2", "Blender 5.3", "Blender 4.10"):
        _fake_executable(foundation / version / "blender.exe")
    candidates = tool.default_install_candidates({"ProgramFiles": str(tmp_path / "Program Files")}, "win32")

    versions = [path.parent.name for source, path in candidates if source == "Blender Foundation"]

    assert versions == ["Blender 5.3", "Blender 4.10", "Blender 4.2"]


def test_macos_and_linux_candidates_use_platform_locations(tmp_path):
    # as_posix(): no Windows str(Path) usaria barras invertidas e o teste deixaria de comparar o caminho POSIX.
    mac = [path.as_posix() for _, path in tool.default_install_candidates({"HOME": str(tmp_path)}, "darwin")]
    linux = [path.as_posix() for _, path in tool.default_install_candidates({"HOME": str(tmp_path)}, "linux")]

    assert "/Applications/Blender.app/Contents/MacOS/Blender" in mac
    assert any(path.endswith("steamapps/common/Blender/blender") for path in linux)


def test_missing_blender_lists_where_it_looked(tmp_path, monkeypatch):
    _no_path(monkeypatch)

    with pytest.raises(tool.BlenderNotFoundError) as error:
        tool.locate_blender(environ={"HOME": str(tmp_path)}, platform="linux")

    message = str(error.value)
    assert "BLENDER_EXE" in message and "Locais verificados" in message


def test_blender_command_keeps_the_explicit_only_contract(tmp_path):
    with pytest.raises(FileNotFoundError):
        tool.blender_command(str(tmp_path / "nao-existe" / "blender"))


def test_cli_dry_run_uses_the_located_blender(tmp_path, monkeypatch, capsys):
    exe = _fake_executable(tmp_path / "blender")

    assert tool.main(["validate", "--blender", str(exe), "--dry-run"]) == 0

    assert "extension validate" in capsys.readouterr().out
