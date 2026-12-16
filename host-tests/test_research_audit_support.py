"""Construtores sintéticos compartilhados pelos testes de ``tools/audit_research_archive.py``.

Nenhum arquivo binário é versionado: PDFs, RAR 5 e ZIPs de teste são montados em memória.
Este módulo não contém testes; os arquivos ``test_research_audit_*.py`` o carregam por caminho.
"""

from __future__ import annotations

import importlib.util
import io
import struct
import sys
import types
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "audit_research_archive.py"
_TOOL_MODULE_NAME = "audit_research_archive"
_SUPPORT_MODULE_NAME = "research_audit_support"


def load_tool() -> types.ModuleType:
    """Carrega ``tools/audit_research_archive.py`` uma única vez por processo."""
    module = sys.modules.get(_TOOL_MODULE_NAME)
    if module is None:
        spec = importlib.util.spec_from_file_location(_TOOL_MODULE_NAME, TOOL_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_TOOL_MODULE_NAME] = module
        spec.loader.exec_module(module)
    return module


def load_support(test_file: str) -> types.ModuleType:
    """Carrega este módulo a partir de um arquivo de teste irmão."""
    module = sys.modules.get(_SUPPORT_MODULE_NAME)
    if module is None:
        spec = importlib.util.spec_from_file_location(
            _SUPPORT_MODULE_NAME, Path(test_file).with_name("test_research_audit_support.py")
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_SUPPORT_MODULE_NAME] = module
        spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------------------
def pdf_text_hex(text: str) -> bytes:
    """String PDF hexadecimal UTF-16BE com BOM."""
    return b"<FEFF" + text.encode("utf-16-be").hex().upper().encode("ascii") + b">"


def _stream_object(dictionary: bytes, payload: bytes, compress: bool) -> bytes:
    if compress:
        payload = zlib.compress(payload)
        dictionary += b" /Filter /FlateDecode"
    return b"<< " + dictionary + b" /Length %d >>\nstream\n" % len(payload) + payload + b"\nendstream"


def make_pdf(
    *,
    info_title: str | None = None,
    outline_title: str | None = None,
    xmp_title: str | None = None,
    stamp: str | None = None,
    info_subject: str | None = None,
    body_text: str = "Conteudo de teste",
    pages: int = 1,
    compress: bool = False,
    encrypt: bool = False,
    objstm: bool = False,
    extra_filter: str | None = None,
) -> bytes:
    """Monta um PDF mínimo e válido para o leitor de metadados.

    Args:
        info_title: ``/Info /Title``.
        outline_title: título do primeiro marcador.
        xmp_title: título XMP (``dc:title``) do ``/Metadata``.
        stamp: texto de carimbo arXiv colocado no fluxo de conteúdo da página.
        info_subject: ``/Info /Subject`` (útil para DOIs).
        body_text: texto do fluxo de conteúdo.
        pages: quantidade de páginas declaradas.
        compress: aplica ``FlateDecode`` aos fluxos.
        encrypt: adiciona ``/Encrypt`` ao trailer.
        objstm: guarda catálogo e Info em *object stream* com *xref stream* (sem ``trailer``).
        extra_filter: adiciona um fluxo de conteúdo com este filtro (não suportado).
    """
    catalog_parts = [b"/Type /Catalog", b"/Pages 2 0 R"]
    if outline_title is not None:
        catalog_parts.append(b"/Outlines 5 0 R")
    if xmp_title is not None:
        catalog_parts.append(b"/Metadata 6 0 R")
    catalog = b"<< " + b" ".join(catalog_parts) + b" >>"
    info_parts: list[bytes] = []
    if info_title is not None:
        info_parts.append(b"/Title " + pdf_text_hex(info_title))
    if info_subject is not None:
        info_parts.append(b"/Subject " + pdf_text_hex(info_subject))
    info = b"<< " + b" ".join(info_parts) + b" >>"
    page_numbers = [3] + [20 + index for index in range(max(pages - 1, 0))]
    objects: dict[int, bytes] = {
        2: b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % number for number in page_numbers)
        + b"] /Count %d >>" % pages,
    }
    for number in page_numbers:
        objects[number] = b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>"
    content = b"BT /F1 12 Tf 10 10 Td (" + body_text.encode("ascii", "replace") + b") Tj ET\n"
    if stamp is not None:
        content += b"BT 1 0 0 1 5 5 Tm (" + stamp.encode("ascii") + b") Tj ET\n"
    objects[4] = _stream_object(b"", content, compress)
    if outline_title is not None:
        objects[5] = b"<< /Type /Outlines /First 8 0 R /Last 8 0 R /Count 1 >>"
        objects[8] = b"<< /Title " + pdf_text_hex(outline_title) + b" /Parent 5 0 R >>"
    if xmp_title is not None:
        xmp = (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><rdf:Description><dc:title><rdf:Alt>'
            f'<rdf:li xml:lang="x-default">{xmp_title}</rdf:li></rdf:Alt></dc:title></rdf:Description></rdf:RDF></x:xmpmeta>'
        ).encode("utf-8")
        objects[6] = _stream_object(b"/Type /Metadata /Subtype /XML", xmp, compress)
    if extra_filter is not None:
        objects[30] = b"<< /Filter /" + extra_filter.encode("ascii") + b" /Length 4 >>\nstream\nabcd\nendstream"
    tail = b""
    if objstm:
        header = b"1 0 7 %d " % (len(catalog) + 1)
        packed = header + catalog + b" " + info
        objects[12] = _stream_object(b"/Type /ObjStm /N 2 /First %d" % len(header), packed, compress)
        objects[13] = b"<< /Type /XRef /Root 1 0 R /Info 7 0 R /Size 14 /Length 0 >>\nstream\n\nendstream"
    else:
        objects[1] = catalog
        objects[7] = info
        trailer = b"<< /Root 1 0 R /Info 7 0 R /Size 31"
        if encrypt:
            trailer += b" /Encrypt 9 0 R"
            objects[9] = b"<< /Filter /Standard /V 1 /R 2 >>"
        tail = b"trailer\n" + trailer + b" >>\nstartxref\n0\n%%EOF\n"
    body = b"%PDF-1.4\n"
    for number in sorted(objects):
        body += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"
    return body + tail


