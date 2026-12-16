"""Contextos que restauram seleção, objeto ativo e modo de interação do Blender.

``bpy`` nunca é importado no carregamento: os contextos só usam o ``context`` recebido e,
para trocar de modo, o ``bpy`` injetável (``bpy_module``) ou importado de forma tardia.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Iterable, Iterator

from .scene_collector import CollectorError, resolve_bpy

if TYPE_CHECKING:  # apenas anotações: o módulo permanece importável fora do Blender (testes host).
    import bpy

logger = logging.getLogger(__name__)

OBJECT_MODE = "OBJECT"


class SelectionError(ValueError):
    """Objetos do escopo não podem ser selecionados (fora do View Layer, ocultos ou bloqueados)."""


class ModeSwitchError(RuntimeError):
    """O Blender recusou a troca de modo necessária para ler ou exportar a cena."""


def _alive_name(obj: Any) -> str | None:
    """Nome do objeto, ou ``None`` quando a referência foi invalidada (ex.: objeto removido)."""
    try:
        return str(obj.name)
    except (ReferenceError, RuntimeError, AttributeError):
        return None


def _set_select(obj: Any, state: bool) -> bool:
    try:
        obj.select_set(state)
    except (ReferenceError, RuntimeError):
        return False
    return True


@contextmanager
def temporary_selection(
    context: bpy.types.Context,
    objects: Iterable[bpy.types.Object],
    *,
    require_selectable: bool = True,
) -> Iterator[tuple[str, ...]]:
    """Seleciona ``objects`` e restaura seleção e objeto ativo ao sair (mesmo em falha).

    O Blender ignora em silêncio ``select_set(True)`` em objetos ocultos (olho ou monitor)
    ou com seleção desativada; os exportadores oficiais usam ``use_selection`` e deixariam
    esses objetos de fora do arquivo sem qualquer aviso. Por isso o padrão é recusar o
    escopo quando algum objeto não pôde ser selecionado.

    Args:
        context: Contexto Blender.
        objects: Objetos do escopo.
        require_selectable: ``True`` (padrão) levanta :class:`SelectionError` se algum objeto
            não ficar selecionado; ``False`` apenas devolve os nomes não selecionáveis.

    Yields:
        Nomes dos objetos que não puderam ser selecionados (vazio quando todos foram).

    Raises:
        SelectionError: Objeto fora do View Layer ativo, ou não selecionável com
            ``require_selectable=True``.
    """
    view_layer = context.view_layer
    view_layer_objects = view_layer.objects
    previous_selected = tuple(context.selected_objects)
    previous_active = view_layer_objects.active
    target_objects = tuple(objects)
    available_names = set(view_layer_objects.keys())
    unavailable = [obj.name for obj in target_objects if obj.name not in available_names]
    if unavailable:
        raise SelectionError(f"Objetos fora do View Layer ativo não podem ser exportados: {unavailable}")
    try:
        for obj in tuple(context.selected_objects):
            obj.select_set(False)
        for obj in target_objects:
            obj.select_set(True)
        unselectable = tuple(obj.name for obj in target_objects if not obj.select_get())
        if unselectable and require_selectable:
            raise SelectionError(
                "Objetos ocultos ou com seleção desativada ficariam fora do arquivo exportado: "
                f"{list(unselectable)}. Torne-os visíveis e selecionáveis (olho, monitor e seta de seleção) "
                "e tente novamente."
            )
        selectable = tuple(obj for obj in target_objects if obj.name not in unselectable)
        preferred_active = next((obj for obj in selectable if obj.type in {"MESH", "ARMATURE"}), None)
        view_layer.objects.active = (
            preferred_active if preferred_active is not None
            else selectable[0] if selectable else None
        )
        yield unselectable
    finally:
        for obj in tuple(context.selected_objects):
            _set_select(obj, False)
        for obj in previous_selected:
            if _alive_name(obj) in available_names:
                _set_select(obj, True)
        restored = previous_active if previous_active is not None and _alive_name(previous_active) in available_names else None
        view_layer.objects.active = restored


def ensure_dependencies_selectable(unselectable: Iterable[str], dependencies: Iterable[str]) -> tuple[str, ...]:
    """Recusa o escopo quando uma *dependência* incluída automaticamente não pôde ser selecionada.

    Objetos pedidos pelo usuário que estão ocultos apenas ficam fora do escopo (o chamador os
    registra); já colisões, LODs e sockets exigidos pelo asset não podem sumir em silêncio.

    Returns:
        Nomes não selecionáveis que **não** são dependências (os pedidos pelo usuário).

    Raises:
        SelectionError: Alguma dependência ficou sem seleção.
    """
    blocked = tuple(unselectable)
    needed = set(dependencies)
    missing = sorted(name for name in blocked if name in needed)
    if missing:
        raise SelectionError(
            "Dependências ocultas ou com seleção desativada ficariam fora do arquivo exportado: "
            f"{missing}. Torne-as visíveis e selecionáveis ou desative 'Include Related Helpers'."
        )
    return tuple(name for name in blocked if name not in needed)


def _set_object_mode(mode: str, bpy_module: Any | None) -> None:
    try:
        bpy_api = resolve_bpy(bpy_module)
    except CollectorError as exc:
        raise ModeSwitchError(str(exc)) from exc
    operator = bpy_api.ops.object.mode_set
    poll = getattr(operator, "poll", None)
    try:
        if callable(poll) and not poll():
            raise ModeSwitchError(f"O Blender não permite entrar no modo '{mode}' neste contexto.")
        operator(mode=mode)
    except (RuntimeError, TypeError) as exc:
        if isinstance(exc, ModeSwitchError):
            raise
        raise ModeSwitchError(f"Não foi possível entrar no modo '{mode}': {exc}") from exc


@contextmanager
def object_mode_guard(context: bpy.types.Context, *, bpy_module: Any | None = None) -> Iterator[str]:
    """Garante o modo Objeto durante o bloco e restaura o modo anterior ao sair.

    No modo de edição/escultura/pose os dados de ``obj.data`` ficam defasados (ou vão para
    o BMesh de edição); ler a cena ou exportar nesse estado produz fatos errados. Os
    exportadores oficiais também forçam o modo Objeto sem restaurá-lo, então o usuário
    perderia o modo em que estava. Entre este contexto e a seleção temporária use a ordem
    ``object_mode_guard`` externo, ``temporary_selection`` interno: a seleção e o objeto
    ativo voltam antes da restauração do modo.

    Args:
        context: Contexto Blender.
        bpy_module: ``bpy`` injetável (testes).

    Yields:
        O modo anterior do objeto ativo (``"OBJECT"`` quando nada foi alterado).

    Raises:
        ModeSwitchError: O Blender recusou sair do modo atual (nada é alterado).
    """
    view_layer = context.view_layer
    active = view_layer.objects.active
    try:
        previous_mode = str(getattr(active, "mode", OBJECT_MODE) or OBJECT_MODE) if active is not None else OBJECT_MODE
    except (ReferenceError, RuntimeError):
        previous_mode, active = OBJECT_MODE, None
    switched = False
    if active is not None and previous_mode != OBJECT_MODE:
        _set_object_mode(OBJECT_MODE, bpy_module)
        switched = True
    try:
        yield previous_mode
    finally:
        if switched:
            try:
                if _alive_name(active) is not None:
                    if view_layer.objects.active is not active:
                        view_layer.objects.active = active
                    _set_object_mode(previous_mode, bpy_module)
            except ModeSwitchError as exc:
                logger.warning("Modo '%s' não restaurado: %s", previous_mode, exc)


__all__ = [
    "ModeSwitchError", "OBJECT_MODE", "SelectionError", "ensure_dependencies_selectable", "object_mode_guard", "temporary_selection",
]
