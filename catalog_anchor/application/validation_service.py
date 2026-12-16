"""Entrada de aplicação para validação, sem dependência de bpy."""

from __future__ import annotations

from ..core.models import RuleOptions
from ..core.profiles import TargetProfile
from ..core.rules import SceneFacts, validate_scene_facts


def validate(
    scene: SceneFacts,
    *,
    selection_only: bool = False,
    profile: TargetProfile | None = None,
    options: RuleOptions | None = None,
):
    """Valida a cena (somente leitura); ``options`` vêm de ``core.config.resolve_config``."""
    return validate_scene_facts(scene, selection_only=selection_only, profile=profile, options=options)
