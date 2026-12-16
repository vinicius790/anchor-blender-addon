"""Convenções de nomes de assets; única fonte de verdade do projeto."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re

from .report import Issue, IssueLevel


class AssetKind(str, Enum):
    STATIC_MESH = "static_mesh"
    SKELETAL_MESH = "skeletal_mesh"
    SKELETON = "skeleton"
    MATERIAL = "material"
    COLLISION_CONVEX = "collision_convex"
    COLLISION_BOX = "collision_box"
    COLLISION_SPHERE = "collision_sphere"
    COLLISION_CAPSULE = "collision_capsule"
    SOCKET = "socket"
    LOD_PART = "lod_part"
    UNKNOWN = "unknown"


# Prefixos longos/mais específicos antes dos prefixos curtos.
PREFIX_RULES: dict[str, AssetKind] = {
    "SKEL_": AssetKind.SKELETON,
    "SOCKET_": AssetKind.SOCKET,
    "UCX_": AssetKind.COLLISION_CONVEX,
    "UBX_": AssetKind.COLLISION_BOX,
    "USP_": AssetKind.COLLISION_SPHERE,
    "UCP_": AssetKind.COLLISION_CAPSULE,
    "SM_": AssetKind.STATIC_MESH,
    "SK_": AssetKind.SKELETAL_MESH,
    "M_": AssetKind.MATERIAL,
}
ASSET_KIND = {kind.value: kind for kind in AssetKind}


@dataclass(frozen=True)
class ClassifiedName:
    kind: AssetKind
    prefix: str = ""
    body: str = ""
    lod_index: int | None = None


def classify_name(name: str) -> ClassifiedName:
    if not isinstance(name, str):
        return ClassifiedName(AssetKind.UNKNOWN)
    for prefix, kind in PREFIX_RULES.items():
        if name.startswith(prefix):
            body = name[len(prefix):]
            lod = re.search(r"_LOD(\d+)$", body, re.IGNORECASE)
            try:
                index = int(lod.group(1)) if lod else None
            except ValueError:  # milhares de dígitos excedem o limite de conversão de int do Python
                index = None
            if lod and kind in {AssetKind.STATIC_MESH, AssetKind.SKELETAL_MESH}:
                kind = AssetKind.LOD_PART
            return ClassifiedName(kind, prefix, body, index)
    return ClassifiedName(AssetKind.UNKNOWN, body=name)


_TRAILING_INDEX = re.compile(r"_\d+$")
_COLLISION_PREFIX_KINDS = frozenset({
    AssetKind.COLLISION_CONVEX, AssetKind.COLLISION_BOX, AssetKind.COLLISION_SPHERE, AssetKind.COLLISION_CAPSULE,
})


def collision_target_candidates(name: str) -> tuple[str, ...]:
    """Nomes de mesh que uma colisão (``UCX_``/``UBX_``/``USP_``/``UCP_``) pode referenciar.

    O índice final ``_NN`` é opcional e, como o importador do Unreal, o nome completo também é aceito: para
    ``UCX_SM_Rock_01`` a mesh pode ser ``SM_Rock`` (``_01`` é o índice da colisão) ou ``SM_Rock_01`` (a colisão
    não tem índice). A forma sem índice vem primeiro por ser a convenção ``UCX_<Malha>_<NN>``.

    Returns:
        Candidatos sem repetição; vazio quando ``name`` não é uma colisão ou não tem corpo.
    """
    info = classify_name(name)
    if info.kind not in _COLLISION_PREFIX_KINDS or not info.body:
        return ()
    stripped = _TRAILING_INDEX.sub("", info.body)
    return tuple(dict.fromkeys(item for item in (stripped, info.body) if item))


def validate_name(
    name: str,
    *,
    allowed_kinds: set[AssetKind] | None = None,
    require_prefix: bool = True,
    object_path: str = "",
) -> list[Issue]:
    issues: list[Issue] = []
    path = object_path or (name if isinstance(name, str) else repr(name))

    def error(code: str, message: str) -> None:
        issues.append(Issue(IssueLevel.ERROR, code, message, path))

    # O tipo é checado antes de classificar: ``None``/``int`` viram NAME_INVALID em vez de AttributeError.
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        error("NAME_INVALID", "Use letras ASCII, números e underscore; comece por uma letra.")
        return issues
    info = classify_name(name)
    if info.kind is AssetKind.UNKNOWN:
        if require_prefix:
            error("NAME_MISSING_PREFIX", "Nome sem prefixo de export reconhecido.")
    elif not info.body or info.body.startswith("_") or info.body.endswith("_"):
        error("NAME_EMPTY_BODY", "O nome deve conter um identificador válido após o prefixo.")
    if allowed_kinds is not None and info.kind not in allowed_kinds:
        error("NAME_WRONG_KIND", f"Prefixo incompatível com o objeto: {info.kind.value}.")
    if info.lod_index is not None and info.lod_index < 0:
        error("LOD_INDEX_INVALID", "O índice de LOD deve ser não negativo.")
    return issues


def valid(name: str) -> bool:
    return not validate_name(name)
