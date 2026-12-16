"""Matemática pura de UV: áreas, texel density, overlap, bounds/UDIM, ilhas e distorção.

Propósito
    Calcular, sem ``bpy`` e apenas com a biblioteca padrão, as métricas de UV que alimentam
    ``UVFacts`` (P2-1: texel density e overlap) e a checagem opcional de UV distorcida ou
    trapezoidal (P2-2). O adaptador Blender extrai as UVs/posições em arrays (``foreach_get``),
    monta um :class:`UVMesh` e chama :func:`analyze_uv_layer`; as regras apenas consomem o
    resultado.

Conteúdo
    * Geometria base: áreas 2D/3D, convexidade, triangulação em leque e *ear clipping*
      (polígonos não convexos), ângulos de canto.
    * Estatísticas robustas (:class:`DistributionStats`: mínimo, mediana, p05, p95, máximo).
    * Texel density em px/m (por face, global e por ilha).
    * Overlap por rasterização (grade configurável, bitsets por linha) e overlap exato
      (SAT + recorte convexo) com aceleração por grade espacial e orçamento de trabalho.
    * Fração fora de [0, 1] com suporte a UDIM.
    * Ilhas UV por união de arestas UV compartilhadas (union-find).
    * Distorção por razão de áreas e por ângulo (SVD fechada do Jacobiano por triângulo).

Limites e contratos
    * Nenhuma função altera as entradas; todas são determinísticas (mesma entrada, mesma
      saída, sem aleatoriedade nem dependência de relógio).
    * Coordenadas não finitas (NaN/inf) nunca derrubam a análise: a face afetada é ignorada
      e contabilizada em ``skipped_face_count``. Estruturas inconsistentes (índices fora da
      faixa, comprimentos incompatíveis) levantam :class:`InvalidGeometryError`.
    * Parâmetros inválidos levantam :class:`InvalidParameterError`. Ambas herdam de
      :class:`catalog_anchor.core.models.ModelValidationError` (e, portanto, de ``ValueError``).
    * A rasterização amostra centros de células: é aproximada (faces menores que uma célula
      podem não ser vistas). Use :func:`overlap_exact` quando a precisão importar; o modo
      ``"auto"`` do :func:`analyze_uv_layer` escolhe pelo tamanho da malha.
    * O overlap exato é limitado por um orçamento de pares candidatos
      (``max_pair_tests``). Ao estourá-lo, o resultado é marcado ``truncated=True`` e um
      aviso é registrado no logger; o chamador deve reportar o resultado como parcial.
    * UVs são tratadas como unidades de textura: UDIM usa tiles ``(u, v)`` inteiros com
      ``u`` em 0..9 e ``v`` em 0..99 (numeração 1001 + u + 10 * v).
    * Convenção de unidades: posições em unidades Blender; ``unit_scale`` converte para
      metros (``Scene.unit_settings.scale_length``).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from .models import ModelValidationError

logger = logging.getLogger(__name__)

__all__ = [
    "BOUNDS_TOLERANCE",
    "DEFAULT_MAX_PAIR_TESTS",
    "DEFAULT_RASTER_RESOLUTION",
    "ISLAND_TOLERANCE",
    "MIN_AREA",
    "OVERLAP_METHODS",
    "OVERLAP_TOLERANCE",
    "UDIM_BASE",
    "BoundsResult",
    "DistortionReport",
    "DistributionStats",
    "ExactOverlapResult",
    "InvalidGeometryError",
    "InvalidParameterError",
    "RasterOverlapResult",
    "TexelDensityResult",
    "UVAnalysis",
    "UVAnalysisOptions",
    "UVIslands",
    "UVMathError",
    "UVMesh",
    "analyze_uv_layer",
    "compute_distortion",
    "compute_islands",
    "compute_texel_density",
    "describe_distribution",
    "is_convex_polygon_2d",
    "normalize_texture_size",
    "out_of_bounds",
    "overlap_exact",
    "overlap_raster",
    "percentile",
    "polygon_area_2d",
    "polygon_area_3d",
    "polygon_corner_angles",
    "polygon_vector_area_3d",
    "signed_polygon_area_2d",
    "texel_density_px_per_m",
    "triangle_area_2d",
    "triangle_area_3d",
    "triangle_intersection_area",
    "triangles_overlap",
    "triangulate_mesh",
    "triangulate_polygon_2d",
    "triangulate_polygon_3d",
    "udim_number",
    "udim_tile_from_number",
    "udim_tile_index",
    "uv_face_triangles",
]

# ---------------------------------------------------------------------------
# Tipos e constantes
# ---------------------------------------------------------------------------

Point2 = tuple[float, float]
UV = Point2
Vec3 = tuple[float, float, float]
Triangle2D = tuple[Point2, Point2, Point2]
IndexTriangle = tuple[int, int, int]
Tile = tuple[int, int]

OverlapMethod = Literal["auto", "raster", "exact"]
DistortionNormalization = Literal["median", "total"]
TriangulationMethod = Literal["auto", "fan", "ear"]

#: Tolerância relativa (à extensão^2 do polígono) para colinearidade/convexidade.
EPSILON: Final[float] = 1e-12
#: Área mínima (UV^2 ou unidades Blender^2) para considerar uma face não degenerada.
MIN_AREA: Final[float] = 1e-12

DEFAULT_TEXTURE_SIZE_PX: Final[int] = 1024
MAX_TEXTURE_SIZE_PX: Final[int] = 1 << 20

MIN_RASTER_RESOLUTION: Final[int] = 8
MAX_RASTER_RESOLUTION: Final[int] = 8192
DEFAULT_RASTER_RESOLUTION: Final[int] = 512

#: Penetração mínima (em UV) para dois triângulos contarem como sobrepostos.
OVERLAP_TOLERANCE: Final[float] = 1e-6
#: Área de interseção mínima (UV^2) para registrar um par sobreposto (~0,13 px^2 em 4K).
MIN_OVERLAP_AREA: Final[float] = 1e-9
DEFAULT_MAX_PAIR_TESTS: Final[int] = 5_000_000
DEFAULT_MAX_REPORTED_PAIRS: Final[int] = 100_000
DEFAULT_EXACT_MAX_TRIANGLES: Final[int] = 20_000
MAX_GRID_DIM: Final[int] = 2048
MAX_CELLS_PER_TRIANGLE: Final[int] = 64

#: Tolerância (UV) de fusão de pontos UV ao detectar ilhas.
ISLAND_TOLERANCE: Final[float] = 1e-6
#: Menor tolerância de fusão aceita (evita overflow ao quantizar coordenadas).
MIN_ISLAND_TOLERANCE: Final[float] = 1e-12
#: Folga (UV) para considerar um vértice ainda dentro do tile.
BOUNDS_TOLERANCE: Final[float] = 1e-6
#: Fração mínima da área de uma face fora dos limites para a face contar como "fora".
FACE_OUT_RATIO_THRESHOLD: Final[float] = 1e-6

UDIM_BASE: Final[int] = 1001
UDIM_TILES_PER_ROW: Final[int] = 10
UDIM_MAX_ROWS: Final[int] = 100

#: Limite de coordenada UV tratada como válida na fusão de pontos (evita overflow).
_MAX_WELD_COORD: Final[float] = 1e9

OVERLAP_METHODS: Final[tuple[str, ...]] = ("auto", "raster", "exact")
DISTORTION_NORMALIZATIONS: Final[tuple[str, ...]] = ("median", "total")
TRIANGULATION_METHODS: Final[tuple[str, ...]] = ("auto", "fan", "ear")

_HALF_PI: Final[float] = math.pi / 2.0

# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------


class UVMathError(ModelValidationError):
    """Base das falhas do cálculo de UV (entrada ou parâmetro inválido).

    Attributes:
        errors: Mensagem única em pt-BR (tupla de um item, compatível com a base).
    """

    prefix = "Cálculo UV inválido"

    def __init__(self, message: str) -> None:
        super().__init__([message])


class InvalidGeometryError(UVMathError):
    """Estrutura de malha/UV inconsistente (índices fora da faixa, tamanhos incompatíveis)."""

    prefix = "Geometria UV inválida"


class InvalidParameterError(UVMathError):
    """Parâmetro de cálculo fora do domínio permitido."""

    prefix = "Parâmetro de cálculo UV inválido"


# ---------------------------------------------------------------------------
# Validação de parâmetros
# ---------------------------------------------------------------------------


def _check_int(name: str, value: Any, minimum: int, maximum: int) -> int:
    """Valida inteiro (não bool) em ``[minimum, maximum]``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidParameterError(f"'{name}' deve ser um inteiro, recebido {value!r}.")
    if not minimum <= value <= maximum:
        raise InvalidParameterError(f"'{name}' deve estar entre {minimum} e {maximum}, recebido {value}.")
    return value


def _check_float(name: str, value: Any, *, minimum: float, maximum: float = math.inf, strict_min: bool = False) -> float:
    """Valida número finito (não bool) no intervalo; ``strict_min`` exclui ``minimum``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidParameterError(f"'{name}' deve ser numérico, recebido {value!r}.")
    number = float(value)
    if not math.isfinite(number):
        raise InvalidParameterError(f"'{name}' deve ser finito, recebido {value!r}.")
    below = number <= minimum if strict_min else number < minimum
    if below or number > maximum:
        operator = ">" if strict_min else ">="
        raise InvalidParameterError(f"'{name}' deve ser {operator} {minimum} e <= {maximum}, recebido {number}.")
    return number


def _check_choice(name: str, value: Any, choices: Sequence[str]) -> str:
    if value not in choices:
        raise InvalidParameterError(f"'{name}' deve ser um de {', '.join(choices)}; recebido {value!r}.")
    return str(value)


def normalize_texture_size(size: int | Sequence[int]) -> tuple[int, int]:
    """Normaliza a resolução de textura para ``(largura, altura)`` em pixels.

    Args:
        size: Inteiro (textura quadrada) ou par ``(largura, altura)``.

    Returns:
        Tupla ``(largura, altura)``.

    Raises:
        InvalidParameterError: Valor não inteiro, não positivo ou acima de 2**20.
    """
    if isinstance(size, bool):
        raise InvalidParameterError(f"Resolução de textura inválida: {size!r}.")
    if isinstance(size, int):
        side = _check_int("texture_size_px", size, 1, MAX_TEXTURE_SIZE_PX)
        return side, side
    try:
        width, height = size
    except (TypeError, ValueError):
        raise InvalidParameterError(
            f"Resolução de textura deve ser inteiro ou par (largura, altura); recebido {size!r}."
        ) from None
    return (
        _check_int("texture_size_px[0]", width, 1, MAX_TEXTURE_SIZE_PX),
        _check_int("texture_size_px[1]", height, 1, MAX_TEXTURE_SIZE_PX),
    )


# ---------------------------------------------------------------------------
# Estatísticas
# ---------------------------------------------------------------------------


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Percentil por interpolação linear (equivalente ao padrão do NumPy).

    Args:
        sorted_values: Valores finitos já ordenados de forma crescente.
        q: Percentil em ``[0, 100]``.

    Returns:
        O valor interpolado.

    Raises:
        InvalidParameterError: Sequência vazia ou ``q`` fora de ``[0, 100]``.
    """
    count = len(sorted_values)
    if count == 0:
        raise InvalidParameterError("Percentil indefinido para sequência vazia.")
    q = _check_float("q", q, minimum=0.0, maximum=100.0)
    position = (count - 1) * q / 100.0
    low = int(math.floor(position))
    high = min(low + 1, count - 1)
    fraction = position - low
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * fraction


