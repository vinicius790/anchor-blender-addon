"""P2-14: exporta a partir de cópias temporárias numa coleção temporária.

A cena original nunca é modificada: os objetos são duplicados (objeto + dados) numa
coleção temporária, os pivôs são ajustados **somente nas cópias**, o exportador roda sobre
as cópias e, ao final (inclusive em erro), cópias, dados e coleção são removidos e
seleção, objeto ativo e modo são restaurados. ``bpy`` é injetável (testes com fakes).

Contratos validados no Blender real (``tests/blender/run_suite_features.py``):

* a hierarquia entre os objetos exportados é preservada (cada cópia filha é reparentada à
  cópia do pai, nunca ao original);
* ajustes de pivô valem para as cópias-raiz; filhos mantêm a posição no mundo (exceto em
  ``WORLD_ORIGIN``, em que o conjunto inteiro acompanha a raiz);
* qualquer tipo de dados (malha, curva, armature, câmera...) é removido na limpeza;
* a limpeza continua mesmo se uma etapa falhar, e o estado de seleção/modo é restaurado;
* com ``keep_names=True`` as cópias assumem os nomes dos originais durante a exportação
  (os originais ficam com nome provisório e recuperam o nome ao final), de modo que o arquivo
  exportado e a validação de nomenclatura vejam ``SM_Hero`` e não ``SM_Hero.001``.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Sequence

from ..adapters.blender.scene_collector import resolve_bpy

logger = logging.getLogger(__name__)

PIVOT_KEEP = "KEEP"
PIVOT_BOUNDING_BOX_CENTER = "BOUNDING_BOX_CENTER"
PIVOT_BOTTOM_CENTER = "BOTTOM_CENTER"
PIVOT_WORLD_ORIGIN = "WORLD_ORIGIN"
PIVOT_MODES: tuple[str, ...] = (PIVOT_KEEP, PIVOT_BOUNDING_BOX_CENTER, PIVOT_BOTTOM_CENTER, PIVOT_WORLD_ORIGIN)
TEMP_COLLECTION_PREFIX = "CatalogAnchor_TempExport"
#: Sufixo do nome provisório dos originais durante ``keep_names=True``.
PARKED_NAME_SUFFIX = ".catalog_anchor_src"


class TempCopyExportError(RuntimeError):
    """Falha acionável na exportação por cópias temporárias."""


@dataclass(frozen=True)
class TempCopyResult:
    """Resultado de :func:`export_from_temporary_copies`.

    Attributes:
        value: Retorno do callback de exportação.
        copy_names: Nomes das cópias exportadas (já removidas ao retornar).
        source_names: Nomes dos objetos originais, em ordem.
        pivot_mode: Modo de pivô aplicado.
    """

    value: Any
    copy_names: tuple[str, ...]
    source_names: tuple[str, ...]
    pivot_mode: str


def pivot_offset(bound_box: Sequence[Sequence[float]], mode: str) -> tuple[float, float, float]:
    """Deslocamento local do pivô desejado em relação à origem do objeto.

    Raises:
        TempCopyExportError: Modo desconhecido ou ``bound_box`` vazio.
    """
    if mode not in PIVOT_MODES:
        raise TempCopyExportError(f"Modo de pivô '{mode}' inválido. Use um de: {', '.join(PIVOT_MODES)}.")
    if mode in (PIVOT_KEEP, PIVOT_WORLD_ORIGIN):
        return (0.0, 0.0, 0.0)
    if not bound_box:
        raise TempCopyExportError("Objeto sem bound_box: não é possível calcular o pivô.")
    lows = [min(float(c[i]) for c in bound_box) for i in range(3)]
    highs = [max(float(c[i]) for c in bound_box) for i in range(3)]
    center = [(a + b) / 2.0 for a, b in zip(lows, highs)]
    if mode == PIVOT_BOTTOM_CENTER:
        center[2] = lows[2]
    return (center[0], center[1], center[2])


def _default_translation(offset: tuple[float, float, float]) -> Any:
    try:
        from mathutils import Matrix  # type: ignore[import-not-found]
    except ImportError as exc:
        raise TempCopyExportError("Ajuste de pivô exige mathutils (execute no Blender) ou 'translation_matrix'.") from exc
    return Matrix.Translation(offset)


def _update_view_layer(bpy_api: Any) -> None:
    """Recalcula as matrizes em cache (``matrix_world``); dublês sem ``update`` são ignorados."""
    update = getattr(bpy_api.context.view_layer, "update", None)
    if callable(update):
        update()


def _apply_pivot(
    copy: Any, mode: str, translation_matrix: Callable[[tuple[float, float, float]], Any]
) -> None:
    """Move o pivô de uma cópia sem mover a geometria no mundo (exceto ``WORLD_ORIGIN``)."""
    if mode == PIVOT_KEEP:
        return
    has_parent = getattr(copy, "parent", None) is not None
    if mode == PIVOT_WORLD_ORIGIN:
        if has_parent:  # ``location`` é relativa ao pai: zere a translação no espaço do mundo.
            world = copy.matrix_world.copy()
            world.translation = (0.0, 0.0, 0.0)
            copy.matrix_world = world
        else:
            copy.location = (0.0, 0.0, 0.0)
        return
    offset = pivot_offset(tuple(copy.bound_box), mode)
    if offset == (0.0, 0.0, 0.0) or copy.type != "MESH":
        return
    copy.data.transform(translation_matrix((-offset[0], -offset[1], -offset[2])))
    if has_parent:
        copy.matrix_world = copy.matrix_world @ translation_matrix(offset)
        return
    world = copy.matrix_world
    delta = tuple(sum(float(world[i][j]) * offset[j] for j in range(3)) for i in range(3))
    copy.location = tuple(float(copy.location[i]) + delta[i] for i in range(3))


def _snapshot_state(bpy_api: Any) -> dict[str, Any]:
    context = bpy_api.context
    view_layer = context.view_layer
    active = view_layer.objects.active
    return {
        "selected": tuple(o.name for o in view_layer.objects if o is not None and o.select_get()),
        "active": active.name if active is not None else None,
        "mode": getattr(active, "mode", "OBJECT") if active is not None else "OBJECT",
    }


def _restore_state(bpy_api: Any, state: dict[str, Any]) -> None:
    view_layer = bpy_api.context.view_layer
    # Objetos removidos continuam como ``None`` em ``view_layer.objects`` até a próxima atualização.
    _update_view_layer(bpy_api)
    wanted = set(state["selected"])
    for obj in view_layer.objects:
        if obj is not None:
            obj.select_set(obj.name in wanted)
    active = bpy_api.data.objects.get(state["active"]) if state["active"] else None
    view_layer.objects.active = active
    if active is not None and state["mode"] != "OBJECT":
        try:
            bpy_api.ops.object.mode_set(mode=state["mode"])
        except RuntimeError as exc:  # pragma: no cover - depende do contexto real
            logger.warning("Modo '%s' não restaurado: %s", state["mode"], exc)


def _remove_data_block(bpy_api: Any, block: Any) -> None:
    """Remove um datablock órfão de qualquer tipo (malha, curva, armature, câmera...)."""
    if getattr(block, "users", 0) != 0:
        return
    batch_remove = getattr(bpy_api.data, "batch_remove", None)
    if callable(batch_remove):
        batch_remove(ids=(block,))
    else:  # dublês de teste só modelam malhas
        bpy_api.data.meshes.remove(block)


def _park_name(block: Any, parked: list[tuple[Any, str]]) -> None:
    """Dá um nome provisório a ``block`` para que a cópia possa assumir o nome original."""
    original = str(block.name)
    block.name = f"{original}{PARKED_NAME_SUFFIX}"
    if block.name == original:
        raise TempCopyExportError(
            f"Não foi possível liberar o nome '{original}' (nome longo demais ou datablock protegido)."
        )
    parked.append((block, original))


def _hierarchy_depth(index: int, parents: Sequence[int | None]) -> int:
    depth, current, seen = 0, parents[index], {index}
    while current is not None and current not in seen:
        seen.add(current)
        depth += 1
        current = parents[current]
    return depth


def _cleanup(
    bpy_api: Any,
    copies: Sequence[Any],
    data_blocks: Sequence[Any],
    collection: Any,
    parked: Sequence[tuple[Any, str]],
    state: dict[str, Any],
) -> list[Exception]:
    """Desfaz tudo; cada etapa é independente para que uma falha não deixe resíduos das demais."""
    problems: list[Exception] = []

    def attempt(label: str, action: Callable[[], None]) -> None:
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - a limpeza deve prosseguir
            logger.warning("Limpeza da exportação temporária: %s falhou: %s", label, exc)
            problems.append(exc)

    for clone in copies:
        attempt("remover cópia", lambda clone=clone: bpy_api.data.objects.remove(clone, do_unlink=True))
    for block in data_blocks:
        attempt("remover dados", lambda block=block: _remove_data_block(bpy_api, block))
    if collection is not None:
        attempt("remover coleção", lambda: bpy_api.data.collections.remove(collection))
    for block, original in reversed(parked):
        attempt("restaurar nome", lambda block=block, original=original: setattr(block, "name", original))
    attempt("restaurar seleção", lambda: _restore_state(bpy_api, state))
    return problems


@contextmanager
def temporary_copies(
    object_names: Sequence[str],
    *,
    pivot_mode: str = PIVOT_KEEP,
    bpy_module: Any | None = None,
    translation_matrix: Callable[[tuple[float, float, float]], Any] | None = None,
    keep_names: bool = False,
) -> Iterator[tuple[Any, ...]]:
    """Cria cópias numa coleção temporária e garante limpeza e restauração de estado.

    Args:
        object_names: Nomes dos objetos originais (repetições são ignoradas).
        pivot_mode: Um de :data:`PIVOT_MODES`; aplicado às cópias-raiz.
        bpy_module: ``bpy`` injetável.
        translation_matrix: Fábrica de matriz de translação (padrão ``mathutils``).
        keep_names: Cópias (e seus dados) assumem os nomes dos originais enquanto existirem;
            os originais ficam provisoriamente com o sufixo :data:`PARKED_NAME_SUFFIX`.

    Yields:
        Cópias selecionadas (a primeira é o objeto ativo).

    Raises:
        TempCopyExportError: Lista vazia, objeto inexistente, pivô inválido ou limpeza incompleta.
    """
    bpy_api = resolve_bpy(bpy_module)
    if pivot_mode not in PIVOT_MODES:
        raise TempCopyExportError(f"Modo de pivô '{pivot_mode}' inválido. Use um de: {', '.join(PIVOT_MODES)}.")
    names = tuple(dict.fromkeys(object_names))
    if not names:
        raise TempCopyExportError("Nenhum objeto informado para exportar a partir de cópias temporárias.")
    sources = []
    for name in names:
        obj = bpy_api.data.objects.get(name)
        if obj is None:
            raise TempCopyExportError(f"Objeto '{name}' não existe na cena; atualize a seleção e tente de novo.")
        sources.append(obj)
    index_by_name = {name: index for index, name in enumerate(names)}
    parent_index: list[int | None] = [
        index_by_name.get(getattr(getattr(source, "parent", None), "name", None)) for source in sources
    ]
    state = _snapshot_state(bpy_api)
    collection: Any = None
    copies: list[Any] = []
    data_blocks: list[Any] = []
    parked: list[tuple[Any, str]] = []
    translate = translation_matrix or _default_translation
    failure: BaseException | None = None
    try:
        # Tudo que altera a cena fica dentro do ``try``: se a troca de modo ou o ``link`` da coleção falhar,
        # a coleção recém-criada ainda é removida e o modo/seleção originais são restaurados.
        if state["mode"] != "OBJECT":
            bpy_api.ops.object.mode_set(mode="OBJECT")
        _update_view_layer(bpy_api)
        collection = bpy_api.data.collections.new(TEMP_COLLECTION_PREFIX)
        bpy_api.context.scene.collection.children.link(collection)
        for source in sources:
            original_name = str(source.name)
            data = getattr(source, "data", None)
            original_data_name = str(data.name) if data is not None else ""
            if keep_names:
                _park_name(source, parked)
                if data is not None and not original_data_name.endswith(PARKED_NAME_SUFFIX):
                    _park_name(data, parked)
            clone = source.copy()
            if data is not None:
                clone.data = data.copy()
                data_blocks.append(clone.data)
            if keep_names:
                clone.name = original_name
                if data is not None:
                    clone.data.name = original_data_name
            collection.objects.link(clone)
            copies.append(clone)
        for index, clone in enumerate(copies):  # a hierarquia fica entre as cópias, nunca com os originais
            if parent_index[index] is not None:
                clone.parent = copies[parent_index[index]]
        children = [index for index, parent in enumerate(parent_index) if parent is not None]
        keep_child_worlds = bool(children) and pivot_mode in (PIVOT_BOUNDING_BOX_CENTER, PIVOT_BOTTOM_CENTER)
        worlds = {index: copies[index].matrix_world.copy() for index in children} if keep_child_worlds else {}
        for index, clone in enumerate(copies):
            if parent_index[index] is None:
                _apply_pivot(clone, pivot_mode, translate)
        if keep_child_worlds:  # o pivô das raízes mudou: filhos devem permanecer onde estavam no mundo
            _update_view_layer(bpy_api)
            for index in sorted(children, key=lambda item: _hierarchy_depth(item, parent_index)):
                copies[index].matrix_world = worlds[index]
        view_layer = bpy_api.context.view_layer
        for obj in view_layer.objects:
            if obj is not None:
                obj.select_set(False)
        for clone in copies:
            clone.select_set(True)
        view_layer.objects.active = copies[0]
        yield tuple(copies)
    except BaseException as exc:
        failure = exc
        raise
    finally:
        problems = _cleanup(bpy_api, copies, data_blocks, collection, parked, state)
        if problems and failure is None:
            raise TempCopyExportError(
                f"Limpeza incompleta após a exportação temporária ({len(problems)} falha(s)): {problems[0]}"
            ) from problems[0]


def export_from_temporary_copies(
    object_names: Sequence[str],
    export: Callable[[tuple[Any, ...]], Any],
    *,
    pivot_mode: str = PIVOT_KEEP,
    bpy_module: Any | None = None,
    translation_matrix: Callable[[tuple[float, float, float]], Any] | None = None,
    keep_names: bool = False,
) -> TempCopyResult:
    """Executa ``export(copias)`` sobre cópias temporárias; a cena original fica intacta.

    Args:
        object_names: Objetos originais a exportar.
        export: Callback que recebe as cópias (já selecionadas) e exporta.
        pivot_mode: Um de :data:`PIVOT_MODES`.
        bpy_module: ``bpy`` injetável.
        translation_matrix: Fábrica de matriz de translação (padrão ``mathutils``).
        keep_names: Ver :func:`temporary_copies`.

    Returns:
        :class:`TempCopyResult`; exceções do ``export`` propagam após a limpeza.
    """
    with temporary_copies(
        object_names, pivot_mode=pivot_mode, bpy_module=bpy_module,
        translation_matrix=translation_matrix, keep_names=keep_names,
    ) as copies:
        names = tuple(c.name for c in copies)
        value = export(copies)
    return TempCopyResult(value=value, copy_names=names, source_names=tuple(dict.fromkeys(object_names)), pivot_mode=pivot_mode)


__all__ = [
    "PARKED_NAME_SUFFIX", "PIVOT_BOTTOM_CENTER", "PIVOT_BOUNDING_BOX_CENTER", "PIVOT_KEEP", "PIVOT_MODES",
    "PIVOT_WORLD_ORIGIN", "TEMP_COLLECTION_PREFIX", "TempCopyExportError", "TempCopyResult",
    "export_from_temporary_copies", "pivot_offset", "temporary_copies",
]
