"""Adaptadores Blender; ``bpy`` é importado de forma tardia/injetável (testáveis fora do Blender)."""

from .scene_collector import CollectOptions, CollectorError, collect_object_fact, collect_scene_facts
from .selection import ModeSwitchError, SelectionError, ensure_dependencies_selectable, object_mode_guard, temporary_selection

__all__ = [
    "CollectOptions", "CollectorError", "ModeSwitchError", "SelectionError",
    "collect_object_fact", "collect_scene_facts", "ensure_dependencies_selectable", "object_mode_guard", "temporary_selection",
]