@dataclass(frozen=True)
class DistributionStats:
    """Resumo estatístico determinístico de uma amostra de valores finitos.

    Attributes:
        count: Quantidade de valores finitos considerados.
        minimum: Menor valor (``None`` se ``count == 0``).
        maximum: Maior valor.
        mean: Média aritmética.
        median: Mediana.
        p05: Percentil 5.
        p95: Percentil 95.
        ignored_non_finite: Valores NaN/inf descartados antes do cálculo.
    """

    count: int = 0
    minimum: float | None = None
    maximum: float | None = None
    mean: float | None = None
    median: float | None = None
    p05: float | None = None
    p95: float | None = None
    ignored_non_finite: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serializa para tipos JSON."""
        return {
            "count": self.count,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "mean": self.mean,
            "median": self.median,
            "p05": self.p05,
            "p95": self.p95,
            "ignored_non_finite": self.ignored_non_finite,
        }


def describe_distribution(values: Iterable[float | None]) -> DistributionStats:
    """Calcula mínimo, mediana, p05, p95, máximo e média ignorando ``None`` e não finitos.

    Args:
        values: Valores numéricos; ``None`` (métrica indisponível) é descartado em silêncio e
            NaN/inf são contados em ``ignored_non_finite``.

    Returns:
        :class:`DistributionStats` (com ``count == 0`` e campos ``None`` se não houver dados).
    """
    clean: list[float] = []
    ignored = 0
    for value in values:
        if value is None:
            continue
        if math.isfinite(value):
            clean.append(float(value))
        else:
            ignored += 1
    if not clean:
        return DistributionStats(ignored_non_finite=ignored)
    clean.sort()
    return DistributionStats(
        count=len(clean),
        minimum=clean[0],
        maximum=clean[-1],
        mean=math.fsum(clean) / len(clean),
        median=percentile(clean, 50.0),
        p05=percentile(clean, 5.0),
        p95=percentile(clean, 95.0),
        ignored_non_finite=ignored,
    )


# ---------------------------------------------------------------------------
# Geometria base 2D/3D
# ---------------------------------------------------------------------------


def signed_polygon_area_2d(points: Sequence[Sequence[float]]) -> float:
    """Área com sinal (fórmula do cadarço, relativa ao primeiro ponto).

    Positiva para sentido anti-horário. Polígonos com menos de 3 pontos têm área 0.

    Args:
        points: Sequência de pares ``(x, y)``.

    Returns:
        Área com sinal.
    """
    count = len(points)
    if count < 3:
        return 0.0
    x0, y0 = points[0][0], points[0][1]
    px, py = points[1][0] - x0, points[1][1] - y0
    total = 0.0
    for index in range(2, count):
        qx, qy = points[index][0] - x0, points[index][1] - y0
        total += px * qy - py * qx
        px, py = qx, qy
    return total * 0.5


def polygon_area_2d(points: Sequence[Sequence[float]]) -> float:
    """Área absoluta de um polígono simples 2D (``|signed_polygon_area_2d|``)."""
    return abs(signed_polygon_area_2d(points))


def triangle_area_2d(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> float:
    """Área absoluta de um triângulo 2D."""
    return abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) * 0.5


def triangle_area_3d(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> float:
    """Área de um triângulo 3D (metade da norma do produto vetorial)."""
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    cx = uy * vz - uz * vy
    cy = uz * vx - ux * vz
    cz = ux * vy - uy * vx
    return math.sqrt(cx * cx + cy * cy + cz * cz) * 0.5


def polygon_vector_area_3d(points: Sequence[Sequence[float]]) -> Vec3:
    """Vetor de área (método de Newell) de um polígono 3D, relativo ao primeiro ponto.

    A norma é a área projetada no plano médio; a direção é a normal segundo o enrolamento.
    Estável para polígonos não planares e não convexos.

    Args:
        points: Sequência de ``(x, y, z)``.

    Returns:
        Vetor ``(x, y, z)`` (zero se houver menos de 3 pontos).
    """
    count = len(points)
    if count < 3:
        return (0.0, 0.0, 0.0)
    x0, y0, z0 = points[0][0], points[0][1], points[0][2]
    px, py, pz = points[1][0] - x0, points[1][1] - y0, points[1][2] - z0
    sx = sy = sz = 0.0
    for index in range(2, count):
        qx, qy, qz = points[index][0] - x0, points[index][1] - y0, points[index][2] - z0
        sx += py * qz - pz * qy
        sy += pz * qx - px * qz
        sz += px * qy - py * qx
        px, py, pz = qx, qy, qz
    return (sx * 0.5, sy * 0.5, sz * 0.5)


def polygon_area_3d(points: Sequence[Sequence[float]], *, method: Literal["newell", "triangulated"] = "newell") -> float:
    """Área de um polígono 3D.

    Args:
        points: Sequência de ``(x, y, z)``.
        method: ``"newell"`` (área projetada no plano médio; exata para polígonos planares) ou
            ``"triangulated"`` (soma das áreas dos triângulos da triangulação; coincide com a
            superfície efetivamente renderizada em polígonos não planares).

    Returns:
        Área não negativa.

    Raises:
        InvalidParameterError: ``method`` desconhecido.
    """
    if method == "newell":
        vx, vy, vz = polygon_vector_area_3d(points)
        return math.sqrt(vx * vx + vy * vy + vz * vz)
    if method == "triangulated":
        return math.fsum(
            triangle_area_3d(points[i], points[j], points[k]) for i, j, k in triangulate_polygon_3d(points)
        )
    raise InvalidParameterError(f"'method' deve ser 'newell' ou 'triangulated'; recebido {method!r}.")


def _extent_squared(points: Sequence[Sequence[float]]) -> float:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    extent = max(max(xs) - min(xs), max(ys) - min(ys))
    return extent * extent


def is_convex_polygon_2d(points: Sequence[Sequence[float]], *, tolerance: float = EPSILON) -> bool:
    """Indica se o polígono 2D é convexo e simples (sem auto-interseção por voltas múltiplas).

    Vértices colineares são tolerados; polígonos totalmente colineares ou com menos de 3
    pontos não são convexos.

    Args:
        points: Sequência de ``(x, y)``.
        tolerance: Tolerância relativa à extensão^2 do polígono para o produto vetorial.

    Returns:
        ``True`` se convexo.
    """
    count = len(points)
    if count < 3:
        return False
    tol = tolerance * _extent_squared(points)
    sign = 0
    for index in range(count):
        ax, ay = points[index][0], points[index][1]
        bx, by = points[(index + 1) % count][0], points[(index + 1) % count][1]
        cx, cy = points[(index + 2) % count][0], points[(index + 2) % count][1]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if cross > tol:
            current = 1
        elif cross < -tol:
            current = -1
        else:
            continue
        if sign == 0:
            sign = current
        elif current != sign:
            return False
    if sign == 0:
        return False
    if count > 4:
        # Distingue polígonos convexos de estrelas (volta total de 4*pi, 6*pi...).
        turning = 0.0
        for index in range(count):
            ax, ay = points[index][0], points[index][1]
            bx, by = points[(index + 1) % count][0], points[(index + 1) % count][1]
            cx, cy = points[(index + 2) % count][0], points[(index + 2) % count][1]
            e1x, e1y, e2x, e2y = bx - ax, by - ay, cx - bx, cy - by
            turning += math.atan2(e1x * e2y - e1y * e2x, e1x * e2x + e1y * e2y)
        if abs(abs(turning) - 2.0 * math.pi) > 1e-6:
            return False
    return True


def _fan(count: int) -> tuple[IndexTriangle, ...]:
    return tuple((0, index, index + 1) for index in range(1, count - 1))


def _cross_at(points: Sequence[Sequence[float]], a: int, b: int, c: int) -> float:
    pa, pb, pc = points[a], points[b], points[c]
    return (pb[0] - pa[0]) * (pc[1] - pb[1]) - (pb[1] - pa[1]) * (pc[0] - pb[0])


def _ear_clip(points: Sequence[Sequence[float]]) -> tuple[IndexTriangle, ...]:
    """*Ear clipping* O(n·r) com lista encadeada e conjunto de vértices reflexos.

    Robusto a vértices colineares/duplicados (removidos sem emitir triângulo) e a entradas
    auto-intersectantes (sempre progride: se não há orelha, corta o vértice mais convexo).
    Polígonos de área ~0 caem para o leque.
    """
    count = len(points)
    area = signed_polygon_area_2d(points)
    scale = _extent_squared(points)
    if scale <= 0.0 or abs(area) <= EPSILON * scale:
        return _fan(count)
    sign = 1.0 if area > 0.0 else -1.0
    tol = EPSILON * scale
    prev = [(index - 1) % count for index in range(count)]
    nxt = [(index + 1) % count for index in range(count)]

    def turn(vertex: int) -> float:
        return sign * _cross_at(points, prev[vertex], vertex, nxt[vertex])

    reflex = {vertex for vertex in range(count) if turn(vertex) < -tol}
    triangles: list[IndexTriangle] = []

    def refresh(vertex: int) -> None:
        if turn(vertex) < -tol:
            reflex.add(vertex)
        else:
            reflex.discard(vertex)

    def remove(vertex: int) -> None:
        before, after = prev[vertex], nxt[vertex]
        nxt[before] = after
        prev[after] = before
        reflex.discard(vertex)
        refresh(before)
        refresh(after)

    def is_ear(vertex: int) -> bool:
        a, c = prev[vertex], nxt[vertex]
        pa, pb, pc = points[a], points[vertex], points[c]
        for other in reflex:
            if other == a or other == vertex or other == c:
                continue
            po = points[other]
            if (po[0] == pa[0] and po[1] == pa[1]) or (po[0] == pb[0] and po[1] == pb[1]) or (po[0] == pc[0] and po[1] == pc[1]):
                continue
            s1 = sign * ((pb[0] - pa[0]) * (po[1] - pa[1]) - (pb[1] - pa[1]) * (po[0] - pa[0]))
            s2 = sign * ((pc[0] - pb[0]) * (po[1] - pb[1]) - (pc[1] - pb[1]) * (po[0] - pb[0]))
            s3 = sign * ((pa[0] - pc[0]) * (po[1] - pc[1]) - (pa[1] - pc[1]) * (po[0] - pc[0]))
            if s1 >= -tol and s2 >= -tol and s3 >= -tol:
                return False
        return True

    remaining = count
    current = 0
    while remaining > 3:
        clipped = False
        best_vertex = current
        best_turn = -math.inf
        vertex = current
        for _ in range(remaining):
            value = turn(vertex)
            if abs(value) <= tol:
                before = prev[vertex]
                remove(vertex)
                remaining -= 1
                current = before
                clipped = True
                break
            if value > tol and is_ear(vertex):
                triangles.append((prev[vertex], vertex, nxt[vertex]))
                before = prev[vertex]
                remove(vertex)
                remaining -= 1
                current = before
                clipped = True
                break
            if value > best_turn:
                best_turn = value
                best_vertex = vertex
            vertex = nxt[vertex]
        if clipped:
            continue
        # Sem orelha válida (entrada auto-intersectante): corta o vértice mais convexo.
        if best_turn > tol:
            triangles.append((prev[best_vertex], best_vertex, nxt[best_vertex]))
        before = prev[best_vertex]
        remove(best_vertex)
        remaining -= 1
        current = before
    if remaining == 3:
        a = current
        b = nxt[a]
        c = nxt[b]
        if abs(_cross_at(points, a, b, c)) > tol:
            triangles.append((a, b, c))
    return tuple(triangles)


def triangulate_polygon_2d(
    points: Sequence[Sequence[float]], *, method: TriangulationMethod = "auto"
) -> tuple[IndexTriangle, ...]:
    """Triangula um polígono 2D preservando o enrolamento dos vértices.

    Args:
        points: Sequência de ``(x, y)``.
        method: ``"fan"`` (leque a partir do vértice 0; correto só para convexos),
            ``"ear"`` (*ear clipping*; qualquer polígono simples) ou ``"auto"`` (leque se
            convexo, senão *ear clipping*).

    Returns:
        Triplas de índices de ``points``. Vazio se houver menos de 3 pontos.

    Raises:
        InvalidParameterError: ``method`` desconhecido.
    """
    _check_choice("method", method, TRIANGULATION_METHODS)
    count = len(points)
    if count < 3:
        return ()
    if count == 3:
        return ((0, 1, 2),)
    if method == "fan":
        return _fan(count)
    if method == "ear":
        return _ear_clip(points)
    return _fan(count) if is_convex_polygon_2d(points) else _ear_clip(points)


def triangulate_polygon_3d(
    points: Sequence[Sequence[float]], *, method: TriangulationMethod = "auto"
) -> tuple[IndexTriangle, ...]:
    """Triangula um polígono 3D (planar ou quase) projetando-o no plano de Newell.

    Args:
        points: Sequência de ``(x, y, z)``.
        method: Ver :func:`triangulate_polygon_2d`.

    Returns:
        Triplas de índices de ``points``; leque se a normal for degenerada.

    Raises:
        InvalidParameterError: ``method`` desconhecido.
    """
    _check_choice("method", method, TRIANGULATION_METHODS)
    count = len(points)
    if count < 3:
        return ()
    if count == 3:
        return ((0, 1, 2),)
    if method == "fan":
        return _fan(count)
    nx, ny, nz = polygon_vector_area_3d(points)
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length <= 0.0:
        return _fan(count)
    nx, ny, nz = nx / length, ny / length, nz / length
    # Eixo auxiliar menos alinhado com a normal para obter uma base ortonormal estável.
    if abs(nx) <= abs(ny) and abs(nx) <= abs(nz):
        ax, ay, az = 1.0, 0.0, 0.0
    elif abs(ny) <= abs(nz):
        ax, ay, az = 0.0, 1.0, 0.0
    else:
        ax, ay, az = 0.0, 0.0, 1.0
    ux, uy, uz = ny * az - nz * ay, nz * ax - nx * az, nx * ay - ny * ax
    ulen = math.sqrt(ux * ux + uy * uy + uz * uz)
    ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
    vx, vy, vz = ny * uz - nz * uy, nz * ux - nx * uz, nx * uy - ny * ux
    projected = [
        (p[0] * ux + p[1] * uy + p[2] * uz, p[0] * vx + p[1] * vy + p[2] * vz) for p in points
    ]
    return triangulate_polygon_2d(projected, method=method)


def polygon_corner_angles(points: Sequence[Sequence[float]]) -> tuple[float | None, ...]:
    """Ângulos internos (radianos, não orientados, em ``[0, pi]``) de cada canto.

    Aceita pontos 2D ou 3D. Cantos com aresta de comprimento ~0 retornam ``None``.

    Args:
        points: Sequência de ``(x, y)`` ou ``(x, y, z)``.

    Returns:
        Um ângulo por vértice, na ordem de ``points``.
    """
    count = len(points)
    if count < 3:
        return tuple(None for _ in points)
    angles: list[float | None] = []
    three_d = len(points[0]) >= 3
    for index in range(count):
        prev = points[index - 1]
        cur = points[index]
        nxt = points[(index + 1) % count]
        if three_d:
            ax, ay, az = prev[0] - cur[0], prev[1] - cur[1], prev[2] - cur[2]
            bx, by, bz = nxt[0] - cur[0], nxt[1] - cur[1], nxt[2] - cur[2]
            cx = ay * bz - az * by
            cy = az * bx - ax * bz
            cz = ax * by - ay * bx
            cross = math.sqrt(cx * cx + cy * cy + cz * cz)
            dot = ax * bx + ay * by + az * bz
            norm_a = ax * ax + ay * ay + az * az
            norm_b = bx * bx + by * by + bz * bz
        else:
            ax, ay = prev[0] - cur[0], prev[1] - cur[1]
            bx, by = nxt[0] - cur[0], nxt[1] - cur[1]
            cross = abs(ax * by - ay * bx)
            dot = ax * bx + ay * by
            norm_a = ax * ax + ay * ay
            norm_b = bx * bx + by * by
        if norm_a <= 0.0 or norm_b <= 0.0:
            angles.append(None)
        else:
            angles.append(math.atan2(cross, dot))
    return tuple(angles)


# ---------------------------------------------------------------------------
# Recorte e interseção de triângulos (SAT + Sutherland-Hodgman)
# ---------------------------------------------------------------------------


def _clip_halfplane(polygon: list[Point2], nx: float, ny: float, offset: float) -> list[Point2]:
    """Mantém a parte de ``polygon`` com ``nx*x + ny*y <= offset`` (Sutherland-Hodgman)."""
    result: list[Point2] = []
    count = len(polygon)
    for index in range(count):
        px, py = polygon[index]
        qx, qy = polygon[(index + 1) % count]
        dp = nx * px + ny * py - offset
        dq = nx * qx + ny * qy - offset
        if dp <= 0.0:
            result.append((px, py))
        if (dp < 0.0 < dq) or (dq < 0.0 < dp):
            t = dp / (dp - dq)
            result.append((px + (qx - px) * t, py + (qy - py) * t))
    return result


def _polygon_area_abs(polygon: Sequence[Sequence[float]]) -> float:
    return abs(signed_polygon_area_2d(polygon))


def _clip_to_rect(polygon: list[Point2], x0: float, y0: float, x1: float, y1: float) -> list[Point2]:
    for nx, ny, offset in ((1.0, 0.0, x1), (-1.0, 0.0, -x0), (0.0, 1.0, y1), (0.0, -1.0, -y0)):
        if not polygon:
            break
        polygon = _clip_halfplane(polygon, nx, ny, offset)
    return polygon


def _ccw(tri: Triangle2D) -> Triangle2D:
    (ax, ay), (bx, by), (cx, cy) = tri
    if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0.0:
        return (tri[0], tri[2], tri[1])
    return tri


def _edge_axes(tri: Triangle2D) -> tuple[tuple[float, float, float], ...] | None:
    """Normais externas unitárias ``(nx, ny, n·p)`` das arestas de um triângulo CCW."""
    axes = []
    for index in range(3):
        px, py = tri[index]
        qx, qy = tri[(index + 1) % 3]
        ex, ey = qx - px, qy - py
        length = math.hypot(ex, ey)
        if length <= 0.0:
            return None
        nx, ny = ey / length, -ex / length
        axes.append((nx, ny, nx * px + ny * py))
    return tuple(axes)


def _sat_penetrates(
    a_axes: tuple[tuple[float, float, float], ...],
    a_verts: tuple[float, ...],
    b_axes: tuple[tuple[float, float, float], ...],
    b_verts: tuple[float, ...],
    eps: float,
) -> bool:
    """Teste SAT: ``True`` se a penetração excede ``eps`` em todos os 6 eixos de aresta."""
    x0, y0, x1, y1, x2, y2 = b_verts
    for nx, ny, offset in a_axes:
        if min(nx * x0 + ny * y0, nx * x1 + ny * y1, nx * x2 + ny * y2) >= offset - eps:
            return False
    x0, y0, x1, y1, x2, y2 = a_verts
    for nx, ny, offset in b_axes:
        if min(nx * x0 + ny * y0, nx * x1 + ny * y1, nx * x2 + ny * y2) >= offset - eps:
            return False
    return True


def triangle_intersection_area(first: Triangle2D, second: Triangle2D) -> float:
    """Área exata da interseção de dois triângulos 2D (qualquer orientação).

    Args:
        first: Três pontos ``(x, y)``.
        second: Três pontos ``(x, y)``.

    Returns:
        Área da interseção (0 se disjuntos, apenas tangentes ou degenerados).
    """
    a = _ccw(first)
    b = _ccw(second)
    axes = _edge_axes(a)
    if axes is None or _edge_axes(b) is None:
        return 0.0
    polygon: list[Point2] = [(float(x), float(y)) for x, y in b]
    for nx, ny, offset in axes:
        polygon = _clip_halfplane(polygon, nx, ny, offset)
        if not polygon:
            return 0.0
    return _polygon_area_abs(polygon)


def triangles_overlap(first: Triangle2D, second: Triangle2D, *, tolerance: float = OVERLAP_TOLERANCE) -> bool:
    """Indica se dois triângulos 2D se sobrepõem com área (SAT com penetração > ``tolerance``).

    Triângulos apenas tangentes (aresta/vértice compartilhado) ou degenerados não se
    sobrepõem.

    Args:
        first: Três pontos ``(x, y)``.
        second: Três pontos ``(x, y)``.
        tolerance: Penetração mínima, em unidades UV, em todos os eixos.

    Returns:
        ``True`` se há sobreposição.

    Raises:
        InvalidParameterError: ``tolerance`` negativa ou não finita.
    """
    eps = _check_float("tolerance", tolerance, minimum=0.0)
    a = _ccw(first)
    b = _ccw(second)
    a_axes, b_axes = _edge_axes(a), _edge_axes(b)
    if a_axes is None or b_axes is None:
        return False
    a_verts = (a[0][0], a[0][1], a[1][0], a[1][1], a[2][0], a[2][1])
    b_verts = (b[0][0], b[0][1], b[1][0], b[1][1], b[2][0], b[2][1])
    return _sat_penetrates(a_axes, a_verts, b_axes, b_verts, eps)


# ---------------------------------------------------------------------------
# Malha UV
# ---------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class UVMesh:
    """Malha de entrada para os cálculos de UV (loops, faces e posições opcionais).

    Attributes:
        loop_uvs: Uma ``(u, v)`` por loop.
        faces: Por face, a tupla de índices de loop (ordem do enrolamento).
        loop_vertices: Índice do vértice de malha de cada loop (opcional; melhora a detecção
            de ilhas e é exigido junto com ``positions``).
        positions: Posições 3D por vértice (opcional; exigidas por texel density e distorção).

    Raises:
        InvalidGeometryError: Índices fora da faixa, comprimentos incompatíveis, UVs que não
            são pares numéricos, ``positions`` sem ``loop_vertices``.
    """

    loop_uvs: tuple[UV, ...]
    faces: tuple[tuple[int, ...], ...]
    loop_vertices: tuple[int, ...] | None = None
    positions: tuple[Vec3, ...] | None = None

    def __post_init__(self) -> None:
        try:
            uvs = tuple((float(uv[0]), float(uv[1])) for uv in self.loop_uvs)
            faces = tuple(tuple(int(loop) for loop in face) for face in self.faces)
        except (TypeError, ValueError, IndexError) as exc:
            raise InvalidGeometryError(f"UVs ou faces com formato inválido ({exc}).") from None
        loop_count = len(uvs)
        for face_index, face in enumerate(faces):
            for loop in face:
                if not 0 <= loop < loop_count:
                    raise InvalidGeometryError(
                        f"Face {face_index} referencia o loop {loop}, fora de 0..{loop_count - 1}."
                    )
        loop_vertices = self.loop_vertices
        positions = self.positions
        if loop_vertices is not None:
            try:
                loop_vertices = tuple(int(vertex) for vertex in loop_vertices)
            except (TypeError, ValueError):
                raise InvalidGeometryError("'loop_vertices' deve conter inteiros.") from None
            if len(loop_vertices) != loop_count:
                raise InvalidGeometryError(
                    f"'loop_vertices' tem {len(loop_vertices)} itens, mas há {loop_count} loops de UV."
                )
        if positions is not None:
            if loop_vertices is None:
                raise InvalidGeometryError("'positions' exige 'loop_vertices' para mapear loops a vértices.")
            try:
                positions = tuple((float(p[0]), float(p[1]), float(p[2])) for p in positions)
            except (TypeError, ValueError, IndexError) as exc:
                raise InvalidGeometryError(f"Posições 3D com formato inválido ({exc}).") from None
            vertex_count = len(positions)
            for vertex in loop_vertices:
                if not 0 <= vertex < vertex_count:
                    raise InvalidGeometryError(
                        f"Loop referencia o vértice {vertex}, fora de 0..{vertex_count - 1}."
                    )
        object.__setattr__(self, "loop_uvs", uvs)
        object.__setattr__(self, "faces", faces)
        object.__setattr__(self, "loop_vertices", loop_vertices)
        object.__setattr__(self, "positions", positions)

    @property
    def face_count(self) -> int:
        """Número de faces."""
        return len(self.faces)

    @property
    def loop_count(self) -> int:
        """Número de loops."""
        return len(self.loop_uvs)

    @property
    def has_positions(self) -> bool:
        """Indica se há posições 3D (necessárias para texel density e distorção)."""
        return self.positions is not None

    @classmethod
    def from_flat(
        cls,
        *,
        loop_uv: Sequence[float],
        loop_start: Sequence[int],
        loop_total: Sequence[int],
        loop_vertex_index: Sequence[int] | None = None,
        vertex_co: Sequence[float] | None = None,
    ) -> UVMesh:
        """Constrói a partir de arrays planos no formato de ``foreach_get`` do Blender.

        Args:
            loop_uv: ``u0, v0, u1, v1, ...`` (um par por loop).
            loop_start: ``Polygon.loop_start`` de cada face.
            loop_total: ``Polygon.loop_total`` de cada face.
            loop_vertex_index: ``Loop.vertex_index`` de cada loop (opcional).
            vertex_co: ``x0, y0, z0, ...`` (opcional; exige ``loop_vertex_index``).

        Returns:
            A :class:`UVMesh` validada.

        Raises:
            InvalidGeometryError: Tamanhos inconsistentes ou índices fora da faixa.
        """
        if len(loop_uv) % 2:
            raise InvalidGeometryError("'loop_uv' deve ter número par de valores (pares u, v).")
        if len(loop_start) != len(loop_total):
            raise InvalidGeometryError("'loop_start' e 'loop_total' devem ter o mesmo tamanho.")
        uvs = tuple(zip(loop_uv[0::2], loop_uv[1::2]))
        faces = tuple(tuple(range(int(start), int(start) + int(total))) for start, total in zip(loop_start, loop_total))
        positions: tuple[Vec3, ...] | None = None
        if vertex_co is not None:
            if len(vertex_co) % 3:
                raise InvalidGeometryError("'vertex_co' deve ter múltiplo de 3 valores (x, y, z).")
            positions = tuple(zip(vertex_co[0::3], vertex_co[1::3], vertex_co[2::3]))
        return cls(
            loop_uvs=uvs,
            faces=faces,
            loop_vertices=tuple(loop_vertex_index) if loop_vertex_index is not None else None,
            positions=positions,
        )

    @classmethod
    def from_faces(
        cls,
        face_uvs: Sequence[Sequence[Sequence[float]]],
        *,
        face_vertices: Sequence[Sequence[int]] | None = None,
        positions: Sequence[Sequence[float]] | None = None,
    ) -> UVMesh:
        """Constrói a partir de listas por face (útil em testes e ferramentas).

        Args:
            face_uvs: Por face, a lista de ``(u, v)`` de seus cantos.
            face_vertices: Por face, os índices de vértice de cada canto (opcional).
            positions: Posições 3D por vértice (exige ``face_vertices``).

        Returns:
            A :class:`UVMesh` validada.

        Raises:
            InvalidGeometryError: Quantidade de cantos diferente entre UVs e vértices.
        """
        uvs: list[UV] = []
        faces: list[tuple[int, ...]] = []
        for face in face_uvs:
            start = len(uvs)
            uvs.extend((uv[0], uv[1]) for uv in face)
            faces.append(tuple(range(start, len(uvs))))
        loop_vertices: list[int] | None = None
        if face_vertices is not None:
            if len(face_vertices) != len(face_uvs):
                raise InvalidGeometryError("'face_vertices' deve ter uma entrada por face.")
            loop_vertices = []
            for index, (face, vertices) in enumerate(zip(face_uvs, face_vertices)):
                if len(face) != len(vertices):
                    raise InvalidGeometryError(
                        f"Face {index}: {len(face)} UVs, mas {len(vertices)} vértices."
                    )
                loop_vertices.extend(vertices)
        return cls(
            loop_uvs=tuple(uvs),
            faces=tuple(faces),
            loop_vertices=tuple(loop_vertices) if loop_vertices is not None else None,
            positions=tuple(tuple(p) for p in positions) if positions is not None else None,  # type: ignore[misc]
        )


def _quad_triangles_3d(points: Sequence[Sequence[float]]) -> tuple[IndexTriangle, ...]:
    """Triangula um quad 3D: menor diagonal se convexo, *ear clipping* caso contrário."""
    p0, p1, p2, p3 = points
    d1x, d1y, d1z = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
    d2x, d2y, d2z = p3[0] - p1[0], p3[1] - p1[1], p3[2] - p1[2]
    nx = d1y * d2z - d1z * d2y
    ny = d1z * d2x - d1x * d2z
    nz = d1x * d2y - d1y * d2x
    nn = nx * nx + ny * ny + nz * nz
    if nn <= 0.0:
        return ((0, 1, 2), (0, 2, 3))
    corners = (p0, p1, p2, p3)
    for index in range(4):
        a, b, c = corners[index], corners[(index + 1) % 4], corners[(index + 2) % 4]
        e1x, e1y, e1z = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        e2x, e2y, e2z = c[0] - b[0], c[1] - b[1], c[2] - b[2]
        cx = e1y * e2z - e1z * e2y
        cy = e1z * e2x - e1x * e2z
        cz = e1x * e2y - e1y * e2x
        along = cx * nx + cy * ny + cz * nz
        if along < 0.0 and along * along > 1e-18 * nn * (cx * cx + cy * cy + cz * cz):
            return triangulate_polygon_3d(points, method="ear")
    if d1x * d1x + d1y * d1y + d1z * d1z <= d2x * d2x + d2y * d2y + d2z * d2z:
        return ((0, 1, 2), (0, 2, 3))
    return ((0, 1, 3), (1, 2, 3))


def triangulate_mesh(mesh: UVMesh, *, prefer_surface: bool = True) -> tuple[tuple[IndexTriangle, ...], ...]:
    """Triangula todas as faces, retornando triplas de **índices de loop**.

    A triangulação usa a geometria 3D quando ``mesh`` tem posições e ``prefer_surface`` é
    verdadeiro (é a que a GPU desenha); caso contrário usa o contorno em UV. Triângulos e
    quads convexos não precisam de projeção (quads usam a menor diagonal).

    Args:
        mesh: Malha de entrada.
        prefer_surface: Triangular pela superfície 3D quando disponível.

    Returns:
        Uma tupla de triângulos por face; vazia para faces com menos de 3 loops ou com
        coordenadas não finitas.
    """
    uvs = mesh.loop_uvs
    use_surface = prefer_surface and mesh.positions is not None
    finite_uv = [math.isfinite(u) and math.isfinite(v) for u, v in uvs]
    positions = mesh.positions
    loop_vertices = mesh.loop_vertices
    finite_position: list[bool] = []
    if use_surface and positions is not None:
        finite_position = [math.isfinite(x) and math.isfinite(y) and math.isfinite(z) for x, y, z in positions]
    result: list[tuple[IndexTriangle, ...]] = []
    for face in mesh.faces:
        count = len(face)
        if count < 3:
            result.append(())
            continue
        if not all(finite_uv[loop] for loop in face):
            result.append(())
            continue
        if use_surface and positions is not None and loop_vertices is not None:
            if not all(finite_position[loop_vertices[loop]] for loop in face):
                result.append(())
                continue
        if count == 3:
            result.append(((face[0], face[1], face[2]),))
            continue
        if use_surface and positions is not None and loop_vertices is not None:
            points3 = [positions[loop_vertices[loop]] for loop in face]
            indices = _quad_triangles_3d(points3) if count == 4 else triangulate_polygon_3d(points3)
        else:
            indices = triangulate_polygon_2d([uvs[loop] for loop in face])
        result.append(tuple((face[i], face[j], face[k]) for i, j, k in indices))
    return tuple(result)


def uv_face_triangles(
    mesh: UVMesh, triangles: Sequence[Sequence[IndexTriangle]] | None = None
) -> list[tuple[Triangle2D, ...]]:
    """Converte a triangulação por loops em triângulos de coordenadas UV, por face.

    Args:
        mesh: Malha de entrada.
        triangles: Triangulação já calculada por :func:`triangulate_mesh` (reuso); se
            ``None``, é calculada.

    Returns:
        Para cada face, a tupla de triângulos ``((u, v), (u, v), (u, v))``.

    Raises:
        InvalidGeometryError: ``triangles`` com tamanho diferente do número de faces.
    """
    tris = _ensure_triangles(mesh, triangles)
    uvs = mesh.loop_uvs
    return [tuple((uvs[a], uvs[b], uvs[c]) for a, b, c in face) for face in tris]


def _ensure_triangles(
    mesh: UVMesh, triangles: Sequence[Sequence[IndexTriangle]] | None
) -> Sequence[Sequence[IndexTriangle]]:
    if triangles is None:
        return triangulate_mesh(mesh)
    if len(triangles) != mesh.face_count:
        raise InvalidGeometryError(
            f"'triangles' tem {len(triangles)} faces, mas a malha tem {mesh.face_count}."
        )
    return triangles


def _require_positions(mesh: UVMesh, what: str) -> tuple[Sequence[Vec3], Sequence[int]]:
    if mesh.positions is None or mesh.loop_vertices is None:
        raise InvalidGeometryError(f"{what} exige posições 3D (UVMesh.positions e loop_vertices).")
    return mesh.positions, mesh.loop_vertices


def _face_areas(
    mesh: UVMesh, triangles: Sequence[Sequence[IndexTriangle]], *, with_surface: bool
) -> tuple[list[float], list[float], list[float]]:
    """Áreas por face: UV absoluta, UV com sinal e superfície 3D (soma dos triângulos)."""
    uvs = mesh.loop_uvs
    uv_abs: list[float] = []
    uv_signed: list[float] = []
    surface: list[float] = []
    positions = mesh.positions
    loop_vertices = mesh.loop_vertices
    for face_tris in triangles:
        absolute = signed_total = surf = 0.0
        for a, b, c in face_tris:
            (ax, ay), (bx, by), (cx, cy) = uvs[a], uvs[b], uvs[c]
            value = ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) * 0.5
            signed_total += value
            absolute += abs(value)
            if with_surface and positions is not None and loop_vertices is not None:
                surf += triangle_area_3d(positions[loop_vertices[a]], positions[loop_vertices[b]], positions[loop_vertices[c]])
        uv_abs.append(absolute)
        uv_signed.append(signed_total)
        surface.append(surf)
    return uv_abs, uv_signed, surface


# ---------------------------------------------------------------------------
# Texel density
# ---------------------------------------------------------------------------


def texel_density_px_per_m(
    uv_area: float,
    surface_area: float,
    texture_size_px: int | Sequence[int] = DEFAULT_TEXTURE_SIZE_PX,
    *,
    unit_scale: float = 1.0,
) -> float | None:
    """Texel density em pixels por metro: ``sqrt(uv_area * W * H / (surface_area * escala^2))``.

    Args:
        uv_area: Área no espaço UV (UV^2).
        surface_area: Área 3D em unidades Blender^2.
        texture_size_px: Resolução (inteiro ou ``(largura, altura)``).
        unit_scale: Metros por unidade Blender.

    Returns:
        Densidade em px/m, ou ``None`` se a área de superfície não for positiva ou ``uv_area``
        for negativa/não finita.

    Raises:
        InvalidParameterError: Resolução ou ``unit_scale`` inválidos.
    """
    width, height = normalize_texture_size(texture_size_px)
    scale = _check_float("unit_scale", unit_scale, minimum=0.0, strict_min=True)
    if not (math.isfinite(uv_area) and math.isfinite(surface_area)) or uv_area < 0.0 or surface_area <= 0.0:
        return None
    return math.sqrt(uv_area * width * height / (surface_area * scale * scale))


@dataclass(frozen=True)
class TexelDensityResult:
    """Resultado da análise de texel density.

    Attributes:
        texture_width_px: Largura de referência.
        texture_height_px: Altura de referência.
        unit_scale: Metros por unidade Blender usados.
        average_px_per_m: Densidade global ``sqrt(Σ uv · W·H / Σ superfície)`` das faces
            válidas (``None`` se não houver nenhuma).
        face_px_per_m: Densidade por face (``None`` para faces inválidas ou degeneradas).
        face_stats: Estatísticas (mínimo/mediana/p95...) das densidades por face.
        island_stats: Estatísticas das densidades por ilha (vazias sem ``island_of_face``).
        valid_face_count: Faces com ambas as áreas positivas.
        zero_uv_area_face_count: Faces com área UV ~0 e superfície positiva (UV colapsada).
        zero_surface_area_face_count: Faces com superfície ~0 (geometria degenerada).
        skipped_face_count: Faces sem triângulos (menos de 3 loops ou coordenadas não finitas).
        total_uv_area: Soma das áreas UV das faces válidas.
        total_surface_area: Soma das superfícies das faces válidas (unidades Blender^2).
    """

    texture_width_px: int
    texture_height_px: int
    unit_scale: float
    average_px_per_m: float | None
    face_px_per_m: tuple[float | None, ...]
    face_stats: DistributionStats
    island_stats: DistributionStats
    valid_face_count: int
    zero_uv_area_face_count: int
    zero_surface_area_face_count: int
    skipped_face_count: int
    total_uv_area: float
    total_surface_area: float

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resumo (sem o vetor por face) para tipos JSON."""
        return {
            "texture_width_px": self.texture_width_px,
            "texture_height_px": self.texture_height_px,
            "unit_scale": self.unit_scale,
            "average_px_per_m": self.average_px_per_m,
            "face_stats": self.face_stats.to_dict(),
            "island_stats": self.island_stats.to_dict(),
            "valid_face_count": self.valid_face_count,
            "zero_uv_area_face_count": self.zero_uv_area_face_count,
            "zero_surface_area_face_count": self.zero_surface_area_face_count,
            "skipped_face_count": self.skipped_face_count,
            "total_uv_area": self.total_uv_area,
            "total_surface_area": self.total_surface_area,
        }


