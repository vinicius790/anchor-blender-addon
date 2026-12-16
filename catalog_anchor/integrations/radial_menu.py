"""Menu radial (pie) e atalho para validar e exportar (P6-7). Opcional; exige o Blender (``bpy``).

Propósito
    Um menu pie com as ações de maior uso do add-on (validar a cena, exportar a seleção, exportar as
    coleções, preparar assets e abrir o último relatório), acionado por um atalho no 3D Viewport.

Ligação com o add-on
    ``register()`` e ``unregister()`` deste módulo são idempotentes e não tocam em ``catalog_anchor/__init__.py``.
    Para ativá-lo, o registro do pacote precisa chamar ``radial_menu.register()`` (e ``unregister()`` na
    desativação). Esta ligação é uma linha que pertence ao ``__init__.py`` e está descrita em ``docs/INTEGRACOES.md``.

Limites e garantias
    * Atalho padrão: Shift+Alt+C no 3D Viewport, em ``wm.keyconfigs.addon`` (não altera o keymap do usuário;
      pode ser trocado em Preferências > Keymap > Catalog Anchor).
    * Só chama operadores que o add-on já registra; não cria ação nova de escrita.
    * ``unregister()`` remove somente o keymap e as classes criados aqui.
"""

from __future__ import annotations

from typing import Any

try:
    import bpy
except ImportError:  # importável em host Python: CLASSES fica vazio e nada é registrado
    bpy = None  # type: ignore[assignment]

#: Identificador do menu pie.
PIE_MENU_ID = "CATALOG_MT_radial_pie"
#: Keymap de destino (3D Viewport) e atalho padrão.
KEYMAP_NAME = "3D View"
KEYMAP_SPACE = "VIEW_3D"
HOTKEY_TYPE = "C"
HOTKEY_MODIFIERS = {"shift": True, "alt": True}
#: Ações do menu: (bl_idname do operador, rótulo, ícone). Todas já existem no add-on.
PIE_ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("catalog_anchor.validate_scene", "Validar cena", "CHECKMARK"),
    ("catalog_anchor.export_selection", "Exportar seleção", "EXPORT"),
    ("catalog_anchor.export_collections", "Exportar coleções", "OUTLINER_COLLECTION"),
    ("catalog_anchor.prepare_assets", "Preparar assets", "MODIFIER_DATA"),
    ("catalog_anchor.open_report", "Abrir relatório", "TEXT"),
)

_KEYMAP_ENTRIES: list[tuple[Any, Any]] = []


def _menu_class() -> type:
    class CATALOG_MT_radial_pie(bpy.types.Menu):  # type: ignore[name-defined, misc]
        """Pie com as ações do Catalog Anchor (ver ``PIE_ACTIONS``)."""

        bl_idname = PIE_MENU_ID
        bl_label = "Catalog Anchor"

        def draw(self, context: Any) -> None:
            pie = self.layout.menu_pie()
            for idname, label, icon in PIE_ACTIONS:
                pie.operator(idname, text=label, icon=icon)

    return CATALOG_MT_radial_pie


CLASSES: tuple[type, ...] = (_menu_class(),) if bpy is not None else ()


def register_keymap() -> bool:
    """Cria o atalho que abre o pie. Idempotente; devolve ``False`` se não há keyconfig de add-on (ex.: sem janela)."""
    if _KEYMAP_ENTRIES:
        return True
    addon = bpy.context.window_manager.keyconfigs.addon
    if addon is None:
        return False
    keymap = addon.keymaps.new(name=KEYMAP_NAME, space_type=KEYMAP_SPACE)
    item = keymap.keymap_items.new("wm.call_menu_pie", type=HOTKEY_TYPE, value="PRESS", **HOTKEY_MODIFIERS)
    item.properties.name = PIE_MENU_ID
    _KEYMAP_ENTRIES.append((keymap, item))
    return True


def unregister_keymap() -> None:
    """Remove apenas o atalho criado por :func:`register_keymap`."""
    if not _KEYMAP_ENTRIES:
        return
    addon = bpy.context.window_manager.keyconfigs.addon
    for keymap, item in _KEYMAP_ENTRIES:
        try:
            keymap.keymap_items.remove(item)
        except (RuntimeError, ReferenceError):  # já removido pelo Blender
            continue
        if addon is not None and len(keymap.keymap_items) == 0:
            try:
                addon.keymaps.remove(keymap)
            except (RuntimeError, ReferenceError):
                continue
    _KEYMAP_ENTRIES.clear()


def register() -> None:
    """Registra o menu pie e o atalho. Chamadas repetidas não duplicam nada.

    Raises:
        RuntimeError: Chamado fora do Blender (sem ``bpy``).
    """
    if bpy is None:
        raise RuntimeError("radial_menu.register() requer o Blender e seu módulo bpy.")
    for cls in CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError as exc:
            if "already registered" not in str(exc).lower():
                raise
    register_keymap()


def unregister() -> None:
    """Remove atalho e classes criados por :func:`register`; idempotente."""
    if bpy is None:
        return
    unregister_keymap()
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except (RuntimeError, ValueError):
            continue


__all__ = [
    "CLASSES", "HOTKEY_MODIFIERS", "HOTKEY_TYPE", "KEYMAP_NAME", "KEYMAP_SPACE", "PIE_ACTIONS", "PIE_MENU_ID",
    "register", "register_keymap", "unregister", "unregister_keymap",
]
