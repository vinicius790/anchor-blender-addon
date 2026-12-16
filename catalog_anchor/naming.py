"""Compatibilidade retroativa: encaminha naming legado para o núcleo canônico."""

from __future__ import annotations

from .core.naming import valid


def suggest(role: str, side: str = "C") -> str:
    """Sugere nome de controle sem declará-lo como tipo de asset exportável."""
    normalized_side = str(side).upper()
    if normalized_side not in {"L", "R", "C"}:
        raise ValueError("side deve ser L, R ou C")
    clean_role = "_".join(part for part in str(role).strip().split() if part)
    if not clean_role or any(not (c.isalnum() or c == "_") for c in clean_role):
        raise ValueError("role deve conter apenas letras, números ou underscore")
    return f"CTRL_{normalized_side}_{clean_role}"


__all__ = ["valid", "suggest"]