def compute_texel_density(
    mesh: UVMesh,
    *,
    texture_size_px: int | Sequence[int] = DEFAULT_TEXTURE_SIZE_PX,
    unit_scale: float = 1.0,
    triangles: Sequence[Sequence[IndexTriangle]] | None = None,
    min_area: float = MIN_AREA,
    island_of_face: Sequence[int] | None = None,
) -> TexelDensityResult:
    """Calcula a texel density por face, global e (opcionalmente) por ilha.

    Args:
        mesh: Malha com posições 3D.
        texture_size_px: Resolução de referência (inteiro ou ``(largura, altura)``).
        unit_scale: Metros por unidade Blender (``> 0``).
        triangles: Triangulação reutilizável de :func:`triangulate_mesh`.
        min_area: Área mínima (UV^2 / unidades^2) para considerar a face não degenerada.
        island_of_face: Ilha de cada face (de :func:`compute_islands`) para estatísticas por ilha.

    Returns:
        :class:`TexelDensityResult`.

    Raises:
        InvalidGeometryError: Malha sem posições, ou ``triangles``/``island_of_face`` com
            tamanho incompatível.
        InvalidParameterError: Parâmetros fora do domínio.
    """
    width, height = normalize_texture_size(texture_size_px)
    scale = _check_float("unit_scale", unit_scale, minimum=0.0, strict_min=True)
    floor_area = _check_float("min_area", min_area, minimum=0.0)
    _require_positions(mesh, "Texel density")
    tris = _ensure_triangles(mesh, triangles)
    if island_of_face is not None and len(island_of_face) != mesh.face_count:
        raise InvalidGeometryError(
            f"'island_of_face' tem {len(island_of_face)} itens, mas a malha tem {mesh.face_count} faces."
        )
    uv_abs, _signed, surface = _face_areas(mesh, tris, with_surface=True)
    pixel_area = float(width) * float(height)
    scale2 = scale * scale
    densities: list[float | None] = []
    valid = zero_uv = zero_surface = skipped = 0
    total_uv = total_surface = 0.0
    island_uv: dict[int, float] = {}
    island_surface: dict[int, float] = {}
    for face_index, face_tris in enumerate(tris):
        if not face_tris:
            skipped += 1
            densities.append(None)
            continue
        uv_area, surf = uv_abs[face_index], surface[face_index]
        if surf <= floor_area:
            zero_surface += 1
            densities.append(None)
            continue
        if uv_area <= floor_area:
            zero_uv += 1
            densities.append(None)
            continue
        valid += 1
        total_uv += uv_area
        total_surface += surf
        densities.append(math.sqrt(uv_area * pixel_area / (surf * scale2)))
        if island_of_face is not None:
            island = island_of_face[face_index]
            island_uv[island] = island_uv.get(island, 0.0) + uv_area
            island_surface[island] = island_surface.get(island, 0.0) + surf
    average = math.sqrt(total_uv * pixel_area / (total_surface * scale2)) if total_surface > 0.0 else None
    island_values = [
        math.sqrt(island_uv[key] * pixel_area / (island_surface[key] * scale2)) for key in sorted(island_uv)
    ]
    return TexelDensityResult(
        texture_width_px=width,
        texture_height_px=height,
        unit_scale=scale,
        average_px_per_m=average,
        face_px_per_m=tuple(densities),
        face_stats=describe_distribution(densities),
        island_stats=describe_distribution(island_values),
        valid_face_count=valid,
        zero_uv_area_face_count=zero_uv,
        zero_surface_area_face_count=zero_surface,
        skipped_face_count=skipped,
        total_uv_area=total_uv,
        total_surface_area=total_surface,
    )


