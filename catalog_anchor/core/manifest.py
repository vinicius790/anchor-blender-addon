"""Construção de manifesto Catalog Anchor v3, sem dependência de Blender."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .models import SceneFacts
from .naming import AssetKind, classify_name, collision_target_candidates
from .paths import sanitize_basename
from .profiles import TargetProfile, get_profile


class ExportTarget(str, Enum):
    GODOT = "godot"
    UNITY = "unity"
    UNREAL = "unreal"
    WEB = "web"


@dataclass
class SocketEntry:
    name: str
    parent: str | None
    location_local: tuple[float, float, float]
    rotation_local_euler_deg: tuple[float, float, float]
    location_world: tuple[float, float, float] | None
    rotation_world_euler_deg: tuple[float, float, float] | None


@dataclass
class HelperEntry:
    name: str
    parent: str | None
    parent_type: str | None
    location_local: tuple[float, float, float]
    rotation_local_euler_deg: tuple[float, float, float]
    scale_local: tuple[float, float, float]
    collections: list[str]


@dataclass
class MaterialEntry:
    name: str
    used_by: list[str] = field(default_factory=list)
    diffuse_color: tuple[float, float, float, float] | None = None
    use_nodes: bool = False
    principled_pbr: dict[str, Any] = field(default_factory=dict)
    image_names: list[str] = field(default_factory=list)
    node_types: list[str] = field(default_factory=list)


@dataclass
class MeshEntry:
    name: str
    kind: str
    lod_index: int | None
    materials: list[str]
    collections: list[str]
    parent: str | None
    location_local: tuple[float, float, float]
    rotation_local_euler_deg: tuple[float, float, float]
    scale_local: tuple[float, float, float]
    dimensions: tuple[float, float, float] | None
    location_world: tuple[float, float, float] | None
    rotation_world_euler_deg: tuple[float, float, float] | None
    scale_world: tuple[float, float, float] | None
    data_name: str | None
    vertex_count: int | None
    edge_count: int | None
    polygon_count: int | None
    triangle_count: int | None
    non_manifold_edge_count: int | None
    degenerate_face_count: int | None
    material_slot_count: int | None
    empty_material_slots: int
    modifier_names: list[str]
    shape_key_count: int


def _target_value(target: ExportTarget | str) -> str:
    return str(getattr(target, "value", target)).lower()


def _stable_id(target: str, basename: str, name: str, collections: tuple[str, ...]) -> str:
    seed = "|".join((target, basename, name, "/".join(sorted(collections))))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def _scoped_collections(scene: SceneFacts, objects: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Inclui somente Collections relacionadas aos objetos e ancestrais."""
    by_name = {item.name: item for item in scene.collections}
    selected_object_names = {obj.name for obj in objects}
    included: set[str] = set()
    pending = [name for obj in objects for name in obj.collection_names]
    pending.extend(
        item.name for item in scene.collections
        if selected_object_names.intersection(item.object_names)
    )
    while pending:
        name = pending.pop()
        if name in included:
            continue
        included.add(name)
        entry = by_name.get(name)
        if entry and entry.parent_name:
            pending.append(entry.parent_name)

    return [
        {
            "name": item.name,
            "parent": item.parent_name,
            "objects": sorted(set(item.object_names).intersection(selected_object_names)),
            "children": [name for name in item.child_names if name in included],
        }
        for item in sorted(scene.collections, key=lambda value: (value.parent_name or "", value.name))
        if item.name in included
    ]


