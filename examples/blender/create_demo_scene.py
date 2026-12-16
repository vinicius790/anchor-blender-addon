"""Cria uma cena de demonstração real para testar o Catalog Anchor no Blender.

Execute:
  blender --background --python examples/blender/create_demo_scene.py -- --output /tmp/catalog_anchor_demo.blend
Sem --output, cria a cena na sessão atual sem salvar automaticamente.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import bpy


def _parse_args() -> argparse.Namespace:
    values = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Arquivo .blend de saída")
    return parser.parse_args(values)


def _move_to_collection(obj: bpy.types.Object, collection: bpy.types.Collection) -> None:
    for owner in tuple(obj.users_collection):
        owner.objects.unlink(obj)
    collection.objects.link(obj)


def _unwrap(obj: bpy.types.Object) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(island_margin=0.02)
    bpy.ops.object.mode_set(mode="OBJECT")
    obj.select_set(False)


def build_demo_scene() -> None:
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    for collection in tuple(bpy.data.collections):
        if collection.name != "Collection":
            bpy.data.collections.remove(collection)

    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    scene.frame_start = 1
    scene.frame_end = 120
    scene.render.fps = 30

    collection = bpy.data.collections.new("Props_Demo")
    scene.collection.children.link(collection)
    bpy.context.view_layer.active_layer_collection = next(
        layer for layer in bpy.context.view_layer.layer_collection.children if layer.collection == collection
    )

    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=0.5, location=(0.0, 0.0, 0.0))
    base = bpy.context.object
    base.name = "SM_Crate"
    base.data.name = "SM_Crate_Mesh"
    _move_to_collection(base, collection)
    _unwrap(base)

    material = bpy.data.materials.new("M_Crate")
    material.diffuse_color = (0.42, 0.19, 0.07, 1.0)
    if material.node_tree is None:  # Blender 4.2-4.x: sem árvore até ligar os nós; no 5.x ela já existe e use_nodes é obsoleto
        material.use_nodes = True
    principled = next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    principled.inputs["Base Color"].default_value = material.diffuse_color
    principled.inputs["Roughness"].default_value = 0.68
    base.data.materials.append(material)

    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=0.5, location=(1.5, 0.0, 0.0))
    lod = bpy.context.object
    lod.name = "SM_Crate_LOD1"
    lod.data.name = "SM_Crate_LOD1_Mesh"
    _move_to_collection(lod, collection)
    _unwrap(lod)
    lod.data.materials.append(material)

    bpy.ops.mesh.primitive_cube_add(size=0.9, location=(0.0, 0.0, 0.0))
    collision = bpy.context.object
    collision.name = "UCX_SM_Crate_00"
    collision.data.name = "UCX_SM_Crate_00_Mesh"
    _move_to_collection(collision, collection)
    collision.display_type = "WIRE"

    socket = bpy.data.objects.new("SOCKET_Grip", None)
    socket.empty_display_type = "ARROWS"
    socket.location = (0.0, 0.0, 0.25)
    collection.objects.link(socket)
    socket.parent = base

    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    scene.tool_settings.use_keyframe_insert_auto = False

    text = bpy.data.texts.get("CatalogAnchor_Demo_Readme") or bpy.data.texts.new("CatalogAnchor_Demo_Readme")
    text.clear()
    text.write(
        "Cena de demonstração do Catalog Anchor 1.2.0.\n"
        "Selecione SM_Crate e valide/exporte para Godot, Unity, Unreal ou Web.\n"
        "Contém mesh base, LOD1, colisão UCX e socket parentado.\n"
        "A esfera é ilustrativa; substitua-a por um asset real antes de produção.\n"
    )


def main() -> None:
    args = _parse_args()
    build_demo_scene()
    if args.output:
        destination = args.output.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(destination))
        print(f"Catalog Anchor demo scene saved: {destination}")
    else:
        print("Catalog Anchor demo scene created in the current Blender session.")


if __name__ == "__main__":
    main()
