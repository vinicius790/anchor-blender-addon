"""SBOM CycloneDX, índice do repositório de extensões e portas do quality gate sobre os artefatos de release.

``tools/sbom.py`` e ``tools/build_extension_repo.py`` rodavam no gate, mas nenhum teste os exercitava: um
defeito neles geraria metadados de release errados sem que a suíte percebesse.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tomllib
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))["version"]


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"release_sbom_repo_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pack_extension = _load_tool("pack_extension")
build_wheel = _load_tool("build_wheel")
sbom = _load_tool("sbom")
build_extension_repo = _load_tool("build_extension_repo")
check_release = _load_tool("check_release")
quality_gate = _load_tool("quality_gate")


@pytest.fixture()
def artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1767225600")
    release = tmp_path / "release"
    extension = pack_extension.pack(release / f"catalog_anchor-{VERSION}-extension.zip")
    wheel = build_wheel.build_wheel(release)
    return release, extension, wheel


def _walk(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    else:
        yield value


# --- SBOM ------------------------------------------------------------------------------------------------


def test_sbom_of_real_artifacts_is_valid_deterministic_and_has_no_local_paths(artifacts, tmp_path):
    release, extension, wheel = artifacts
    options = sbom.SbomOptions(project_root=ROOT)
    document = sbom.build_sbom([extension, wheel], options)
    assert sbom.validate_sbom(document) == ()
    assert document["bomFormat"] == "CycloneDX" and document["specVersion"] == "1.5"
    assert sbom.render_sbom(document) == sbom.render_sbom(sbom.build_sbom([wheel, extension], options))

    rendered = sbom.render_sbom(document)
    digests = {check_release.sha256_file(extension), check_release.sha256_file(wheel)}
    assert all(digest in rendered for digest in digests)
    assert VERSION in rendered
    for forbidden in (str(tmp_path), tmp_path.as_posix(), str(ROOT), ROOT.as_posix()):
        assert forbidden not in rendered
    # Cada membro do ZIP vira um componente com SHA-256, inclusive presets e schemas empacotados.
    members = {item for item in _walk(document) if isinstance(item, str)}
    assert any("presets/mobile.json" in item for item in members)
    assert any("catalog-anchor-manifest-v3.1.schema.json" in item for item in members)


def test_sbom_validation_reports_dangling_dependency_references(artifacts):
    _, extension, _ = artifacts
    document = sbom.build_sbom([extension], sbom.SbomOptions(project_root=ROOT))
    broken = json.loads(json.dumps(document))
    broken.setdefault("dependencies", []).append({"ref": "pkg:generic/nao-existe@0", "dependsOn": ["pkg:generic/tambem-nao@0"]})
    assert sbom.validate_sbom(broken)
    assert sbom.validate_sbom({"bomFormat": "outro"})


def test_sbom_cli_writes_a_file_that_validates(artifacts, tmp_path):
    release, _, _ = artifacts
    output = tmp_path / "sbom.cdx.json"
    assert sbom.main([str(release), "--output", str(output), "--project-root", str(ROOT)]) == 0
    assert sbom.main(["--validate", str(output)]) == 0
    corrupted = tmp_path / "bad.cdx.json"
    corrupted.write_text(json.dumps({"bomFormat": "CycloneDX"}), encoding="utf-8")
    assert sbom.main(["--validate", str(corrupted)]) != 0


def test_write_checksums_regenerates_a_stale_sha256sums_instead_of_refusing(artifacts, capsys):
    """Regressão: o SHA256SUMS antigo reprovava os artefatos novos e impedia o próprio ``--write-checksums``."""
    release, extension, wheel = artifacts
    checksums = release / "SHA256SUMS.txt"
    checksums.write_text(f"{'0' * 64}  release/{extension.name}\n{'1' * 64}  release/{wheel.name}\n", encoding="utf-8")
    assert check_release.main([str(release)]) != 0  # sem --write-checksums o arquivo defasado continua sendo erro
    assert check_release.main([str(release), "--write-checksums", str(checksums)]) == 0
    written = checksums.read_text(encoding="utf-8")
    assert check_release.sha256_file(extension) in written and check_release.sha256_file(wheel) in written
    assert check_release.main([str(release)]) == 0  # o arquivo regenerado confere
    capsys.readouterr()


# --- repositório de extensões -----------------------------------------------------------------------------


def test_extension_repository_roundtrip_matches_the_archive_and_detects_tampering(artifacts, tmp_path):
    release, extension, _ = artifacts
    archives = build_extension_repo.collect_archives([release])
    assert archives == [extension]  # o wheel não é uma extensão e não entra no índice
    build = build_extension_repo.build_repository(archives)
    assert build.ok, [issue.message for issue in build.errors]
    (entry,) = build.entries
    assert entry.id == "catalog_anchor" and entry.version == VERSION
    assert entry.record["archive_hash"] == "sha256:" + check_release.sha256_file(extension)
    assert entry.record["archive_size"] == extension.stat().st_size

    repo = tmp_path / "repo"
    build_extension_repo.write_repository(build, repo)
    assert {path.name for path in repo.iterdir()} >= {"index.json", "index.html", ".nojekyll", extension.name}
    assert not [issue for issue in build_extension_repo.verify_repository(repo) if issue.severity.value == "error"]

    copied = repo / extension.name
    copied.write_bytes(copied.read_bytes() + b"\x00")
    codes = {issue.code for issue in build_extension_repo.verify_repository(repo)}
    assert {"REPO_ARCHIVE_SIZE_MISMATCH"} <= codes


def test_extension_repository_refuses_extensions_that_fail_the_release_audit(tmp_path):
    release = tmp_path / "release"
    release.mkdir()
    bad = release / "catalog_anchor-9.9.9-extension.zip"
    manifest = (ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8").replace(f'version = "{VERSION}"', 'version = "9.9.9"')
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("blender_manifest.toml", manifest)
        archive.writestr("__init__.py", "")
        archive.writestr("LICENSE", (ROOT / "LICENSE").read_text(encoding="utf-8"))
        archive.writestr("../evil.py", "x = 1\n")  # ZIP-slip
    build = build_extension_repo.build_repository([bad])
    assert not build.ok and not build.entries
    with pytest.raises(build_extension_repo.RepositoryError):
        build_extension_repo.write_repository(build, tmp_path / "repo")


# --- portas do quality gate sobre o diretório de release --------------------------------------------------


def test_gate_release_checks_pass_for_fresh_artifacts_and_fail_after_the_source_changes(artifacts):
    release, extension, wheel = artifacts
    for check in (quality_gate.check_release_freshness, quality_gate.check_release_audit,
                  quality_gate.check_sbom, quality_gate.check_extension_repository):
        status, detail = check(release, ROOT) if check is not quality_gate.check_extension_repository else check(release)
        assert status == quality_gate.STATUS_PASSED, (check.__name__, detail)

    # Um artefato com conteúdo diferente do código atual precisa reprovar o frescor.
    with zipfile.ZipFile(extension) as source:
        members = {info.filename: source.read(info) for info in source.infolist()}
    members["core/rules.py"] = members["core/rules.py"] + b"\n# adulterado\n"
    stale = release / extension.name
    with zipfile.ZipFile(stale, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in members.items():
            target.writestr(name, data)
    status, detail = quality_gate.check_release_freshness(release, ROOT)
    assert status == quality_gate.STATUS_FAILED and "core/rules.py" in detail
    assert wheel.exists()


def test_gate_release_checks_are_not_run_without_artifacts(tmp_path):
    empty = tmp_path / "release"
    empty.mkdir()
    for check in (quality_gate.check_release_freshness, quality_gate.check_release_audit, quality_gate.check_sbom):
        assert check(empty, ROOT)[0] == quality_gate.STATUS_NOT_RUN
    assert quality_gate.check_extension_repository(empty)[0] == quality_gate.STATUS_NOT_RUN


def test_gate_runs_both_blender_suites_with_their_real_markers():
    for script, marker in ((quality_gate.INTEGRATION_SUITE, quality_gate.BLENDER_SUITE_MARKER),
                           (quality_gate.FEATURES_SUITE, quality_gate.BLENDER_FEATURES_MARKER)):
        source = (ROOT / script).read_text(encoding="utf-8")
        assert f'print("{marker}")' in source, f"{script} não imprime o marcador que o gate exige"


def test_gate_records_the_features_suite_when_blender_is_missing(tmp_path, monkeypatch):
    import argparse

    # mypy/codespell são opcionais e lentos: o teste só quer o contrato das etapas Blender.
    monkeypatch.setattr(quality_gate, "check_optional_tool", lambda *a, **k: (quality_gate.STATUS_NOT_AVAILABLE, "ignorado"))
    args = argparse.Namespace(skip_tests=True, test_command=None, with_blender=False, blender="blender-que-nao-existe-aqui",
                              release_dir=tmp_path / "release", output=tmp_path / "report.json")
    checks = {item["name"]: item for item in quality_gate.run_checks(args)}
    for name in ("blender_extension_cli", "blender_integration_suite", "blender_features_suite"):
        assert checks[name]["status"] == quality_gate.STATUS_NOT_AVAILABLE, name


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
