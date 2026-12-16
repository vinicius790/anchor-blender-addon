"""Auditoria offline de dependências e tabela de licenças (item P8-4).

``tools/audit_dependencies.py`` e a tabela de licenças de ``tools/sbom.py`` rodam sem rede. Os testes usam um
``pyproject.toml`` temporário e metadados injetados; a parte de SBOM roda sobre os artefatos reais de ``release/``.
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"dependency_audit_test_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


audit = _load_tool("audit_dependencies")
sbom = _load_tool("sbom")


PYPROJECT = """
[project]
name = "exemplo"
version = "9.9.9"
dependencies = ["requests>=2.32", "gplpkg==1.0; python_version >= '3.11'"]

[project.optional-dependencies]
dev = ["pytest>=8.3", "pacote-ausente>=1"]
"""


def _write_pyproject(tmp_path: Path, text: str = PYPROJECT) -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _fake_lookup(table: dict[str, dict]):
    def lookup(name: str):
        if name not in table:
            raise importlib_metadata.PackageNotFoundError(name)
        return table[name]
    return lookup


# --- classificação de licenças --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MIT", "permissiva"),
        ("Apache-2.0", "permissiva"),
        ("BSD-3-Clause", "permissiva"),
        ("GPL-3.0-or-later", "copyleft"),
        ("LGPL-2.1-only", "copyleft"),
        ("AGPL-3.0", "copyleft"),
        ("Creative Commons Attribution-NonCommercial 4.0", "copyleft"),
        ("", "não declarada"),
        ("UNKNOWN", "não declarada"),
        ("Proprietary EULA", "desconhecida"),
    ],
)
def test_license_classification_puts_copyleft_before_permissive(text, expected):
    assert audit.classify_license(text) == expected


# --- leitura do pyproject e cruzamento com o ambiente ----------------------------------------------------------


def test_declared_dependencies_keep_group_and_specifier(tmp_path):
    declared = audit.read_declared_dependencies(_write_pyproject(tmp_path))
    pairs = [(item.group, item.name, item.specifier) for item in declared]
    assert ("runtime", "requests", ">=2.32") in pairs
    assert ("runtime", "gplpkg", "==1.0") in pairs
    assert ("dev", "pytest", ">=8.3") in pairs
    assert audit.read_project_version(_write_pyproject(tmp_path)) == "9.9.9"


def test_pyproject_errors_are_actionable(tmp_path):
    with pytest.raises(audit.AuditError) as missing:
        audit.read_declared_dependencies(tmp_path / "nao_existe.toml")
    assert "não encontrado" in str(missing.value)
    with pytest.raises(audit.AuditError) as broken:
        audit.read_declared_dependencies(_write_pyproject(tmp_path, "[project\nnome = 1"))
    assert "inválido" in str(broken.value)


def test_installed_license_prefers_spdx_expression_then_free_text_then_classifier():
    assert audit.installed_license({"License-Expression": "MIT", "License": "x"}) == "MIT"
    assert audit.installed_license({"License": "BSD 3-Clause"}) == "BSD 3-Clause"
    assert audit.installed_license({"License": "UNKNOWN", "Classifier": ["License :: OSI Approved :: Apache Software License"]}) \
        == "Apache Software License"
    assert audit.installed_license({"License": "linha1\nlinha2"}) == ""


def test_rows_mark_installed_and_missing_packages_without_installing_anything(tmp_path):
    declared = audit.read_declared_dependencies(_write_pyproject(tmp_path))
    lookup = _fake_lookup({
        "requests": {"Version": "2.32.3", "License-Expression": "Apache-2.0"},
        "gplpkg": {"Version": "1.0", "License": "GPL-3.0-or-later"},
        "pytest": {"Version": "8.3.5", "License": "MIT"},
    })
    rows = {row.name: row for row in audit.build_dependency_rows(declared, lookup)}
    assert rows["requests"].status == "instalado" and rows["requests"].license_class == "permissiva"
    assert rows["gplpkg"].license_class == "copyleft"
    assert rows["pacote-ausente"].status == "não instalado" and rows["pacote-ausente"].installed_version is None


def test_copyleft_runtime_dependency_blocks_and_missing_dev_dependency_only_warns(tmp_path):
    lookup = _fake_lookup({
        "requests": {"Version": "2.32.3", "License-Expression": "Apache-2.0"},
        "gplpkg": {"Version": "1.0", "License": "GPL-3.0-or-later"},
    })
    report = audit.build_report(_write_pyproject(tmp_path), [], lookup=lookup,
                                find_spec=lambda name: None, which=lambda name: None)
    assert any("gplpkg" in item and "copyleft" in item for item in report.blocking)
    assert not any("pacote-ausente" in item for item in report.blocking)
    assert any("pacote-ausente" in item for item in report.warnings)
    assert report.sbom_status == "sem artefatos"


def test_strict_mode_turns_missing_dev_dependency_into_a_blocker(tmp_path):
    lookup = _fake_lookup({
        "requests": {"Version": "2.32.3", "License-Expression": "Apache-2.0"},
        "gplpkg": {"Version": "1.0", "License-Expression": "MIT"},
    })
    report = audit.build_report(_write_pyproject(tmp_path), [], lookup=lookup, strict=True,
                                find_spec=lambda name: None, which=lambda name: None)
    assert any("pacote-ausente" in item for item in report.blocking)
    assert not any("copyleft" in item for item in report.blocking)


# --- pip-audit ------------------------------------------------------------------------------------------------


def test_pip_audit_is_only_detected_and_never_run_by_default(tmp_path):
    calls: list[list[str]] = []

    def runner(command, timeout):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    report = audit.build_report(_write_pyproject(tmp_path), [], lookup=_fake_lookup({}),
                                find_spec=lambda name: object(), which=lambda name: None, runner=runner)
    assert report.pip_audit.present is True and report.pip_audit.executed is False
    assert calls == []
    assert "não executado" in report.pip_audit.summary


def test_pip_audit_absent_is_reported_without_installing(tmp_path):
    assert audit.detect_pip_audit(find_spec=lambda name: None, which=lambda name: None) == (False, None)
    assert audit.detect_pip_audit(find_spec=lambda name: None, which=lambda name: "C:/x/pip-audit.exe") == (
        True, "executável")


def test_pip_audit_runs_only_on_explicit_request_and_failure_blocks(tmp_path):
    calls: list[list[str]] = []

    def runner(command, timeout):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 1, "vulnerabilidade", "")

    report = audit.build_report(_write_pyproject(tmp_path), [], lookup=_fake_lookup({}), run_pip=True,
                                find_spec=lambda name: object(), which=lambda name: None, runner=runner)
    assert len(calls) == 1 and "--progress-spinner" in calls[0]
    assert report.pip_audit.executed and report.pip_audit.exit_code == 1
    assert any("pip-audit encontrou problemas" in item for item in report.blocking)


def test_pip_audit_timeout_and_os_errors_are_reported_not_raised():
    def timeout_runner(command, timeout):
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)

    def os_runner(command, timeout):
        raise OSError(13, "negado")

    timed = audit.run_pip_audit(via="executável", runner=timeout_runner, timeout_s=5)
    assert timed.executed and "excedeu" in timed.summary
    failed = audit.run_pip_audit(via="executável", runner=os_runner)
    assert failed.executed is False and "falha ao executar" in failed.summary


# --- SBOM e tabela de licenças sobre artefatos reais -------------------------------------------------------------


def test_license_table_covers_the_real_release_artifacts(tmp_path):
    artifacts = [item for item in (ROOT / "release").iterdir() if item.suffix in {".zip", ".whl"}]
    assert artifacts, "os artefatos de release devem existir para a auditoria de SBOM"
    status, components, rows, error = audit.sbom_section(artifacts)
    assert status == "ok" and error is None and components >= 2
    assert rows and all(row["licenses"] and len(row["sha256"]) == 64 for row in rows if row["sha256"])
    assert any("MIT" in row["licenses"] for row in rows)

    document = sbom.build_sbom(artifacts, sbom.SbomOptions(include_files=False, project_root=None))
    markdown = sbom.render_license_markdown(document)
    assert markdown.startswith("| Componente | Versão | Tipo | Licença (SPDX ou declarada) | SHA-256 |")
    assert markdown.count("\n") == len(sbom.license_table(document)) + 2


def test_sbom_cli_writes_license_table_next_to_the_sbom(tmp_path):
    artifact = next(item for item in (ROOT / "release").iterdir() if item.suffix == ".zip")
    output = tmp_path / "sbom.cdx.json"
    table = tmp_path / "LICENCAS.md"
    assert sbom.main([str(artifact), "--no-project", "--output", str(output), "--license-table", str(table)]) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["bomFormat"] == "CycloneDX"
    assert table.read_text(encoding="utf-8").startswith("| Componente |")


def test_license_table_rejects_documents_without_components():
    with pytest.raises(sbom.SbomError):
        sbom.license_table({"bomFormat": "CycloneDX"})


def test_license_table_escapes_pipes_and_marks_undeclared_licenses():
    document = {"components": [
        {"name": "a|b", "version": "1", "type": "library", "licenses": [], "hashes": [], "purl": "pkg:x/a"},
        {"name": "c", "version": "", "type": "library", "licenses": [{"license": {"id": "MIT"}}],
         "hashes": [{"alg": "SHA-256", "content": "f" * 64}]},
        {"name": "arquivo", "version": "", "type": "file", "licenses": []},
    ]}
    markdown = sbom.render_license_markdown(document)
    assert "a\\|b" in markdown and "não declarada" in markdown and "arquivo" not in markdown
    rows = sbom.license_table(document)
    assert [row["name"] for row in rows] == ["a|b", "c"]


def test_full_report_renders_and_cli_returns_ok_on_this_repository(tmp_path):
    report = audit.build_report(ROOT / "pyproject.toml", [], lookup=_fake_lookup({}),
                                find_spec=lambda name: None, which=lambda name: None)
    markdown = audit.render_markdown(report)
    assert "## Dependências declaradas" in markdown and "## pip-audit" in markdown
    assert report.project_version == audit.read_project_version(ROOT / "pyproject.toml")

    output = tmp_path / "AUDITORIA.md"
    assert audit.main(["--output", str(output)]) == audit.EXIT_OK
    assert "Auditoria offline de dependências" in output.read_text(encoding="utf-8")
    assert audit.main(["--pyproject", str(tmp_path / "ausente.toml")]) == audit.EXIT_IO_ERROR
