"""Documentos de segurança e licença da Fase 8 (P8-1, P8-4, P8-5) e de release (P5-2): caminhos reais e cobertura.

Os documentos citam ferramentas, testes e arquivos. Esta suíte garante que cada citação aponta para algo que existe,
que a matriz de licenças cobre cada compactado de ``Repositórios/`` (quando a pasta estiver disponível) e que os
comandos documentados correspondem aos parâmetros reais das ferramentas.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SECURITY_DOCS = sorted(DOCS.glob("SEGURANCA*.md"))
LICENSE_MATRIX = DOCS / "LICENCAS_TERCEIROS.md"
REFERENCES_DIR = ROOT.parent / "Repositórios"

_PATH = re.compile(
    r"(?<![\w/.\-])((?:tools|docs|tests|host-tests|catalog_anchor|research|release|\.github)"
    r"/[A-Za-z0-9_./\-]+?\.(?:py|md|json|toml|yml|yaml|zip|whl|txt|pdf|cdx\.json|rar|asc))"
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_security_documents_exist_and_are_in_portuguese():
    names = {path.name for path in SECURITY_DOCS}
    assert {"SEGURANCA_RELEASE.md", "SEGURANCA_DEPENDENCIAS.md", "SEGURANCA_MODELO_DE_AMEACAS.md"} <= names
    for path in SECURITY_DOCS:
        assert "Ã" not in _text(path), f"{path.name} parece ter texto com codificação quebrada"


@pytest.mark.parametrize("document", SECURITY_DOCS, ids=lambda p: p.name)
def test_every_repository_path_cited_by_a_security_document_exists(document):
    missing = []
    for match in _PATH.finditer(_text(document)):
        relative = match.group(1)
        if any(marker in relative for marker in ("X.Y.Z", "<", ">", "...")):
            continue
        if not (ROOT / relative).exists():
            missing.append(relative)
    assert not missing, f"{document.name} cita caminhos inexistentes: {sorted(set(missing))}"


def test_dependency_document_mentions_every_audit_tool_with_real_flags():
    text = _text(DOCS / "SEGURANCA_DEPENDENCIAS.md")
    audit = _text(ROOT / "tools" / "audit_dependencies.py")
    sbom = _text(ROOT / "tools" / "sbom.py")
    assert "tools/audit_dependencies.py" in text and "tools/sbom.py" in text
    for flag in ("--json", "--strict", "--run-pip-audit", "--output"):
        assert flag in audit and flag in text, flag
    for flag in ("--validate", "--license-table", "--output"):
        assert flag in sbom and flag in text, flag


def test_release_document_lists_the_real_sign_release_commands_and_exit_codes():
    text = _text(DOCS / "SEGURANCA_RELEASE.md")
    tool = _text(ROOT / "tools" / "sign_release.py")
    for command in ("checksums", "verify-checksums", "sign", "verify"):
        assert f"sign_release.py {command}" in text, command
        assert f'add_parser("{command}"' in tool, command
    for code in ("EXIT_OK = 0", "EXIT_FAILED = 1", "EXIT_USAGE = 2", "EXIT_IO_ERROR = 3", "EXIT_GPG_UNAVAILABLE = 4"):
        assert code in tool, code
    assert "--trusted-fingerprint" in text and "--trusted-fingerprint" in tool
    assert "--key-id" in text and "--key-id" in tool
    # A ferramenta nunca cria chaves: o documento deixa isso com o usuário.
    assert "gpg --full-generate-key" in text
    for forbidden in ('"--gen-key"', '"--import"', '"--passphrase"'):
        assert forbidden not in tool, forbidden


def test_threat_model_references_existing_tests_and_the_blender_suite():
    text = _text(DOCS / "SEGURANCA_MODELO_DE_AMEACAS.md")
    assert "tests/blender/suite_blend_probe.py" in text
    assert "CATALOG_ANCHOR_BLEND_PROBE_OK" in _text(ROOT / "tests" / "blender" / "suite_blend_probe.py")
    for path in re.findall(r"host-tests/(test_[a-z0-9_]+)\.py", text):
        assert (ROOT / "host-tests" / f"{path}.py").exists(), path
    assert "--factory-startup" in text and "--background" in text
    assert "subprocesso" in text


def test_license_matrix_covers_every_reference_archive_when_available():
    text = _text(LICENSE_MATRIX)
    assert "Referenciar, não copiar" in text
    assert "SPDX" in text
    if not REFERENCES_DIR.is_dir():
        pytest.skip("pasta Repositórios/ não disponível neste ambiente")
    archives = sorted(path.name for path in REFERENCES_DIR.iterdir() if path.suffix.lower() in {".zip", ".rar"})
    assert archives, "a pasta Repositórios/ existe mas não tem compactados"
    missing = []
    for name in archives:
        stem = name if name.lower().endswith(".rar") else re.sub(r"\.zip$", "", name)
        if f"`{stem}`" not in text:
            missing.append(stem)
    assert not missing, f"referências sem linha na matriz de licenças: {missing}"


def test_every_strong_copyleft_row_forbids_copying_code_into_the_mit_project():
    text = _text(LICENSE_MATRIX)
    assert "Código GPL, AGPL e LGPL **não** entra no MIT" in text
    rows = [row for row in text.splitlines() if row.startswith("| ") and "| `" in row and "copyleft forte" in row]
    assert rows, "a matriz deveria conter referências copyleft forte"
    for row in rows:
        assert "nenhum trecho no MIT" in row, row[:120]
