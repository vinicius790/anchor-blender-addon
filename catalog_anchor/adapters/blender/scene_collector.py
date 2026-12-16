"""Adaptador de leitura da cena Blender para DTOs puros e serializáveis.

``bpy`` (e ``bmesh``) são **injetáveis**: todas as funções públicas aceitam ``bpy_module``/
``bmesh_module``, o que permite testar o coletor com fakes fora do Blender. Sem injeção, o
módulo real é importado de forma tardia, com erro acionável quando ausente.

Fatos coletados além dos básicos (P1/P2): ``custom_properties``, ``uv_metrics``,
``is_convex``, ``modifiers``, ``shape_key_names``, ``is_linked_duplicate``, ``tags``,
``MaterialFact.node_group_names`` e ``SceneFacts.source_blend_path``. Análises caras (UV,
convexidade, topologia profunda) são opt-in via :class:`CollectOptions`. A coleta **nunca**
altera a cena nem os datablocks.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Sequence

from ...core.models import (
    CollectionFact,
    MaterialFact,
    ModifierFact,
    ObjectFact,
    SceneFacts,
    TextureFact,
    UVFacts,
)
from ...core.naming import AssetKind, classify_name
from ...core.uv_math import UVAnalysisOptions, UVMathError, UVMesh, analyze_uv_layer

if TYPE_CHECKING:  # apenas anotações: o módulo importa fora do Blender.
    import bpy

logger = logging.getLogger(__name__)

_DEGENERATE_AREA_EPSILON = 1e-12

#: Propriedades customizadas cujo valor vira ``ObjectFact.tags`` (texto ``a, b`` ou lista).
TAGS_PROPERTY_KEYS: tuple[str, ...] = ("catalog_anchor_tags", "tags")
#: Chaves internas do Blender que não são propriedades do usuário.
_IGNORED_PROPERTY_KEYS = frozenset({"_RNA_UI"})
#: Teto padrão de faces para a análise de UV (acima disso as métricas ficam ``None``).
DEFAULT_MAX_UV_FACES = 50_000
#: Teto padrão de vértices para a análise de convexidade (custo O(faces x vértices)).
DEFAULT_MAX_CONVEX_VERTICES = 2_000
#: Colunas do Principled BSDF coletadas: ``(canal, sockets em ordem de preferência)``.
_PRINCIPLED_CHANNELS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("base_color", ("Base Color",)),
    ("metallic", ("Metallic",)),
    ("roughness", ("Roughness",)),
    ("alpha", ("Alpha",)),
    ("ior", ("IOR",)),
    ("emission_color", ("Emission Color", "Emission")),
    ("emission_strength", ("Emission Strength",)),
    ("specular_ior_level", ("Specular IOR Level", "Specular")),
    ("transmission_weight", ("Transmission Weight", "Transmission")),
    ("coat_weight", ("Coat Weight", "Clearcoat")),
)


class CollectorError(RuntimeError):
    """Falha de coleta com mensagem acionável (por exemplo ``bpy`` indisponível)."""


@dataclass(frozen=True)
class CollectOptions:
    """Opções de coleta; análises caras são opt-in.

    Attributes:
        deep_topology: Varredura BMesh de arestas não-manifold e faces degeneradas.
        uv_metrics: Calcular métricas por UV layer (texel density, overlap, bounds, ilhas).
        uv_options: Opções da análise de UV; ``None`` usa o padrão com a escala da cena.
        max_uv_faces: Malhas com mais faces ficam sem métricas de UV (``None`` nos campos).
        convexity: Calcular ``ObjectFact.is_convex`` (colisões UCX/UBX).
        max_convex_vertices: Malhas maiores ficam com ``is_convex=None``.
        convex_tolerance: Tolerância relativa à diagonal da malha.
        convexity_filter: Predicado ``nome -> bool`` que limita quais objetos são analisados.
    """

    deep_topology: bool = False
    uv_metrics: bool = False
    uv_options: UVAnalysisOptions | None = None
    max_uv_faces: int = DEFAULT_MAX_UV_FACES
    convexity: bool = False
    max_convex_vertices: int = DEFAULT_MAX_CONVEX_VERTICES
    convex_tolerance: float = 1e-5
    convexity_filter: Callable[[str], bool] | None = None


def _is_convex_collision_name(name: str) -> bool:
    return classify_name(name).kind is AssetKind.COLLISION_CONVEX


def collect_options_for_rules(rule_options: Any | None = None, profile: Any | None = None, *, deep_topology: bool = False) -> CollectOptions:
    """Liga só as análises caras que alguma regra ativa realmente consome.

    A coleta de métricas de UV e de convexidade é opt-in no coletor; sem esta ponte, as regras
    ``UV_*`` com limite de orçamento e ``COLLISION_NOT_CONVEX`` nunca recebem dados pela UI/CLI.

    * ``uv_metrics``: grupo ``uv`` ativo **e** (algum limite de UV no orçamento efetivo — texel
      density mínima/máxima, razão de overlap — ou ``uv_distortion_check``).
    * ``convexity``: grupo ``collision`` ativo; só malhas ``UCX_`` são analisadas.

    Args:
        rule_options: :class:`~catalog_anchor.core.models.RuleOptions` resolvidas (``None`` = padrões).
        profile: Perfil de destino cujo orçamento é herdado (``None`` = sem herança).
        deep_topology: Mantém a varredura BMesh pedida pelo chamador.
    """
    from ...core.rules import effective_rule_options

    options = effective_rule_options(profile, rule_options)
    budget = options.budget
    wants_uv = options.is_group_enabled("uv") and (
        options.uv_distortion_check
        or any(getattr(budget, name, None) is not None for name in ("max_uv_overlap_ratio", "min_texel_density_px_per_m", "max_texel_density_px_per_m"))
    )
    wants_convexity = options.is_group_enabled("collision")
    return CollectOptions(
        deep_topology=bool(deep_topology),
        uv_metrics=bool(wants_uv),
        convexity=wants_convexity,
        convexity_filter=_is_convex_collision_name if wants_convexity else None,
    )


def resolve_bpy(bpy_module: Any | None = None) -> Any:
    """Retorna ``bpy_module`` ou importa o ``bpy`` real.

    Raises:
        CollectorError: ``bpy`` indisponível e nenhum módulo injetado.
    """
    if bpy_module is not None:
        return bpy_module
    try:
        import bpy as real_bpy  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CollectorError(
            "O coletor de cena exige o Blender (bpy indisponível). Execute dentro do Blender "
            "ou injete 'bpy_module'."
        ) from exc
    return real_bpy


def _resolve_bmesh(bmesh_module: Any | None) -> Any:
    if bmesh_module is not None:
        return bmesh_module
    try:
        import bmesh as real_bmesh  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CollectorError("A varredura de topologia profunda exige bmesh (execute dentro do Blender).") from exc
    return real_bmesh


# ---------------------------------------------------------------------------
# Utilitários puros
# ---------------------------------------------------------------------------


def _vector(value: Any) -> tuple[float, float, float]:
    return (float(value[0]), float(value[1]), float(value[2]))


def _euler_degrees(value: Any) -> tuple[float, float, float]:
    return tuple(float(math.degrees(component)) for component in value)  # type: ignore[return-value]


def _mesh_data(obj: Any) -> Any | None:
    return obj.data if obj.type == "MESH" and obj.data is not None else None


def _uv_layers(obj: Any) -> tuple[str, ...]:
    mesh = _mesh_data(obj)
    if mesh is None:
        return ()
    layers = getattr(mesh, "uv_layers", None)
    return tuple(layer.name for layer in layers) if layers is not None else ()


def _materials(obj: Any) -> tuple[str, ...]:
    if _mesh_data(obj) is None:
        return ()
    return tuple(slot.material.name for slot in obj.material_slots if slot.material is not None)


def _foreach(collection: Any, attribute: str, count: int, default: float | int) -> list[Any]:
    """Lê ``attribute`` de toda a coleção via ``foreach_get`` (buffer de lista simples)."""
    buffer: list[Any] = [default] * count
    if count:
        collection.foreach_get(attribute, buffer)
    return buffer


def _custom_properties(obj: Any) -> dict[str, Any]:
    """Propriedades do usuário; a sanitização para JSON acontece em ``ObjectFact``."""
    try:
        keys = tuple(obj.keys())
    except (AttributeError, TypeError):
        return {}
    return {str(key): obj[key] for key in keys if key not in _IGNORED_PROPERTY_KEYS}


def _tags_from_properties(properties: dict[str, Any]) -> tuple[str, ...]:
    """Extrai tags de ``catalog_anchor_tags``/``tags`` (texto separado por ``,``/``;`` ou lista)."""
    found: list[str] = []
    for key in TAGS_PROPERTY_KEYS:
        raw = properties.get(key)
        if raw is None:
            continue
        if isinstance(raw, str):
            parts: Iterable[Any] = raw.replace(";", ",").split(",")
        elif hasattr(raw, "to_list"):
            parts = raw.to_list()
        elif isinstance(raw, (list, tuple)):
            parts = raw
        else:
            continue
        for part in parts:
            if isinstance(part, str) and part.strip() and part.strip() not in found:
                found.append(part.strip())
    return tuple(found)


def _modifier_facts(obj: Any) -> tuple[ModifierFact, ...]:
    return tuple(
        ModifierFact(
            name=str(modifier.name),
            type=str(modifier.type),
            show_viewport=bool(getattr(modifier, "show_viewport", True)),
            show_render=bool(getattr(modifier, "show_render", True)),
        )
        for modifier in getattr(obj, "modifiers", ())
    )


def _has_active_modifiers(obj: Any) -> bool:
    """``True`` quando algum modificador está ligado no viewport ou no render (altera a geometria exportada)."""
    return any(
        bool(getattr(modifier, "show_viewport", True)) or bool(getattr(modifier, "show_render", True))
        for modifier in getattr(obj, "modifiers", ())
    )


def is_shared_mesh_data(mesh: Any | None) -> bool:
    """``True`` quando a malha é usada por mais de um objeto (Alt+D), ignorando o fake user."""
    if mesh is None:
        return False
    users = int(getattr(mesh, "users", 1)) - (1 if getattr(mesh, "use_fake_user", False) else 0)
    return users > 1


def is_convex_mesh(
    positions: Sequence[Sequence[float]],
    faces: Sequence[Sequence[int]],
    *,
    tolerance: float = 1e-5,
) -> bool | None:
    """Decide se uma malha é um sólido convexo fechado (independente do sentido de enrolamento).

    Cada face define um plano (normal de Newell); a malha é convexa quando nenhum vértice
    fica do lado externo de nenhum plano. Malhas abertas (arestas que não pertencem a
    exatamente duas faces) não são sólidos e retornam ``False``.

    Args:
        positions: Posições ``(x, y, z)`` por vértice.
        faces: Índices de vértice de cada face.
        tolerance: Tolerância relativa à diagonal da caixa envolvente.

    Returns:
        ``True``/``False``, ou ``None`` quando a análise não se aplica (menos de 4 vértices,
        menos de 4 faces ou geometria sem volume).
    """
    if len(positions) < 4 or len(faces) < 4:
        return None
    if not all(math.isfinite(axis) for point in positions for axis in point):
        return None  # NaN/Inf tornaria todas as comparações falsas e a malha seria dada como convexa
    count = len(positions)
    edge_use: dict[tuple[int, int], int] = {}
    for face in faces:
        if len(face) < 3 or any(not 0 <= index < count for index in face):
            return None
        for a, b in zip(face, (*face[1:], face[0])):
            key = (a, b) if a < b else (b, a)
            edge_use[key] = edge_use.get(key, 0) + 1
    if any(uses != 2 for uses in edge_use.values()):
        return False
    xs, ys, zs = zip(*positions)
    diagonal = math.dist((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
    if diagonal <= 0.0:
        return None
    limit = tolerance * diagonal
    centroid = tuple(sum(axis) / count for axis in (xs, ys, zs))
    planes: list[tuple[float, float, float, float]] = []
    for face in faces:
        points = [positions[index] for index in face]
        nx = ny = nz = 0.0
        for (x0, y0, z0), (x1, y1, z1) in zip(points, (*points[1:], points[0])):
            nx += (y0 - y1) * (z0 + z1)
            ny += (z0 - z1) * (x0 + x1)
            nz += (x0 - x1) * (y0 + y1)
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length <= 1e-30:
            continue  # face degenerada não define plano
        nx, ny, nz = nx / length, ny / length, nz / length
        px, py, pz = points[0]
        offset = nx * px + ny * py + nz * pz
        if nx * centroid[0] + ny * centroid[1] + nz * centroid[2] - offset > 0.0:
            nx, ny, nz, offset = -nx, -ny, -nz, -offset  # normal sempre para fora
        planes.append((nx, ny, nz, offset))
    if not planes:
        return None
    for nx, ny, nz, offset in planes:
        for x, y, z in positions:
            if nx * x + ny * y + nz * z - offset > limit:
                return False
    return True


# ---------------------------------------------------------------------------
# Geometria da malha
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _MeshArrays:
    positions: tuple[tuple[float, float, float], ...]
    loop_start: tuple[int, ...]
    loop_total: tuple[int, ...]
    loop_vertex: tuple[int, ...]

    def faces(self) -> tuple[tuple[int, ...], ...]:
        return tuple(
            tuple(self.loop_vertex[start:start + total]) for start, total in zip(self.loop_start, self.loop_total)
        )


def _mesh_arrays(mesh: Any) -> _MeshArrays:
    vertex_count, face_count, loop_count = len(mesh.vertices), len(mesh.polygons), len(mesh.loops)
    flat = _foreach(mesh.vertices, "co", vertex_count * 3, 0.0)
    return _MeshArrays(
        positions=tuple(zip(flat[0::3], flat[1::3], flat[2::3])),
        loop_start=tuple(int(v) for v in _foreach(mesh.polygons, "loop_start", face_count, 0)),
        loop_total=tuple(int(v) for v in _foreach(mesh.polygons, "loop_total", face_count, 0)),
        loop_vertex=tuple(int(v) for v in _foreach(mesh.loops, "vertex_index", loop_count, 0)),
    )


def _convexity(mesh: Any, options: CollectOptions) -> bool | None:
    if len(mesh.vertices) > options.max_convex_vertices:
        logger.info("Convexidade não analisada: %d vértices excedem o teto %d.", len(mesh.vertices), options.max_convex_vertices)
        return None
    arrays = _mesh_arrays(mesh)
    return is_convex_mesh(arrays.positions, arrays.faces(), tolerance=options.convex_tolerance)


def _world_scale(obj: Any) -> tuple[float, float, float]:
    try:
        return _vector(obj.matrix_world.to_scale())
    except (AttributeError, TypeError, IndexError):
        return (1.0, 1.0, 1.0)


def _layer_uv_flat(layer: Any, loop_count: int) -> list[Any]:
    """Coordenadas UV (u0, v0, u1, v1...) de uma camada, compatível com Blender 4.2 até 5.x.

    O Blender 4.5+ guarda a UV como atributo float2 (``layer.uv[i].vector``) e marca
    ``layer.data[i].uv`` como obsoleto; versões anteriores só têm ``layer.data``.
    """
    attribute = getattr(layer, "uv", None)
    if attribute is not None:
        try:
            return _foreach(attribute, "vector", loop_count * 2, 0.0)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            logger.debug("UV '%s' não lida por 'uv'; usando 'data'.", getattr(layer, "name", "?"))
    return _foreach(layer.data, "uv", loop_count * 2, 0.0)


def _uv_metrics(obj: Any, mesh: Any, options: CollectOptions, unit_scale: float) -> tuple[UVFacts, ...]:
    """Métricas por UV layer; falhas por camada deixam os campos ``None`` (não calculado)."""
    layers = tuple(getattr(mesh, "uv_layers", ()))
    if not layers:
        return ()
    names = tuple(layer.name for layer in layers)
    face_count = len(mesh.polygons)
    if face_count == 0 or face_count > options.max_uv_faces:
        if face_count:
            logger.info("UV de '%s' não analisada: %d faces excedem o teto %d.", obj.name, face_count, options.max_uv_faces)
        return tuple(UVFacts(layer_name=name) for name in names)
    arrays = _mesh_arrays(mesh)
    sx, sy, sz = _world_scale(obj)
    positions = [(x * sx, y * sy, z * sz) for x, y, z in arrays.positions]
    flat_positions = [axis for point in positions for axis in point]
    analysis_options = options.uv_options or UVAnalysisOptions(unit_scale=unit_scale if unit_scale > 0 else 1.0)
    result: list[UVFacts] = []
    for layer in layers:
        try:
            uv = _layer_uv_flat(layer, len(mesh.loops))
            uv_mesh = UVMesh.from_flat(
                loop_uv=uv,
                loop_start=arrays.loop_start,
                loop_total=arrays.loop_total,
                loop_vertex_index=arrays.loop_vertex,
                vertex_co=flat_positions,
            )
            result.append(analyze_uv_layer(uv_mesh, analysis_options).to_uv_facts(layer.name))
        except UVMathError as exc:
            logger.warning("UV '%s' de '%s' não analisada: %s", layer.name, obj.name, exc)
            result.append(UVFacts(layer_name=layer.name))
    return tuple(result)


def _deep_topology_metrics(mesh: Any, bmesh_module: Any | None = None) -> tuple[int, int]:
    """Conta arestas não-manifold e faces degeneradas sem editar o Mesh original."""
    bmesh = _resolve_bmesh(bmesh_module)
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        non_manifold = sum(1 for edge in bm.edges if not edge.is_manifold)
        degenerate = sum(1 for face in bm.faces if face.calc_area() <= _DEGENERATE_AREA_EPSILON)
        return non_manifold, degenerate
    finally:
        bm.free()


# ---------------------------------------------------------------------------
# Objetos
# ---------------------------------------------------------------------------


def collect_object_fact(
    obj: bpy.types.Object,
    *,
    forward: str = "-Y",
    up: str = "Z",
    deep_topology: bool = False,
    options: CollectOptions | None = None,
    unit_scale: float = 1.0,
    bpy_module: Any | None = None,
    bmesh_module: Any | None = None,
) -> ObjectFact:
    """Cria o :class:`ObjectFact` de ``obj`` sem alterar a cena.

    Args:
        obj: Objeto Blender (ou fake compatível).
        forward: Eixo frontal da cena.
        up: Eixo vertical da cena.
        deep_topology: Atalho para ``CollectOptions(deep_topology=True)``.
        options: Análises opcionais (UV, convexidade, topologia).
        unit_scale: ``scene.unit_settings.scale_length`` (usado na texel density).
        bpy_module: Reservado à injeção (mantém a assinatura simétrica com a cena).
        bmesh_module: ``bmesh`` injetável para a topologia profunda.

    Returns:
        DTO imutável do objeto.

    Raises:
        CollectorError: ``deep_topology`` pedida sem ``bmesh`` disponível.
    """
    opts = options or CollectOptions()
    if deep_topology and not opts.deep_topology:
        opts = replace(opts, deep_topology=True)
    uv_names = _uv_layers(obj)
    world = obj.matrix_world
    world_euler = world.to_euler("XYZ")
    mesh_data = _mesh_data(obj)
    vertex_count = len(mesh_data.vertices) if mesh_data is not None else None
    edge_count = len(mesh_data.edges) if mesh_data is not None else None
    polygon_count = len(mesh_data.polygons) if mesh_data is not None else None
    triangle_count = None
    non_manifold_edge_count = None
    degenerate_face_count = None
    uv_metrics: tuple[UVFacts, ...] = ()
    is_convex: bool | None = None
    if mesh_data is not None:
        mesh_data.calc_loop_triangles()
        triangle_count = len(mesh_data.loop_triangles)
        if opts.deep_topology:
            non_manifold_edge_count, degenerate_face_count = _deep_topology_metrics(mesh_data, bmesh_module)
        if opts.uv_metrics:
            uv_metrics = _uv_metrics(obj, mesh_data, opts, unit_scale)
        if opts.convexity and (opts.convexity_filter is None or opts.convexity_filter(obj.name)):
            if _has_active_modifiers(obj):
                # A convexidade é lida da malha base; Mirror/Bevel/Array ativos mudam o sólido exportado, e julgá-lo
                # pela base (ex.: meio casco espelhado, aberto) bloquearia a exportação com um falso positivo.
                logger.info("Convexidade de '%s' não analisada: há modificadores ativos.", obj.name)
            else:
                is_convex = _convexity(mesh_data, opts)

    material_slots = tuple(obj.material_slots) if mesh_data is not None else ()
    empty_material_slots = sum(1 for slot in material_slots if slot.material is None)
    shape_keys = getattr(mesh_data, "shape_keys", None) if mesh_data is not None else None
    shape_key_names = tuple(str(block.name) for block in shape_keys.key_blocks) if shape_keys is not None else ()
    shape_key_count = max(0, len(shape_key_names) - 1)  # Basis não é uma shape key animável.

    try:
        hidden_viewport = bool(obj.hide_get()) or bool(obj.hide_viewport)
    except (RuntimeError, TypeError):
        hidden_viewport = bool(obj.hide_viewport)

    properties = _custom_properties(obj)
    modifiers = _modifier_facts(obj)
    data = getattr(obj, "data", None)

    return ObjectFact(
        name=obj.name,
        object_type=obj.type,
        location=_vector(obj.location),
        rotation_euler_deg=_euler_degrees(obj.rotation_euler),
        scale=_vector(obj.scale),
        has_uv_map=bool(uv_names),
        uv_count=len(uv_names),
        material_names=_materials(obj),
        parent_name=obj.parent.name if obj.parent else None,
        collection_names=tuple(collection.name for collection in obj.users_collection),
        is_selected=bool(obj.select_get()),
        scene_forward=forward,
        scene_up=up,
        dimensions=_vector(obj.dimensions) if mesh_data is not None else None,
        world_location=_vector(world.to_translation()),
        world_rotation_euler_deg=_euler_degrees(world_euler),
        world_scale=_vector(world.to_scale()),
        uv_layer_names=uv_names,
        parent_type=obj.parent.type if obj.parent else None,
        data_name=data.name if data is not None else None,
        vertex_count=vertex_count,
        edge_count=edge_count,
        polygon_count=polygon_count,
        triangle_count=triangle_count,
        non_manifold_edge_count=non_manifold_edge_count,
        degenerate_face_count=degenerate_face_count,
        material_slot_count=len(material_slots) if mesh_data is not None else None,
        empty_material_slots=empty_material_slots,
        modifier_names=tuple(modifier.name for modifier in modifiers),
        shape_key_count=shape_key_count,
        hidden_viewport=hidden_viewport,
        hidden_render=bool(obj.hide_render),
        custom_properties=properties,
        uv_metrics=uv_metrics,
        is_convex=is_convex,
        modifiers=modifiers,
        shape_key_names=shape_key_names,
        is_linked_duplicate=is_shared_mesh_data(mesh_data),
        tags=_tags_from_properties(properties),
    )


# ---------------------------------------------------------------------------
# Materiais e texturas
# ---------------------------------------------------------------------------


def _socket_value(socket: Any) -> Any | None:
    value = socket.default_value
    try:
        return tuple(float(v) for v in value)
    except TypeError:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None


def _socket_entry(socket: Any) -> Any | None:
    """Constante do socket ou ``{"is_linked": True, "default_value": ...}`` quando ligado."""
    value = _socket_value(socket)
    if getattr(socket, "is_linked", False):
        entry: dict[str, Any] = {"is_linked": True}
        if value is not None:
            entry["default_value"] = value
        return entry
    return value


def _active_principled(tree: Any) -> Any | None:
    """Principled ligado à saída ativa; senão o primeiro do material."""
    nodes = tuple(tree.nodes)
    outputs = [node for node in nodes if node.type == "OUTPUT_MATERIAL"]
    output = next((node for node in outputs if getattr(node, "is_active_output", False)), outputs[0] if outputs else None)
    if output is not None:
        surface = output.inputs.get("Surface")
        if surface is not None and getattr(surface, "is_linked", False) and surface.links:
            source = surface.links[0].from_node
            if source.type == "BSDF_PRINCIPLED":
                return source
    return next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)


def _principled_values(material: Any) -> dict[str, Any]:
    """Canais do Principled BSDF no contrato de ``core.materials`` (``is_linked`` explícito)."""
    values: dict[str, Any] = {}
    if not _material_uses_nodes(material):
        return values
    node = _active_principled(material.node_tree)
    if node is None:
        return values
    values["principled_found"] = True
    for channel, sockets in _PRINCIPLED_CHANNELS:
        socket = next((node.inputs.get(name) for name in sockets if node.inputs.get(name) is not None), None)
        if socket is None:
            continue
        entry = _socket_entry(socket)
        if entry is not None:
            values[channel] = entry
    normal = node.inputs.get("Normal")
    if normal is not None and getattr(normal, "is_linked", False):
        values["normal"] = True
        source = normal.links[0].from_node if normal.links else None
        strength = source.inputs.get("Strength") if source is not None and source.type == "NORMAL_MAP" else None
        if strength is not None:
            entry = _socket_entry(strength)
            if entry is not None:
                values["normal_strength"] = entry
    return values


def _material_uses_nodes(material: Any) -> bool:
    """``True`` se o material tem árvore de nós ativa.

    No Blender 5 ``Material.use_nodes`` está obsoleto (previsto para sair no 6.0) porque todo
    material usa nós; lá basta existir ``node_tree`` e a propriedade nem é lida. Nas versões
    anteriores a propriedade continua decisiva (``node_tree`` pode existir com ``use_nodes`` falso).
    """
    if getattr(material, "node_tree", None) is None:
        return False
    bpy_module = sys.modules.get("bpy")
    version = getattr(getattr(bpy_module, "app", None), "version", None)
    if isinstance(version, tuple) and version >= (5, 0, 0):
        return True
    return bool(material.use_nodes)


def _node_group_names(material: Any) -> tuple[str, ...]:
    """Node groups usados pela árvore do material, inclusive aninhados."""
    if not _material_uses_nodes(material):
        return ()
    names: set[str] = set()
    pending = [material.node_tree]
    seen: set[int] = set()
    while pending:
        tree = pending.pop()
        if id(tree) in seen:
            continue
        seen.add(id(tree))
        for node in tree.nodes:
            group = getattr(node, "node_tree", None) if node.type == "GROUP" else None
            if group is not None:
                names.add(str(group.name))
                pending.append(group)
    return tuple(sorted(names))


UDIM_TOKEN = "<UDIM>"


_LOCAL_LONG_PATH = re.compile(r"^\\\\\?\\[A-Za-z]:\\")


def is_remote_or_device_path(path: str) -> bool:
    """``True`` para caminhos UNC (``\\\\servidor\\share``, ``//servidor/share``) e de dispositivo (``\\\\.\\``, ``\\\\?\\UNC``).

    O caminho de uma imagem vem do ``.blend``, que pode ser de terceiros. Consultar a existência de um UNC no Windows
    abre uma conexão SMB com o servidor indicado (vazamento de credenciais NTLM e acesso à rede que a extensão
    não declara), então o coletor nunca toca nesses caminhos.
    """
    normalized = path.replace("/", "\\")
    return normalized.startswith("\\\\") and _LOCAL_LONG_PATH.match(normalized) is None


def _texture_file_exists(path: str, *, tiled: bool) -> bool | None:
    """Existência do arquivo (``None`` se não verificável); imagens UDIM existem se houver ao menos um tile."""
    if is_remote_or_device_path(path):
        return None
    if not (tiled and UDIM_TOKEN in path):
        return Path(path).is_file()
    pattern = Path(path)
    name_regex = re.compile("^" + r"\d{4}".join(re.escape(part) for part in pattern.name.split(UDIM_TOKEN)) + "$")
    try:
        with os.scandir(pattern.parent) as entries:
            return any(name_regex.match(entry.name) and entry.is_file() for entry in entries)
    except OSError:
        return False


def _material_facts(
    objects: tuple[Any, ...],
    bpy_module: Any | None = None,
) -> tuple[tuple[MaterialFact, ...], tuple[TextureFact, ...]]:
    used_by: dict[str, set[str]] = {}
    material_refs: dict[str, Any] = {}
    for obj in objects:
        for slot in getattr(obj, "material_slots", ()):
            material = slot.material
            if material is not None:
                material_refs[material.name] = material
                used_by.setdefault(material.name, set()).add(obj.name)

    materials: list[MaterialFact] = []
    texture_users: dict[str, set[str]] = {}
    texture_refs: dict[str, Any] = {}
    for name, material in sorted(material_refs.items()):
        nodes = tuple(material.node_tree.nodes) if _material_uses_nodes(material) else ()
        materials.append(MaterialFact(
            name=name,
            users=tuple(sorted(used_by.get(name, set()))),
            diffuse_color=tuple(float(v) for v in material.diffuse_color),
            use_nodes=_material_uses_nodes(material),
            principled_pbr=_principled_values(material),
            image_names=tuple(sorted({node.image.name for node in nodes if getattr(node, "image", None) is not None})),
            node_types=tuple(sorted({str(node.type) for node in nodes})),
            node_group_names=_node_group_names(material),
        ))
        for node in nodes:
            image = getattr(node, "image", None)
            if image is not None:
                texture_refs[image.name] = image
                texture_users.setdefault(image.name, set()).add(name)

    textures: list[TextureFact] = []
    for name, image in sorted(texture_refs.items()):
        raw_path = str(image.filepath or "")
        absolute = resolve_bpy(bpy_module).path.abspath(raw_path) if raw_path else ""
        packed = bool(getattr(image, "packed_file", None) or getattr(image, "packed_files", ()))
        generated = str(getattr(image, "source", "")) == "GENERATED"
        tiled = str(getattr(image, "source", "")) == "TILED"
        exists = _texture_file_exists(absolute, tiled=tiled) if absolute and not packed and not generated else None
        textures.append(TextureFact(
            name=name,
            image_name=image.name,
            path_hint=Path(raw_path).name if raw_path else "",
            packed=packed,
            file_exists=exists,
            users_materials=tuple(sorted(texture_users.get(name, set()))),
            color_space=str(getattr(getattr(image, "colorspace_settings", None), "name", "")),
            generated=generated,
            tiled=tiled,
        ))
    return tuple(materials), tuple(textures)


def _collection_facts(scene: Any) -> tuple[CollectionFact, ...]:
    entries: list[CollectionFact] = []

    def visit(collection: Any, parent_name: str | None = None) -> None:
        children = tuple(child.name for child in collection.children)
        entries.append(CollectionFact(
            name=collection.name,
            parent_name=parent_name,
            object_names=tuple(sorted(obj.name for obj in collection.objects)),
            child_names=children,
        ))
        for child in collection.children:
            visit(child, collection.name)

    visit(scene.collection)
    return tuple(entries)


def collect_scene_facts(
    context: bpy.types.Context | None = None,
    *,
    objects: Iterable[bpy.types.Object] | None = None,
    deep_topology: bool = False,
    options: CollectOptions | None = None,
    bpy_module: Any | None = None,
    bmesh_module: Any | None = None,
) -> SceneFacts:
    """Coleta os objetos indicados ou a cena inteira.

    ``deep_topology=True`` executa uma varredura BMesh sem gravar mudanças no
    datablock original; ela custa mais em cenas grandes e deve ser opt-in. O mesmo vale
    para ``options.uv_metrics`` e ``options.convexity``.

    Args:
        context: Contexto Blender; padrão ``bpy.context``.
        objects: Subconjunto de objetos; padrão ``scene.objects``.
        deep_topology: Atalho para ``CollectOptions(deep_topology=True)``.
        options: Análises opcionais.
        bpy_module: ``bpy`` injetável (testes).
        bmesh_module: ``bmesh`` injetável (testes).

    Returns:
        :class:`SceneFacts` com ``source_blend_path`` preenchido quando o arquivo foi salvo.

    Raises:
        CollectorError: ``bpy`` indisponível.
    """
    bpy_api = resolve_bpy(bpy_module)
    opts = options or CollectOptions()
    if deep_topology and not opts.deep_topology:
        opts = replace(opts, deep_topology=True)
    ctx = context or bpy_api.context
    scene = ctx.scene
    unit = scene.unit_settings
    unit_scale = float(unit.scale_length)
    items = tuple(objects if objects is not None else scene.objects)
    materials, textures = _material_facts(items, bpy_api)
    return SceneFacts(
        objects=tuple(
            collect_object_fact(obj, options=opts, unit_scale=unit_scale, bpy_module=bpy_api, bmesh_module=bmesh_module)
            for obj in items
        ),
        unit_scale=unit_scale,
        system=str(unit.system),
        forward_axis="-Y",
        up_axis="Z",
        blender_version=str(bpy_api.app.version_string),
        scene_name=scene.name,
        materials=materials,
        textures=textures,
        collections=_collection_facts(scene),
        frame_start=int(scene.frame_start),
        frame_end=int(scene.frame_end),
        fps=float(scene.render.fps / scene.render.fps_base) if scene.render.fps_base else None,
        source_blend_path=str(getattr(bpy_api.data, "filepath", "") or ""),
    )


__all__ = [
    "DEFAULT_MAX_CONVEX_VERTICES", "DEFAULT_MAX_UV_FACES", "TAGS_PROPERTY_KEYS",
    "CollectOptions", "CollectorError", "collect_object_fact", "collect_options_for_rules", "collect_scene_facts",
    "is_convex_mesh", "is_shared_mesh_data", "resolve_bpy",
]
