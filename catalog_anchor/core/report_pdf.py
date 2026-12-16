"""Relatório documental em PDF (BOM de materiais e texturas) gerado só com a biblioteca padrão (P4-8).

O PDF é escrito diretamente: objetos, tabela de referências cruzadas e fluxo de conteúdo em PostScript
com as fontes base-14 Helvetica e Helvetica-Bold, codificadas em WinAnsi (acentos do pt-BR). Os dados
vêm do mesmo modelo normalizado do relatório HTML (:func:`catalog_anchor.core.report_html.build_report_model`),
então os dois documentos descrevem o mesmo manifesto. Não importa ``bpy`` e não grava nada sem pedido explícito.

Uso pela linha de comando (sem Blender)::

    python -m catalog_anchor.core.report_pdf <manifesto.json> --output <relatorio.pdf> [--locale en_US]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import confined_output_path
from .report_html import (
    ReportModel,
    build_report_model,
    linear_rgba_to_hex,
    normalize_report_locale,
)

PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0
MARGIN = 40.0
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN
PDF_SUFFIX = ".pdf"
_BODY_SIZE = 8.0
_FOOTER_SIZE = 7.0
_LEADING = 10.5
_HEADING_SIZE = 11.0
_TITLE_SIZE = 16.0
_CELL_PADDING = 3.0
_BOTTOM_LIMIT = PAGE_HEIGHT - MARGIN
_FONT_REGULAR = "F1"
_FONT_BOLD = "F2"


class PdfReportError(ValueError):
    """Falha acionável ao montar ou gravar o relatório PDF."""


# --------------------------------------------------------------------------- rótulos

_LABELS: dict[str, dict[str, str]] = {
    "pt_BR": {
        "title": "Relatório BOM de materiais e texturas",
        "subtitle": "Catalog Anchor: documento gerado a partir do manifesto de exportação",
        "summary": "Resumo", "materials": "Materiais", "textures": "Texturas", "meshes": "Malhas",
        "files": "Arquivos publicados", "issues": "Problemas de validação",
        "none": "Nenhum registro.",
        "page": "Página {page} de {total}", "truncated": "Tabela truncada: {shown} de {total} linhas exibidas.",
        "field": "Campo", "value": "Valor",
        "asset": "Asset", "schema": "Schema", "export_status": "Status da exportação", "verdict": "Veredito",
        "profile": "Perfil", "errors": "Erros", "warnings": "Avisos", "infos": "Informações",
        "total_bytes": "Tamanho total (bytes)", "total_triangles": "Triângulos",
        "material": "Material", "used_by": "Usado por", "base_color": "Cor base", "metallic": "Metálico",
        "roughness": "Rugosidade", "textures_col": "Texturas", "notes": "Avisos",
        "texture": "Textura", "origin": "Origem", "resolution": "Resolução", "file_exists": "Arquivo existe",
        "color_space": "Espaço de cor", "materials_col": "Materiais",
        "mesh": "Malha", "kind": "Tipo", "triangles": "Triângulos", "vertices": "Vértices",
        "path": "Caminho", "format": "Formato", "size": "Tamanho", "sha256": "SHA-256",
        "level": "Nível", "code": "Código", "message": "Mensagem",
        "yes": "sim", "no": "não",
    },
    "en_US": {
        "title": "Bill of materials and textures report",
        "subtitle": "Catalog Anchor: document generated from the export manifest",
        "summary": "Summary", "materials": "Materials", "textures": "Textures", "meshes": "Meshes",
        "files": "Published files", "issues": "Validation issues",
        "none": "No records.",
        "page": "Page {page} of {total}", "truncated": "Table truncated: {shown} of {total} rows shown.",
        "field": "Field", "value": "Value",
        "asset": "Asset", "schema": "Schema", "export_status": "Export status", "verdict": "Verdict",
        "profile": "Profile", "errors": "Errors", "warnings": "Warnings", "infos": "Information",
        "total_bytes": "Total size (bytes)", "total_triangles": "Triangles",
        "material": "Material", "used_by": "Used by", "base_color": "Base color", "metallic": "Metallic",
        "roughness": "Roughness", "textures_col": "Textures", "notes": "Warnings",
        "texture": "Texture", "origin": "Origin", "resolution": "Resolution", "file_exists": "File exists",
        "color_space": "Color space", "materials_col": "Materials",
        "mesh": "Mesh", "kind": "Kind", "triangles": "Triangles", "vertices": "Vertices",
        "path": "Path", "format": "Format", "size": "Size", "sha256": "SHA-256",
        "level": "Level", "code": "Code", "message": "Message",
        "yes": "yes", "no": "no",
    },
}

_VERDICTS: dict[str, dict[str, str]] = {
    "pt_BR": {"passed": "aprovado", "warnings": "aprovado com avisos", "failed": "reprovado", "not_validated": "não validado"},
    "en_US": {"passed": "passed", "warnings": "passed with warnings", "failed": "failed", "not_validated": "not validated"},
}
_LEVELS: dict[str, dict[str, str]] = {
    "pt_BR": {"error": "erro", "warning": "aviso", "info": "info"},
    "en_US": {"error": "error", "warning": "warning", "info": "info"},
}


@dataclass(frozen=True)
class BomPdfOptions:
    """Opções do relatório PDF.

    Attributes:
        locale: ``pt_BR`` ou ``en_US`` (variantes como ``pt-BR`` são normalizadas).
        title: Título explícito; padrão é o título localizado.
        include_meshes: Inclui a tabela de malhas.
        max_rows: Máximo de linhas por tabela antes de truncar (>= 1).

    Raises:
        PdfReportError: Idioma não suportado ou ``max_rows`` inválido.
    """

    locale: str = "pt_BR"
    title: str | None = None
    include_meshes: bool = True
    max_rows: int = 500

    def __post_init__(self) -> None:
        try:
            locale = normalize_report_locale(self.locale)
        except ValueError as exc:
            raise PdfReportError(str(exc)) from exc
        object.__setattr__(self, "locale", locale)
        if isinstance(self.max_rows, bool) or not isinstance(self.max_rows, int) or self.max_rows < 1:
            raise PdfReportError(f"max_rows deve ser um inteiro >= 1; recebido: {self.max_rows!r}.")
        if self.title is not None and (not isinstance(self.title, str) or not self.title.strip()):
            raise PdfReportError("O título do relatório PDF deve ser um texto não vazio ou None.")

    @property
    def labels(self) -> dict[str, str]:
        """Rótulos do idioma escolhido."""
        return _LABELS[self.locale]


# --------------------------------------------------------------------------- texto


# Larguras aproximadas da Helvetica (fração do corpo), suficientes para quebrar linhas com folga.
_NARROW = frozenset("il.,;:'|!ftjIÍÌÎ ")
_WIDE = frozenset("mwMWÁÉÍÓÚÂÊÔÃÕÇ@%")


def _char_width(char: str, bold: bool) -> float:
    if char in _NARROW:
        base = 0.28
    elif char in _WIDE:
        base = 0.84
    elif char.isupper():
        base = 0.68
    elif char.isdigit():
        base = 0.56
    else:
        base = 0.55
    return base * (1.06 if bold else 1.0)


def _text_width(text: str, size: float, bold: bool = False) -> float:
    return sum(_char_width(char, bold) for char in text) * size


def _pdf_string(text: str) -> bytes:
    """Literal PDF ASCII em WinAnsi (cp1252); caracteres fora do alfabeto viram ``?``."""
    out = bytearray(b"(")
    for byte in text.encode("cp1252", errors="replace"):
        if byte in (0x28, 0x29, 0x5C):
            out += b"\\" + bytes((byte,))
        elif 0x20 <= byte < 0x7F:
            out.append(byte)
        else:
            out += f"\\{byte:03o}".encode("ascii")
    out += b")"
    return bytes(out)


def _clean(value: Any) -> str:
    """Texto de uma célula em uma linha, sem quebras nem espaços repetidos."""
    if value is None:
        return "-"
    return " ".join(str(value).split()) or "-"


def _chunk_word(word: str, width: float, size: float, bold: bool) -> list[str]:
    """Fraciona uma palavra que não cabe na largura, caractere a caractere."""
    chunks: list[str] = []
    current = ""
    for char in word:
        if current and _text_width(current + char, size, bold) > width:
            chunks.append(current)
            current = char
        else:
            current += char
    chunks.append(current)
    return chunks


def _wrap(text: str, width: float, size: float, bold: bool = False) -> list[str]:
    """Quebra ``text`` em linhas de até ``width`` pontos, preservando palavras inteiras quando possível."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        if _text_width(word, size, bold) > width:
            if current:
                lines.append(current)
                current = ""
            chunks = _chunk_word(word, width, size, bold)
            lines.extend(chunks[:-1])
            current = chunks[-1]
            continue
        candidate = word if not current else f"{current} {word}"
        if _text_width(candidate, size, bold) <= width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _number(value: Any, decimals: int = 3) -> str:
    if value is None:
        return "-"
    if isinstance(value, int):
        return f"{value:,}".replace(",", ".")
    try:
        return f"{float(value):.{decimals}f}"
    except (TypeError, ValueError):
        return _clean(value)