def build_export_manifest(
    scene: SceneFacts,
    *,
    target: ExportTarget | str,
    source_blend: str = "",
    asset_basename: str = "export",
    selection_only: bool = False,
    profile: TargetProfile | None = None,
    export_status: str = "prepared",
    output_files: list[dict[str, Any]] | None = None,
    addon_version: str = "1.2.0",
    export_format: str | None = None,
    export_options: dict[str, Any] | None = None,
    verification_level: str = "not_exported",
    external_validator: str = "not_run",
) -> dict[str, Any]:
    """Gera manifesto v3 e registra apenas fatos efetivamente coletados."""
    target_name = _target_value(target)
    selected_profile = profile or get_profile(target_name)
    basename = sanitize_basename(asset_basename)
    fmt = (export_format or selected_profile.default_format).upper()
    file_forward, file_up = selected_profile.axes_for_format(fmt)
    objects = tuple(obj for obj in scene.objects if obj.is_selected) if selection_only else scene.objects

    meshes: list[dict[str, Any]] = []
    sockets: list[dict[str, Any]] = []
    helpers: list[dict[str, Any]] = []
    collisions: list[dict[str, Any]] = []
    materials: dict[str, MaterialEntry] = {}
    mesh_names = {fact.name for fact in objects if fact.object_type.upper() == "MESH"}

    for fact in objects:
        kind = classify_name(fact.name)
        if fact.object_type.upper() == "EMPTY":
            if kind.kind is AssetKind.SOCKET:
                sockets.append(asdict(SocketEntry(
                    name=fact.name,
                    parent=fact.parent_name,
                    location_local=fact.location,
                    rotation_local_euler_deg=fact.rotation_euler_deg,
                    location_world=fact.world_location,
                    rotation_world_euler_deg=fact.world_rotation_euler_deg,
                )))
            else:
                helpers.append(asdict(HelperEntry(
                    name=fact.name,
                    parent=fact.parent_name,
                    parent_type=fact.parent_type,
                    location_local=fact.location,
                    rotation_local_euler_deg=fact.rotation_euler_deg,
                    scale_local=fact.scale,
                    collections=list(fact.collection_names),
                )))
            continue
        if fact.object_type.upper() != "MESH":
            continue

        mesh_data = asdict(MeshEntry(
            name=fact.name,
            kind=kind.kind.value,
            lod_index=kind.lod_index,
            materials=list(fact.material_names),
            collections=list(fact.collection_names),
            parent=fact.parent_name,
            location_local=fact.location,
            rotation_local_euler_deg=fact.rotation_euler_deg,
            scale_local=fact.scale,
            dimensions=fact.dimensions,
            location_world=fact.world_location,
            rotation_world_euler_deg=fact.world_rotation_euler_deg,
            scale_world=fact.world_scale,
            data_name=fact.data_name,
            vertex_count=fact.vertex_count,
            edge_count=fact.edge_count,
            polygon_count=fact.polygon_count,
            triangle_count=fact.triangle_count,
            non_manifold_edge_count=fact.non_manifold_edge_count,
            degenerate_face_count=fact.degenerate_face_count,
            material_slot_count=fact.material_slot_count,
            empty_material_slots=fact.empty_material_slots,
            modifier_names=list(fact.modifier_names),
            shape_key_count=fact.shape_key_count,
        ))
        mesh_data["asset_id"] = _stable_id(target_name, basename, fact.name, fact.collection_names)
        meshes.append(mesh_data)
        if kind.kind in {
            AssetKind.COLLISION_CONVEX, AssetKind.COLLISION_BOX,
            AssetKind.COLLISION_SPHERE, AssetKind.COLLISION_CAPSULE,
        }:
            collisions.append({
                "name": fact.name,
                # ``UCX_SM_Rock_01``: a mesh é ``SM_Rock`` (índice) ou ``SM_Rock_01`` (sem índice); vale a que existe.
                "target_mesh": next(
                    (item for item in collision_target_candidates(fact.name) if item in mesh_names),
                    re.sub(r"_\d+$", "", kind.body),
                ),
                "kind": kind.kind.value,
                "dimensions": fact.dimensions,
                "location_local": fact.location,
                "rotation_local_euler_deg": fact.rotation_euler_deg,
                "vertex_count": fact.vertex_count,
                "triangle_count": fact.triangle_count,
            })
        for material in fact.material_names:
            entry = materials.setdefault(material, MaterialEntry(name=material))
            if fact.name not in entry.used_by:
                entry.used_by.append(fact.name)

    material_facts = {item.name: item for item in scene.materials}
    in_scope_names = {obj.name for obj in objects}
    for name, entry in materials.items():
        fact = material_facts.get(name)
        if fact is not None:
            entry.diffuse_color = fact.diffuse_color
            entry.use_nodes = fact.use_nodes
            entry.principled_pbr = dict(fact.principled_pbr)
            entry.image_names = list(fact.image_names)
            entry.node_types = list(fact.node_types)
            if fact.users:
                # Em exportação por seleção, usuários fora do escopo não podem vazar para o manifesto.
                users = [user for user in fact.users if user in in_scope_names] if selection_only else fact.users
                entry.used_by = sorted(set(entry.used_by).union(users))

    used_material_names = set(materials)
    texture_entries = [
        {
            "name": item.name,
            "image_name": item.image_name,
            "path_hint": item.path_hint,
            "packed": item.packed,
            "file_exists": item.file_exists,
            "users_materials": list(item.users_materials),
            "color_space": item.color_space,
            "generated": item.generated,
            "tiled": item.tiled,
        }
        for item in sorted(scene.textures, key=lambda value: value.name)
        if set(item.users_materials).intersection(used_material_names)
    ]
    collection_entries = _scoped_collections(scene, tuple(objects))

    payload = {
        "schema": "catalog_anchor.export_manifest/v3",
        "schema_version": 3,
        "asset": {
            "id": _stable_id(target_name, basename, basename, ()),
            "name": basename,
            "source_blend": Path(source_blend).name if source_blend else "",
            "source_scene": scene.scene_name,
        },
        "export": {
            "status": export_status,
            "target": target_name,
            "profile": selected_profile.id,
            "format": fmt,
            "options": export_options or {},
            "addon_version": addon_version,
            "blender_version": scene.blender_version,
            "output_files": output_files or [],
            "verification": {
                "level": verification_level,
                "external_validator": external_validator,
            },
        },
        "coordinate_system": {
            "unit_system": scene.system,
            "unit_scale": scene.unit_scale,
            "unit_name": selected_profile.unit_name,
            "scene_forward_axis": scene.forward_axis,
            "scene_up_axis": scene.up_axis,
            # Campos históricos agora descrevem o formato realmente escrito.
            "target_forward_axis": file_forward,
            "target_up_axis": file_up,
            "file_forward_axis": file_forward,
            "file_up_axis": file_up,
            "file_handedness": "right",
            "file_units": "meter",
        },
        "meshes": meshes,
        "collisions": collisions,
        "sockets": sockets,
        "helpers": helpers,
        "materials": [asdict(entry) for entry in sorted(materials.values(), key=lambda item: item.name)],
        "textures": texture_entries,
        "collections": collection_entries,
        "capabilities": {
            "supports_sockets": selected_profile.supports_sockets,
            "supports_collisions": selected_profile.supports_collisions,
            "supports_lods": selected_profile.supports_lods,
            "supports_animations": selected_profile.supports_animations,
        },
        "profile_info": {
            "label": selected_profile.label,
            "engine_dependencies": list(selected_profile.engine_dependencies),
            "notes": list(selected_profile.notes),
        },
        "scene": {
            "frame_start": scene.frame_start,
            "frame_end": scene.frame_end,
            "fps": scene.fps,
        },
        "notes": list(selected_profile.notes),
    }
    try:
        return json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    except ValueError as exc:
        location = _first_non_finite(payload)
        if location is None:
            raise
        raise ValueError(
            f"O manifesto não aceita NaN/Infinity (JSON estrito); valor não finito em '{location}'. "
            "Corrija a transformação/dimensão do objeto antes de exportar."
        ) from exc


