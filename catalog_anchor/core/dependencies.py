"""Resolve dependências previsíveis entre meshes, colisões, LODs e sockets."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Container, Iterable

from .models import ObjectFact
from .naming import AssetKind, classify_name, collision_target_candidates

_COLLISION_KINDS = {
    AssetKind.COLLISION_CONVEX,
    AssetKind.COLLISION_BOX,
    AssetKind.COLLISION_SPHERE,
    AssetKind.COLLISION_CAPSULE,
}
_RENDER_KINDS = {AssetKind.STATIC_MESH, AssetKind.SKELETAL_MESH}


def _asset_base(fact: ObjectFact, known_names: Container[str] | None = None) -> str | None:
    info = classify_name(fact.name)
    if fact.object_type.upper() == "MESH" and info.kind in _RENDER_KINDS:
        return fact.name
    if fact.object_type.upper() == "MESH" and info.kind is AssetKind.LOD_PART:
        return re.sub(r"_LOD\d+$", "", fact.name, flags=re.IGNORECASE)
    if fact.object_type.upper() == "MESH" and info.kind in _COLLISION_KINDS:
        candidates = collision_target_candidates(fact.name)
        # ``UCX_SM_Rock_01`` pode apontar para ``SM_Rock`` (índice) ou ``SM_Rock_01`` (sem índice): vale a que existe.
        existing = next((item for item in candidates if known_names is not None and item in known_names), None)
        return existing or re.sub(r"_\d+$", "", info.body)
    if fact.object_type.upper() == "EMPTY" and info.kind is AssetKind.SOCKET:
        return fact.parent_name
    return None


@dataclass(frozen=True)
class ScopeResolution:
    objects: tuple[ObjectFact, ...]
    requested_names: tuple[str, ...]
    auto_included_names: tuple[str, ...]


def resolve_export_scope(
    objects: Iterable[ObjectFact],
    requested_names: Iterable[str],
    *,
    include_related: bool = True,
) -> ScopeResolution:
    """Resolve um conjunto de objetos sem puxar helpers arbitrários da cena.

    Ao selecionar uma mesh, inclui apenas dependências reconhecíveis por
    convenção: colisões UCX/UBX/USP/UCP, LODs e sockets parentados. Ao selecionar
    um helper relacionado, inclui a mesh-base correspondente. Armatures que
    sejam parent diretos de uma mesh incluída também são incluídos.
    """
    all_objects = tuple(objects)
    by_name = {item.name: item for item in all_objects}
    requested = tuple(dict.fromkeys(name for name in requested_names if name in by_name))
    included = set(requested)
    mesh_names = {name for name, item in by_name.items() if item.object_type.upper() == "MESH"}
    if include_related:
        changed = True
        while changed:
            changed = False
            current = [by_name[name] for name in tuple(included)]
            asset_bases = {base for item in current if (base := _asset_base(item, mesh_names))}
            for item in all_objects:
                info = classify_name(item.name)
                candidate_base = _asset_base(item, mesh_names)
                should_include = False
                if candidate_base and candidate_base in asset_bases:
                    should_include = True
                if item.object_type.upper() == "EMPTY" and info.kind is AssetKind.SOCKET and item.parent_name in included:
                    should_include = True
                if item.object_type.upper() == "ARMATURE" and any(
                    child.parent_name == item.name
                    and child.object_type.upper() in {"MESH", "EMPTY"}
                    and child.name in included
                    for child in all_objects
                ):
                    should_include = True
                if item.object_type.upper() == "MESH" and item.parent_name in included and item.name not in included:
                    # Mesh skinned/parented directly to an included rig is a dependent render asset.
                    should_include = True
                if should_include and item.name not in included:
                    included.add(item.name)
                    changed = True
    resolved = tuple(item for item in all_objects if item.name in included)
    requested_set = set(requested)
    auto = tuple(item.name for item in resolved if item.name not in requested_set)
    return ScopeResolution(resolved, requested, auto)