# --------------------------------------------------------------------------- escritor de PDF


class _Document:
    """Gera o arquivo PDF com objetos fixos (catálogo, páginas, fontes, informações) e as páginas."""

    def __init__(self, title: str) -> None:
        self._title = title
        self._contents: list[bytes] = []

    def add_page(self, content: bytes) -> None:
        self._contents.append(content)

    def render(self) -> bytes:
        if not self._contents:
            raise PdfReportError("O documento PDF não tem páginas.")
        page_ids = [6 + 2 * index for index in range(len(self._contents))]
        kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
        objects: list[bytes] = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii"),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
            b"<< /Title " + _pdf_string(self._title) + b" /Producer (Catalog Anchor) /Creator (Catalog Anchor) >>",
        ]
        resources = f"<< /Font << /{_FONT_REGULAR} 3 0 R /{_FONT_BOLD} 4 0 R >> >>"
        for index, content in enumerate(self._contents):
            page_number = 6 + 2 * index
            objects.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH:g} {PAGE_HEIGHT:g}] "
                f"/Resources {resources} /Contents {page_number + 1} 0 R >>".encode("ascii")
            )
            objects.append(f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream")
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
        xref_offset = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
        for offset in offsets:
            out += f"{offset:010d} 00000 n \n".encode("ascii")
        out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 5 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
        return bytes(out)


class _Page:
    """Operadores de uma página; as coordenadas de linha são medidas a partir do topo."""

    def __init__(self) -> None:
        self.ops: list[bytes] = []

    def text(self, x: float, top: float, size: float, text: str, *, bold: bool = False) -> None:
        font = _FONT_BOLD if bold else _FONT_REGULAR
        baseline = PAGE_HEIGHT - top - size
        self.ops.append(
            f"BT /{font} {size:g} Tf {x:.2f} {baseline:.2f} Td ".encode("ascii") + _pdf_string(text) + b" Tj ET"
        )

    def rect(self, x: float, top: float, width: float, height: float, gray: float) -> None:
        bottom = PAGE_HEIGHT - top - height
        self.ops.append(f"{gray:.3f} g {x:.2f} {bottom:.2f} {width:.2f} {height:.2f} re f 0 g".encode("ascii"))

    def rule(self, x: float, top: float, width: float) -> None:
        y = PAGE_HEIGHT - top
        self.ops.append(f"0.6 G {x:.2f} {y:.2f} m {x + width:.2f} {y:.2f} l S 0 G".encode("ascii"))

    def content(self) -> bytes:
        return b"\n".join(self.ops)


class _Layout:
    """Fluxo vertical: quebra de página automática e tabelas que repetem o cabeçalho."""

    def __init__(self, title: str) -> None:
        self.document = _Document(title)
        self.pages: list[_Page] = []
        self.cursor = MARGIN
        self._start_page()

    def _start_page(self) -> None:
        self.pages.append(_Page())
        self.cursor = MARGIN

    @property
    def page(self) -> _Page:
        return self.pages[-1]

    def _reserve(self, height: float) -> None:
        if self.cursor + height > _BOTTOM_LIMIT:
            self._start_page()

    def heading(self, text: str) -> None:
        self._reserve(_HEADING_SIZE + 14)
        self.cursor += 6
        self.page.text(MARGIN, self.cursor, _HEADING_SIZE, text, bold=True)
        self.cursor += _HEADING_SIZE + 3
        self.page.rule(MARGIN, self.cursor, CONTENT_WIDTH)
        self.cursor += 6

    def paragraph(self, text: str, *, size: float = _BODY_SIZE, bold: bool = False) -> None:
        for line in _wrap(text, CONTENT_WIDTH, size, bold):
            self._reserve(_LEADING)
            self.page.text(MARGIN, self.cursor, size, line, bold=bold)
            self.cursor += _LEADING
        self.cursor += 2

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[Any]], weights: Sequence[float]) -> None:
        total = sum(weights)
        widths = [CONTENT_WIDTH * weight / total for weight in weights]

        def draw(cells: Sequence[str], *, bold: bool, shade: bool) -> None:
            wrapped = [_wrap(cell, width - 2 * _CELL_PADDING, _BODY_SIZE, bold) for cell, width in zip(cells, widths)]
            height = max(len(lines) for lines in wrapped) * _LEADING + 2 * _CELL_PADDING
            self._reserve(height)
            if shade:
                self.page.rect(MARGIN, self.cursor, CONTENT_WIDTH, height, 0.93)
            x = MARGIN
            for lines, width in zip(wrapped, widths):
                for index, line in enumerate(lines):
                    line_top = self.cursor + _CELL_PADDING + index * _LEADING
                    self.page.text(x + _CELL_PADDING, line_top, _BODY_SIZE, line, bold=bold)
                x += width
            self.cursor += height
            self.page.rule(MARGIN, self.cursor, CONTENT_WIDTH)

        draw(list(headers), bold=True, shade=True)
        for index, row in enumerate(rows):
            draw([_clean(cell) for cell in row], bold=False, shade=index % 2 == 1)
        self.cursor += 6

    def finish(self, labels: Mapping[str, str]) -> bytes:
        total = len(self.pages)
        for number, page in enumerate(self.pages, start=1):
            footer = labels["page"].format(page=number, total=total)
            page.text(MARGIN, PAGE_HEIGHT - 30, _FOOTER_SIZE, "Catalog Anchor")
            page.text(PAGE_WIDTH - MARGIN - _text_width(footer, _FOOTER_SIZE), PAGE_HEIGHT - 30, _FOOTER_SIZE, footer)
            self.document.add_page(page.content())
        return self.document.render()