# ---------------------------------------------------------------------------
# UDIM
# ---------------------------------------------------------------------------


def udim_tile_index(u: float, v: float) -> Tile:
    """Tile inteiro ``(coluna, linha)`` que contém o ponto UV ``(u, v)``.

    Args:
        u: Coordenada U finita.
        v: Coordenada V finita.

    Returns:
        ``(floor(u), floor(v))``.

    Raises:
        InvalidParameterError: Coordenadas não finitas.
    """
    if not (math.isfinite(u) and math.isfinite(v)):
        raise InvalidParameterError(f"Coordenadas UV não finitas: ({u!r}, {v!r}).")
    return (math.floor(u), math.floor(v))


def udim_number(tile: Tile) -> int | None:
    """Número UDIM (``1001 + u + 10 * v``) de um tile, ou ``None`` se estiver fora da grade válida."""
    column, row = tile
    if 0 <= column < UDIM_TILES_PER_ROW and 0 <= row < UDIM_MAX_ROWS:
        return UDIM_BASE + column + UDIM_TILES_PER_ROW * row
    return None


def udim_tile_from_number(number: int) -> Tile:
    """Tile ``(coluna, linha)`` correspondente a um número UDIM.

    Args:
        number: Número UDIM (>= 1001).

    Returns:
        ``(coluna, linha)``.

    Raises:
        InvalidParameterError: Número fora da grade UDIM suportada.
    """
    if isinstance(number, bool) or not isinstance(number, int):
        raise InvalidParameterError(f"Número UDIM deve ser inteiro, recebido {number!r}.")
    offset = number - UDIM_BASE
    row, column = divmod(offset, UDIM_TILES_PER_ROW)
    if offset < 0 or row >= UDIM_MAX_ROWS:
        raise InvalidParameterError(
            f"Número UDIM {number} fora de {UDIM_BASE}..{UDIM_BASE + UDIM_TILES_PER_ROW * UDIM_MAX_ROWS - 1}."
        )
    return (column, row)


