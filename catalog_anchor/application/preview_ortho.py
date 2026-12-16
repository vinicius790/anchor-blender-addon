"""P4-9: prévia técnica em vistas ortográficas, gravada como PNG e anexada ao manifesto.

O rasterizador é puro Python (z-buffer e sombreamento flat com luz fixa de duas faces), sem ``bpy``, sem
Pillow e sem rede, e aceita qualquer conjunto de triângulos. A coleta a partir da cena do Blender fica em
:func:`collect_blender_triangles`, que só importa ``bpy`` quando chamada e nunca altera a cena: malhas
avaliadas são obtidas pelo depsgraph e liberadas com ``to_mesh_clear``.

Convenção de espaço: coordenadas do Blender (Z para cima), em metros, no espaço mundial. Cada vista
é nomeada pelo lado que o observador vê: ``front`` olha de -Y para +Y, ``right`` olha de +X para -X,
``top`` olha de cima para baixo, e assim por diante. Esta é uma prévia de projeto: não reproduz a
iluminação nem os materiais da engine.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from .preview_manifest import attach_artifacts
from .preview_png import write_png

Vec3 = tuple[float, float, float]
Triangle = tuple[Vec3, Vec3, Vec3]

MIN_SIZE = 64
MAX_SIZE = 2048
DEFAULT_SIZE = 512
DEFAULT_MAX_TRIANGLES = 200_000
PREVIEW_KIND = "technical_ortho"
_PADDING = 0.06
_BACKGROUND = (236, 238, 241)
_BASE_COLOR = (0.78, 0.80, 0.84)
_LIGHT = (0.40, 0.50, 0.77)  # em coordenadas de vista: direita, cima, em direção ao observador


class PreviewError(ValueError):
    """Entrada inválida ou limite excedido na geração da prévia."""


class OrthoView(str, Enum):
    """Vistas ortográficas. O valor é o nome usado em arquivos e no manifesto."""

    FRONT = "front"
    BACK = "back"
    LEFT = "left"
    RIGHT = "right"
    TOP = "top"
    BOTTOM = "bottom"


# (eixo horizontal, sinal, eixo vertical, sinal, eixo de profundidade, sinal); 0=X, 1=Y, 2=Z.
# A profundidade é positiva na direção do observador.
_VIEW_AXES: dict[OrthoView, tuple[int, float, int, float, int, float]] = {
    OrthoView.FRONT: (0, 1.0, 2, 1.0, 1, -1.0),
    OrthoView.BACK: (0, -1.0, 2, 1.0, 1, 1.0),
    OrthoView.RIGHT: (1, 1.0, 2, 1.0, 0, 1.0),
    OrthoView.LEFT: (1, -1.0, 2, 1.0, 0, -1.0),
    OrthoView.TOP: (0, 1.0, 1, 1.0, 2, 1.0),
    OrthoView.BOTTOM: (0, 1.0, 1, -1.0, 2, -1.0),
}


@dataclass(frozen=True)
class PreviewEntry:
    """Prévia gravada: vista, arquivo, hash e dimensões. ``path`` é o caminho absoluto gravado."""

    view: OrthoView
    path: Path
    sha256: str
    width: int
    height: int
    triangles: int

    def manifest_entry(self, relative_to: Path) -> dict[str, Any]:
        """Entrada do bloco ``artifacts.previews``; o caminho é relativo à pasta do manifesto."""
        try:
            name = self.path.relative_to(relative_to).as_posix()
        except ValueError:
            name = self.path.name
        return {
            "view": self.view.value,
            "path": name,
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
            "kind": PREVIEW_KIND,
            "triangles": self.triangles,
        }


@dataclass(frozen=True)
class RasterResult:
    """Imagem RGB de 8 bits produzida pelo rasterizador, com contagens para diagnóstico."""

    width: int
    height: int
    pixels: bytes
    triangles_drawn: int
    triangles_skipped: int


def parse_views(values: Iterable[str | OrthoView] | None) -> tuple[OrthoView, ...]:
    """Converte nomes de vista (``front``, ``top``...) em :class:`OrthoView`, sem repetição.

    Raises:
        PreviewError: Nome desconhecido ou lista vazia.
    """
    if values is None:
        return (OrthoView.FRONT, OrthoView.RIGHT, OrthoView.TOP)
    result: list[OrthoView] = []
    for value in values:
        try:
            view = value if isinstance(value, OrthoView) else OrthoView(str(value).lower())
        except ValueError as exc:
            names = ", ".join(v.value for v in OrthoView)
            raise PreviewError(f"Vista desconhecida: {value!r}. Use uma de: {names}.") from exc
        if view not in result:
            result.append(view)
    if not result:
        raise PreviewError("Informe pelo menos uma vista ortográfica.")
    return tuple(result)


def _check_size(size: int) -> int:
    if isinstance(size, bool) or not isinstance(size, int) or not MIN_SIZE <= size <= MAX_SIZE:
        raise PreviewError(f"O tamanho da prévia deve ser um inteiro entre {MIN_SIZE} e {MAX_SIZE}; recebido: {size!r}.")
    return size


def _normal(a: Vec3, b: Vec3, c: Vec3) -> Vec3 | None:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length <= 1e-18:
        return None
    return nx / length, ny / length, nz / length


def rasterize_triangles(
    triangles: Sequence[Triangle],
    view: OrthoView,
    *,
    size: int = DEFAULT_SIZE,
    max_triangles: int = DEFAULT_MAX_TRIANGLES,
) -> RasterResult:
    """Projeta e sombreia os triângulos na vista pedida, com z-buffer.

    Args:
        triangles: Triângulos ``((x, y, z), (x, y, z), (x, y, z))`` no espaço do Blender.
        view: Vista ortográfica.
        size: Lado maior da imagem em pixels (a proporção segue a extensão do modelo).
        max_triangles: Limite de triângulos; acima dele a prévia é recusada com orientação.

    Raises:
        PreviewError: Tamanho inválido, nenhum triângulo ou limite excedido.
    """
    side = _check_size(size)
    if len(triangles) > max_triangles:
        raise PreviewError(
            f"A cena tem {len(triangles)} triângulos; o limite da prévia é {max_triangles}. "
            "Selecione menos objetos ou aumente max_triangles."
        )
    if not triangles:
        raise PreviewError("Nenhum triângulo para desenhar: selecione malhas com geometria.")
    u_index, u_sign, v_index, v_sign, d_index, d_sign = _VIEW_AXES[view]
    lows = [math.inf, math.inf]
    highs = [-math.inf, -math.inf]
    for triangle in triangles:
        for vertex in triangle:
            u = u_sign * vertex[u_index]
            v = v_sign * vertex[v_index]
            lows[0], highs[0] = min(lows[0], u), max(highs[0], u)
            lows[1], highs[1] = min(lows[1], v), max(highs[1], v)
    span_u = max(highs[0] - lows[0], 1e-9)
    span_v = max(highs[1] - lows[1], 1e-9)
    # O lado maior da imagem recebe ``side`` pixels; o outro segue a proporção do modelo.
    if span_u >= span_v:
        width = side
        height = max(1, round(side * span_v / span_u))
    else:
        height = side
        width = max(1, round(side * span_u / span_v))
    scale = min(width * (1.0 - 2.0 * _PADDING) / span_u, height * (1.0 - 2.0 * _PADDING) / span_v)
    offset_x = (width - span_u * scale) / 2.0
    offset_y = (height - span_v * scale) / 2.0
    depth_buffer = [-math.inf] * (width * height)
    packed = [0] * (width * height)
    light_length = math.sqrt(sum(component * component for component in _LIGHT))
    light = tuple(component / light_length for component in _LIGHT)
    drawn = 0
    skipped = 0
    for triangle in triangles:
        normal = _normal(*triangle)
        if normal is None:
            skipped += 1
            continue
        projected = []
        depths = []
        for vertex in triangle:
            u = u_sign * vertex[u_index] - lows[0]
            v = v_sign * vertex[v_index] - lows[1]
            projected.append((offset_x + u * scale, height - (offset_y + v * scale)))
            depths.append(d_sign * vertex[d_index])
        (x0, y0), (x1, y1), (x2, y2) = projected
        denominator = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denominator) < 1e-12:
            skipped += 1
            continue
        nu, nv, nd = normal[u_index] * u_sign, normal[v_index] * v_sign, normal[d_index] * d_sign
        lambert = abs(nu * light[0] + nv * light[1] + nd * light[2])
        intensity = 0.25 + 0.75 * lambert
        color = (
            min(255, int(255 * _BASE_COLOR[0] * intensity)) << 16
            | min(255, int(255 * _BASE_COLOR[1] * intensity)) << 8
            | min(255, int(255 * _BASE_COLOR[2] * intensity))
        )
        min_x = max(0, math.floor(min(x0, x1, x2)))
        max_x = min(width - 1, math.ceil(max(x0, x1, x2)))
        min_y = max(0, math.floor(min(y0, y1, y2)))
        max_y = min(height - 1, math.ceil(max(y0, y1, y2)))
        d0, d1, d2 = depths
        for py in range(min_y, max_y + 1):
            cy = py + 0.5
            row = py * width
            for px in range(min_x, max_x + 1):
                cx = px + 0.5
                w0 = ((y1 - y2) * (cx - x2) + (x2 - x1) * (cy - y2)) / denominator
                w1 = ((y2 - y0) * (cx - x2) + (x0 - x2) * (cy - y2)) / denominator
                w2 = 1.0 - w0 - w1
                if w0 < -1e-9 or w1 < -1e-9 or w2 < -1e-9:
                    continue
                depth = w0 * d0 + w1 * d1 + w2 * d2
                index = row + px
                if depth > depth_buffer[index]:
                    depth_buffer[index] = depth
                    packed[index] = color
        drawn += 1
    if drawn == 0:
        raise PreviewError("Nenhum triângulo válido na vista pedida (todos degenerados).")
    background = (_BACKGROUND[0] << 16) | (_BACKGROUND[1] << 8) | _BACKGROUND[2]
    out = bytearray(width * height * 3)
    for index, value in enumerate(packed):
        if depth_buffer[index] == -math.inf:
            value = background
        out[index * 3] = (value >> 16) & 0xFF
        out[index * 3 + 1] = (value >> 8) & 0xFF
        out[index * 3 + 2] = value & 0xFF
    return RasterResult(width, height, bytes(out), drawn, skipped)


def render_technical_previews(
    triangles: Sequence[Triangle],
    output_dir: str | Path,
    basename: str,
    *,
    views: Iterable[str | OrthoView] | None = None,
    size: int = DEFAULT_SIZE,
    max_triangles: int = DEFAULT_MAX_TRIANGLES,
) -> list[PreviewEntry]:
    """Grava um PNG por vista em ``output_dir`` como ``<basename>.preview.<vista>.png``.

    Raises:
        PreviewError: Entrada inválida (vista, tamanho, triângulos ou limite).
        OSError: Falha de escrita.
    """
    if not basename or any(sep in basename for sep in ("/", "\\", "\x00")):
        raise PreviewError(f"Nome base inválido para a prévia: {basename!r}.")
    folder = Path(output_dir).expanduser()
    entries: list[PreviewEntry] = []
    for view in parse_views(views):
        raster = rasterize_triangles(triangles, view, size=size, max_triangles=max_triangles)
        target = folder / f"{basename}.preview.{view.value}.png"
        write_png(target, raster.width, raster.height, raster.pixels)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        entries.append(PreviewEntry(
            view=view,
            path=target.resolve(),
            sha256=digest,
            width=raster.width,
            height=raster.height,
            triangles=raster.triangles_drawn,
        ))
    return entries


def attach_previews(manifest_path: str | Path, entries: Sequence[PreviewEntry]) -> dict[str, Any]:
    """Registra as prévias em ``artifacts.previews`` do manifesto (caminhos relativos à pasta do manifesto).

    Raises:
        PreviewError: Lista vazia.
        ManifestAttachError: Manifesto ilegível ou inválido.
    """
    if not entries:
        raise PreviewError("Nenhuma prévia para anexar ao manifesto.")
    manifest = Path(manifest_path).expanduser().resolve()
    serial = [entry.manifest_entry(manifest.parent) for entry in entries]
    data = attach_artifacts(manifest, {"previews": serial})
    return data


def collect_blender_triangles(objects: Iterable[Any], depsgraph: Any = None) -> list[Triangle]:
    """Triângulos em coordenadas mundiais dos objetos de malha, a partir da geometria avaliada.

    Não altera a cena: malhas temporárias de ``to_mesh`` são sempre liberadas com ``to_mesh_clear``.
    Objetos que não são malha, ou que não têm geometria, são ignorados.

    Raises:
        PreviewError: Nenhuma malha com geometria foi encontrada.
    """
    import bpy  # importação tardia: o módulo deve carregar sem Blender (testes host)

    graph = depsgraph or bpy.context.evaluated_depsgraph_get()
    triangles: list[Triangle] = []
    for obj in objects:
        if getattr(obj, "type", None) != "MESH":
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            matrix = obj.matrix_world
            mesh.calc_loop_triangles()
            points = [tuple(matrix @ vertex.co) for vertex in mesh.vertices]
            for tri in mesh.loop_triangles:
                a, b, c = (points[index] for index in tri.vertices)
                triangles.append((tuple(a), tuple(b), tuple(c)))
        finally:
            evaluated.to_mesh_clear()
    if not triangles:
        raise PreviewError("Nenhuma malha com geometria: selecione objetos do tipo MESH antes da prévia.")
    return triangles


__all__ = [
    "DEFAULT_MAX_TRIANGLES", "DEFAULT_SIZE", "OrthoView", "PREVIEW_KIND", "PreviewEntry", "PreviewError",
    "RasterResult", "attach_previews", "collect_blender_triangles", "parse_views", "rasterize_triangles",
    "render_technical_previews",
]