# --------------------------------------------------------------------------- conteúdo


def _summary_rows(model: ReportModel, labels: Mapping[str, str], locale: str) -> list[list[Any]]:
    asset = dict(model.asset)
    export = dict(model.export)
    rows: list[list[Any]] = [
        [labels["asset"], asset.get("name") or asset.get("asset_name") or asset.get("id")],
        [labels["schema"], model.schema],
        [labels["export_status"], export.get("status") or model.export_status],
        [labels["verdict"], _VERDICTS[locale].get(model.verdict, model.verdict)],
        [labels["profile"], model.profile_label],
        [labels["errors"], str(model.error_count)],
        [labels["warnings"], str(model.warning_count)],
        [labels["infos"], str(model.info_count)],
        [labels["total_bytes"], _number(model.total_bytes)],
    ]
    if model.total_triangles is not None:
        rows.append([labels["total_triangles"], _number(model.total_triangles)])
    return rows


def _material_rows(model: ReportModel) -> list[list[Any]]:
    return [
        [
            material.name,
            ", ".join(material.used_by),
            linear_rgba_to_hex(material.base_color) if material.base_color else None,
            _number(material.metallic),
            _number(material.roughness),
            ", ".join(material.textures),
            "; ".join(material.warnings),
        ]
        for material in model.materials
    ]


