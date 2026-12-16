"""Suíte Blender real para P2-4 (geração de LOD), P3-5 (fluxo mobile) e P2-10 (expansão de node groups).

Execute com::

    blender --background --factory-startup --python tests/blender/run_suite_lod_material.py

Exercita de verdade, numa cena vazia por funcionalidade: LODs decimados em cópias (LOD0 intacto,
nomes, undo, opt-in, bloqueios), o fluxo analisar -> LOD -> exportar com GLB real e a expansão de
node groups com dry-run, undo e verificação do glTF exportado (valores preservados e grupos aninhados).

O script imprime ``CATALOG_ANCHOR_BLENDER_LOD_MATERIAL_OK`` e sai com código 0 somente se todas as
funcionalidades passarem; qualquer falha lista o traceback e sai com código 1.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import json
import struct
import tempfile
import traceback
from pathlib import Path

import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from catalog_anchor.application.lod_generation import LodGenerationError, apply_lod_generation, undo_lod_generation  # noqa: E402
from catalog_anchor.application.lod_mobile_flow import run_mobile_flow  # noqa: E402
from catalog_anchor.application.material_expand import (  # noqa: E402
    apply_node_group_expansion,
    plan_node_group_expansion,
    undo_node_group_expansion,
)

# Prefixo curto: o Windows limita caminhos a 260 caracteres.
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ca-lod-"))
FEATURES: list = []


# --------------------------------------------------------------------------- harness

def check(condition, message):
    if not condition:
        raise AssertionError(message)


def check_equal(actual, expected, label=""):
    if actual != expected:
        raise AssertionError(f"{label}: esperado {expected!r}, obtido {actual!r}")


def check_close(actual, expected, label="", tolerance=1e-3):
    if abs(float(actual) - float(expected)) > tolerance:
        raise AssertionError(f"{label}: esperado {expected!r} (+-{tolerance}), obtido {actual!r}")


def feature(function):
    FEATURES.append(function)
    return function


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def make_sphere(name, *, segments=32, rings=16, location=(0.0, 0.0, 0.0), material=None):
    """Esfera UV com nome de objeto e de malha iguais (sem avisos de NAME_DATA_MISMATCH)."""
    bpy.ops.mesh.primitive_uv_sphere_add(segments=segments, ring_count=rings, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.data.name = name
    if material is not None:
        obj.data.materials.append(material)
    return obj


def triangles(obj):
    return sum(max(len(poly.vertices) - 2, 0) for poly in obj.data.polygons)


def export_glb(objects, path):
    """Exporta só ``objects`` com o exportador glTF do Blender e devolve o JSON do GLB."""
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.export_scene.gltf(filepath=str(path), export_format="GLB", use_selection=True)
    return glb_json(path)


def glb_json(path):
    data = Path(path).read_bytes()
    check(data[:4] == b"glTF", f"{path} não é um GLB")
    chunk_length, chunk_type = struct.unpack("<I4s", data[12:20])
    check(chunk_type == b"JSON", "o primeiro chunk do GLB deveria ser JSON")
    return json.loads(data[20:20 + chunk_length].decode("utf-8"))


def gltf_material(document, name):
    for material in document.get("materials", []):
        if material.get("name") == name:
            return material
    raise AssertionError(f"material '{name}' ausente no GLB: {[m.get('name') for m in document.get('materials', [])]}")


# --------------------------------------------------------------------------- P2-4: LOD

@feature
def lod_generation_uses_copies_and_keeps_lod0():
    reset_scene()
    base = make_sphere("SM_Hero", location=(1.0, 2.0, 0.0))
    material = bpy.data.materials.new("M_Hero")
    base.data.materials.append(material)
    base_tris, base_vertices, base_mesh = triangles(base), len(base.data.vertices), base.data
    session = apply_lod_generation(["SM_Hero"], enabled=True, dry_run=False)
    check_equal(session.created, ["SM_Hero_LOD1", "SM_Hero_LOD2"], "nomes criados")
    check(base.data is base_mesh and base.data.name == "SM_Hero", "o LOD0 trocou de malha")
    check_equal(len(base.data.vertices), base_vertices, "vértices do LOD0 alterados")
    check_equal(triangles(base), base_tris, "triângulos do LOD0 alterados")
    lod1, lod2 = bpy.data.objects["SM_Hero_LOD1"], bpy.data.objects["SM_Hero_LOD2"]
    t1, t2 = triangles(lod1), triangles(lod2)
    check(0.35 * base_tris <= t1 <= 0.65 * base_tris, f"LOD1 com {t1} tris de {base_tris} (esperado ~50%)")
    check(0.10 * base_tris <= t2 <= 0.30 * base_tris and t2 < t1, f"LOD2 com {t2} tris (LOD1 {t1})")
    check(lod1.data is not base_mesh and lod1.data.name == "SM_Hero_LOD1", "LOD1 deve ter malha própria")
    check_equal(len(lod1.modifiers), 0, "LOD1 não deve manter modifiers")
    check_equal(tuple(round(v, 6) for v in lod1.location), (1.0, 2.0, 0.0), "pivô do LOD1")
    check(lod1.material_slots[0].material == material, "LOD1 deve manter o material do LOD0")
    check(lod1.users_collection[0] == base.users_collection[0], "LOD1 deve ficar na mesma coleção")


@feature
def lod_dry_run_and_guards_block_without_side_effects():
    reset_scene()
    make_sphere("SM_B")
    make_sphere("SM_B_LOD1")  # nome ocupado: nada pode ser sobrescrito
    bpy.ops.object.empty_add()
    empty = bpy.context.object
    empty.name = "Helper"
    before = len(bpy.data.objects)
    items = apply_lod_generation(["SM_B", "SM_Ausente", "Helper", "SM_B_LOD1"]).items
    check_equal(len(bpy.data.objects), before, "dry-run criou objetos")
    by_base = {(item.base_name, item.index): item for item in items}
    check(by_base[("SM_B", 1)].applicable is False and "já existe" in by_base[("SM_B", 1)].reason, "nome ocupado não bloqueou")
    check(by_base[("SM_B", 2)].applicable is True, "LOD2 de SM_B deveria ser aplicável")
    check("inexistente" in by_base[("SM_Ausente", 1)].reason, "objeto ausente não foi reportado")
    check("não é uma malha" in by_base[("Helper", 1)].reason, "empty não foi recusado")
    check("já é um LOD" in by_base[("SM_B_LOD1", 1)].reason, "LOD como base não foi recusado")
    try:
        apply_lod_generation(["SM_B"], enabled=False, dry_run=False)
    except LodGenerationError as exc:
        check("opt-in" in str(exc), f"mensagem de opt-in inesperada: {exc}")
    else:
        raise AssertionError("a geração sem opt-in deveria ser recusada")
    check_equal(len(bpy.data.objects), before, "a recusa sem opt-in alterou a cena")


@feature
def lod_undo_removes_objects_and_meshes():
    reset_scene()
    make_sphere("SM_U")
    objects_before, meshes_before = len(bpy.data.objects), len(bpy.data.meshes)
    session = apply_lod_generation(["SM_U"], enabled=True, dry_run=False)
    check_equal(len(bpy.data.objects), objects_before + 2, "criação dos LODs")
    removed = undo_lod_generation(session)
    check_equal(removed, 2, "itens desfeitos")
    check_equal(len(bpy.data.objects), objects_before, "objetos após undo")
    check_equal(len(bpy.data.meshes), meshes_before, "malhas órfãs após undo")
    check(bpy.data.objects.get("SM_U") is not None, "o LOD0 sumiu no undo")


# --------------------------------------------------------------------------- P3-5: fluxo mobile

@feature
def mobile_flow_dry_run_then_real_glb_export():
    reset_scene()
    make_sphere("SM_Mobile", material=bpy.data.materials.new("M_Mobile"))
    out = TEMP_ROOT / "mobile"
    out.mkdir(parents=True, exist_ok=True)
    dry = run_mobile_flow(["SM_Mobile"], output_dir=out, basename="SM_Mobile", generate_lods=True, dry_run=True)
    check(dry.ok, f"fluxo em dry-run bloqueado: {dry.to_dict()['stages']}")
    check_equal(dry.stage("lod").status, "dry_run", "estado do LOD em dry-run")
    check_equal(dry.stage("export").status, "dry_run", "estado da exportação em dry-run")
    check(bpy.data.objects.get("SM_Mobile_LOD1") is None, "dry-run criou LOD")
    check(not any(out.iterdir()), "dry-run gravou arquivos")
    result = run_mobile_flow(["SM_Mobile"], output_dir=out, basename="SM_Mobile", generate_lods=True, dry_run=False)
    check(result.ok, f"fluxo real falhou: {result.to_dict()['stages']}")
    check_equal(result.created_lods, ("SM_Mobile_LOD1", "SM_Mobile_LOD2"), "LODs criados")
    check(result.export_result is not None and result.export_result.success, "exportação não concluída")
    document = glb_json(out / "SM_Mobile.glb")
    node_names = {node.get("name") for node in document.get("nodes", [])}
    check({"SM_Mobile", "SM_Mobile_LOD1", "SM_Mobile_LOD2"} <= node_names, f"nós no GLB: {sorted(node_names)}")


# --------------------------------------------------------------------------- P2-10: node groups

def _interface_group(name):
    group = bpy.data.node_groups.new(name, "ShaderNodeTree")
    group.interface.new_socket(name="Base Color", in_out="INPUT", socket_type="NodeSocketColor")
    group.interface.new_socket(name="BSDF", in_out="OUTPUT", socket_type="NodeSocketShader")
    return group


def _surface_group():
    group = _interface_group("NG_Surface")
    gin = group.nodes.new("NodeGroupInput")
    gout = group.nodes.new("NodeGroupOutput")
    principled = group.nodes.new("ShaderNodeBsdfPrincipled")
    group.links.new(gin.outputs["Base Color"], principled.inputs["Base Color"])
    group.links.new(principled.outputs["BSDF"], gout.inputs["BSDF"])
    return group


def _clear_tree(tree):
    for node in list(tree.nodes):
        tree.nodes.remove(node)


def _material_with_group(name, group, default_color=None, linked_color=None):
    """Material com ``group`` -> Material Output; ``linked_color`` liga um nó RGB (mesma árvore) à entrada."""
    material = bpy.data.materials.new(name)  # no Blender 5 todo material já nasce com árvore de nós
    tree = material.node_tree
    check(tree is not None, f"o material '{name}' não tem árvore de nós")
    _clear_tree(tree)
    group_node = tree.nodes.new("ShaderNodeGroup")
    group_node.node_tree = group
    if default_color is not None:
        group_node.inputs["Base Color"].default_value = default_color
    if linked_color is not None:
        rgb = tree.nodes.new("ShaderNodeRGB")
        rgb.outputs["Color"].default_value = linked_color
        tree.links.new(rgb.outputs["Color"], group_node.inputs["Base Color"])
    output = tree.nodes.new("ShaderNodeOutputMaterial")
    tree.links.new(group_node.outputs["BSDF"], output.inputs["Surface"])
    return material


@feature
def node_group_expansion_keeps_values_and_reaches_glb():
    reset_scene()
    surface = _surface_group()
    material = _material_with_group("M_Group", surface, default_color=(0.2, 0.4, 0.6, 1.0))
    cube = make_sphere("SM_Glass", material=material)
    plan = plan_node_group_expansion(["M_Group"])
    check(plan[0].applicable and plan[0].groups == ("NG_Surface",), f"plano inesperado: {plan}")
    check(any(node.type == "GROUP" for node in material.node_tree.nodes), "o dry-run alterou a árvore")
    session = apply_node_group_expansion(["M_Group"], enabled=True, dry_run=False)
    check_equal(session.expanded, ["M_Group"], "materiais expandidos")
    check(not any(node.type == "GROUP" for node in material.node_tree.nodes), "grupo não foi removido")
    principled = next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    check_close(principled.inputs["Base Color"].default_value[0], 0.2, "valor R preservado")
    check_close(principled.inputs["Base Color"].default_value[2], 0.6, "valor B preservado")
    document = export_glb([cube], TEMP_ROOT / "expanded.glb")
    factor = gltf_material(document, "M_Group")["pbrMetallicRoughness"]["baseColorFactor"]
    check_close(factor[0], 0.2, "baseColorFactor R no glTF")
    check_close(factor[1], 0.4, "baseColorFactor G no glTF")
    check_close(factor[2], 0.6, "baseColorFactor B no glTF")


@feature
def node_group_expansion_handles_links_and_nested_groups():
    reset_scene()
    surface = _surface_group()
    outer = _interface_group("NG_Outer")
    gin = outer.nodes.new("NodeGroupInput")
    gout = outer.nodes.new("NodeGroupOutput")
    inner_node = outer.nodes.new("ShaderNodeGroup")
    inner_node.node_tree = surface
    outer.links.new(gin.outputs["Base Color"], inner_node.inputs["Base Color"])
    outer.links.new(inner_node.outputs["BSDF"], gout.inputs["BSDF"])
    nested = _material_with_group("M_Nested", outer, default_color=(0.3, 0.3, 0.9, 1.0))
    linked_group = _material_with_group("M_Linked_Tree", surface, linked_color=(0.9, 0.1, 0.1, 1.0))
    linked_tree = linked_group.node_tree
    cube = make_sphere("SM_Nested", material=nested)
    session = apply_node_group_expansion(["M_Nested", "M_Linked_Tree"], enabled=True, dry_run=False)
    check_equal(sorted(session.expanded), ["M_Linked_Tree", "M_Nested"], "materiais expandidos")
    for material in (nested, linked_group):
        check(not any(node.type == "GROUP" for node in material.node_tree.nodes), f"{material.name} ainda tem grupo")
    nested_principled = next(node for node in nested.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    check_close(nested_principled.inputs["Base Color"].default_value[2], 0.9, "valor propagado pelo grupo aninhado")
    linked_principled = next(node for node in linked_tree.nodes if node.type == "BSDF_PRINCIPLED")
    check(linked_principled.inputs["Base Color"].is_linked, "a ligação de entrada do grupo se perdeu")
    check_equal(linked_principled.inputs["Base Color"].links[0].from_node.type, "RGB", "origem da ligação")
    check(cube.material_slots[0].material == nested, "o objeto deixou de usar o material expandido")


@feature
def node_group_expansion_undo_restores_material_and_slots():
    reset_scene()
    surface = _surface_group()
    material = _material_with_group("M_Undo", surface, default_color=(0.5, 0.5, 0.5, 1.0))
    cube = make_sphere("SM_Undo", material=material)
    nodes_before = len(material.node_tree.nodes)
    session = apply_node_group_expansion(["M_Undo"], enabled=True, dry_run=False)
    check(not any(node.type == "GROUP" for node in material.node_tree.nodes), "expansão não ocorreu")
    restored = undo_node_group_expansion(session)
    check_equal(restored, 1, "materiais restaurados")
    slot_material = cube.material_slots[0].material
    check(slot_material is not None and slot_material.name == "M_Undo", f"slot após undo: {slot_material}")
    check(any(node.type == "GROUP" for node in slot_material.node_tree.nodes), "o grupo não voltou após undo")
    check_equal(len(slot_material.node_tree.nodes), nodes_before, "nós após undo")
    check(bpy.data.materials.get("M_Undo.expand_backup") is None, "a cópia de segurança ficou com o nome antigo")


def run_all():
    failures = []
    for function in FEATURES:
        name = function.__name__
        try:
            function()
            print(f"OK   {name}")
        except Exception:  # noqa: BLE001 - a suíte lista todas as falhas, não só a primeira
            failures.append(name)
            print(f"FAIL {name}\n{traceback.format_exc()}")
    return failures


if __name__ == "__main__":
    failed = run_all()
    if failed:
        print(f"CATALOG_ANCHOR_BLENDER_LOD_MATERIAL_FAILED: {', '.join(failed)}")
        sys.exit(1)
    print("CATALOG_ANCHOR_BLENDER_LOD_MATERIAL_OK")
    sys.exit(0)