def _first_non_finite(value: Any, path: str = "$") -> str | None:
    """Caminho (``$.meshes[0].dimensions[1]``) do primeiro float NaN/Infinity, ou ``None``."""
    if isinstance(value, float):
        return None if value == value and value not in (float("inf"), float("-inf")) else path
    if isinstance(value, dict):
        for key, item in value.items():
            found = _first_non_finite(item, f"{path}.{key}")
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = _first_non_finite(item, f"{path}[{index}]")
            if found:
                return found
    return None


def manifest_output_name(basename: str, target: ExportTarget | str) -> str:
    return f"{sanitize_basename(basename)}.{_target_value(target)}.catalog.json"


def binary_output_name(basename: str, target: ExportTarget | str) -> str:
    """Retorna a extensão do formato padrão do perfil."""
    profile = get_profile(_target_value(target))
    extension = {"FBX": ".fbx", "GLB": ".glb", "GLTF": ".gltf"}[profile.default_format]
    return f"{sanitize_basename(basename)}{extension}"


def binary_stub_name(basename: str, target: ExportTarget | str) -> str:
    """Alias legado; use ``binary_output_name``."""
    import warnings
    warnings.warn("binary_stub_name foi renomeada para binary_output_name.", DeprecationWarning, stacklevel=2)
    return binary_output_name(basename, target)


