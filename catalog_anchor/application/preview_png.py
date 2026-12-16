"""Codificação e decodificação PNG mínimas, só com a biblioteca padrão (P4-9, P4-11, P7-2).

Usado pelas prévias técnicas ortográficas, pelo turntable e pelos testes do showcase. Não depende de
``bpy`` nem de Pillow: o formato é simples (8 bits por canal, sem entrelaçamento), e a leitura aceita
apenas o que o próprio módulo grava e o que o Blender produz (RGB/RGBA/cinza/cinza+alfa de 8 bits).
"""

from __future__ import annotations

import os
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_DIMENSION = 8192
MAX_PIXELS = 16 * 1024 * 1024

_COLOR_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


class PngError(ValueError):
    """PNG inválido, não suportado ou com dimensões fora do limite."""


@dataclass(frozen=True)
class PngImage:
    """Imagem decodificada: pixels de 8 bits em ordem de linha, sempre com 3 (RGB) ou 4 (RGBA) canais."""

    width: int
    height: int
    channels: int
    pixels: bytes

    def pixel(self, x: int, y: int) -> tuple[int, ...]:
        """Cor do pixel ``(x, y)`` com origem no canto superior esquerdo."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise IndexError(f"pixel fora da imagem: ({x}, {y}) em {self.width}x{self.height}")
        start = (y * self.width + x) * self.channels
        return tuple(self.pixels[start:start + self.channels])


def _check_dimensions(width: int, height: int) -> None:
    if isinstance(width, bool) or isinstance(height, bool) or not isinstance(width, int) or not isinstance(height, int):
        raise PngError("Largura e altura do PNG devem ser inteiros.")
    if not (1 <= width <= MAX_DIMENSION and 1 <= height <= MAX_DIMENSION):
        raise PngError(f"Dimensões PNG fora do limite (1..{MAX_DIMENSION}): {width}x{height}.")
    if width * height > MAX_PIXELS:
        raise PngError(f"Imagem com {width * height} pixels excede o limite de {MAX_PIXELS}.")


def _chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def encode_png(width: int, height: int, pixels: bytes, *, alpha: bool = False) -> bytes:
    """Codifica pixels crus de 8 bits (RGB, ou RGBA quando ``alpha``) em um PNG.

    Raises:
        PngError: Dimensões inválidas ou tamanho de ``pixels`` incompatível.
    """
    _check_dimensions(width, height)
    channels = 4 if alpha else 3
    row_bytes = width * channels
    if len(pixels) != row_bytes * height:
        raise PngError(f"Buffer de {len(pixels)} bytes não corresponde a {width}x{height}x{channels}.")
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filtro "None" por linha: saída determinística e leitura simples
        raw += pixels[y * row_bytes:(y + 1) * row_bytes]
    header = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return PNG_SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + _chunk(b"IEND", b"")


def write_png(path: str | Path, width: int, height: int, pixels: bytes, *, alpha: bool = False) -> Path:
    """Grava o PNG de forma atômica (arquivo temporário e substituição).

    Raises:
        PngError: Imagem inválida.
        OSError: Falha de escrita no destino.
    """
    data = encode_png(width, height, pixels, alpha=alpha)
    destination = Path(path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, destination)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return destination


def _paeth(left: int, up: int, upper_left: int) -> int:
    estimate = left + up - upper_left
    d_left, d_up, d_upper_left = abs(estimate - left), abs(estimate - up), abs(estimate - upper_left)
    if d_left <= d_up and d_left <= d_upper_left:
        return left
    return up if d_up <= d_upper_left else upper_left


def _unfilter(filter_type: int, row: bytearray, previous: bytearray, bpp: int) -> None:
    if filter_type == 0:
        return
    if filter_type == 1:
        for i in range(bpp, len(row)):
            row[i] = (row[i] + row[i - bpp]) & 0xFF
    elif filter_type == 2:
        for i in range(len(row)):
            row[i] = (row[i] + previous[i]) & 0xFF
    elif filter_type == 3:
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + ((left + previous[i]) >> 1)) & 0xFF
    elif filter_type == 4:
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            upper_left = previous[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + _paeth(left, previous[i], upper_left)) & 0xFF
    else:
        raise PngError(f"Tipo de filtro PNG desconhecido: {filter_type}.")


def decode_png(data: bytes) -> PngImage:
    """Decodifica um PNG de 8 bits, não entrelaçado, em cinza, RGB, cinza+alfa ou RGBA.

    Raises:
        PngError: Assinatura ausente, cabeçalho inconsistente, dados truncados ou formato não suportado.
    """
    if not data.startswith(PNG_SIGNATURE):
        raise PngError("Arquivo não é um PNG (assinatura ausente).")
    offset = len(PNG_SIGNATURE)
    header: tuple[int, int, int, int, int] | None = None
    compressed = bytearray()
    while offset + 8 <= len(data):
        (length,) = struct.unpack(">I", data[offset:offset + 4])
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:offset + 8 + length]
        if len(payload) != length or offset + 12 + length > len(data):
            raise PngError("PNG truncado: bloco sem dados completos.")
        (crc,) = struct.unpack(">I", data[offset + 8 + length:offset + 12 + length])
        if zlib.crc32(kind + payload) & 0xFFFFFFFF != crc:
            raise PngError(f"CRC inválido no bloco {kind.decode('latin-1')}.")
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", payload)
        elif kind == b"IDAT":
            compressed += payload
        elif kind == b"IEND":
            break
        offset += 12 + length
    if header is None:
        raise PngError("PNG sem bloco IHDR.")
    width, height, bit_depth, color_type, _compression, _filter, interlace = header
    if bit_depth != 8 or interlace != 0 or color_type not in _COLOR_CHANNELS:
        raise PngError(f"PNG não suportado (bit_depth={bit_depth}, color_type={color_type}, interlace={interlace}).")
    _check_dimensions(width, height)
    samples = _COLOR_CHANNELS[color_type]
    row_bytes = width * samples
    try:
        raw = zlib.decompress(bytes(compressed))
    except zlib.error as exc:
        raise PngError(f"Dados de imagem corrompidos: {exc}.") from exc
    if len(raw) != (row_bytes + 1) * height:
        raise PngError("Dados de imagem com tamanho inesperado para o cabeçalho.")
    out = bytearray()
    previous = bytearray(row_bytes)
    for y in range(height):
        base = y * (row_bytes + 1)
        row = bytearray(raw[base + 1:base + 1 + row_bytes])
        _unfilter(raw[base], row, previous, samples)
        out += row
        previous = row
    if color_type in (0, 4):  # cinza -> RGB(A) para uma única representação
        rgb_channels = 4 if color_type == 4 else 3
        expanded = bytearray()
        for i in range(0, len(out), samples):
            gray = out[i]
            expanded += bytes((gray, gray, gray)) + (bytes((out[i + 1],)) if color_type == 4 else b"")
        return PngImage(width, height, rgb_channels, bytes(expanded))
    return PngImage(width, height, samples, bytes(out))


def read_png(path: str | Path) -> PngImage:
    """Lê e decodifica o PNG em ``path``.

    Raises:
        PngError: Conteúdo inválido.
        OSError: Arquivo ausente ou ilegível.
    """
    return decode_png(Path(path).expanduser().read_bytes())


def png_dimensions(data: bytes) -> tuple[int, int]:
    """Largura e altura lidas apenas do cabeçalho IHDR (sem descomprimir).

    Raises:
        PngError: Cabeçalho ausente ou inválido.
    """
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise PngError("Cabeçalho IHDR ausente: não é um PNG válido.")
    return struct.unpack(">II", data[16:24])


__all__ = [
    "MAX_DIMENSION", "PNG_SIGNATURE", "PngError", "PngImage", "decode_png", "encode_png",
    "png_dimensions", "read_png", "write_png",
]
