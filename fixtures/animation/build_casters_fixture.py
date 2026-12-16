"""Gera a fixture de animação "carrinho com rodas e casters" (P4-10), de forma determinística.

Cena: um corpo que se desloca em X (96 quadros a 24 fps), quatro casters (swivel + roda) que giram em Z (direção)
e em X (rolagem da roda), e um eixo de rotação constante. A roda é filha do swivel, e o swivel é filho do corpo.

Execute no Blender (regenera o ``.blend`` e o JSON de referência)::

    blender --background --factory-startup --python fixtures/animation/build_casters_fixture.py -- --output fixtures/animation

Saídas: ``casters_cart.blend`` (cena) e ``casters_cart.expected.json`` (quadros, fps e curvas de animação por
objeto, lidas da própria cena depois de construída). ``tests/blender/run_suite_animation_fixture.py`` regenera a
fixture numa pasta temporária e confere que o JSON não muda. A fixture é autoral e gerada por código: não contém
dados de terceiros.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

FRAME_END = 96
FPS = 24
WHEEL_RADIUS = 0.12
CASTER_OFFSETS = (
    ("FL", (0.9, 0.45)),
    ("FR", (0.9, -0.45)),
    ("RL", (-0.9, 0.45)),
    ("RR", (-0.9, -0.45)),
)
FORMAT = "catalog-anchor-animation-fixture"
VERSION = 1


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gera a fixture de animação dos casters.")
    parser.add_argument("--output", required=True, help="Pasta onde gravar o .blend e o JSON")
    return parser.parse_args(argv)


def _blender_argv() -> list[str]:
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def _key(obj, data_path: str, index: int, frame: int, value: float) -> None:
    """Grava uma chave em ``data_path[index]`` no quadro ``frame`` com o valor dado."""
    setattr_path = data_path.split(".")
    target = obj
    for part in setattr_path[:-1]:
        target = getattr(target, part)
    attribute = setattr_path[-1]
    current = getattr(target, attribute)
    current[index] = value
    obj.keyframe_insert(data_path=data_path, index=index, frame=frame)


def _cylinder_along_x(bpy, name: str, radius: float, depth: float):
    """Cilindro cujo eixo é X: a roda gira em torno do próprio eixo quando ``rotation_euler[0]`` muda."""
    mesh = bpy.data.meshes.new(f"{name}_mesh")
    verts = []
    faces = []
    segments = 24
    half = depth / 2.0
    for ring_x in (-half, half):
        for side in range(segments):
            angle = 2 * math.pi * side / segments
            verts.append((ring_x, radius * math.cos(angle), radius * math.sin(angle)))
    for side in range(segments):
        nxt = (side + 1) % segments
        faces.append((side, nxt, segments + nxt, segments + side))
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def build_scene(bpy) -> None:
    """Monta a cena dentro do Blender atual (apaga o conteúdo anterior)."""
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = FRAME_END
    scene.render.fps = FPS
    scene.render.fps_base = 1.0

    body = bpy.data.objects.new("Cart_Body", bpy.data.meshes.new("Cart_Body_mesh"))
    body.data.from_pydata(
        [(-1.1, -0.6, 0.0), (1.1, -0.6, 0.0), (1.1, 0.6, 0.0), (-1.1, 0.6, 0.0),
         (-1.1, -0.6, 0.6), (1.1, -0.6, 0.6), (1.1, 0.6, 0.6), (-1.1, 0.6, 0.6)],
        [],
        [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    )
    scene.collection.objects.link(body)
    body.location = (0.0, 0.0, 0.2)
    _key(body, "location", 0, 1, -3.0)
    _key(body, "location", 0, FRAME_END, 3.0)
    _key(body, "location", 1, 1, 0.0)
    _key(body, "location", 1, FRAME_END, 0.0)
    _key(body, "location", 2, 1, 0.2)
    _key(body, "location", 2, FRAME_END, 0.2)

    # O corpo anda 6 m (de -3 a 3 m) e a roda rola sem deslizar: ângulo = distância / raio.
    roll_angle = 6.0 / WHEEL_RADIUS
    for label, (x, y) in CASTER_OFFSETS:
        swivel = bpy.data.objects.new(f"Caster_{label}_Swivel", None)
        swivel.empty_display_type = "PLAIN_AXES"
        swivel.empty_display_size = 0.1
        scene.collection.objects.link(swivel)
        swivel.parent = body
        swivel.location = (x, y, -0.2)
        _key(swivel, "rotation_euler", 2, 1, 0.0)
        _key(swivel, "rotation_euler", 2, FRAME_END // 2, math.radians(25.0 if y > 0 else -25.0))
        _key(swivel, "rotation_euler", 2, FRAME_END, 0.0)

        wheel = _cylinder_along_x(bpy, f"Caster_{label}_Wheel", WHEEL_RADIUS, 0.08)
        wheel.parent = swivel
        wheel.location = (0.0, 0.0, -WHEEL_RADIUS)
        _key(wheel, "rotation_euler", 0, 1, 0.0)
        _key(wheel, "rotation_euler", 0, FRAME_END, roll_angle)

    # Movimento de velocidade constante: interpolação linear em todas as chaves.
    for obj in scene.objects:
        if obj.animation_data and obj.animation_data.action:
            for fcurve in _fcurves(obj.animation_data.action):
                for point in fcurve.keyframe_points:
                    point.interpolation = "LINEAR"


def _fcurves(action) -> list:
    """Curvas de uma ação, com suporte ao formato de ``slots`` do Blender 4.4+ quando existir."""
    legacy = getattr(action, "fcurves", None)
    if legacy is not None and len(legacy):
        return list(legacy)
    curves = []
    for layer in getattr(action, "layers", []):
        for strip in layer.strips:
            for channelbag in getattr(strip, "channelbags", []):
                curves.extend(channelbag.fcurves)
    return curves


def _describe(bpy) -> dict:
    """Resumo determinístico das curvas e das chaves de cada objeto animado."""
    objects = {}
    for obj in sorted(bpy.context.scene.objects, key=lambda item: item.name):
        action = obj.animation_data.action if obj.animation_data else None
        if action is None:
            continue
        curves = []
        for fcurve in sorted(_fcurves(action), key=lambda item: (item.data_path, item.array_index)):
            frames = [round(point.co[0], 3) for point in fcurve.keyframe_points]
            curves.append({
                "data_path": fcurve.data_path,
                "index": fcurve.array_index,
                "keyframes": len(fcurve.keyframe_points),
                "frames": frames,
            })
        objects[obj.name] = {"type": obj.type, "parent": obj.parent.name if obj.parent else None, "fcurves": curves}
    scene = bpy.context.scene
    return {
        "format": FORMAT,
        "version": VERSION,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "fps": scene.render.fps,
        "objects": objects,
    }


def generate(output_dir: Path) -> dict:
    """Grava ``casters_cart.blend`` e ``casters_cart.expected.json`` em ``output_dir`` e devolve o resumo."""
    import bpy

    output_dir.mkdir(parents=True, exist_ok=True)
    build_scene(bpy)
    summary = _describe(bpy)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_dir / "casters_cart.blend"), copy=True)
    (output_dir / "casters_cart.expected.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return summary


def main() -> int:
    """Ponto de entrada no Blender: ``-- --output <pasta>``."""
    args = _parse_args(_blender_argv())
    summary = generate(Path(args.output))
    print(f"CATALOG_ANCHOR_ANIMATION_FIXTURE_OK objects={len(summary['objects'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