ARXIV_GREEN = "arXiv:2108.03028v1 [cs.SE] 6 Aug 2021"
ARXIV_OTHER = "arXiv:2201.00001v3 [math.NA] 3 Jan 2022"


# --------------------------------------------------------------------------------------
# RAR 5
# --------------------------------------------------------------------------------------
def vint(value: int) -> bytes:
    """Codifica um inteiro variável RAR5."""
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def rar5_block(header_type: int, flags: int, fields: bytes, extra: bytes = b"", data: bytes = b"") -> bytes:
    """Monta um cabeçalho RAR5 (CRC32 + tamanho + corpo) seguido da área de dados."""
    if extra:
        flags |= 0x1
    if data:
        flags |= 0x2
    body = vint(header_type) + vint(flags)
    if extra:
        body += vint(len(extra))
    if data:
        body += vint(len(data))
    body += fields + extra
    size = vint(len(body))
    return struct.pack("<I", zlib.crc32(size + body) & 0xFFFFFFFF) + size + body + data


def rar5_extra_record(record_type: int, payload: bytes = b"") -> bytes:
    """Registro extra RAR5 (tamanho + tipo + dados)."""
    inner = vint(record_type) + payload
    return vint(len(inner)) + inner


@dataclass
class RarMember:
    """Membro de um RAR 5 sintético."""

    name: str
    data: bytes = b""
    method: int = 0
    is_dir: bool = False
    link: bool = False
    encrypted: bool = False
    packed: bytes | None = None
    crc: int | None = None
    unknown_size: bool = False
    with_mtime: bool = False
    header_flags: int = 0


def make_rar5(
    members: list[RarMember],
    *,
    volume: bool = False,
    solid: bool = False,
    end_marker: bool = True,
    prefix: bytes = b"",
    encrypted_headers: bool = False,
) -> bytes:
    """Monta um arquivo RAR 5.0 sintético (dados armazenados ou "comprimidos" opacos)."""
    out = bytearray(prefix + b"Rar!\x1a\x07\x01\x00")
    archive_flags = (0x1 if volume else 0) | (0x4 if solid else 0)
    out += rar5_block(1, 0, vint(archive_flags))
    if encrypted_headers:
        out += rar5_block(4, 0, b"\x00" * 4)
    for member in members:
        file_flags = 0x1 if member.is_dir else 0
        if member.with_mtime:
            file_flags |= 0x2
        crc = zlib.crc32(member.data) & 0xFFFFFFFF if member.crc is None else member.crc
        file_flags |= 0x4
        if member.unknown_size:
            file_flags |= 0x8
        name = member.name.encode("utf-8")
        size = 0 if member.unknown_size else len(member.data)
        fields = vint(file_flags) + vint(size) + vint(0)
        if member.with_mtime:
            fields += struct.pack("<I", 0)
        fields += struct.pack("<I", crc) + vint(member.method << 7) + vint(0) + vint(len(name)) + name
        extra = b""
        if member.link:
            extra += rar5_extra_record(5, vint(1) + vint(0) + vint(1) + b"x")
        if member.encrypted:
            extra += rar5_extra_record(1, b"\x00" * 8)
        packed = member.data if member.packed is None else member.packed
        out += rar5_block(2, member.header_flags, fields, extra=extra, data=b"" if member.is_dir else packed)
    if end_marker:
        out += rar5_block(5, 0, vint(0))
    return bytes(out)


class FakeRunner:
    """Executor de processos falso: devolve o conteúdo do membro pedido ao "UnRAR"."""

    def __init__(self, tool: Any, outputs: dict[str, bytes] | None = None, *, returncode: int = 0,
                 truncated: bool = False, stdout: bytes | None = None) -> None:
        self.tool = tool
        self.outputs = outputs or {}
        self.returncode = returncode
        self.truncated = truncated
        self.stdout = stdout
        self.calls: list[list[str]] = []

    def __call__(self, command: Any, timeout: float, max_stdout_bytes: int) -> Any:
        self.calls.append([str(item) for item in command])
        payload = self.stdout if self.stdout is not None else self.outputs.get(str(command[-1]), b"")
        return self.tool.ProcessResult(self.returncode, payload, b"", self.truncated)


# --------------------------------------------------------------------------------------
# ZIP
# --------------------------------------------------------------------------------------
def make_zip(members: dict[str, bytes | str], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    """Monta um ZIP em memória; nomes terminados em ``/`` viram diretórios."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        for name, content in members.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = compression
            archive.writestr(info, content if isinstance(content, bytes) else content.encode("utf-8"))
    return buffer.getvalue()
