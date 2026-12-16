"""P2-4: geração opt-in de LODs por decimação de cópias, com dry-run e undo.

Propósito
    Cria, para cada malha escolhida, um objeto ``<base>_LODn`` com malha própria decimada
    (modifier Decimate avaliado e gravado num novo datablock). O LOD0 nunca é alterado.

Contratos
    * Nunca chamada pela validação. A execução real exige ``enabled=True``; ``dry_run=True``
      (padrão) só devolve o plano, sem tocar na cena.
    * O LOD herda o objeto-base (transform, pai, coleções, slots de material e propriedades
      customizadas) porque é criado com ``Object.copy()``; a malha é um datablock novo.
    * O resultado é "LOD0 avaliado" decimado: modifiers do LOD0 são aplicados no LOD e o
      objeto final não tem modifiers.
    * Nomes já existentes bloqueiam o item (nada é sobrescrito). Se a criação falhar no meio,
      os objetos já criados nesta execução são removidos antes de a exceção propagar.
    * :func:`undo_lod_generation` remove os objetos e as malhas criados na sessão.
    * ``bpy`` é injetável; a lógica pura está em :mod:`catalog_anchor.core.lod_plan`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ..adapters.blender.scene_collector import collect_object_fact, resolve_bpy
from ..core.lod_plan import LodLevel, LodPlanItem, default_lod_levels, plan_lod_generation, validate_lod_levels
from ..core.models import ObjectFact

logger = logging.getLogger(__name__)

#: Nome do modifier temporário usado para decimar a cópia (removido após o bake).
LOD_DECIMATE_MODIFIER = "CA_LOD_DECIMATE"


class LodGenerationError(RuntimeError):
    """Falha acionável na geração de LODs (opt-in ausente, objeto inexistente ou criação revertida)."""


@dataclass
class LodSession:
    """Resultado de :func:`apply_lod_generation`.

    Attributes:
        items: Plano completo (aplicáveis e bloqueados), na ordem ``base -> nível``.
        dry_run: ``True`` quando nada foi criado.
        created: Nomes dos objetos LOD criados (ordem de criação).
        undone: ``True`` depois de :func:`undo_lod_generation`.
    """

    items: tuple[LodPlanItem, ...]
    dry_run: bool = True
    created: list[str] = field(default_factory=list)
    undone: bool = False

    @property
    def applicable(self) -> tuple[LodPlanItem, ...]:
        """Itens que podem ser (ou foram) executados."""
        return tuple(item for item in self.items if item.applicable)

    @property
    def blocked(self) -> tuple[LodPlanItem, ...]:
        """Itens recusados, com o motivo em ``reason``."""
        return tuple(item for item in self.items if not item.applicable)


def _missing_items(name: str, levels: Sequence[LodLevel]) -> tuple[LodPlanItem, ...]:
    return tuple(
        LodPlanItem(name, f"{name}_LOD{level.index}", level.index, level.ratio, None, None, False, "objeto inexistente na cena")
        for level in levels
    )


def plan_lods(
    object_names: Sequence[str],
    levels: Sequence[LodLevel] | None = None,
    *,
    base_facts: Sequence[ObjectFact] | None = None,
    bpy_module: Any | None = None,
) -> tuple[LodPlanItem, ...]:
    """Plano de LODs sem alterar a cena.

    Args:
        object_names: Objetos-base, na ordem desejada (repetições são ignoradas).
        levels: Níveis (padrão :func:`default_lod_levels`).
        base_facts: Fatos já coletados dos objetos-base; quando ``None`` são coletados da cena.
        bpy_module: ``bpy`` injetável.

    Raises:
        LodGenerationError: Nenhum objeto informado.
        LodPlanError: Níveis inválidos.
    """
    names = tuple(dict.fromkeys(object_names))
    if not names:
        raise LodGenerationError("Nenhum objeto informado para gerar LODs.")
    chosen = validate_lod_levels(levels if levels is not None else default_lod_levels())
    bpy_api = resolve_bpy(bpy_module)
    objects = bpy_api.data.objects
    if base_facts is None:
        base_facts = tuple(collect_object_fact(objects[name], bpy_module=bpy_api) for name in names if objects.get(name) is not None)
    facts_by_name = {fact.name: fact for fact in base_facts}

    def name_taken(candidate: str) -> bool:
        return objects.get(candidate) is not None

    items: list[LodPlanItem] = []
    for name in names:
        fact = facts_by_name.get(name)
        if fact is None:
            items.extend(_missing_items(name, chosen))
        else:
            items.extend(plan_lod_generation([fact], chosen, name_taken=name_taken))
    return tuple(items)


def _create_lod(bpy_api: Any, base: Any, item: LodPlanItem, depsgraph: Any, created: list[str]) -> None:
    """Cria o objeto LOD de ``item`` a partir de ``base``; registra o nome em ``created`` assim que ele existe."""
    clone = base.copy()  # herda transform, pai, modifiers e propriedades; ainda sem coleção
    clone.data = base.data.copy()  # malha própria: o LOD0 continua apontando para os dados originais
    clone.name = item.lod_name
    if clone.name != item.lod_name:  # o Blender renomeou (nome ocupado após a coleta): não sobrescreve nada
        bpy_api.data.objects.remove(clone, do_unlink=True)
        raise LodGenerationError(f"Não foi possível usar o nome '{item.lod_name}' para o LOD de '{item.base_name}'.")
    created.append(item.lod_name)  # a partir daqui um undo remove o objeto, mesmo que a decimação falhe
    for collection in base.users_collection:
        collection.objects.link(clone)
    decimate = clone.modifiers.new(name=LOD_DECIMATE_MODIFIER, type="DECIMATE")
    decimate.decimate_type = "COLLAPSE"
    decimate.ratio = item.ratio
    depsgraph.update()
    baked = bpy_api.data.meshes.new_from_object(clone.evaluated_get(depsgraph), depsgraph=depsgraph)
    for modifier in list(clone.modifiers):
        clone.modifiers.remove(modifier)
    previous = clone.data
    clone.data = baked
    baked.name = item.lod_name
    if previous is not None and getattr(previous, "users", 0) == 0:
        bpy_api.data.meshes.remove(previous)
    depsgraph.update()


def apply_lod_generation(
    object_names: Sequence[str],
    levels: Sequence[LodLevel] | None = None,
    *,
    enabled: bool = False,
    dry_run: bool = True,
    base_facts: Sequence[ObjectFact] | None = None,
    bpy_module: Any | None = None,
) -> LodSession:
    """Planeja ou cria os LODs dos objetos informados.

    Args:
        object_names: Objetos-base (LOD0).
        levels: Níveis a gerar (padrão :func:`default_lod_levels`).
        enabled: Opt-in explícito; sem ele a execução real é recusada.
        dry_run: ``True`` (padrão) apenas devolve o plano.
        base_facts: Fatos já coletados dos objetos-base (opcional).
        bpy_module: ``bpy`` injetável.

    Returns:
        :class:`LodSession`; use :func:`undo_lod_generation` para remover o que foi criado.

    Raises:
        LodGenerationError: Sem opt-in em execução real, nenhum objeto, ou criação revertida após falha.
        LodPlanError: Níveis inválidos.
    """
    items = plan_lods(object_names, levels, base_facts=base_facts, bpy_module=bpy_module)
    session = LodSession(items=items, dry_run=dry_run)
    if dry_run:
        return session
    if not enabled:
        raise LodGenerationError("A geração de LODs é opt-in: passe enabled=True (ou dry_run=True para ver o plano).")
    bpy_api = resolve_bpy(bpy_module)
    undo_push = getattr(getattr(bpy_api.ops, "ed", None), "undo_push", None)
    if callable(undo_push):
        undo_push(message="Catalog Anchor: geração de LODs")
    depsgraph = bpy_api.context.evaluated_depsgraph_get()
    try:
        for item in session.applicable:
            base = bpy_api.data.objects.get(item.base_name)
            if base is None:  # removido entre o plano e a execução
                raise LodGenerationError(f"O objeto '{item.base_name}' desapareceu durante a geração de LODs.")
            _create_lod(bpy_api, base, item, depsgraph, session.created)
    except Exception as exc:
        undo_lod_generation(session, bpy_module=bpy_api)
        raise LodGenerationError(f"Geração de LODs falhou e foi revertida: {exc}") from exc
    return session


def undo_lod_generation(session: LodSession, *, bpy_module: Any | None = None) -> int:
    """Remove os objetos LOD criados pela sessão (e suas malhas); devolve quantos foram removidos."""
    if session.undone:
        return 0
    bpy_api = resolve_bpy(bpy_module)
    removed = 0
    for name in reversed(session.created):
        obj = bpy_api.data.objects.get(name)
        if obj is None:
            logger.warning("LOD '%s' não existe mais; undo ignorado.", name)
            continue
        mesh = obj.data if getattr(obj, "type", "") == "MESH" else None
        bpy_api.data.objects.remove(obj, do_unlink=True)
        if mesh is not None and getattr(mesh, "users", 1) == 0:
            bpy_api.data.meshes.remove(mesh)
        removed += 1
    session.undone = True
    return removed


__all__ = [
    "LOD_DECIMATE_MODIFIER", "LodGenerationError", "LodSession", "apply_lod_generation", "plan_lods",
    "undo_lod_generation",
]
