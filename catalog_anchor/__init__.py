"""Catalog Anchor — add-on Blender para validar e exportar assets 3D."""

from __future__ import annotations

import sys

bl_info = {
    "name": "Catalog Anchor",
    "author": "Geraliza Castlevania",
    "version": (1, 2, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > Catalog",
    "description": "Audita cenas 3D e exporta assets FBX/glTF com manifesto versionado",
    "category": "Import-Export",
}

try:
    import bpy
except ImportError:  # importável em host Python para testes do núcleo
    bpy = None  # type: ignore[assignment]


def _classes():
    from .operators import CLASSES as OPERATOR_CLASSES
    from .ui import CLASSES as UI_CLASSES
    return (*OPERATOR_CLASSES, *UI_CLASSES)


def register() -> None:
    if bpy is None:
        raise RuntimeError("register() requer o Blender e seu módulo bpy.")
    try:
        for cls in _classes():
            try:
                bpy.utils.register_class(cls)
            except ValueError as exc:
                if "already registered" not in str(exc).lower():
                    raise
        bpy.types.WindowManager.catalog_anchor_last_report_html = bpy.props.StringProperty(name="Last HTML Report", default="")
        from .integrations import radial_menu
        radial_menu.register()
    except Exception:
        # Falha parcial: não deixa classes órfãs registradas (o Blender desabilitaria a extensão
        # sem chamar unregister(), e a reativação falharia com "already registered").
        unregister()
        raise
    try:
        from . import i18n
        i18n.register(bpy)
    except Exception:  # traduções são opcionais; a UI funciona em inglês/português literal
        pass


def _reset_operator_state() -> None:
    """Solta referências a datablocks guardadas pelos operadores (sessão de preparação assistida)."""
    module = sys.modules.get(f"{__name__}.operators.prepare_op")
    reset = getattr(module, "reset_session", None)
    if callable(reset):
        reset()


def unregister() -> None:
    if bpy is None:
        return
    try:
        from . import i18n
        i18n.unregister(bpy)
    except Exception:
        pass
    _reset_operator_state()
    try:
        from .integrations import radial_menu
        radial_menu.unregister()
    except ImportError:
        pass
    if hasattr(bpy.types.WindowManager, "catalog_anchor_last_report_html"):
        del bpy.types.WindowManager.catalog_anchor_last_report_html
    try:
        classes = tuple(reversed(_classes()))
    except Exception:  # importação dos operadores falhou: nada foi registrado por eles
        classes = ()
    for cls in classes:
        try:
            bpy.utils.unregister_class(cls)
        except (RuntimeError, ValueError):
            # Idempotência: uma classe já removida não deve impedir as demais.
            continue


__all__ = ["bl_info", "register", "unregister"]