# ---------------------------------------------------------------------------
# Overlap por rasterização
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RasterOverlapResult:
    """Resultado do overlap por rasterização.

    Attributes:
        resolution: Células por lado de tile.
        udim: Se cada tile UDIM foi rasterizado separadamente (senão só o tile 0,0).
        face_count: Faces processadas.
        covered_cells: Células cobertas por pelo menos uma face.
        overlapped_cells: Células cobertas por duas ou mais faces distintas.
        overlap_ratio: ``overlapped_cells / covered_cells`` (fração da área coberta que está
            sobreposta; 0 se nada coberto).
        covered_area: Área coberta em UV^2.
        overlapped_area: Área sobreposta em UV^2.
        tiles: Tiles com alguma cobertura (ordenados).
    """

    resolution: int
    udim: bool
    face_count: int
    covered_cells: int
    overlapped_cells: int
    overlap_ratio: float
    covered_area: float
    overlapped_area: float
    tiles: tuple[Tile, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serializa para tipos JSON (tiles como números UDIM quando válidos)."""
        return {
            "method": "raster",
            "resolution": self.resolution,
            "udim": self.udim,
            "face_count": self.face_count,
            "covered_cells": self.covered_cells,
            "overlapped_cells": self.overlapped_cells,
            "overlap_ratio": self.overlap_ratio,
            "covered_area": self.covered_area,
            "overlapped_area": self.overlapped_area,
            "tiles": [udim_number(tile) or list(tile) for tile in self.tiles],
        }


def _triangle_spans(tri: Triangle2D, res: int, udim: bool) -> Iterator[tuple[int, int, int, int]]:
    """Gera ``(tile_u, tile_v, linha, máscara)`` das células cujo centro está no triângulo.

    Regra semiaberta (``[x_esq, x_dir)``, ``[y_baixo, y_cima)``): triângulos vizinhos não
    contam a mesma célula duas vezes nem deixam frestas.
    """
    (ax, ay), (bx, by), (cx, cy) = tri
    minx, maxx = min(ax, bx, cx), max(ax, bx, cx)
    miny, maxy = min(ay, by, cy), max(ay, by, cy)
    if not (math.isfinite(minx) and math.isfinite(maxx) and math.isfinite(miny) and math.isfinite(maxy)):
        return
    if udim:
        if maxx <= 0.0 or maxy <= 0.0 or minx >= UDIM_TILES_PER_ROW or miny >= UDIM_MAX_ROWS:
            return
        tu0 = max(0, math.floor(minx))
        tu1 = min(UDIM_TILES_PER_ROW - 1, math.ceil(maxx) - 1)
        tv0 = max(0, math.floor(miny))
        tv1 = min(UDIM_MAX_ROWS - 1, math.ceil(maxy) - 1)
    else:
        if maxx <= 0.0 or maxy <= 0.0 or minx >= 1.0 or miny >= 1.0:
            return
        tu0 = tu1 = tv0 = tv1 = 0
    for tv in range(tv0, tv1 + 1):
        for tu in range(tu0, tu1 + 1):
            lax, lay = (ax - tu) * res, (ay - tv) * res
            lbx, lby = (bx - tu) * res, (by - tv) * res
            lcx, lcy = (cx - tu) * res, (cy - tv) * res
            edges = []
            for x0, y0, x1, y1 in ((lax, lay, lbx, lby), (lbx, lby, lcx, lcy), (lcx, lcy, lax, lay)):
                if y0 != y1:
                    edges.append((x0, y0, y1, (x1 - x0) / (y1 - y0)))
            if not edges:
                continue
            row_min = max(0, math.ceil(min(lay, lby, lcy) - 0.5))
            row_max = min(res - 1, math.ceil(max(lay, lby, lcy) - 0.5) - 1)
            for row in range(row_min, row_max + 1):
                yc = row + 0.5
                left = math.inf
                right = -math.inf
                for x0, y0, y1, slope in edges:
                    if (y0 <= yc < y1) or (y1 <= yc < y0):
                        x = x0 + (yc - y0) * slope
                        if x < left:
                            left = x
                        if x > right:
                            right = x
                if right < left:
                    continue
                first = max(0, math.ceil(left - 0.5))
                last = min(res, math.ceil(right - 0.5))
                if last > first:
                    yield tu, tv, row, ((1 << (last - first)) - 1) << first


def overlap_raster(
    face_triangles: Sequence[Sequence[Triangle2D]],
    *,
    resolution: int = DEFAULT_RASTER_RESOLUTION,
    udim: bool = False,
) -> RasterOverlapResult:
    """Estima o overlap de UV rasterizando cada face em uma grade de bitsets por linha.

    Cada face é rasterizada como a união de seus triângulos (triângulos da mesma face nunca
    se contam como sobrepostos entre si). Uma célula é "sobreposta" quando é coberta por duas
    ou mais faces distintas. O custo é proporcional às linhas atravessadas por triângulo, com
    operações inteiras sobre ``resolution`` bits por linha.

    Args:
        face_triangles: Para cada face, seus triângulos UV (ver :func:`uv_face_triangles`).
        resolution: Células por lado de tile (8 a 8192).
        udim: ``False`` mede somente o tile ``[0, 1)``; ``True`` mede cada tile UDIM
            separadamente (faces de tiles diferentes nunca se sobrepõem).

    Returns:
        :class:`RasterOverlapResult`.

    Raises:
        InvalidParameterError: Resolução fora da faixa.
    """
    res = _check_int("resolution", resolution, MIN_RASTER_RESOLUTION, MAX_RASTER_RESOLUTION)
    states: dict[Tile, tuple[list[int], list[int]]] = {}

    def apply(tile: Tile, row: int, mask: int) -> None:
        state = states.get(tile)
        if state is None:
            state = ([0] * res, [0] * res)
            states[tile] = state
        covered, overlapped = state
        current = covered[row]
        overlapped[row] |= current & mask
        covered[row] = current | mask

    for tris in face_triangles:
        if len(tris) == 1:
            for tu, tv, row, mask in _triangle_spans(tris[0], res, udim):
                apply((tu, tv), row, mask)
            continue
        merged: dict[tuple[int, int, int], int] = {}
        for tri in tris:
            for tu, tv, row, mask in _triangle_spans(tri, res, udim):
                key = (tu, tv, row)
                merged[key] = merged.get(key, 0) | mask
        for (tu, tv, row), mask in merged.items():
            apply((tu, tv), row, mask)

    covered_cells = sum(value.bit_count() for covered, _ in states.values() for value in covered)
    overlapped_cells = sum(value.bit_count() for _, overlapped in states.values() for value in overlapped)
    cell_area = 1.0 / (res * res)
    return RasterOverlapResult(
        resolution=res,
        udim=bool(udim),
        face_count=len(face_triangles),
        covered_cells=covered_cells,
        overlapped_cells=overlapped_cells,
        overlap_ratio=overlapped_cells / covered_cells if covered_cells else 0.0,
        covered_area=covered_cells * cell_area,
        overlapped_area=overlapped_cells * cell_area,
        tiles=tuple(sorted(states)),
    )


# ---------------------------------------------------------------------------
# Overlap exato (SAT + grade espacial)
# ---------------------------------------------------------------------------


class _Tri:
    """Triângulo preparado (CCW) para o teste exato."""

    __slots__ = ("face", "verts", "axes", "minx", "miny", "maxx", "maxy")

    def __init__(
        self,
        face: int,
        verts: tuple[float, ...],
        axes: tuple[tuple[float, float, float], ...],
    ) -> None:
        self.face = face
        self.verts = verts
        self.axes = axes
        xs = verts[0::2]
        ys = verts[1::2]
        self.minx, self.maxx = min(xs), max(xs)
        self.miny, self.maxy = min(ys), max(ys)


@dataclass(frozen=True)
class ExactOverlapResult:
    """Resultado do overlap exato por interseção de triângulos.

    Attributes:
        face_count: Faces recebidas.
        triangle_count: Triângulos não degenerados avaliados.
        skipped_triangle_count: Triângulos degenerados ou não finitos descartados.
        candidate_pairs: Pares candidatos examinados (consumo do orçamento).
        overlapping_pairs: ``(face_a, face_b, área)`` com ``face_a < face_b``, ordenados.
        overlapping_faces: Faces envolvidas em ao menos um par sobreposto.
        overlap_ratio: Fração da área UV (com multiplicidade) que está em sobreposição:
            ``Σ min(área_f, Σ interseções de f) / Σ área_f``.
        overlapping_face_ratio: ``len(overlapping_faces) / faces com área``.
        total_area: ``Σ área_f`` (UV^2).
        overlap_area: ``Σ min(área_f, Σ interseções de f)`` (UV^2).
        truncated: ``True`` se um orçamento foi esgotado (resultado parcial).
        truncation_reason: Motivo do truncamento em pt-BR (vazio se completo).
    """

    face_count: int
    triangle_count: int
    skipped_triangle_count: int
    candidate_pairs: int
    overlapping_pairs: tuple[tuple[int, int, float], ...]
    overlapping_faces: tuple[int, ...]
    overlap_ratio: float
    overlapping_face_ratio: float
    total_area: float
    overlap_area: float
    truncated: bool = False
    truncation_reason: str = ""

    def to_dict(self, *, max_pairs: int = 50) -> dict[str, Any]:
        """Serializa para JSON, limitando a lista de pares a ``max_pairs`` (os maiores)."""
        top = sorted(self.overlapping_pairs, key=lambda item: (-item[2], item[0], item[1]))[: max(0, max_pairs)]
        return {
            "method": "exact",
            "face_count": self.face_count,
            "triangle_count": self.triangle_count,
            "skipped_triangle_count": self.skipped_triangle_count,
            "candidate_pairs": self.candidate_pairs,
            "overlapping_pair_count": len(self.overlapping_pairs),
            "overlapping_face_count": len(self.overlapping_faces),
            "overlap_ratio": self.overlap_ratio,
            "overlapping_face_ratio": self.overlapping_face_ratio,
            "total_area": self.total_area,
            "overlap_area": self.overlap_area,
            "truncated": self.truncated,
            "truncation_reason": self.truncation_reason,
            "largest_pairs": [{"face_a": a, "face_b": b, "area": area} for a, b, area in top],
        }


def _prepare_triangle(face: int, tri: Triangle2D) -> _Tri | None:
    try:
        (ax, ay), (bx, by), (cx, cy) = tri
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (ax, ay, bx, by, cx, cy)):
        return None
    ordered = _ccw(((ax, ay), (bx, by), (cx, cy)))
    axes = _edge_axes(ordered)
    if axes is None:
        return None
    if triangle_area_2d(*ordered) <= 0.0:
        return None
    verts = (ordered[0][0], ordered[0][1], ordered[1][0], ordered[1][1], ordered[2][0], ordered[2][1])
    return _Tri(face, verts, axes)


def _candidate_pairs(tris: list[_Tri]) -> Iterator[tuple[_Tri, _Tri]]:
    """Gera pares candidatos (bbox sobreposta) sem repetição, via grade espacial esparsa."""
    count = len(tris)
    gx0 = min(t.minx for t in tris)
    gy0 = min(t.miny for t in tris)
    gx1 = max(t.maxx for t in tris)
    gy1 = max(t.maxy for t in tris)
    widths = sorted(t.maxx - t.minx for t in tris)
    heights = sorted(t.maxy - t.miny for t in tris)
    cell = max(widths[count // 2], heights[count // 2])
    extent = max(gx1 - gx0, gy1 - gy0)
    cell = max(cell, extent / MAX_GRID_DIM)
    if cell <= 0.0:
        cell = 1.0
    inv = 1.0 / cell
    nx = int((gx1 - gx0) * inv) + 1
    ny = int((gy1 - gy0) * inv) + 1
    grid: dict[int, list[int]] = {}
    large: list[int] = []
    is_large = [False] * count
    for index, t in enumerate(tris):
        ix0 = min(int((t.minx - gx0) * inv), nx - 1)
        ix1 = min(int((t.maxx - gx0) * inv), nx - 1)
        iy0 = min(int((t.miny - gy0) * inv), ny - 1)
        iy1 = min(int((t.maxy - gy0) * inv), ny - 1)
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > MAX_CELLS_PER_TRIANGLE:
            large.append(index)
            is_large[index] = True
            continue
        for ix in range(ix0, ix1 + 1):
            base = ix * ny
            for iy in range(iy0, iy1 + 1):
                grid.setdefault(base + iy, []).append(index)
    for key, members in grid.items():
        size = len(members)
        if size < 2:
            continue
        cell_x, cell_y = divmod(key, ny)
        for i in range(size):
            ta = tris[members[i]]
            for j in range(i + 1, size):
                tb = tris[members[j]]
                ref_x = ta.minx if ta.minx > tb.minx else tb.minx
                ref_y = ta.miny if ta.miny > tb.miny else tb.miny
                if ref_x > min(ta.maxx, tb.maxx) or ref_y > min(ta.maxy, tb.maxy):
                    continue
                if min(int((ref_x - gx0) * inv), nx - 1) != cell_x or min(int((ref_y - gy0) * inv), ny - 1) != cell_y:
                    continue
                yield ta, tb
    for index in large:
        ta = tris[index]
        for other in range(count):
            if other == index or (is_large[other] and other < index):
                continue
            tb = tris[other]
            if ta.maxx < tb.minx or tb.maxx < ta.minx or ta.maxy < tb.miny or tb.maxy < ta.miny:
                continue
            yield ta, tb


def overlap_exact(
    face_triangles: Sequence[Sequence[Triangle2D]],
    *,
    tolerance: float = OVERLAP_TOLERANCE,
    min_area: float = MIN_OVERLAP_AREA,
    max_pair_tests: int = DEFAULT_MAX_PAIR_TESTS,
    max_reported_pairs: int = DEFAULT_MAX_REPORTED_PAIRS,
) -> ExactOverlapResult:
    """Detecta overlap exato entre faces: SAT por par de triângulos + área por recorte.

    Pares candidatos vêm de uma grade espacial esparsa cujo tamanho de célula acompanha a
    mediana das caixas dos triângulos; triângulos muito maiores (mais de
    ``MAX_CELLS_PER_TRIANGLE`` células) são tratados à parte. Triângulos de uma mesma face
    são ignorados entre si, e pares que apenas se tocam (penetração <= ``tolerance`` ou área
    < ``min_area``) não contam.

    Args:
        face_triangles: Para cada face, seus triângulos UV.
        tolerance: Penetração mínima (UV) em todos os eixos para considerar sobreposição.
        min_area: Área de interseção mínima (UV^2) para registrar o par.
        max_pair_tests: Orçamento de pares candidatos; ao esgotar, resultado parcial.
        max_reported_pairs: Máximo de pares registrados; ao esgotar, resultado parcial.

    Returns:
        :class:`ExactOverlapResult` (``truncated=True`` se algum orçamento foi esgotado).

    Raises:
        InvalidParameterError: Parâmetros fora do domínio.
    """
    eps = _check_float("tolerance", tolerance, minimum=0.0)
    area_floor = _check_float("min_area", min_area, minimum=0.0)
    pair_budget = _check_int("max_pair_tests", max_pair_tests, 1, 1 << 62)
    report_budget = _check_int("max_reported_pairs", max_reported_pairs, 1, 1 << 62)

    tris: list[_Tri] = []
    face_area = [0.0] * len(face_triangles)
    skipped = 0
    for face_index, face in enumerate(face_triangles):
        for tri in face:
            prepared = _prepare_triangle(face_index, tri)
            if prepared is None:
                skipped += 1
                continue
            tris.append(prepared)
            face_area[face_index] += triangle_area_2d(*tri)

    pair_area: dict[tuple[int, int], float] = {}
    candidates = 0
    truncated = False
    reason = ""
    if len(tris) >= 2:
        for ta, tb in _candidate_pairs(tris):
            if ta.face == tb.face:
                continue
            candidates += 1
            if candidates > pair_budget:
                truncated = True
                reason = (
                    f"Orçamento de {pair_budget} pares candidatos esgotado; o overlap exato é parcial. "
                    "Aumente 'max_pair_tests' ou use o método 'raster'."
                )
                break
            if not _sat_penetrates(ta.axes, ta.verts, tb.axes, tb.verts, eps):
                continue
            polygon: list[Point2] = [(tb.verts[0], tb.verts[1]), (tb.verts[2], tb.verts[3]), (tb.verts[4], tb.verts[5])]
            for nx_, ny_, offset in ta.axes:
                polygon = _clip_halfplane(polygon, nx_, ny_, offset)
                if not polygon:
                    break
            if not polygon:
                continue
            area = _polygon_area_abs(polygon)
            if area < area_floor:
                continue
            key = (ta.face, tb.face) if ta.face < tb.face else (tb.face, ta.face)
            if key not in pair_area and len(pair_area) >= report_budget:
                truncated = True
                reason = (
                    f"Limite de {report_budget} pares sobrepostos registrados atingido; o overlap exato é parcial. "
                    "Aumente 'max_reported_pairs'."
                )
                break
            pair_area[key] = pair_area.get(key, 0.0) + area
    if truncated:
        logger.warning("overlap exato truncado: %s", reason)

    per_face: dict[int, float] = {}
    for (first, second), area in pair_area.items():
        per_face[first] = per_face.get(first, 0.0) + area
        per_face[second] = per_face.get(second, 0.0) + area
    total_area = math.fsum(face_area)
    overlap_area = math.fsum(min(face_area[face], value) for face, value in per_face.items())
    faces_with_area = sum(1 for value in face_area if value > 0.0)
    pairs = tuple((a, b, area) for (a, b), area in sorted(pair_area.items()))
    return ExactOverlapResult(
        face_count=len(face_triangles),
        triangle_count=len(tris),
        skipped_triangle_count=skipped,
        candidate_pairs=candidates,
        overlapping_pairs=pairs,
        overlapping_faces=tuple(sorted(per_face)),
        overlap_ratio=min(1.0, overlap_area / total_area) if total_area > 0.0 else 0.0,
        overlapping_face_ratio=len(per_face) / faces_with_area if faces_with_area else 0.0,
        total_area=total_area,
        overlap_area=overlap_area,
        truncated=truncated,
        truncation_reason=reason,
    )


# ---------------------------------------------------------------------------
# Fora de [0, 1] / UDIM
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BoundsResult:
    """Fração da área UV fora do domínio válido.

    Attributes:
        udim: Se o modo UDIM foi usado (domínio = tile "doméstico" de cada face).
        face_count: Faces processadas.
        total_area: Soma das áreas UV das faces (UV^2).
        out_of_bounds_area: Parte dessa área fora do domínio válido.
        out_of_bounds_ratio: ``out_of_bounds_area / total_area`` em ``[0, 1]`` (0 sem área).
        out_of_bounds_face_count: Faces com fração fora do domínio acima de 1e-6.
        invalid_tile_face_count: (UDIM) faces cujo tile doméstico está fora da grade válida ou
            não permitido.
        face_out_ratio: Fração fora do domínio de cada face.
        tiles: (UDIM) tiles domésticos usados (ordenados).
    """

    udim: bool
    face_count: int
    total_area: float
    out_of_bounds_area: float
    out_of_bounds_ratio: float
    out_of_bounds_face_count: int
    invalid_tile_face_count: int
    face_out_ratio: tuple[float, ...]
    tiles: tuple[Tile, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resumo (sem o vetor por face) para tipos JSON."""
        return {
            "udim": self.udim,
            "face_count": self.face_count,
            "total_area": self.total_area,
            "out_of_bounds_area": self.out_of_bounds_area,
            "out_of_bounds_ratio": self.out_of_bounds_ratio,
            "out_of_bounds_face_count": self.out_of_bounds_face_count,
            "invalid_tile_face_count": self.invalid_tile_face_count,
            "tiles": [udim_number(tile) or list(tile) for tile in self.tiles],
        }


def out_of_bounds(
    face_triangles: Sequence[Sequence[Triangle2D]],
    *,
    udim: bool = False,
    allowed_tiles: Collection[Tile] | None = None,
    tolerance: float = BOUNDS_TOLERANCE,
) -> BoundsResult:
    """Calcula a fração da área UV fora do domínio de textura.

    Modo padrão (``udim=False``): domínio = quadrado ``[0, 1]^2``. Modo UDIM: o domínio de
    cada face é o tile que contém o centroide (ponderado por área) da face; a parte da face
    fora desse tile (face que cruza a borda do tile) e faces cujo tile não existe na grade
    UDIM, ou não está em ``allowed_tiles``, contam como fora. A área é a soma das áreas dos
    triângulos recortados (exata, Sutherland-Hodgman).

    Args:
        face_triangles: Para cada face, seus triângulos UV.
        udim: Ativa o modo UDIM.
        allowed_tiles: (UDIM) tiles existentes na imagem; ``None`` aceita toda a grade válida.
        tolerance: Folga (UV) em torno do domínio para absorver ruído de ponto flutuante.

    Returns:
        :class:`BoundsResult`.

    Raises:
        InvalidParameterError: ``tolerance`` negativa ou ``allowed_tiles`` malformado.
    """
    tol = _check_float("tolerance", tolerance, minimum=0.0, maximum=0.5)
    allowed: frozenset[Tile] | None = None
    if allowed_tiles is not None:
        try:
            allowed = frozenset((int(column), int(row)) for column, row in allowed_tiles)
        except (TypeError, ValueError):
            raise InvalidParameterError("'allowed_tiles' deve ser uma coleção de pares (coluna, linha).") from None
    ratios: list[float] = []
    totals: list[float] = []
    outs: list[float] = []
    invalid_tile_faces = 0
    tiles_used: set[Tile] = set()
    for tris in face_triangles:
        tri_areas = [triangle_area_2d(*tri) for tri in tris]
        area = math.fsum(tri_areas)
        if area <= 0.0 or not math.isfinite(area):
            ratios.append(0.0)
            totals.append(0.0)
            outs.append(0.0)
            continue
        if udim:
            cx = math.fsum(area_i * (tri[0][0] + tri[1][0] + tri[2][0]) / 3.0 for area_i, tri in zip(tri_areas, tris)) / area
            cy = math.fsum(area_i * (tri[0][1] + tri[1][1] + tri[2][1]) / 3.0 for area_i, tri in zip(tri_areas, tris)) / area
            tile = (math.floor(cx), math.floor(cy))
            valid = udim_number(tile) is not None and (allowed is None or tile in allowed)
            if valid:
                tiles_used.add(tile)
                x0, y0 = float(tile[0]), float(tile[1])
            else:
                invalid_tile_faces += 1
        else:
            valid = True
            x0 = y0 = 0.0
        inside = 0.0
        if valid:
            rx0, ry0, rx1, ry1 = x0 - tol, y0 - tol, x0 + 1.0 + tol, y0 + 1.0 + tol
            for tri, tri_area in zip(tris, tri_areas):
                xs = (tri[0][0], tri[1][0], tri[2][0])
                ys = (tri[0][1], tri[1][1], tri[2][1])
                if min(xs) >= rx0 and max(xs) <= rx1 and min(ys) >= ry0 and max(ys) <= ry1:
                    inside += tri_area
                    continue
                clipped = _clip_to_rect([(float(x), float(y)) for x, y in tri], rx0, ry0, rx1, ry1)
                inside += min(tri_area, _polygon_area_abs(clipped)) if clipped else 0.0
        out = max(0.0, area - inside)
        totals.append(area)
        outs.append(out)
        ratios.append(min(1.0, out / area))
    total_area = math.fsum(totals)
    out_area = math.fsum(outs)
    return BoundsResult(
        udim=bool(udim),
        face_count=len(face_triangles),
        total_area=total_area,
        out_of_bounds_area=out_area,
        out_of_bounds_ratio=min(1.0, out_area / total_area) if total_area > 0.0 else 0.0,
        out_of_bounds_face_count=sum(1 for ratio in ratios if ratio > FACE_OUT_RATIO_THRESHOLD),
        invalid_tile_face_count=invalid_tile_faces,
        face_out_ratio=tuple(ratios),
        tiles=tuple(sorted(tiles_used)),
    )


# ---------------------------------------------------------------------------
# Ilhas UV
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UVIslands:
    """Ilhas UV (componentes conexos por arestas UV compartilhadas).

    Attributes:
        face_island: Índice da ilha de cada face (numeradas pela primeira face que as contém).
        island_count: Quantidade de ilhas.
        island_face_counts: Faces por ilha.
        island_uv_areas: Área UV por ilha (zeros se ``face_uv_areas`` não foi fornecido).
    """

    face_island: tuple[int, ...]
    island_count: int
    island_face_counts: tuple[int, ...]
    island_uv_areas: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resumo (sem o vetor por face) para tipos JSON."""
        return {
            "island_count": self.island_count,
            "island_face_counts": list(self.island_face_counts),
            "island_uv_areas": list(self.island_uv_areas),
        }


def compute_islands(
    mesh: UVMesh,
    *,
    tolerance: float = ISLAND_TOLERANCE,
    use_vertex_ids: bool = True,
    face_uv_areas: Sequence[float] | None = None,
) -> UVIslands:
    """Agrupa faces em ilhas UV por união de arestas UV compartilhadas (union-find).

    Duas faces pertencem à mesma ilha se compartilham uma aresta cujas extremidades têm as
    mesmas coordenadas UV (dentro de ``tolerance``) em ambas — e, quando ``loop_vertices`` e
    ``use_vertex_ids`` estão disponíveis, o mesmo vértice de malha. Assim, ilhas
    empacotadas lado a lado (UVs coincidentes mas vértices distintos) não se fundem. Pontos
    UV são fundidos por hash espacial com busca nas 8 células vizinhas.

    Args:
        mesh: Malha de entrada.
        tolerance: Distância UV máxima para fundir pontos (``>= 1e-12``).
        use_vertex_ids: Exigir também o mesmo vértice de malha (recomendado).
        face_uv_areas: Áreas UV por face para preencher ``island_uv_areas``.

    Returns:
        :class:`UVIslands`.

    Raises:
        InvalidParameterError: ``tolerance`` menor que 1e-12.
        InvalidGeometryError: ``face_uv_areas`` com tamanho incompatível.
    """
    tol = _check_float("tolerance", tolerance, minimum=MIN_ISLAND_TOLERANCE)
    face_count = mesh.face_count
    if face_uv_areas is not None and len(face_uv_areas) != face_count:
        raise InvalidGeometryError(f"'face_uv_areas' tem {len(face_uv_areas)} itens, mas a malha tem {face_count} faces.")
    inv = 1.0 / tol
    uvs = mesh.loop_uvs
    # Fusão de pontos UV: loop -> id de ponto.
    reps: list[Point2] = []
    cell_to_point: dict[tuple[int, int], int] = {}
    loop_point = [0] * len(uvs)
    tol2 = tol * tol
    for loop, (u, v) in enumerate(uvs):
        if not (abs(u) < _MAX_WELD_COORD and abs(v) < _MAX_WELD_COORD):
            reps.append((u, v))
            loop_point[loop] = len(reps) - 1  # não finito/enorme: ponto único, nunca fundido
            continue
        cell = (math.floor(u * inv), math.floor(v * inv))
        found = cell_to_point.get(cell)
        if found is None:
            cu, cv = cell
            for du in (-1, 0, 1):
                for dv in (-1, 0, 1):
                    if du == 0 and dv == 0:
                        continue
                    candidate = cell_to_point.get((cu + du, cv + dv))
                    if candidate is not None:
                        ru, rv = reps[candidate]
                        if (ru - u) ** 2 + (rv - v) ** 2 <= tol2:
                            found = candidate
                            break
                if found is not None:
                    break
        if found is None:
            reps.append((u, v))
            found = len(reps) - 1
            cell_to_point[cell] = found
        loop_point[loop] = found
    loop_vertices = mesh.loop_vertices if use_vertex_ids else None
    if loop_vertices is not None:
        nodes: dict[tuple[int, int], int] = {}
        loop_node = [nodes.setdefault((loop_vertices[loop], loop_point[loop]), len(nodes)) for loop in range(len(uvs))]
    else:
        loop_node = loop_point

    parent = list(range(face_count))
    rank = [0] * face_count

    def find(item: int) -> int:
        root = item
        while parent[root] != root:
            root = parent[root]
        while parent[item] != root:
            parent[item], item = root, parent[item]
        return root

    def union(first: int, second: int) -> None:
        root_a, root_b = find(first), find(second)
        if root_a == root_b:
            return
        if rank[root_a] < rank[root_b]:
            root_a, root_b = root_b, root_a
        parent[root_b] = root_a
        if rank[root_a] == rank[root_b]:
            rank[root_a] += 1

    edge_owner: dict[tuple[int, int], int] = {}
    for face_index, face in enumerate(mesh.faces):
        count = len(face)
        if count < 2:
            continue
        for index in range(count):
            n0 = loop_node[face[index]]
            n1 = loop_node[face[(index + 1) % count]]
            if n0 == n1:
                continue
            key = (n0, n1) if n0 < n1 else (n1, n0)
            owner = edge_owner.setdefault(key, face_index)
            if owner != face_index:
                union(owner, face_index)

    label_of_root: dict[int, int] = {}
    face_island: list[int] = []
    for face_index in range(face_count):
        root = find(face_index)
        label = label_of_root.get(root)
        if label is None:
            label = len(label_of_root)
            label_of_root[root] = label
        face_island.append(label)
    island_count = len(label_of_root)
    counts = [0] * island_count
    areas = [0.0] * island_count
    for face_index, label in enumerate(face_island):
        counts[label] += 1
        if face_uv_areas is not None:
            areas[label] += face_uv_areas[face_index]
    return UVIslands(
        face_island=tuple(face_island),
        island_count=island_count,
        island_face_counts=tuple(counts),
        island_uv_areas=tuple(areas),
    )


# ---------------------------------------------------------------------------
# Distorção
# ---------------------------------------------------------------------------


def _triangle_singular_values(
    p0: Sequence[float],
    p1: Sequence[float],
    p2: Sequence[float],
    uv0: Sequence[float],
    uv1: Sequence[float],
    uv2: Sequence[float],
) -> tuple[float, float, float] | None:
    """Valores singulares do Jacobiano 3D->UV de um triângulo e o sinal do determinante.

    Returns:
        ``(sigma_max, sigma_min, det)`` ou ``None`` se o triângulo 3D for degenerado. ``det``
        negativo indica UV com enrolamento invertido (espelhado) em relação à superfície.
    """
    e1x, e1y, e1z = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    wx, wy, wz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
    l1 = math.sqrt(e1x * e1x + e1y * e1y + e1z * e1z)
    if l1 <= 0.0:
        return None
    ex, ey, ez = e1x / l1, e1y / l1, e1z / l1
    x2 = wx * ex + wy * ey + wz * ez
    zx, zy, zz = wx - x2 * ex, wy - x2 * ey, wz - x2 * ez
    y2 = math.sqrt(zx * zx + zy * zy + zz * zz)
    if y2 <= 0.0:
        return None
    du1, dv1 = uv1[0] - uv0[0], uv1[1] - uv0[1]
    du2, dv2 = uv2[0] - uv0[0], uv2[1] - uv0[1]
    j00 = du1 / l1
    j10 = dv1 / l1
    j01 = (du2 * l1 - du1 * x2) / (l1 * y2)
    j11 = (dv2 * l1 - dv1 * x2) / (l1 * y2)
    big_e = (j00 + j11) * 0.5
    big_f = (j00 - j11) * 0.5
    big_g = (j10 + j01) * 0.5
    big_h = (j10 - j01) * 0.5
    q = math.hypot(big_e, big_h)
    r = math.hypot(big_f, big_g)
    return (q + r, abs(q - r), j00 * j11 - j01 * j10)


@dataclass(frozen=True)
class DistortionReport:
    """Distorção de UV por face e agregada.

    A pontuação por face em ``[0, 1]`` é a média de dois termos: ``area_term = 1 - min(r, 1/r)``
    (``r`` = razão de áreas UV/superfície normalizada pela escala de referência) e
    ``angle_term = min(erro_angular_máximo / 90°, 1)``. Zero significa sem distorção.

    Attributes:
        normalization: Referência de escala usada (``"median"`` ou ``"total"``).
        reference_uv_per_surface: Razão UV/superfície de referência.
        face_scores: Pontuação por face (``None`` se degenerada ou ignorada).
        face_area_ratios: Razão de área normalizada por face (1 = ideal).
        face_angle_errors_deg: Erro angular máximo por face, em graus.
        face_stretch: Anisotropia máxima ``σ1/σ2`` por face (1 = conforme; ``None`` se indefinida).
        face_flipped: Face com enrolamento UV invertido.
        mean_score: Média ponderada pela superfície das pontuações válidas (``None`` sem dados).
        max_score: Maior pontuação.
        score_stats: Estatísticas das pontuações por face.
        stretch_stats: Estatísticas da anisotropia por face.
        angle_error_stats_deg: Estatísticas do erro angular em graus.
        valid_face_count: Faces com pontuação.
        degenerate_face_count: Faces com área UV ou de superfície ~0.
        skipped_face_count: Faces sem triângulos.
        flipped_face_count: Faces com enrolamento invertido.
    """

    normalization: str
    reference_uv_per_surface: float | None
    face_scores: tuple[float | None, ...]
    face_area_ratios: tuple[float | None, ...]
    face_angle_errors_deg: tuple[float | None, ...]
    face_stretch: tuple[float | None, ...]
    face_flipped: tuple[bool, ...]
    mean_score: float | None
    max_score: float | None
    score_stats: DistributionStats
    stretch_stats: DistributionStats
    angle_error_stats_deg: DistributionStats
    valid_face_count: int
    degenerate_face_count: int
    skipped_face_count: int
    flipped_face_count: int

    def faces_above(self, threshold: float) -> tuple[int, ...]:
        """Índices das faces com pontuação acima de ``threshold`` (ordem crescente).

        Raises:
            InvalidParameterError: ``threshold`` fora de ``[0, 1]``.
        """
        limit = _check_float("threshold", threshold, minimum=0.0, maximum=1.0)
        return tuple(index for index, score in enumerate(self.face_scores) if score is not None and score > limit)

    def worst_faces(self, limit: int = 10) -> tuple[tuple[int, float], ...]:
        """Até ``limit`` faces com maior pontuação, como ``(índice, pontuação)`` decrescente."""
        count = _check_int("limit", limit, 0, 1 << 30)
        scored = [(index, score) for index, score in enumerate(self.face_scores) if score is not None]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return tuple(scored[:count])

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resumo (sem os vetores por face) para tipos JSON."""
        return {
            "normalization": self.normalization,
            "reference_uv_per_surface": self.reference_uv_per_surface,
            "mean_score": self.mean_score,
            "max_score": self.max_score,
            "score_stats": self.score_stats.to_dict(),
            "stretch_stats": self.stretch_stats.to_dict(),
            "angle_error_stats_deg": self.angle_error_stats_deg.to_dict(),
            "valid_face_count": self.valid_face_count,
            "degenerate_face_count": self.degenerate_face_count,
            "skipped_face_count": self.skipped_face_count,
            "flipped_face_count": self.flipped_face_count,
        }


def compute_distortion(
    mesh: UVMesh,
    *,
    triangles: Sequence[Sequence[IndexTriangle]] | None = None,
    normalization: DistortionNormalization = "median",
    min_area: float = MIN_AREA,
) -> DistortionReport:
    """Mede a distorção das UVs por razão de áreas, ângulos e anisotropia do Jacobiano.

    Por face: (1) razão ``(área UV / área superfície)`` dividida pela referência (mediana das
    faces ou razão total); (2) maior diferença entre o ângulo de cada canto da face em 3D e em
    UV (detecta retângulos mapeados como trapézios); (3) anisotropia ``σ1/σ2`` por triângulo
    (informativa); (4) enrolamento invertido (área UV com sinal negativa).

    Args:
        mesh: Malha com posições 3D.
        triangles: Triangulação reutilizável de :func:`triangulate_mesh`.
        normalization: ``"median"`` (robusta a faces atípicas) ou ``"total"`` (Σ UV / Σ superfície).
        min_area: Área mínima para uma face ser considerada não degenerada.

    Returns:
        :class:`DistortionReport`.

    Raises:
        InvalidGeometryError: Malha sem posições ou ``triangles`` incompatível.
        InvalidParameterError: ``normalization`` ou ``min_area`` inválidos.
    """
    _check_choice("normalization", normalization, DISTORTION_NORMALIZATIONS)
    floor_area = _check_float("min_area", min_area, minimum=0.0)
    positions, loop_vertices = _require_positions(mesh, "Distorção")
    tris = _ensure_triangles(mesh, triangles)
    uvs = mesh.loop_uvs
    uv_abs, uv_signed, surface = _face_areas(mesh, tris, with_surface=True)
    face_count = len(tris)

    usable = [
        bool(tris[i]) and surface[i] > floor_area and uv_abs[i] > floor_area for i in range(face_count)
    ]
    skipped = sum(1 for face_tris in tris if not face_tris)
    degenerate = sum(1 for i in range(face_count) if tris[i] and not usable[i])
    ratios_raw = [uv_abs[i] / surface[i] if usable[i] else None for i in range(face_count)]
    valid_ratios = sorted(r for r in ratios_raw if r is not None)
    reference: float | None
    if not valid_ratios:
        reference = None
    elif normalization == "median":
        reference = percentile(valid_ratios, 50.0)
    else:
        reference = math.fsum(uv_abs[i] for i in range(face_count) if usable[i]) / math.fsum(
            surface[i] for i in range(face_count) if usable[i]
        )

    scores: list[float | None] = []
    area_ratios: list[float | None] = []
    angle_errors: list[float | None] = []
    stretches: list[float | None] = []
    flipped: list[bool] = []
    for index, face_tris in enumerate(tris):
        face = mesh.faces[index]
        is_flipped = bool(face_tris) and uv_signed[index] < -floor_area
        flipped.append(is_flipped)
        if not usable[index] or reference is None or reference <= 0.0:
            scores.append(None)
            area_ratios.append(None)
            angle_errors.append(None)
            stretches.append(None)
            continue
        ratio = ratios_raw[index] / reference  # type: ignore[operator]
        area_term = 1.0 - min(ratio, 1.0 / ratio)
        corners3 = [positions[loop_vertices[loop]] for loop in face]
        corners2 = [uvs[loop] for loop in face]
        angles3 = polygon_corner_angles(corners3)
        angles2 = polygon_corner_angles(corners2)
        worst = 0.0
        for a3, a2 in zip(angles3, angles2):
            if a3 is not None and a2 is not None:
                worst = max(worst, abs(a3 - a2))
        angle_term = min(worst / _HALF_PI, 1.0)
        face_stretch: float | None = None
        for a, b, c in face_tris:
            values = _triangle_singular_values(
                positions[loop_vertices[a]], positions[loop_vertices[b]], positions[loop_vertices[c]], uvs[a], uvs[b], uvs[c]
            )
            if values is None:
                continue
            sigma_max, sigma_min, _det = values
            if sigma_min > 1e-12 * sigma_max and sigma_max > 0.0:
                value = sigma_max / sigma_min
                face_stretch = value if face_stretch is None else max(face_stretch, value)
        scores.append((area_term + angle_term) * 0.5)
        area_ratios.append(ratio)
        angle_errors.append(math.degrees(worst))
        stretches.append(face_stretch)

    weighted = [(score, surface[i]) for i, score in enumerate(scores) if score is not None]
    weight_total = math.fsum(weight for _, weight in weighted)
    mean_score = math.fsum(score * weight for score, weight in weighted) / weight_total if weight_total > 0.0 else None
    score_stats = describe_distribution(scores)
    return DistortionReport(
        normalization=normalization,
        reference_uv_per_surface=reference,
        face_scores=tuple(scores),
        face_area_ratios=tuple(area_ratios),
        face_angle_errors_deg=tuple(angle_errors),
        face_stretch=tuple(stretches),
        face_flipped=tuple(flipped),
        mean_score=mean_score,
        max_score=score_stats.maximum,
        score_stats=score_stats,
        stretch_stats=describe_distribution(stretches),
        angle_error_stats_deg=describe_distribution(angle_errors),
        valid_face_count=score_stats.count,
        degenerate_face_count=degenerate,
        skipped_face_count=skipped,
        flipped_face_count=sum(flipped),
    )


# ---------------------------------------------------------------------------
# Análise completa de uma UV layer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UVAnalysisOptions:
    """Opções de :func:`analyze_uv_layer` (validadas no construtor).

    Attributes:
        texture_size_px: Resolução de referência (inteiro ou ``(largura, altura)``).
        unit_scale: Metros por unidade Blender.
        compute_overlap: Calcular overlap.
        overlap_method: ``"raster"``, ``"exact"`` ou ``"auto"`` (exato até
            ``exact_max_triangles`` triângulos; raster acima disso).
        raster_resolution: Células por lado de tile no overlap por rasterização.
        exact_max_triangles: Limite do modo ``"auto"`` para usar o método exato.
        max_pair_tests: Orçamento de pares do método exato.
        udim: Medir overlap e limites por tile UDIM.
        allowed_tiles: (UDIM) tiles existentes na imagem; ``None`` aceita toda a grade.
        island_tolerance: Distância UV para fundir pontos ao detectar ilhas.
        bounds_tolerance: Folga UV em torno do domínio.
        compute_distortion: Calcular distorção (P2-2; desligado por padrão).
        distortion_normalization: ``"median"`` ou ``"total"``.
        min_area: Área mínima de face não degenerada.
    """

    texture_size_px: int | tuple[int, int] = DEFAULT_TEXTURE_SIZE_PX
    unit_scale: float = 1.0
    compute_overlap: bool = True
    overlap_method: OverlapMethod = "auto"
    raster_resolution: int = DEFAULT_RASTER_RESOLUTION
    exact_max_triangles: int = DEFAULT_EXACT_MAX_TRIANGLES
    max_pair_tests: int = DEFAULT_MAX_PAIR_TESTS
    udim: bool = False
    allowed_tiles: frozenset[Tile] | None = None
    island_tolerance: float = ISLAND_TOLERANCE
    bounds_tolerance: float = BOUNDS_TOLERANCE
    compute_distortion: bool = False
    distortion_normalization: DistortionNormalization = "median"
    min_area: float = MIN_AREA

    def __post_init__(self) -> None:
        size = normalize_texture_size(self.texture_size_px)
        if not isinstance(self.texture_size_px, int):
            object.__setattr__(self, "texture_size_px", size)
        _check_float("unit_scale", self.unit_scale, minimum=0.0, strict_min=True)
        _check_choice("overlap_method", self.overlap_method, OVERLAP_METHODS)
        _check_int("raster_resolution", self.raster_resolution, MIN_RASTER_RESOLUTION, MAX_RASTER_RESOLUTION)
        _check_int("exact_max_triangles", self.exact_max_triangles, 0, 1 << 30)
        _check_int("max_pair_tests", self.max_pair_tests, 1, 1 << 62)
        _check_float("island_tolerance", self.island_tolerance, minimum=MIN_ISLAND_TOLERANCE)
        _check_float("bounds_tolerance", self.bounds_tolerance, minimum=0.0, maximum=0.5)
        _check_choice("distortion_normalization", self.distortion_normalization, DISTORTION_NORMALIZATIONS)
        _check_float("min_area", self.min_area, minimum=0.0)
        if self.allowed_tiles is not None:
            try:
                tiles = frozenset((int(column), int(row)) for column, row in self.allowed_tiles)
            except (TypeError, ValueError):
                raise InvalidParameterError("'allowed_tiles' deve ser uma coleção de pares (coluna, linha).") from None
            object.__setattr__(self, "allowed_tiles", tiles)


@dataclass(frozen=True)
class UVAnalysis:
    """Resultado completo da análise de uma UV layer.

    Attributes:
        face_count: Faces da malha.
        triangle_count: Triângulos gerados.
        skipped_face_count: Faces sem triângulos (menos de 3 loops ou coordenadas não finitas).
        texel: Texel density (``None`` se a malha não tem posições 3D).
        overlap_method: Método efetivamente usado (``"raster"``, ``"exact"``) ou ``None``.
        raster: Resultado do overlap por rasterização (se usado).
        exact: Resultado do overlap exato (se usado).
        bounds: Fração fora de [0, 1] / UDIM.
        islands: Ilhas UV.
        distortion: Distorção (``None`` se não pedida ou sem posições).
        options: Opções usadas.
        notes: Avisos em pt-BR sobre métricas puladas ou parciais.
    """

    face_count: int
    triangle_count: int
    skipped_face_count: int
    texel: TexelDensityResult | None
    overlap_method: str | None
    raster: RasterOverlapResult | None
    exact: ExactOverlapResult | None
    bounds: BoundsResult
    islands: UVIslands
    distortion: DistortionReport | None
    options: UVAnalysisOptions
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def overlap_ratio(self) -> float | None:
        """Fração sobreposta do método usado (``None`` se overlap não foi calculado)."""
        if self.exact is not None:
            return self.exact.overlap_ratio
        if self.raster is not None:
            return self.raster.overlap_ratio
        return None

    @property
    def overlap_truncated(self) -> bool:
        """Indica resultado exato parcial por orçamento esgotado."""
        return self.exact is not None and self.exact.truncated

    def facts_fields(self) -> dict[str, Any]:
        """Campos de :class:`catalog_anchor.core.models.UVFacts` (sem ``layer_name``).

        ``texture_size_px`` é a média geométrica ``sqrt(W·H)`` arredondada (a própria
        resolução em texturas quadradas). Métricas não calculadas ficam ``None``.
        """
        width, height = normalize_texture_size(self.options.texture_size_px)
        has_area = self.bounds.total_area > 0.0
        return {
            "texel_density_px_per_m": self.texel.average_px_per_m if self.texel is not None else None,
            "overlap_ratio": self.overlap_ratio,
            "out_of_bounds_ratio": self.bounds.out_of_bounds_ratio if has_area else None,
            "island_count": self.islands.island_count,
            "texture_size_px": int(round(math.sqrt(width * height))),
            "distortion_ratio": self.distortion.mean_score if self.distortion is not None else None,
        }

    def to_uv_facts(self, layer_name: str) -> Any:
        """Cria o ``UVFacts`` correspondente (importação tardia para evitar acoplamento).

        Args:
            layer_name: Nome da UV layer no Blender.

        Returns:
            Instância de :class:`catalog_anchor.core.models.UVFacts`.
        """
        from .models import UVFacts

        return UVFacts(layer_name=layer_name, **self.facts_fields())

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resumo completo para tipos JSON (sem vetores por face)."""
        return {
            "face_count": self.face_count,
            "triangle_count": self.triangle_count,
            "skipped_face_count": self.skipped_face_count,
            "texel": self.texel.to_dict() if self.texel is not None else None,
            "overlap_method": self.overlap_method,
            "overlap_ratio": self.overlap_ratio,
            "overlap_truncated": self.overlap_truncated,
            "overlap": (
                self.exact.to_dict() if self.exact is not None else self.raster.to_dict() if self.raster is not None else None
            ),
            "bounds": self.bounds.to_dict(),
            "islands": self.islands.to_dict(),
            "distortion": self.distortion.to_dict() if self.distortion is not None else None,
            "facts": self.facts_fields(),
            "notes": list(self.notes),
        }


def analyze_uv_layer(mesh: UVMesh, options: UVAnalysisOptions | None = None) -> UVAnalysis:
    """Executa a análise completa de uma UV layer (texel density, overlap, bounds, ilhas, distorção).

    A triangulação é calculada uma única vez e reutilizada. Métricas que exigem posições 3D
    (texel density, distorção) são puladas, com nota em pt-BR, quando ``mesh`` não as tem.

    Args:
        mesh: Malha com UVs (e, idealmente, posições 3D).
        options: Opções; padrão ``UVAnalysisOptions()``.

    Returns:
        :class:`UVAnalysis`.

    Raises:
        InvalidParameterError: Opções inválidas (validadas em :class:`UVAnalysisOptions`).
    """
    opts = options if options is not None else UVAnalysisOptions()
    notes: list[str] = []
    triangles = triangulate_mesh(mesh)
    face_tris = uv_face_triangles(mesh, triangles)
    triangle_count = sum(len(face) for face in triangles)
    skipped = sum(1 for face in triangles if not face)
    if skipped:
        notes.append(f"{skipped} face(s) ignorada(s) por terem menos de 3 loops ou coordenadas não finitas.")

    uv_abs, _signed, _surface = _face_areas(mesh, triangles, with_surface=False)
    islands = compute_islands(
        mesh, tolerance=opts.island_tolerance, face_uv_areas=uv_abs
    )

    texel: TexelDensityResult | None = None
    if mesh.has_positions:
        texel = compute_texel_density(
            mesh,
            texture_size_px=opts.texture_size_px,
            unit_scale=opts.unit_scale,
            triangles=triangles,
            min_area=opts.min_area,
            island_of_face=islands.face_island,
        )
        if texel.zero_uv_area_face_count:
            notes.append(f"{texel.zero_uv_area_face_count} face(s) com área UV colapsada (texel density indefinida).")
    else:
        notes.append("Malha sem posições 3D: texel density e distorção não foram calculadas.")

    method_used: str | None = None
    raster: RasterOverlapResult | None = None
    exact: ExactOverlapResult | None = None
    if opts.compute_overlap:
        method_used = opts.overlap_method
        if method_used == "auto":
            method_used = "exact" if triangle_count <= opts.exact_max_triangles else "raster"
        if method_used == "exact":
            exact = overlap_exact(face_tris, max_pair_tests=opts.max_pair_tests)
            if exact.truncated:
                notes.append(exact.truncation_reason)
        else:
            raster = overlap_raster(face_tris, resolution=opts.raster_resolution, udim=opts.udim)

    bounds = out_of_bounds(
        face_tris, udim=opts.udim, allowed_tiles=opts.allowed_tiles, tolerance=opts.bounds_tolerance
    )

    distortion: DistortionReport | None = None
    if opts.compute_distortion and not mesh.has_positions:
        notes.append("Distorção solicitada, mas a malha não tem posições 3D; ignorada.")
    if opts.compute_distortion and mesh.has_positions:
        distortion = compute_distortion(
            mesh,
            triangles=triangles,
            normalization=opts.distortion_normalization,
            min_area=opts.min_area,
        )

    return UVAnalysis(
        face_count=mesh.face_count,
        triangle_count=triangle_count,
        skipped_face_count=skipped,
        texel=texel,
        overlap_method=method_used,
        raster=raster,
        exact=exact,
        bounds=bounds,
        islands=islands,
        distortion=distortion,
        options=opts,
        notes=tuple(notes),
    )
