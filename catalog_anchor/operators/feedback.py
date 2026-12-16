"""Aviso ao fim de um lote no Blender: toast (popup breve) e som curto (P4-2).

Só é chamado quando o operador foi configurado com a notificação ligada (opt-in; padrão desligado).
A decisão do que avisar e o áudio em si estão em :mod:`catalog_anchor.application.notify`; aqui
ficam apenas as chamadas que dependem de ``bpy`` e de ``aud``. Falhas de áudio nunca interrompem
o fluxo: o lote já terminou e o aviso é acessório.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import bpy

from ..application.notify import write_chime_file
from ..i18n import tr

LOGGER = logging.getLogger(__name__)

_ICONS: dict[str, str] = {"INFO": "CHECKMARK", "WARNING": "ERROR", "ERROR": "CANCEL"}
_DEVICE: Any = None


def show_toast(context: Any, text: str, level: str = "INFO") -> None:
    """Mostra ``text`` num popup breve que fecha ao mover o mouse.

    Blender não tem toast nativo; o popup de ``window_manager`` é o equivalente mais próximo e
    não bloqueia o lote (a chamada volta imediatamente).
    """
    icon = _ICONS.get(level, "INFO")

    def draw(self, _context: Any) -> None:
        self.layout.label(text=text, icon=icon)

    try:
        context.window_manager.popup_menu(draw, title=tr("Catalog Anchor"), icon=icon)
    except (AttributeError, RuntimeError, TypeError) as exc:
        LOGGER.warning("Toast indisponível neste contexto: %s", exc)


def _device() -> Any:
    global _DEVICE
    if _DEVICE is None:
        import aud

        _DEVICE = aud.Device()
    return _DEVICE


def play_chime(success: bool) -> bool:
    """Toca o aviso sonoro (dois tons). Devolve ``False`` se o áudio não estiver disponível."""
    try:
        import aud
    except ImportError:
        return False
    folder = Path(bpy.app.tempdir) / "catalog_anchor_sounds"
    try:
        path = write_chime_file(folder, success)
        _device().play(aud.Sound.file(str(path)))
    except Exception as exc:  # áudio é opcional: dispositivo ausente, pasta sem permissão etc.
        LOGGER.warning("Aviso sonoro não tocado: %s", exc)
        return False
    return True


__all__ = ["play_chime", "show_toast"]