# ---------------------------------------------------------------------------
# Manifesto v3.1
# ---------------------------------------------------------------------------

#: Identificadores de schema (a revisão 3.1 mantém ``schema_version`` = 3).
SCHEMA_V3 = "catalog_anchor.export_manifest/v3"
SCHEMA_V31 = "catalog_anchor.export_manifest/v3.1"

#: Tipos de verificação externa que alimentam indicadores de alto nível.
VERIFICATION_KIND_GLTF_VALIDATOR = "gltf_validator"
VERIFICATION_KIND_ENGINE_IMPORT = "engine_import"
VERIFICATION_KIND_GLTF_OPTIMIZATION = "gltf_optimization"

_KIND_RE = re.compile(r"[a-z][a-z0-9_]*")
_HASH_CHUNK = 1024 * 1024
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_BLEND_HEADER_BYTES = 17
#: Bytes lidos do início do arquivo: cobrem cabeçalho de frame Zstandard, de bloco e de literais + 17 bytes.
_COMPRESSED_PREFIX_BYTES = 64


def compute_blend_sha256(path: str | Path) -> str:
    """Calcula o SHA-256 (hex minúsculo) de um ``.blend`` em blocos.

    Raises:
        FileNotFoundError: ``path`` não é um arquivo existente.
        OSError: Falha de leitura.
    """
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Arquivo .blend não encontrado: {source}")
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_blend_header(header: bytes) -> str | None:
    """Extrai ``"maior.menor"`` do cabeçalho de um ``.blend`` descomprimido.

    Aceita o cabeçalho legado (``BLENDER-v405``, 12 bytes) e o atual do Blender 5
    (``BLENDER17-01v0500``, 17 bytes). Retorna ``None`` se o cabeçalho não for reconhecido.
    """
    legacy = re.fullmatch(rb"BLENDER[-_][vV](\d)(\d{2})", header[:12])
    if legacy:
        return f"{int(legacy.group(1))}.{int(legacy.group(2))}"
    current = re.fullmatch(rb"BLENDER\d{2}-\d{2}v(\d{2})(\d{2})", header[:_BLEND_HEADER_BYTES])
    if current:
        return f"{int(current.group(1))}.{int(current.group(2))}"
    return None


