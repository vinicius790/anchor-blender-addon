"""Testes de contrato do empacotamento completo do repositório."""

import importlib.util
import shutil
import subprocess
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("package_project_tool", ROOT / "tools/package_project.py")
module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(module)


def test_project_package_contains_sources_docs_tests_and_quality_evidence(tmp_path):
    output = tmp_path / "Catalog-Anchor-test.zip"
    checksum = tmp_path / "SHA256SUMS.txt"

    built, digest, count = module.build(output)
    checksum.write_text(f"{digest}  {built.name}\n", encoding="utf-8")

    assert count > 50
    assert len(digest) == 64
    assert checksum.read_text(encoding="utf-8").startswith(digest)
    with zipfile.ZipFile(built) as archive:
        names = set(archive.namelist())
        root = ROOT.name + "/"
        assert root + "README.md" in names
        assert root + ".github/workflows/ci.yml" in names
        assert root + ".github/dependabot.yml" in names
        assert root + "docs/GIT_E_GITHUB.md" in names
        assert not any(name.startswith(root + ".git/") for name in names)
        assert root + "catalog_anchor/__init__.py" in names
        assert root + "docs/PLANO_MESTRE_CATALOG_ANCHOR.md" in names
        assert root + "host-tests/test_release_packaging.py" in names
        assert root + "QUALITY_REPORT.json" in names
        assert root + "research/source_archive/Blender.rar" in names
        assert root + "research/references.json" in names
        assert root + "research/TECHNICAL_SYNTHESIS.md" in names
        assert root + "benchmarks/results/host-baseline-2026-12-07.json" in names
        assert root + "release/catalog_anchor-1.2.0-extension.zip" in names
        assert root + "release/catalog_anchor_blender-1.2.0-py3-none-any.whl" in names
        assert not any("__pycache__" in name or name.endswith(".pyc") for name in names)
        assert archive.testzip() is None


def test_project_package_can_include_git_metadata_when_requested(tmp_path):
    git_head = ROOT / ".git/HEAD"
    if not git_head.is_file():
        import pytest
        pytest.skip("A local .git repository is not initialized in this checkout")

    output = tmp_path / "Catalog-Anchor-with-git.zip"
    module.build(output, include_git=True)
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
        root = ROOT.name + "/"
        assert root + ".git/HEAD" in names
        assert root + ".git/config" in names
        assert root + ".git/refs/heads/" in names
        assert root + ".git/objects/pack/" in names
        assert root + ".github/workflows/ci.yml" in names
        assert archive.testzip() is None

    git = shutil.which("git")
    if git is None:
        import pytest
        pytest.skip("Git CLI not installed; archive structure was still checked")
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extracted)
    checkout = extracted / ROOT.name
    result = subprocess.run([git, "-C", str(checkout), "status", "--short", "--branch"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("## No commits yet on main")
