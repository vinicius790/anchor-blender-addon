"""Compatibilidade: coleta de fatos delegada ao adaptador Blender canônico."""

from ..adapters.blender.scene_collector import collect_object_fact, collect_scene_facts

__all__ = ["collect_scene_facts", "collect_object_fact"]