def _zstd_leading_bytes(prefix: bytes, count: int) -> bytes:
    """Primeiros ``count`` bytes descomprimidos de um frame Zstandard, sem biblioteca Zstandard.

    O Blender 5 grava ``.blend`` comprimidos por padrão e o Python 3.13 do Blender não traz
    ``compression.zstd``. O primeiro bloco gravado pelo Blender usa *literais brutos* (RFC 8878,
    seção 3.1.1.3.1): os bytes iniciais da saída são os primeiros literais, sem decodificar
    Huffman nem sequências. Formatos que exigiriam um decodificador completo (literais
    Huffman, bloco RLE, frame truncado) devolvem ``b""``; o chamador valida o cabeçalho.
    """
    if prefix[:4] != _ZSTD_MAGIC or len(prefix) < 6:
        return b""
    descriptor = prefix[4]
    single_segment = (descriptor >> 5) & 1
    position = 5 + (0 if single_segment else 1)  # Window_Descriptor
    position += (0, 1, 2, 4)[descriptor & 3]  # Dictionary_ID
    position += (1 if single_segment else 0, 2, 4, 8)[descriptor >> 6]  # Frame_Content_Size
    block_header = prefix[position:position + 3]
    if len(block_header) < 3:
        return b""
    value = int.from_bytes(block_header, "little")
    block_type = (value >> 1) & 3
    position += 3
    if block_type == 0:  # Raw_Block: o conteúdo é a própria saída
        return prefix[position:position + count]
    if block_type != 2:  # RLE_Block ou reservado
        return b""
    if position >= len(prefix) or prefix[position] & 3 != 0:  # só Raw_Literals_Block
        return b""
    first = prefix[position]
    size_format = (first >> 2) & 3
    if size_format in (0, 2):
        header_size, size = 1, first >> 3
    elif size_format == 1:
        header_size, size = 2, (first >> 4) | (prefix[position + 1] << 4 if position + 1 < len(prefix) else 0)
    else:
        extra = prefix[position + 1:position + 3]
        header_size, size = 3, (first >> 4) | (int.from_bytes(extra, "little") << 4 if len(extra) == 2 else 0)
    if size < count:  # a saída inicial mistura sequências; exigiria o decodificador completo
        return b""
    start = position + header_size
    return prefix[start:start + count]


def read_blend_version(path: str | Path) -> str | None:
    """Lê a versão do Blender que gravou o ``.blend`` (``"4.5"``), sem abrir o Blender.

    Suporta arquivos descomprimidos, gzip e Zstandard (o padrão do Blender 5): com
    ``compression.zstd`` (Python 3.14+) descomprime de verdade; sem ele, lê o início do primeiro
    bloco quando este usa literais brutos, como o Blender grava. Retorna ``None`` para arquivo
    ausente, ilegível ou de formato desconhecido.
    """
    import gzip

    source = Path(path).expanduser()
    try:
        with source.open("rb") as stream:
            head = stream.read(_COMPRESSED_PREFIX_BYTES)
        if head.startswith(b"\x1f\x8b"):
            with gzip.open(source, "rb") as packed:
                head = packed.read(_BLEND_HEADER_BYTES)
        elif head.startswith(_ZSTD_MAGIC):
            try:
                from compression import zstd  # type: ignore[import-not-found]
            except ImportError:
                head = _zstd_leading_bytes(head, _BLEND_HEADER_BYTES)
            else:
                with zstd.open(source, "rb") as packed:
                    head = packed.read(_BLEND_HEADER_BYTES)
    except Exception:  # noqa: BLE001 - zlib.error/zstd.ZstdError (arquivo corrompido) também significam "versão desconhecida"
        return None
    return parse_blend_header(head)


def _custom_props_in_scope(objects: tuple[Any, ...]) -> dict[str, dict[str, Any]]:
    """Propriedades customizadas JSON dos objetos no escopo, ordenadas por nome."""
    return {
        fact.name: json.loads(json.dumps(dict(fact.custom_properties), allow_nan=False, sort_keys=True))
        for fact in sorted(objects, key=lambda item: item.name)
        if getattr(fact, "custom_properties", None)
    }


