"""P4-11 e P7-7: turntable e close-ups automáticos por asset, gerados como PNG pelo Blender real.

O planejamento (órbita em torno do centro da caixa delimitadora, distância para caber o asset no campo de
visão, close-ups nos quatro cantos) é puro Python e é testado no host. O render (:func:`render_turntable`)
importa ``bpy`` só quando chamado e restaura a cena ao final: câmera temporária removida, motor, resolução,
caminho de saída, quadro atual, câmera ativa e material de sobreposição voltam ao estado anterior.

Saídas: ``<base>_turntable_###.png`` (uma imagem por quadro da órbita) e ``<base>_closeup_<nome>.png``.
:func:`attach_turntable` registra os nomes dos arquivos em ``artifacts.turntable`` do manifesto.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .preview_manifest import attach_artifacts

Vec3 = tuple[float, float, float]

MAX_FRAMES = 720
MAX_RESOLUTION = 4096
DEFAULT_ENGINE = "BLENDER_WORKBENCH"
ALLOWED_ENGINES = ("BLENDER_WORKBENCH", "BLENDER_EEVEE")
CLOSEUP_NAMES = ("corner_front_left", "corner_front_right", "corner_back_right", "corner_back_left")
#: Espessura das arestas no modo wireframe, como fração do raio da caixa delimitadora (escala do asset).
WIREFRAME_RELATIVE_SIZE = 0.02


class TurntableError(ValueError):
    """Parâmetro inválido ou cena sem geometria para o turntable."""


@dataclass(frozen=True)
class Bounds:
    """Caixa delimitadora alinhada aos eixos, em metros."""

    minimum: Vec3
    maximum: Vec3

    @property
    def center(self) -> Vec3:
        """Centro geométrico da caixa."""
        return tuple((a + b) / 2.0 for a, b in zip(self.minimum, self.maximum))  # type: ignore[return-value]

    @property
    def radius(self) -> float:
        """Metade da diagonal: raio da esfera que envolve a caixa."""
        diagonal = [b - a for a, b in zip(self.minimum, self.maximum)]
        return max(math.sqrt(sum(part * part for part in diagonal)) / 2.0, 1e-6)


@dataclass(frozen=True)
class CameraShot:
    """Uma posição de câmera apontada para ``target``; ``name`` vira o sufixo do arquivo."""

    name: str
    location: Vec3
    target: Vec3


@dataclass(frozen=True)
class TurntableResult:
    """Arquivos gerados pelo render, na ordem dos quadros e dos close-ups."""

    frames: tuple[Path, ...] = ()
    closeups: tuple[Path, ...] = ()
    resolution: tuple[int, int] = (512, 512)
    engine: str = DEFAULT_ENGINE


def bounds_from_points(points: Iterable[Sequence[float]]) -> Bounds:
    """Caixa delimitadora de uma nuvem de pontos ``(x, y, z)``.

    Raises:
        TurntableError: Nenhum ponto, ou coordenadas não finitas.
    """
    lows = [math.inf, math.inf, math.inf]
    highs = [-math.inf, -math.inf, -math.inf]
    count = 0
    for point in points:
        if len(point) != 3 or not all(math.isfinite(float(value)) for value in point):
            raise TurntableError(f"Ponto inválido na caixa delimitadora: {tuple(point)!r}.")
        count += 1
        for axis in range(3):
            lows[axis] = min(lows[axis], float(point[axis]))
            highs[axis] = max(highs[axis], float(point[axis]))
    if count == 0:
        raise TurntableError("Nenhum ponto para calcular a caixa delimitadora: selecione malhas com geometria.")
    return Bounds(tuple(lows), tuple(highs))  # type: ignore[arg-type]


def camera_distance(radius: float, fov_deg: float, margin: float = 1.15) -> float:
    """Distância para que a esfera de raio ``radius`` caiba no campo de visão ``fov_deg`` com folga ``margin``."""
    if not 5.0 <= fov_deg <= 120.0:
        raise TurntableError(f"O campo de visão deve estar entre 5 e 120 graus; recebido: {fov_deg}.")
    if margin < 1.0:
        raise TurntableError("A folga (margin) deve ser >= 1.0 para o asset caber no quadro.")
    return radius / math.sin(math.radians(fov_deg) / 2.0) * margin


def plan_turntable(
    bounds: Bounds,
    *,
    frames: int = 36,
    elevation_deg: float = 15.0,
    fov_deg: float = 35.0,
    margin: float = 1.15,
) -> list[CameraShot]:
    """Órbita de ``frames`` câmeras em torno do asset, no sentido anti-horário visto de cima.

    Raises:
        TurntableError: Parâmetros fora dos limites.
    """
    if isinstance(frames, bool) or not isinstance(frames, int) or not 1 <= frames <= MAX_FRAMES:
        raise TurntableError(f"O número de quadros deve estar entre 1 e {MAX_FRAMES}; recebido: {frames!r}.")
    if not -89.0 <= elevation_deg <= 89.0:
        raise TurntableError(f"A elevação deve estar entre -89 e 89 graus; recebido: {elevation_deg}.")
    distance = camera_distance(bounds.radius, fov_deg, margin)
    cx, cy, cz = bounds.center
    elevation = math.radians(elevation_deg)
    shots: list[CameraShot] = []
    for index in range(frames):
        azimuth = 2.0 * math.pi * index / frames
        location = (
            cx + distance * math.cos(elevation) * math.cos(azimuth),
            cy + distance * math.cos(elevation) * math.sin(azimuth),
            cz + distance * math.sin(elevation),
        )
        shots.append(CameraShot(f"{index + 1:03d}", location, bounds.center))
    return shots


def plan_closeups(bounds: Bounds, *, fov_deg: float = 35.0, margin: float = 0.6) -> list[CameraShot]:
    """Quatro close-ups, um por canto frontal/traseiro da caixa, com a câmera elevada 20 graus.

    A folga menor aproxima a câmera; o alvo é o centro de cada metade da caixa para mostrar detalhes do canto.

    Raises:
        TurntableError: Parâmetros fora dos limites.
    """
    if margin <= 0.0:
        raise TurntableError("A folga dos close-ups deve ser positiva.")
    distance = camera_distance(bounds.radius * 0.5, fov_deg, margin + 0.5)
    cx, cy, cz = bounds.center
    lx, ly = bounds.minimum[0], bounds.minimum[1]
    hx, hy = bounds.maximum[0], bounds.maximum[1]
    elevation = math.radians(20.0)
    corners = (
        (lx, ly),
        (hx, ly),
        (hx, hy),
        (lx, hy),
    )
    shots: list[CameraShot] = []
    for name, (x, y) in zip(CLOSEUP_NAMES, corners):
        direction = (x - cx, y - cy)
        length = math.hypot(*direction) or 1.0
        ux, uy = direction[0] / length, direction[1] / length
        target = ((x + cx) / 2.0, (y + cy) / 2.0, cz)
        location = (
            target[0] + ux * distance * math.cos(elevation),
            target[1] + uy * distance * math.cos(elevation),
            target[2] + distance * math.sin(elevation),
        )
        shots.append(CameraShot(name, location, target))
    return shots


def _validate_render_options(frames: int, resolution: tuple[int, int], engine: str) -> None:
    if isinstance(frames, bool) or not isinstance(frames, int) or not 1 <= frames <= MAX_FRAMES:
        raise TurntableError(f"O número de quadros deve estar entre 1 e {MAX_FRAMES}; recebido: {frames!r}.")
    width, height = resolution
    if not all(isinstance(v, int) and not isinstance(v, bool) and 16 <= v <= MAX_RESOLUTION for v in (width, height)):
        raise TurntableError(f"Resolução inválida {resolution!r}: use inteiros entre 16 e {MAX_RESOLUTION}.")
    if engine not in ALLOWED_ENGINES:
        raise TurntableError(f"Motor de render '{engine}' não permitido para o turntable; use {', '.join(ALLOWED_ENGINES)}.")


def _mesh_bounds_world(objects: Iterable[Any]) -> Bounds:
    from mathutils import Vector  # disponível apenas dentro do Blender

    points: list[tuple[float, float, float]] = []
    for obj in objects:
        if getattr(obj, "type", None) != "MESH":
            continue
        matrix = obj.matrix_world
        for corner in obj.bound_box:
            world = matrix @ Vector(corner)
            points.append((float(world.x), float(world.y), float(world.z)))
    if not points:
        raise TurntableError("Nenhuma malha no conjunto: selecione objetos do tipo MESH para o turntable.")
    return bounds_from_points(points)


def _wireframe_material(bpy: Any, basename: str, line_size: float) -> Any:
    """Material de sobreposição que desenha só as arestas dos triângulos (nó Wireframe, motor EEVEE)."""
    material = bpy.data.materials.new(f"{basename}_wireframe_override")
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    output = tree.nodes.new("ShaderNodeOutputMaterial")
    emission = tree.nodes.new("ShaderNodeEmission")
    emission.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    wire = tree.nodes.new("ShaderNodeWireframe")
    wire.inputs["Size"].default_value = line_size
    wire.use_pixel_size = False
    tree.links.new(wire.outputs["Factor"], emission.inputs["Strength"])
    tree.links.new(emission.outputs["Emission"], output.inputs["Surface"])
    return material


def render_turntable(
    objects: Iterable[Any],
    output_dir: str | Path,
    basename: str,
    *,
    frames: int = 36,
    resolution: tuple[int, int] = (512, 512),
    engine: str = DEFAULT_ENGINE,
    closeups: bool = False,
    clay: bool = False,
    wireframe: bool = False,
    elevation_deg: float = 15.0,
    fov_deg: float = 35.0,
) -> TurntableResult:
    """Renderiza o turntable (e, opcionalmente, os close-ups) dos objetos de malha com o Blender.

    Args:
        objects: Objetos do asset; apenas os ``MESH`` entram na caixa delimitadora.
        output_dir: Pasta de saída (criada se necessário).
        basename: Prefixo dos arquivos PNG; sem separadores de caminho.
        frames: Quadros da órbita.
        resolution: ``(largura, altura)`` em pixels.
        engine: ``BLENDER_WORKBENCH`` (padrão, rápido) ou ``BLENDER_EEVEE``. O modo ``wireframe`` usa
            EEVEE porque o nó Wireframe só existe nesse motor (o motor pedido é substituído e restaurado).
        closeups: Também renderiza os quatro close-ups.
        clay: Aplica um material cinza de sobreposição (revelação "white model"), restaurado ao final.
        wireframe: Aplica um material que desenha só as arestas (revelação "wireframe"). Exclusivo com ``clay``.
        elevation_deg: Elevação da órbita.
        fov_deg: Campo de visão da câmera temporária.

    Raises:
        TurntableError: Opções inválidas, ``clay`` e ``wireframe`` juntos, ou nenhuma malha no conjunto.
        OSError: Falha ao gravar as imagens.
    """
    import bpy  # importação tardia: o módulo deve carregar sem Blender (testes host)

    if clay and wireframe:
        raise TurntableError("Escolha um material de sobreposição: clay ou wireframe, não os dois.")
    if wireframe:
        engine = "BLENDER_EEVEE"
    _validate_render_options(frames, resolution, engine)
    if not basename or any(sep in basename for sep in ("/", "\\", "\x00")):
        raise TurntableError(f"Nome base inválido: {basename!r}.")
    folder = Path(output_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    object_list = list(objects)
    bounds = _mesh_bounds_world(object_list)
    orbit = plan_turntable(bounds, frames=frames, elevation_deg=elevation_deg, fov_deg=fov_deg)
    shots = plan_closeups(bounds, fov_deg=fov_deg) if closeups else []
    scene = bpy.context.scene
    view_layer = bpy.context.view_layer
    state = _capture_state(scene, view_layer)
    camera_data = bpy.data.cameras.new(f"{basename}_turntable_cam")
    camera_data.angle = math.radians(fov_deg)
    camera = bpy.data.objects.new(f"{basename}_turntable_cam", camera_data)
    scene.collection.objects.link(camera)
    written_frames: list[Path] = []
    written_closeups: list[Path] = []
    override_material = None
    try:
        scene.camera = camera
        scene.render.engine = engine
        scene.render.resolution_x, scene.render.resolution_y = resolution
        scene.render.resolution_percentage = 100
        _set_still_png(scene)
        if clay:
            override_material = bpy.data.materials.new(f"{basename}_clay_override")
            override_material.use_nodes = False
            override_material.diffuse_color = (0.62, 0.63, 0.65, 1.0)
            view_layer.material_override = override_material
        elif wireframe:
            override_material = _wireframe_material(bpy, basename, line_size=bounds.radius * WIREFRAME_RELATIVE_SIZE)
            view_layer.material_override = override_material
        for shot in orbit:
            _aim(camera, shot)
            target = folder / f"{basename}_turntable_{shot.name}.png"
            scene.render.filepath = str(target)
            bpy.ops.render.render(write_still=True)
            written_frames.append(target)
        for shot in shots:
            _aim(camera, shot)
            target = folder / f"{basename}_closeup_{shot.name}.png"
            scene.render.filepath = str(target)
            bpy.ops.render.render(write_still=True)
            written_closeups.append(target)
    finally:
        view_layer.material_override = state["material_override"]
        if override_material is not None:
            bpy.data.materials.remove(override_material)
        _restore_state(scene, state)
        bpy.data.objects.remove(camera, do_unlink=True)
        bpy.data.cameras.remove(camera_data)
    return TurntableResult(
        frames=tuple(written_frames),
        closeups=tuple(written_closeups),
        resolution=resolution,
        engine=engine,
    )


def _set_still_png(scene: Any) -> None:
    """Saída PNG de imagem única; ``media_type`` só existe a partir do Blender 5.x e é ajustado quando presente."""
    settings = scene.render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "IMAGE"
    settings.file_format = "PNG"


def _capture_state(scene: Any, view_layer: Any) -> dict[str, Any]:
    render = scene.render
    settings = render.image_settings
    return {
        "camera": scene.camera,
        "engine": render.engine,
        "resolution": (render.resolution_x, render.resolution_y, render.resolution_percentage),
        "filepath": render.filepath,
        "media_type": getattr(settings, "media_type", None),
        "file_format": settings.file_format,
        "frame": scene.frame_current,
        "material_override": view_layer.material_override,
    }


def _restore_state(scene: Any, state: dict[str, Any]) -> None:
    render = scene.render
    scene.camera = state["camera"]
    render.engine = state["engine"]
    render.resolution_x, render.resolution_y, render.resolution_percentage = state["resolution"]
    render.filepath = state["filepath"]
    if state["media_type"] is not None:
        render.image_settings.media_type = state["media_type"]
    render.image_settings.file_format = state["file_format"]
    scene.frame_current = state["frame"]


def _aim(camera: Any, shot: CameraShot) -> None:
    """Posiciona a câmera em ``shot.location`` olhando para ``shot.target`` (eixo -Z da câmera, Y para cima)."""
    from mathutils import Vector

    camera.location = Vector(shot.location)
    direction = Vector(shot.target) - Vector(shot.location)
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def turntable_artifact(result: TurntableResult, folder: Path) -> dict[str, Any]:
    """Bloco ``artifacts.turntable`` com nomes relativos à pasta do manifesto."""
    def name(path: Path) -> str:
        try:
            return path.relative_to(folder).as_posix()
        except ValueError:
            return path.name

    return {
        "frames": len(result.frames),
        "files": [name(path) for path in result.frames],
        "closeups": [name(path) for path in result.closeups],
    }


def attach_turntable(manifest_path: str | Path, result: TurntableResult) -> dict[str, Any]:
    """Registra o turntable no manifesto publicado (``artifacts.turntable``).

    Raises:
        ManifestAttachError: Manifesto ilegível ou inválido.
    """
    manifest = Path(manifest_path).expanduser().resolve()
    return attach_artifacts(manifest, {"turntable": turntable_artifact(result, manifest.parent)})


__all__ = [
    "ALLOWED_ENGINES", "Bounds", "CLOSEUP_NAMES", "CameraShot", "DEFAULT_ENGINE", "TurntableError", "TurntableResult",
    "attach_turntable", "bounds_from_points", "camera_distance", "plan_closeups", "plan_turntable", "render_turntable",
    "turntable_artifact",
]
