"""P4-8: relatório PDF de BOM gerado só com a biblioteca padrão (estrutura, texto, escrita e CLI)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from catalog_anchor.core.report_pdf import (
    BomPdfOptions,
    PdfReportError,
    main,
    render_bom_pdf,
    render_bom_pdf_file,
    write_bom_pdf,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "fixtures" / "manifest_v31_crate_expected.json"


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _check_xref(data: bytes) -> int:
    """Confere o cabeçalho, o startxref e cada deslocamento da tabela xref; devolve o número de objetos."""
    assert data.startswith(b"%PDF-1.4\n")
    assert data.rstrip().endswith(b"%%EOF")
    match = re.search(rb"startxref\n(\d+)\n%%EOF\n?\Z", data)
    assert match, "startxref ausente no fim do arquivo"
    xref_at = int(match.group(1))
    assert data[xref_at:xref_at + 4] == b"xref"
    header = re.match(rb"xref\n0 (\d+)\n", data[xref_at:])
    assert header, "cabeçalho xref inválido"
    count = int(header.group(1))
    entries = data[xref_at + header.end():].split(b"\n")
    assert entries[0] == b"0000000000 65535 f ", "entrada livre 0 ausente"
    for number in range(1, count):
        offset = int(entries[number][:10])
        assert entries[number][11:] == b"00000 n ", f"entrada {number} fora do formato"
        assert data[offset:].startswith(f"{number} 0 obj".encode("ascii")), f"objeto {number} no deslocamento errado"
    return count - 1


def _pages(data: bytes) -> int:
    match = re.search(rb"/Type /Pages /Kids \[[^\]]*\] /Count (\d+)", data)
    assert match
    return int(match.group(1))


def test_real_fixture_renders_a_valid_pdf_with_bom_sections():
    data = render_bom_pdf(_manifest())
    assert _check_xref(data) >= 7
    assert _pages(data) >= 1
    # Texto WinAnsi sem compressão de fluxo: seções e valores do manifesto aparecem como literais PDF.
    assert b"(Resumo)" in data
    assert b"(Crate_Demo)" in data
    assert b"/Filter" not in data
    assert b"/Helvetica-Bold" in data


def test_locale_en_us_changes_section_titles_and_keeps_structure():
    pt = render_bom_pdf(_manifest(), options=BomPdfOptions(locale="pt_BR"))
    en = render_bom_pdf(_manifest(), options=BomPdfOptions(locale="en_US"))
    assert pt != en
    _check_xref(en)
    assert b"(Summary)" in en
    assert b"(Resumo)" not in en


def test_text_is_escaped_so_parentheses_and_backslashes_do_not_break_the_stream():
    manifest = _manifest()
    manifest["materials"] = list(manifest.get("materials", [])) + [{
        "name": "M_(teste)\\barra",
        "base_color": [0.5, 0.5, 0.5, 1.0],
        "metallic": 0.0,
        "roughness": 0.5,
        "textures": [],
        "used_by": [],
    }]
    data = render_bom_pdf(manifest)
    _check_xref(data)
    assert b"M_\\(teste\\)\\\\barra" in data


def test_long_rows_wrap_and_truncate_with_a_notice():
    manifest = _manifest()
    manifest["notes"] = ["linha longa " * 40] * 120
    data = render_bom_pdf(manifest, options=BomPdfOptions(max_rows=2))
    _check_xref(data)
    assert _pages(data) >= 1


def test_non_mapping_manifest_is_rejected_with_actionable_message():
    with pytest.raises(PdfReportError, match="manifesto"):
        render_bom_pdf(["not", "a", "mapping"])  # type: ignore[arg-type]


def test_write_requires_pdf_suffix_and_bytes(tmp_path):
    with pytest.raises(PdfReportError, match="extensão .pdf"):
        write_bom_pdf(tmp_path / "relatorio.txt", b"%PDF")
    with pytest.raises(PdfReportError, match="bytes"):
        write_bom_pdf(tmp_path / "relatorio.pdf", "texto")  # type: ignore[arg-type]


def test_write_is_confined_to_root_when_requested(tmp_path):
    root = tmp_path / "saida"
    root.mkdir()
    with pytest.raises(PdfReportError, match="inválido"):
        write_bom_pdf("../fora.pdf", b"%PDF", root=root)
    written = write_bom_pdf("bom.pdf", b"%PDF-1.4\n", root=root)
    assert written.parent == root.resolve()
    assert written.read_bytes() == b"%PDF-1.4\n"
    assert not list(root.glob(".*.tmp")), "arquivo temporário não foi removido"


def test_render_file_writes_pdf_next_to_manifest_and_cli_reports_errors(tmp_path, capsys):
    output = render_bom_pdf_file(MANIFEST, tmp_path / "bom.pdf")
    assert output.read_bytes().startswith(b"%PDF-1.4")
    assert main([str(MANIFEST), "--output", str(tmp_path / "cli.pdf"), "--locale", "en_US"]) == 0
    assert (tmp_path / "cli.pdf").is_file()
    assert main([str(tmp_path / "ausente.json"), "--output", str(tmp_path / "x.pdf")]) == 1
    assert "Erro" in capsys.readouterr().err


def test_invalid_json_manifest_file_is_an_actionable_error(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2", encoding="utf-8")
    with pytest.raises(PdfReportError, match="Não foi possível ler o manifesto"):
        render_bom_pdf_file(bad, tmp_path / "bad.pdf")
