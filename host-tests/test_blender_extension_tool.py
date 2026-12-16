"""Contrato de construção dos comandos da CLI oficial do Blender."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("blender_extension_tool", ROOT / "tools/blender_extension.py")
module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(module)


def test_official_cli_validate_command_is_wired():
    command = module.validate_command("/opt/blender", ROOT / "catalog_anchor")
    assert command == [
        "/opt/blender", "--command", "extension", "validate", str((ROOT / "catalog_anchor").resolve())
    ]


def test_official_cli_build_command_uses_source_and_output_paths(tmp_path):
    source = ROOT / "catalog_anchor"
    output = tmp_path / "catalog_anchor.zip"
    command = module.build_command("blender", source, output)
    assert command[:4] == ["blender", "--command", "extension", "build"]
    assert command[command.index("--source-dir") + 1] == str(source.resolve())
    assert command[command.index("--output-filepath") + 1] == str(output.resolve())
    # O Blender recusa "--output-dir" junto com "--output-filepath" (FATAL_ERROR: set one or the other).
    assert "--output-dir" not in command


def test_official_build_default_output_follows_manifest_version():
    import tomllib

    version = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))["version"]
    assert module.default_output().name == f"catalog_anchor-{version}-official.zip"


def test_manifest_build_excludes_nested_python_caches_and_dev_directories():
    """Padrões com "/" inicial valem só na raiz; caches aninhados precisam de padrão sem barra inicial."""
    import tomllib

    manifest = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))
    patterns = manifest["build"]["paths_exclude_pattern"]
    assert "__pycache__/" in patterns and "*.pyc" in patterns
    assert "/__pycache__/" not in patterns
    assert {"/.git/", "/host-tests/", "/tests/", "/docs/", "/tools/"} <= set(patterns)


def test_custom_extension_package_has_manifest_at_archive_root(tmp_path):
    import subprocess
    import sys
    import zipfile

    output = tmp_path / "catalog_anchor-extension.zip"
    subprocess.run(
        [sys.executable, str(ROOT / "tools/pack_extension.py"), "--output", str(output)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
        assert "blender_manifest.toml" in names
        assert "__init__.py" in names
        assert "core/rules.py" in names
        assert not any(name.startswith("catalog_anchor/") for name in names)


def test_extension_package_includes_license_and_excludes_python_caches(tmp_path):
    import subprocess
    import sys
    import zipfile

    output = tmp_path / "catalog_anchor-license-check.zip"
    subprocess.run(
        [sys.executable, str(ROOT / "tools/pack_extension.py"), "--output", str(output)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
        assert "LICENSE" in names
        assert not any("__pycache__" in name or name.endswith(".pyc") for name in names)