def build_export_manifest_v31(
    scene: SceneFacts,
    *,
    blend_path: str | Path | None = None,
    blend_sha256: str | None = None,
    blend_version: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Gera manifesto v3.1: v3 + ``custom_props``, materiais PBR, hash e versão do ``.blend``.

    Aceita os mesmos argumentos de :func:`build_export_manifest`. Quando ``blend_path``
    aponta para um arquivo existente, hash e versão são calculados dele (a menos que
    ``blend_sha256``/``blend_version`` sejam informados); sem arquivo ficam ``null``.
    ``khronos_validated`` e ``engine_import_verified`` nascem ``null`` (não executado) e só
    mudam via :func:`apply_external_verification`.

    Raises:
        OSError: Falha ao ler ``blend_path``.
    """
    from .migrations import migrate_manifest_v3_to_v31

    base = build_export_manifest(scene, **kwargs)
    objects = tuple(obj for obj in scene.objects if obj.is_selected) if kwargs.get("selection_only") else scene.objects
    path = Path(blend_path).expanduser() if blend_path else None
    if path is not None and path.is_file():
        blend_sha256 = blend_sha256 or compute_blend_sha256(path)
        blend_version = blend_version or read_blend_version(path)
    return migrate_manifest_v3_to_v31(
        base, custom_props=_custom_props_in_scope(objects), blend_sha256=blend_sha256, blend_version=blend_version,
    )


def apply_external_verification(
    manifest: dict[str, Any],
    kind: str,
    tool: str,
    version: str,
    passed: bool,
    details: Any = None,
) -> dict[str, Any]:
    """Registra o resultado de uma verificação externa e devolve um novo manifesto v3.1.

    O manifesto recebido não é modificado; manifestos v1/v2/v3 são migrados para v3.1.
    Registros com o mesmo ``kind`` e ``tool`` são substituídos (reexecução). Indicadores:

    * ``gltf_validator``: ``khronos_validated`` = todos os registros passaram; se verdadeiro,
      ``level`` sobe para ``external_specification`` e ``external_validator`` recebe ``tool``.
    * ``engine_import``: ``engine_import_verified`` = todos os registros passaram.
    * Outros tipos (por exemplo ``gltf_optimization``, de ``GltfpackResult.verification()``)
      apenas são registrados.

    Args:
        manifest: Manifesto de qualquer versão conhecida.
        kind: Tipo em ``snake_case`` (``gltf_validator``, ``engine_import``...).
        tool: Nome da ferramenta (``gltf-validator``, ``godot``...).
        version: Versão da ferramenta (``"unknown"`` se indisponível).
        passed: Resultado (booleano estrito).
        details: Detalhes serializáveis em JSON (sem NaN/Infinity), ou ``None``.

    Raises:
        ValueError: Argumento inválido, ``details`` não serializável ou schema desconhecido.
    """
    from .migrations import migrate_manifest_to_v31

    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
        raise ValueError(f"kind deve estar em snake_case minúsculo (ex.: 'gltf_validator'); recebido: {kind!r}.")
    if not isinstance(tool, str) or not tool.strip():
        raise ValueError("tool deve ser um texto não vazio (ex.: 'gltf-validator').")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("version deve ser um texto não vazio; use 'unknown' quando a ferramenta não informar.")
    if not isinstance(passed, bool):
        raise ValueError(f"passed deve ser bool; recebido: {type(passed).__name__}.")
    try:
        clean_details = json.loads(json.dumps(details, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"details deve ser serializável em JSON (sem NaN/Infinity): {exc}") from exc

    result = migrate_manifest_to_v31(manifest)
    verification = result["export"]["verification"]
    entry = {"kind": kind, "tool": tool.strip(), "version": version.strip(), "passed": passed, "details": clean_details}
    previous = verification.get("external")
    previous = previous if isinstance(previous, list) else []  # v3.1 antigo/incompleto sem ``external``
    external = [
        item for item in previous
        if not isinstance(item, dict) or (item.get("kind"), item.get("tool")) != (kind, entry["tool"])
    ]
    external.append(entry)
    verification["external"] = external

    def _combined(wanted: str) -> bool | None:
        outcomes = [item.get("passed") is True for item in external if isinstance(item, dict) and item.get("kind") == wanted]
        return all(outcomes) if outcomes else None

    verification["khronos_validated"] = _combined(VERIFICATION_KIND_GLTF_VALIDATOR)
    verification["engine_import_verified"] = _combined(VERIFICATION_KIND_ENGINE_IMPORT)
    if kind == VERIFICATION_KIND_GLTF_VALIDATOR:
        verification["external_validator"] = entry["tool"]
    if verification["khronos_validated"]:
        verification["level"] = "external_specification"
    elif verification.get("level") == "external_specification":
        verification["level"] = "local_structural"
    return result
