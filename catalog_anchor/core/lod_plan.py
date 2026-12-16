"""P2-4: planejamento puro da geração opt-in de LODs (sem ``bpy``).

Propósito
    Define o que é um nível de LOD (índice, razão de triângulos em relação ao LOD0), como os
    nomes ``<base>_LODn`` são formados, quais objetos podem gerar LODs e quantos triângulos
    cada nível deve ter. A execução sobre o Blender fica em
    :mod:`catalog_anchor.application.lod_generation`; este módulo só calcula.

Contratos
    * Razões são frações de triângulos do LOD0, estritamente decrescentes (LOD1 > LOD2 > ...),
      no intervalo ``[MIN_LOD_RATIO, MAX_LOD_RATIO]``; no máximo :data:`MAX_LOD_LEVELS` níveis.
    * Um objeto que já é um LOD (``_LODn``), uma colisão (``UCX_``, ``UBX_``...), uma não-malha
      ou um objeto sem triângulos não gera LODs; o motivo é informado em ``LodPlanItem.reason``.
    * Nome que já existe na cena bloqueia o item: nada é sobrescrito.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from .models import ObjectFact
from .naming import AssetKind, classify_name

__all__ = [
    "DEFAULT_LOD_RATIOS", "MAX_LOD_LEVELS", "MAX_LOD_RATIO", "MIN_LOD_RATIO", "LodLevel", "LodPlanError",
    "LodPlanItem", "default_lod_levels", "expected_triangles", "is_lod_name", "lod_chain_problems",
    "lod_object_name", "plan_lod_generation", "triangles_from_polygon_sizes", "validate_lod_levels",
]

#: Níveis de LOD gerados no máximo (LOD1 a LOD4), o limite prático de um asset de catálogo.
MAX_LOD_LEVELS: Final[int] = 4
#: Razões padrão (fração dos triângulos do LOD0): LOD1 com metade, LOD2 com um quinto.
#: Cada degrau fica abaixo de 0,5 em relação ao anterior, o limite de ``max_lod_ratio`` do perfil mobile.
DEFAULT_LOD_RATIOS: Final[tuple[float, ...]] = (0.5, 0.2)
#: Menor razão aceita: abaixo disso a malha vira pouco mais que um casco.
MIN_LOD_RATIO: Final[float] = 0.01
#: Maior razão aceita: acima disso o nível não reduz nada e não é LOD.
MAX_LOD_RATIO: Final[float] = 0.95

_LOD_SUFFIX: Final = re.compile(r"_LOD\d+$", re.IGNORECASE)
_COLLISION_KINDS: Final = frozenset({
    AssetKind.COLLISION_CONVEX, AssetKind.COLLISION_BOX, AssetKind.COLLISION_SPHERE, AssetKind.COLLISION_CAPSULE,
})


class LodPlanError(ValueError):
    """Pedido de LOD inválido (níveis, razões, nomes ou índices fora dos limites)."""


@dataclass(frozen=True)
class LodLevel:
    """Um nível de LOD pedido.

    Attributes:
        index: Índice do nível (1 a :data:`MAX_LOD_LEVELS`); o LOD0 é a malha original.
        ratio: Fração de triângulos do LOD0 que o nível mantém.

    Raises:
        LodPlanError: Índice fora de ``[1, MAX_LOD_LEVELS]`` ou razão não finita/fora dos limites.
    """

    index: int
    ratio: float

    def __post_init__(self) -> None:
        if isinstance(self.index, bool) or not isinstance(self.index, int) or not 1 <= self.index <= MAX_LOD_LEVELS:
            raise LodPlanError(
                f"Índice de LOD inválido: {self.index!r}. Use um inteiro de 1 a {MAX_LOD_LEVELS} (LOD0 é a malha original)."
            )
        ratio = self.ratio
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not math.isfinite(ratio):
            raise LodPlanError(f"Razão do LOD{self.index} deve ser um número finito; recebido: {ratio!r}.")
        if not MIN_LOD_RATIO <= float(ratio) <= MAX_LOD_RATIO:
            raise LodPlanError(
                f"Razão do LOD{self.index} = {ratio:g} fora do intervalo [{MIN_LOD_RATIO:g}, {MAX_LOD_RATIO:g}]."
            )
        object.__setattr__(self, "ratio", float(ratio))


@dataclass(frozen=True)
class LodPlanItem:
    """Ação planejada para um objeto e um nível.

    Attributes:
        base_name: Nome do LOD0 de origem.
        lod_name: Nome do objeto a criar (``<base>_LODn``).
        index: Índice do nível.
        ratio: Razão aplicada.
        source_triangles: Triângulos do LOD0 (``None`` quando não coletados).
        expected_triangles: Triângulos esperados do nível (``None`` sem a contagem de origem).
        applicable: ``False`` quando o item não será executado.
        reason: Motivo do bloqueio (vazio quando aplicável).
    """

    base_name: str
    lod_name: str
    index: int
    ratio: float
    source_triangles: int | None
    expected_triangles: int | None
    applicable: bool = True
    reason: str = ""


def default_lod_levels() -> tuple[LodLevel, ...]:
    """Níveis padrão (:data:`DEFAULT_LOD_RATIOS`) numerados a partir de LOD1."""
    return tuple(LodLevel(index=i, ratio=ratio) for i, ratio in enumerate(DEFAULT_LOD_RATIOS, start=1))


def validate_lod_levels(levels: Sequence[LodLevel]) -> tuple[LodLevel, ...]:
    """Confere a sequência de níveis: 1..n consecutivos e razões estritamente decrescentes.

    Raises:
        LodPlanError: Lista vazia, índices fora de ordem ou razões que não decrescem.
    """
    items = tuple(levels)
    if not items:
        raise LodPlanError("Informe ao menos um nível de LOD (ex.: LOD1 com razão 0.5).")
    if len(items) > MAX_LOD_LEVELS:
        raise LodPlanError(f"Peça no máximo {MAX_LOD_LEVELS} níveis de LOD; recebidos {len(items)}.")
    for position, level in enumerate(items, start=1):
        if level.index != position:
            raise LodPlanError(
                f"Os níveis devem ser consecutivos a partir de LOD1; esperado LOD{position}, recebido LOD{level.index}."
            )
    for previous, current in zip(items, items[1:]):
        if current.ratio >= previous.ratio:
            raise LodPlanError(
                f"A razão do LOD{current.index} ({current.ratio:g}) deve ser menor que a do LOD{previous.index} "
                f"({previous.ratio:g}): cada nível precisa reduzir a malha."
            )
    return items


def lod_object_name(base_name: str, index: int) -> str:
    """Nome do objeto LOD para ``base_name`` (``SM_Hero`` + 1 -> ``SM_Hero_LOD1``).

    Raises:
        LodPlanError: Nome vazio, base que já é um LOD ou índice inválido.
    """
    if not isinstance(base_name, str) or not base_name.strip():
        raise LodPlanError("O nome do objeto-base não pode ser vazio.")
    if _LOD_SUFFIX.search(base_name):
        raise LodPlanError(f"'{base_name}' já é um LOD; gere os níveis a partir do LOD0.")
    if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= MAX_LOD_LEVELS:
        raise LodPlanError(f"Índice de LOD inválido: {index!r}.")
    return f"{base_name}_LOD{index}"


def is_lod_name(name: str) -> bool:
    """``True`` quando o nome termina em ``_LODn`` (sem distinção de maiúsculas)."""
    return bool(_LOD_SUFFIX.search(name))


def triangles_from_polygon_sizes(sizes: Iterable[int]) -> int:
    """Triângulos de uma malha a partir do número de vértices de cada face (fan triangulation).

    Faces com menos de três vértices não contam; o total nunca é negativo.
    """
    return sum(max(int(size) - 2, 0) for size in sizes)


def expected_triangles(source_triangles: int | None, ratio: float) -> int | None:
    """Triângulos esperados após decimar ``source_triangles`` para ``ratio`` (no mínimo 1 quando há geometria)."""
    if source_triangles is None:
        return None
    if source_triangles <= 0:
        return 0
    return max(1, round(source_triangles * ratio))


def _blocker(base: ObjectFact, lod_name: str, name_taken: Callable[[str], bool]) -> str:
    if base.object_type.upper() != "MESH":
        return f"'{base.name}' não é uma malha ({base.object_type}); só malhas geram LODs."
    if is_lod_name(base.name):
        return "o objeto já é um LOD (_LODn); gere os níveis a partir do LOD0."
    if classify_name(base.name).kind in _COLLISION_KINDS:
        return "colisões (UCX_/UBX_/USP_/UCP_) não recebem LODs."
    if base.triangle_count is not None and base.triangle_count == 0:
        return "a malha não tem triângulos."
    if name_taken(lod_name):
        return f"já existe um objeto chamado '{lod_name}'; renomeie-o ou remova-o antes de gerar LODs."
    return ""


def plan_lod_generation(
    bases: Sequence[ObjectFact],
    levels: Sequence[LodLevel],
    *,
    name_taken: Callable[[str], bool],
) -> tuple[LodPlanItem, ...]:
    """Lista o que seria criado para cada base e nível, sem alterar nada.

    Args:
        bases: Fatos dos objetos-base (LOD0), na ordem desejada; repetições são ignoradas.
        levels: Níveis pedidos (validados por :func:`validate_lod_levels`).
        name_taken: Predicado que informa se um nome já existe na cena/dados.

    Returns:
        Itens na ordem ``base -> nível``; itens bloqueados trazem ``reason`` e ``applicable=False``.

    Raises:
        LodPlanError: Níveis inválidos.
    """
    chosen = validate_lod_levels(levels)
    seen: set[str] = set()
    items: list[LodPlanItem] = []
    for base in bases:
        if base.name in seen:
            continue
        seen.add(base.name)
        triangles = base.triangle_count if isinstance(base.triangle_count, int) and not isinstance(base.triangle_count, bool) else None
        for level in chosen:
            lod_name = f"{base.name}_LOD{level.index}"  # o bloqueio por ser LOD já é verificado em _blocker
            reason = _blocker(base, lod_name, name_taken)
            items.append(LodPlanItem(
                base_name=base.name,
                lod_name=lod_name,
                index=level.index,
                ratio=level.ratio,
                source_triangles=triangles,
                expected_triangles=expected_triangles(triangles, level.ratio),
                applicable=not reason,
                reason=reason,
            ))
    return tuple(items)


def lod_chain_problems(triangle_counts: Sequence[int | None], *, max_step_ratio: float | None = None) -> tuple[str, ...]:
    """Problemas de uma cadeia ``LOD0, LOD1, ...`` medida (contagens ``None`` são ignoradas).

    Verifica monotonicidade estrita e, opcionalmente, que cada degrau mantenha no máximo
    ``max_step_ratio`` dos triângulos do nível anterior. Uma lista de respostas vazia significa cadeia válida.
    """
    problems: list[str] = []
    known = [(index, value) for index, value in enumerate(triangle_counts) if value is not None]
    for (before_index, before), (after_index, after) in zip(known, known[1:]):
        if after >= before:
            problems.append(f"LOD{after_index} ({after} tris) não reduz LOD{before_index} ({before} tris).")
        elif max_step_ratio is not None and before > 0 and after / before > max_step_ratio + 1e-6:
            problems.append(
                f"LOD{after_index} mantém {after / before:.0%} de LOD{before_index}, acima do máximo {max_step_ratio:.0%}."
            )
    return tuple(problems)