def _texture_rows(model: ReportModel, labels: Mapping[str, str]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for texture in model.textures:
        resolution = f"{texture.resolution[0]}x{texture.resolution[1]}" if texture.resolution else None
        if texture.file_exists is None:
            exists = None
        else:
            exists = labels["yes"] if texture.file_exists else labels["no"]
        rows.append([texture.name, texture.origin, resolution, exists, texture.color_space, ", ".join(texture.materials)])
    return rows


def _mesh_rows(model: ReportModel) -> list[list[Any]]:
    return [
        [mesh.name, mesh.kind, _number(mesh.triangle_count), _number(mesh.vertex_count), ", ".join(mesh.materials)]
        for mesh in model.meshes
    ]


def _file_rows(model: ReportModel) -> list[list[Any]]:
    return [[item.path, item.format, _number(item.size_bytes), item.sha256] for item in model.files]


def _issue_rows(model: ReportModel, locale: str) -> list[list[Any]]:
    return [
        [_LEVELS[locale].get(str(issue.level.value), str(issue.level.value)), issue.code, issue.path, issue.message]
        for issue in model.issues
    ]


def render_bom_pdf(
    manifest: Mapping[str, Any],
    *,
    validation: Any = None,
    options: BomPdfOptions | None = None,
) -> bytes:
    """Gera o relatório PDF de BOM a partir de um manifesto Catalog Anchor.

    Args:
        manifest: Manifesto v1/v2/v3/v3.1 (migrado pelo modelo do relatório).
        validation: Relatório de validação opcional (mesmas formas aceitas pelo relatório HTML).
        options: Idioma, título e limites; padrão ``pt_BR``.

    Returns:
        Bytes de um PDF 1.4 com resumo, materiais, texturas, malhas, arquivos publicados e problemas.

    Raises:
        PdfReportError: Opções inválidas ou erro ao montar o documento.
        HtmlReportError: Manifesto fora do contrato (propagado pelo modelo do relatório).
    """
    if not isinstance(manifest, Mapping):
        raise PdfReportError("Forneça o manifesto (objeto JSON) para gerar o relatório PDF.")
    opts = options or BomPdfOptions()
    labels = opts.labels
    title = opts.title or labels["title"]
    model = build_report_model(manifest, validation)
    layout = _Layout(title)
    layout.paragraph(title, size=_TITLE_SIZE, bold=True)
    layout.paragraph(labels["subtitle"])
    layout.heading(labels["summary"])
    layout.table((labels["field"], labels["value"]), _summary_rows(model, labels, opts.locale), (1, 2))
    sections: list[tuple[str, Sequence[str], list[list[Any]], Sequence[float]]] = [
        (
            labels["materials"],
            (labels["material"], labels["used_by"], labels["base_color"], labels["metallic"], labels["roughness"],
             labels["textures_col"], labels["notes"]),
            _material_rows(model),
            (2, 2, 1.4, 1, 1, 2, 2),
        ),
        (
            labels["textures"],
            (labels["texture"], labels["origin"], labels["resolution"], labels["file_exists"], labels["color_space"],
             labels["materials_col"]),
            _texture_rows(model, labels),
            (2.4, 1, 1.2, 1, 1.2, 2),
        ),
    ]
    if opts.include_meshes:
        sections.append((
            labels["meshes"],
            (labels["mesh"], labels["kind"], labels["triangles"], labels["vertices"], labels["materials_col"]),
            _mesh_rows(model),
            (2.4, 1.2, 1.1, 1.1, 2.4),
        ))
    sections.append((
        labels["files"],
        (labels["path"], labels["format"], labels["size"], labels["sha256"]),
        _file_rows(model),
        (2.6, 0.9, 1, 3.3),
    ))
    sections.append((
        labels["issues"],
        (labels["level"], labels["code"], labels["path"], labels["message"]),
        _issue_rows(model, opts.locale),
        (0.9, 2.2, 2.2, 4.2),
    ))
    for heading, headers, rows, weights in sections:
        layout.heading(heading)
        if not rows:
            layout.paragraph(labels["none"])
            continue
        shown = rows[: opts.max_rows]
        layout.table(headers, shown, weights)
        if len(rows) > len(shown):
            layout.paragraph(labels["truncated"].format(shown=len(shown), total=len(rows)))
    return layout.finish(labels)


# --------------------------------------------------------------------------- gravação


def write_bom_pdf(destination: str | Path, data: bytes, *, root: str | Path | None = None) -> Path:
    """Grava o PDF de forma atômica; com ``root``, o destino fica confinado a esse diretório.

    Raises:
        PdfReportError: Conteúdo não é ``bytes``, extensão diferente de ``.pdf`` ou destino fora de ``root``.
        OSError: Falha de escrita.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise PdfReportError(f"O conteúdo do PDF deve ser bytes; recebido: {type(data).__name__}.")
    if root is not None:
        try:
            target = confined_output_path(root, str(destination))
        except ValueError as exc:
            raise PdfReportError(f"Destino do relatório PDF inválido: {exc}") from exc
    else:
        target = Path(destination).expanduser().resolve()
    if target.suffix.lower() != PDF_SUFFIX:
        raise PdfReportError(f"O relatório deve ter extensão .pdf; recebido: {target.name!r}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(bytes(data))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return target


def render_bom_pdf_file(manifest_path: str | Path, output: str | Path, *, locale: str = "pt_BR") -> Path:
    """Lê um manifesto JSON e grava o PDF correspondente em ``output``.

    Raises:
        PdfReportError: Manifesto ilegível, JSON inválido ou relatório inconsistente.
    """
    try:
        manifest = json.loads(Path(manifest_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PdfReportError(f"Não foi possível ler o manifesto '{manifest_path}': {exc}.") from exc
    if not isinstance(manifest, dict):
        raise PdfReportError("O manifesto deve ser um objeto JSON.")
    data = render_bom_pdf(manifest, options=BomPdfOptions(locale=locale))
    return write_bom_pdf(output, data)


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada ``python -m catalog_anchor.core.report_pdf``; devolve o código de saída."""
    parser = argparse.ArgumentParser(description="Gera o relatório PDF de BOM a partir de um manifesto Catalog Anchor.")
    parser.add_argument("manifest", help="Manifesto .json publicado pela exportação")
    parser.add_argument("--output", required=True, help="Arquivo .pdf de saída")
    parser.add_argument("--locale", default="pt_BR", help="pt_BR (padrão) ou en_US")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        written = render_bom_pdf_file(args.manifest, args.output, locale=args.locale)
    except (PdfReportError, OSError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    print(written)
    return 0


__all__ = ["BomPdfOptions", "PdfReportError", "main", "render_bom_pdf", "render_bom_pdf_file", "write_bom_pdf"]


if __name__ == "__main__":  # pragma: no cover - exercitado pela linha de comando
    raise SystemExit(main())
