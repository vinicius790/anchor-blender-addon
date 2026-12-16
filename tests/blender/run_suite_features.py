"""Suíte de funcionalidades com Blender real (sem dublês de ``bpy``).

Execute com::

    blender --background --factory-startup --python tests/blender/run_suite_features.py

Exercita de verdade: coleta de fatos (custom props, UV, modifiers, shape keys, linked duplicates,
node groups, ``source_blend_path``), regras sobre fatos reais, exportação por cópias temporárias,
sidecar de materiais, preparação assistida (dry-run e undo), snapshot pré-export, exportadores
registrados (FBX/glTF/OBJ/USD), manifesto 3.1 validado contra o JSON Schema, operadores e painel.

Cada funcionalidade roda numa cena vazia nova. O script imprime ``CATALOG_ANCHOR_BLENDER_FEATURES_OK``
e sai com código 0 somente se todas passarem; qualquer falha lista o traceback e sai com código 1.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import traceback
import warnings
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import catalog_anchor
from catalog_anchor.adapters.blender.scene_collector import CollectOptions, collect_scene_facts
from catalog_anchor.application.assisted_prep import PREP_STEPS, apply_preparation, plan_preparation, undo_preparation
from catalog_anchor.application.export_service import execute_export
from catalog_anchor.application.material_sidecar import export_material_sidecar
from catalog_anchor.application.pre_export_snapshot import create_pre_export_snapshot
from catalog_anchor.application.temp_copy_export import (
    PARKED_NAME_SUFFIX,
    PIVOT_BOTTOM_CENTER,
    PIVOT_BOUNDING_BOX_CENTER,
    PIVOT_WORLD_ORIGIN,
    TempCopyExportError,
    export_from_temporary_copies,
)
from catalog_anchor.core.models import Budget, RuleOptions
from catalog_anchor.core.profiles import get_profile
from catalog_anchor.core.rules import validate_scene_facts
from catalog_anchor.core.uv_math import UVAnalysisOptions
from catalog_anchor.exporters.registry import get_exporter, list_exporters

ADDON_DIR = PROJECT_ROOT / "catalog_anchor"
MANIFEST_SCHEMA = ADDON_DIR / "schemas" / "catalog-anchor-manifest-v3.1.schema.json"
# Prefixo curto: o Windows limita caminhos a 260 caracteres e os arquivos temporários de staging são longos.
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ca-feat-"))
FEATURES: list = []


# --------------------------------------------------------------------------- harness


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def check_equal(actual, expected, label=""):
    if actual != expected:
        raise AssertionError(f"{label}: esperado {expected!r}, obtido {actual!r}")


def check_close(actual, expected, label="", tolerance=1e-4):
    if abs(float(actual) - float(expected)) > tolerance:
        raise AssertionError(f"{label}: esperado {expected!r} (+-{tolerance}), obtido {actual!r}")


def feature(function):
    FEATURES.append(function)
    return function


def reset_scene():
    """Cena vazia nova; o add-on continua registrado (``read_factory_settings`` não o desregistra)."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    check(hasattr(bpy.types, "CATALOG_PT_main_panel"), "O add-on perdeu o registro ao reiniciar a cena.")


def feature_dir(name):
    path = TEMP_ROOT / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def select_only(*objects):
    view_layer = bpy.context.view_layer
    for obj in view_layer.objects:
        if obj is not None:
            obj.select_set(False)
    for obj in objects:
        obj.select_set(True)
    view_layer.objects.active = objects[0] if objects else None


def add_cube(name, *, size=1.0, location=(0.0, 0.0, 0.0), material=True):
    bpy.ops.mesh.primitive_cube_add(size=size, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.data.name = name
    if material:
        mat = bpy.data.materials.get(f"M_{name}") or bpy.data.materials.new(f"M_{name}")
        obj.data.materials.append(mat)
    return obj


def add_plane(name, *, size=1.0, location=(0.0, 0.0, 0.0)):
    bpy.ops.mesh.primitive_plane_add(size=size, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.data.name = name
    return obj


def add_empty(name, *, parent=None, location=(0.0, 0.0, 0.0)):
    obj = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = parent
    obj.location = location
    return obj


def facts_of(**kwargs):
    bpy.context.view_layer.update()
    return collect_scene_facts(bpy.context, **kwargs)


def fact_named(facts, name):
    for item in facts.objects:
        if item.name == name:
            return item
    raise AssertionError(f"Objeto '{name}' ausente dos fatos: {[o.name for o in facts.objects]}")


def validate(facts, *, target="godot", selection_only=False, options=None):
    return validate_scene_facts(facts, selection_only=selection_only, profile=get_profile(target), options=options)


def counts():
    """Contagem de datablocks que as cópias temporárias/preparação não podem vazar."""
    data = bpy.data
    return {
        "objects": len(data.objects), "meshes": len(data.meshes), "curves": len(data.curves),
        "armatures": len(data.armatures), "collections": len(data.collections),
        "shape_keys": len(data.shape_keys), "materials": len(data.materials),
    }


def glb_document(path):
    with Path(path).open("rb") as stream:
        check(stream.read(4) == b"glTF", f"GLB inválido: {path}")
        stream.read(8)
        length, kind = struct.unpack("<I4s", stream.read(8))
        check(kind == b"JSON", "GLB sem chunk JSON inicial")
        return json.loads(stream.read(length).decode("utf-8").rstrip("\x00 \t\r\n"))


def world_bbox(obj):
    corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    return (
        tuple(round(min(c[i] for c in corners), 4) for i in range(3)),
        tuple(round(max(c[i] for c in corners), 4) for i in range(3)),
    )


def read_text(name):
    return bpy.data.texts[name].as_string()


def call_operator(call, **kwargs):
    """Chama um operador devolvendo ``(status, mensagem)``; relatórios ERROR viram RuntimeError."""
    try:
        return set(call("EXEC_DEFAULT", **kwargs)), ""
    except RuntimeError as exc:
        return {"CANCELLED"}, str(exc)


# --------------------------------------------------------------------------- JSON Schema (subconjunto 2020-12)

_SCHEMA_IGNORED = frozenset({"$schema", "$id", "$defs", "$comment", "title", "description", "format", "examples", "default"})
_JSON_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _json_type_ok(value, expected):
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _JSON_TYPES[expected])


def _json_equal(left, right):
    return type(left) is type(right) and left == right if isinstance(left, bool) or isinstance(right, bool) else left == right


def schema_errors(instance, schema, root, path="$"):
    """Valida ``instance`` e devolve a lista de erros; palavras-chave desconhecidas falham (sem validação falsa)."""
    errors = []
    if "$ref" in schema:
        reference = schema["$ref"]
        check(reference.startswith("#/"), f"$ref não suportado: {reference}")
        target = root
        for part in reference[2:].split("/"):
            target = target[part]
        errors += schema_errors(instance, target, root, path)
    for keyword, value in schema.items():
        if keyword in _SCHEMA_IGNORED or keyword == "$ref":
            continue
        if keyword == "type":
            expected = [value] if isinstance(value, str) else list(value)
            if not any(_json_type_ok(instance, item) for item in expected):
                errors.append(f"{path}: tipo {type(instance).__name__} fora de {expected}")
        elif keyword == "enum":
            if not any(_json_equal(instance, item) for item in value):
                errors.append(f"{path}: {instance!r} fora de {value}")
        elif keyword == "const":
            if not _json_equal(instance, value):
                errors.append(f"{path}: esperado const {value!r}, obtido {instance!r}")
        elif keyword == "required":
            if isinstance(instance, dict):
                errors += [f"{path}: campo obrigatório '{name}' ausente" for name in value if name not in instance]
        elif keyword == "properties":
            if isinstance(instance, dict):
                for name, sub in value.items():
                    if name in instance:
                        errors += schema_errors(instance[name], sub, root, f"{path}.{name}")
        elif keyword == "additionalProperties":
            if isinstance(instance, dict):
                declared = schema.get("properties", {})
                for name, item in instance.items():
                    if name in declared:
                        continue
                    if value is False:
                        errors.append(f"{path}: propriedade inesperada '{name}'")
                    elif isinstance(value, dict):
                        errors += schema_errors(item, value, root, f"{path}.{name}")
        elif keyword == "items":
            if isinstance(instance, list):
                for index, item in enumerate(instance):
                    errors += schema_errors(item, value, root, f"{path}[{index}]")
        elif keyword == "minItems":
            if isinstance(instance, list) and len(instance) < value:
                errors.append(f"{path}: menos de {value} itens")
        elif keyword == "maxItems":
            if isinstance(instance, list) and len(instance) > value:
                errors.append(f"{path}: mais de {value} itens")
        elif keyword == "minLength":
            if isinstance(instance, str) and len(instance) < value:
                errors.append(f"{path}: texto menor que {value}")
        elif keyword == "pattern":
            if isinstance(instance, str) and re.search(value, instance) is None:
                errors.append(f"{path}: {instance!r} não casa com {value!r}")
        elif keyword == "minimum":
            if isinstance(instance, (int, float)) and not isinstance(instance, bool) and instance < value:
                errors.append(f"{path}: {instance} < {value}")
        elif keyword == "exclusiveMinimum":
            if isinstance(instance, (int, float)) and not isinstance(instance, bool) and instance <= value:
                errors.append(f"{path}: {instance} <= {value}")
        elif keyword == "anyOf":
            if not any(not schema_errors(instance, sub, root, path) for sub in value):
                errors.append(f"{path}: nenhum ramo de anyOf aceitou {instance!r}")
        else:
            raise AssertionError(f"Palavra-chave de JSON Schema não suportada pelo validador da suíte: {keyword!r}")
    return errors


def check_manifest_schema(manifest):
    schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
    problems = schema_errors(manifest, schema, schema)
    check(not problems, "Manifesto fora do schema v3.1:\n  " + "\n  ".join(problems[:20]))


# --------------------------------------------------------------------------- coleta de fatos


@feature
def collector_custom_properties_and_tags():
    hero = add_cube("SM_Hero", location=(1.0, 2.0, 3.0))
    hero["lod"] = 2
    hero["flag"] = True
    hero["ratio"] = 0.5
    hero["label"] = "x"
    hero["arr"] = [1, 2, 3]
    hero["nested"] = {"a": 1, "b": [1.5, 2.5]}
    hero["catalog_anchor_tags"] = "hero, prop;hero"
    hero["mat_ref"] = bpy.data.materials["M_SM_Hero"]  # ponteiro de ID: não é JSON
    hero["Label"] = "colisão de maiúsculas"
    hero["_internal"] = 1
    fact = fact_named(facts_of(), "SM_Hero")
    props = fact.custom_properties
    check_equal(props.get("lod"), 2, "custom prop int")
    check_equal(props.get("flag"), True, "custom prop bool")
    check_equal(props.get("ratio"), 0.5, "custom prop float")
    check_equal(props.get("arr"), [1, 2, 3], "IDPropertyArray convertido para lista JSON")
    check_equal(props.get("nested"), {"a": 1, "b": [1.5, 2.5]}, "IDPropertyGroup convertido para dict JSON")
    json.dumps(props, allow_nan=False)  # tudo que o coletor aceita é JSON puro
    check("mat_ref" in fact.rejected_custom_properties, f"Ponteiro de ID deveria ser rejeitado: {fact.rejected_custom_properties}")
    check_equal(props.get("mat_ref"), "<não serializável: Material>", "marcador no lugar do ponteiro de ID")
    check_equal(set(fact.tags), {"hero", "prop"}, "tags de catalog_anchor_tags (sem repetição)")
    report = validate(facts_of())
    for code in ("CUSTOM_PROP_NOT_SERIALIZABLE", "CUSTOM_PROP_KEY_CASE_COLLISION", "CUSTOM_PROP_RESERVED_KEY"):
        check(report.has_code(code), f"Regra {code} não disparou sobre custom props reais: {report.codes()}")


@feature
def collector_modifiers_shape_keys_and_linked_duplicates():
    hero = add_cube("SM_Hero")
    mirror = hero.modifiers.new("Mirror", "MIRROR")
    mirror.show_render = False  # viewport e render divergem
    hero.shape_key_add(name="Basis")
    hero.shape_key_add(name="Smile")
    hero.shape_key_add(name="Smile@0.5")
    hero.shape_key_add(name="Frown@0.3")  # in-between sem chave base
    twin = bpy.data.objects.new("SM_Hero_Twin", hero.data)  # linked duplicate
    bpy.context.scene.collection.objects.link(twin)
    twin.modifiers.new("Subsurf", "SUBSURF")
    facts = facts_of()
    fact = fact_named(facts, "SM_Hero")
    check_equal(tuple(m.type for m in fact.modifiers), ("MIRROR",), "tipos de modifier")
    check(fact.modifiers[0].show_viewport and not fact.modifiers[0].show_render, "show_viewport/show_render reais")
    check(fact.modifiers[0].visibility_mismatch, "visibility_mismatch derivado dos flags reais")
    check_equal(fact.shape_key_names, ("Basis", "Smile", "Smile@0.5", "Frown@0.3"), "nomes de shape keys")
    check(fact.shape_key_count >= 3, f"shape_key_count={fact.shape_key_count}")
    check(fact.is_linked_duplicate and fact_named(facts, "SM_Hero_Twin").is_linked_duplicate, "linked duplicates")
    report = validate(facts)
    for code in ("MODIFIER_VISIBILITY_MISMATCH", "MODIFIERS_EVALUATED_ON_EXPORT", "MODIFIER_LINKED_DUPLICATE",
                 "SHAPE_KEY_INBETWEEN_UNSUPPORTED", "SHAPE_KEY_INBETWEEN_ORPHAN", "SHAPE_KEYS_WITH_MODIFIERS"):
        check(report.has_code(code), f"Regra {code} não disparou: {report.codes()}")
    check(not report.has_code("SHAPE_KEY_COUNT_INCONSISTENT"), "shape_key_count real não pode contradizer os nomes")
    obj_report = validate(facts, options=RuleOptions(export_format="OBJ"))
    check(obj_report.has_code("SHAPE_KEYS_UNSUPPORTED"), "OBJ não grava shape keys: regra ausente")
    # Sem modifiers, shape keys e duplicatas, nada disso aparece.
    reset_scene()
    add_cube("SM_Clean")
    clean = validate(facts_of())
    for code in ("MODIFIER_VISIBILITY_MISMATCH", "MODIFIERS_EVALUATED_ON_EXPORT", "MODIFIER_LINKED_DUPLICATE",
                 "SHAPE_KEYS_WITH_MODIFIERS", "SHAPE_KEY_INBETWEEN_UNSUPPORTED"):
        check(not clean.has_code(code), f"Falso positivo {code} em objeto limpo")


@feature
def collector_uv_metrics_and_rules():
    texel = CollectOptions(uv_metrics=True, uv_options=UVAnalysisOptions(texture_size_px=1024))
    plane = add_plane("SM_Plane")
    metrics = fact_named(facts_of(options=texel), "SM_Plane").uv_metrics
    check_equal(len(metrics), 1, "uma UV layer")
    uv = metrics[0]
    check_close(uv.texel_density_px_per_m, 1024.0, "densidade de texel de um plano 1 m com UV 0..1 a 1024 px", 1.0)
    check_close(uv.overlap_ratio, 0.0, "sem sobreposição", 1e-6)
    check_close(uv.out_of_bounds_ratio, 0.0, "tudo dentro de [0,1]", 1e-6)
    check_equal(uv.texture_size_px, 1024, "texture_size_px usado")
    plane.scale = (2.0, 2.0, 2.0)
    check_close(fact_named(facts_of(options=texel), "SM_Plane").uv_metrics[0].texel_density_px_per_m, 512.0,
                "escala 2 reduz a densidade pela metade", 1.0)
    plane.scale = (1.0, 1.0, 1.0)

    cube = add_cube("SM_Cube", location=(5.0, 0.0, 0.0))
    layer = cube.data.uv_layers.active
    corners = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    for polygon in cube.data.polygons:  # todas as faces ocupam o mesmo quadrado: sobreposição total
        for corner, loop_index in zip(corners, polygon.loop_indices):
            layer.data[loop_index].uv = corner
    overlap = fact_named(facts_of(options=texel), "SM_Cube").uv_metrics[0]
    check(overlap.overlap_ratio is not None and overlap.overlap_ratio > 0.5, f"sobreposição esperada: {overlap}")
    for item in layer.data:
        item.uv = (item.uv.x + 2.0, item.uv.y)
    shifted = fact_named(facts_of(options=texel), "SM_Cube").uv_metrics[0]
    check(shifted.out_of_bounds_ratio is not None and shifted.out_of_bounds_ratio > 0.5, f"fora de [0,1]: {shifted}")

    budget = RuleOptions(budget=Budget(min_texel_density_px_per_m=2048.0, max_uv_overlap_ratio=0.0))
    report = validate(facts_of(options=texel), options=budget)
    for code in ("UV_TEXEL_DENSITY_LOW", "UV_OVERLAP", "UV_OUT_OF_BOUNDS"):
        check(report.has_code(code), f"Regra {code} não disparou sobre UVs reais: {report.codes()}")
    # Sem a análise opt-in não há métricas (e, portanto, nenhuma regra de UV).
    check_equal(fact_named(facts_of(), "SM_Plane").uv_metrics, (), "UV metrics são opt-in")


@feature
def collector_convexity_and_collision_rules():
    add_cube("SM_Hero")
    convex = add_cube("UCX_SM_Hero_01", location=(0.0, 3.0, 0.0), material=False)
    concave = add_cube("UCX_SM_Hero_02", location=(0.0, 6.0, 0.0), material=False)
    concave.data.vertices[7].co = Vector((0.1, 0.1, 0.1))  # empurra um canto para dentro
    concave.data.update()
    facts = facts_of(options=CollectOptions(convexity=True))
    check_equal(fact_named(facts, "UCX_SM_Hero_01").is_convex, True, "cubo é convexo")
    check_equal(fact_named(facts, "UCX_SM_Hero_02").is_convex, False, "cubo com canto afundado é côncavo")
    check_equal(fact_named(facts, "SM_Hero").is_convex, True, "sem filtro, todo objeto é analisado")
    filtered = facts_of(options=CollectOptions(convexity=True, convexity_filter=lambda name: name.startswith("UCX_")))
    check_equal(fact_named(filtered, "SM_Hero").is_convex, None, "o filtro limita a análise às colisões")
    check_equal(fact_named(filtered, "UCX_SM_Hero_02").is_convex, False, "colisão côncava com filtro")
    report = validate(facts)
    offenders = {issue.path for issue in report.issues_with_code("COLLISION_NOT_CONVEX")}
    check_equal(offenders, {"UCX_SM_Hero_02"}, "apenas a colisão côncava é reportada")
    check(not validate(facts_of()).has_code("COLLISION_NOT_CONVEX"), "sem convexidade coletada não há veredito falso")
    check(convex.name == "UCX_SM_Hero_01", "fixture")


@feature
def collector_deep_topology_and_rules():
    open_box = add_cube("SM_Open")
    bm = bmesh.new()
    bm.from_mesh(open_box.data)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[0]], context="FACES_ONLY")
    bm.to_mesh(open_box.data)
    bm.free()
    degenerate = bpy.data.objects.new("SM_Degenerate", bpy.data.meshes.new("SM_Degenerate"))
    degenerate.data.from_pydata([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [], [(0, 1, 2)])  # triângulo colinear
    degenerate.data.update(calc_edges=True)
    bpy.context.scene.collection.objects.link(degenerate)
    plain = facts_of()
    check_equal(fact_named(plain, "SM_Open").non_manifold_edge_count, None, "topologia profunda é opt-in")
    deep = facts_of(deep_topology=True)
    check(fact_named(deep, "SM_Open").non_manifold_edge_count >= 4, f"arestas abertas: {fact_named(deep, 'SM_Open')}")
    check_equal(fact_named(deep, "SM_Degenerate").degenerate_face_count, 1, "face degenerada")
    report = validate(deep)
    check(report.has_code("MESH_NON_MANIFOLD") and report.has_code("MESH_DEGENERATE_FACES"),
          f"Regras de topologia não dispararam: {report.codes()}")
    clean = add_cube("SM_Closed", location=(9, 9, 9))
    check_equal(fact_named(facts_of(deep_topology=True), clean.name).non_manifold_edge_count, 0, "cubo fechado")


@feature
def collector_materials_node_groups_and_textures():
    hero = add_cube("SM_Hero", material=False)
    mat = bpy.data.materials.new("M_Metal")
    mat.use_nodes = True
    hero.data.materials.append(mat)
    hero.data.materials.append(None)  # slot vazio
    tree = mat.node_tree
    image = bpy.data.images.new("albedo", 4, 4)
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = next(node for node in tree.nodes if node.type == "BSDF_PRINCIPLED")
    tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    normal = tree.nodes.new("ShaderNodeNormalMap")
    normal.inputs["Strength"].default_value = 0.5
    tree.links.new(normal.outputs["Normal"], bsdf.inputs["Normal"])
    tree.nodes.new("ShaderNodeTexNoise")  # procedural: não exporta para glTF
    outer = bpy.data.node_groups.new("NG_Outer", "ShaderNodeTree")
    inner = bpy.data.node_groups.new("NG_Inner", "ShaderNodeTree")
    outer.nodes.new("ShaderNodeGroup").node_tree = inner
    tree.nodes.new("ShaderNodeGroup").node_tree = outer
    facts = facts_of()
    fact = fact_named(facts, "SM_Hero")
    check_equal(fact.material_slot_count, 2, "slots de material")
    check_equal(fact.empty_material_slots, 1, "slot vazio")
    material = next(item for item in facts.materials if item.name == "M_Metal")
    check(material.use_nodes and "albedo" in material.image_names, f"imagem do material: {material}")
    check({"NG_Outer", "NG_Inner"} <= set(material.node_group_names), f"grupos aninhados: {material.node_group_names}")
    check("TEX_NOISE" in material.node_types, f"tipos de nó: {material.node_types}")
    principled = material.principled_pbr
    check(principled.get("principled_found"), f"Principled BSDF não encontrado: {principled}")
    check(principled["base_color"]["is_linked"], f"Base Color ligado a textura: {principled}")
    check_close(principled["normal_strength"], 0.5, "força do normal map")
    texture = next(item for item in facts.textures if item.image_name == "albedo")
    check(texture.generated and "M_Metal" in texture.users_materials, f"textura gerada: {texture}")
    report = validate(facts, target="godot")
    for code in ("NODE_GROUP_NOT_EXPORTABLE", "MATERIAL_NODE_NOT_EXPORTABLE", "MATERIAL_SLOT_EMPTY"):
        check(report.has_code(code), f"Regra {code} não disparou sobre materiais reais: {report.codes()}")


@feature
def collector_scene_facts_collections_and_source_blend():
    hero = add_cube("SM_Hero")
    props = bpy.data.collections.new("Props")
    bpy.context.scene.collection.children.link(props)
    props.objects.link(hero)
    bpy.context.scene.collection.objects.unlink(hero)
    facts = facts_of()
    check_equal(facts.source_blend_path, "", "cena não salva não tem caminho")
    check(facts.blender_version.startswith(".".join(map(str, bpy.app.version[:2]))), facts.blender_version)
    check(facts.scene_name == bpy.context.scene.name and facts.fps and facts.frame_end >= facts.frame_start, "dados de cena")
    check(any(c.name == "Props" and c.object_names == ("SM_Hero",) for c in facts.collections), facts.collections)
    check_equal(fact_named(facts, "SM_Hero").collection_names, ("Props",), "coleção do objeto")
    saved = feature_dir("source_blend") / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    check_equal(Path(facts_of().source_blend_path), saved, "source_blend_path depois de salvar")


@feature
def collector_does_not_mutate_the_scene():
    hero = add_cube("SM_Hero")
    add_cube("UCX_SM_Hero_01", location=(0, 3, 0))
    hero.data.uv_layers.active.data[0].uv = (0.25, 0.75)
    select_only(hero)
    before_counts = counts()
    mesh = hero.data
    vertex_signature = [tuple(round(c, 6) for c in v.co) for v in mesh.vertices]
    uv_signature = [tuple(round(c, 6) for c in item.uv) for item in mesh.uv_layers.active.data]
    facts_of(deep_topology=True, options=CollectOptions(uv_metrics=True, convexity=True, deep_topology=True))
    check_equal(counts(), before_counts, "o coletor não pode criar/remover datablocks")
    check_equal([tuple(round(c, 6) for c in v.co) for v in mesh.vertices], vertex_signature, "vértices")
    check_equal([tuple(round(c, 6) for c in item.uv) for item in mesh.uv_layers.active.data], uv_signature, "UVs")
    check_equal(bpy.context.view_layer.objects.active, hero, "objeto ativo")
    check(hero.select_get() and hero.mode == "OBJECT", "seleção/modo preservados")


# --------------------------------------------------------------------------- exportação por cópias temporárias


@feature
def temp_copies_leave_the_scene_intact():
    hero = add_cube("SM_Hero", location=(1.0, 2.0, 3.0))
    hero.shape_key_add(name="Basis")
    hero.shape_key_add(name="Smile")
    other = add_cube("Other", location=(5.0, 0.0, 0.0))
    select_only(other)
    other.select_set(True)
    before = counts()
    seen = {}

    def export(copies):
        seen["names"] = [c.name for c in copies]
        seen["selected"] = sorted(o.name for o in bpy.context.view_layer.objects if o.select_get())
        seen["active"] = bpy.context.view_layer.objects.active.name
        seen["collections"] = [c.name for c in bpy.data.collections]
        return "ok"

    result = export_from_temporary_copies(["SM_Hero"], export, bpy_module=bpy)
    check_equal(result.value, "ok", "valor devolvido pelo callback")
    check_equal(seen["names"], ["SM_Hero.001"], "cópia com sufixo do Blender")
    check_equal(seen["selected"], ["SM_Hero.001"], "somente a cópia selecionada durante a exportação")
    check_equal(seen["active"], "SM_Hero.001", "cópia ativa durante a exportação")
    check(any(name.startswith("CatalogAnchor_TempExport") for name in seen["collections"]), seen["collections"])
    check_equal(counts(), before, "nenhum datablock vazou (objetos, malhas, shape keys, coleções)")
    check_equal(bpy.context.view_layer.objects.active, other, "objeto ativo restaurado")
    check_equal(sorted(o.name for o in bpy.context.view_layer.objects if o.select_get()), ["Other"], "seleção restaurada")
    check_equal(tuple(hero.location), (1.0, 2.0, 3.0), "original intocado")
    check_equal(len(hero.data.shape_keys.key_blocks), 2, "shape keys do original intactas")


@feature
def temp_copies_restore_edit_mode_selection_and_cleanup_on_error():
    hero = add_cube("SM_Hero")
    other = add_cube("Other", location=(3, 0, 0))
    select_only(other)
    bpy.ops.object.mode_set(mode="EDIT")
    before = counts()
    try:
        export_from_temporary_copies(["SM_Hero"], lambda copies: None, bpy_module=bpy)
        check_equal(bpy.context.object.mode, "EDIT", "modo de edição restaurado")
        check_equal(bpy.context.object, other, "ativo restaurado em modo de edição")
        bpy.ops.object.mode_set(mode="OBJECT")

        def failing(copies):
            raise RuntimeError("falha do exportador")

        try:
            export_from_temporary_copies(["SM_Hero"], failing, bpy_module=bpy)
        except RuntimeError as exc:
            check("falha do exportador" in str(exc), exc)
        else:
            raise AssertionError("A exceção do exportador deveria propagar.")
        check_equal(counts(), before, "limpeza depois de falha")
        check_equal(sorted(o.name for o in bpy.context.view_layer.objects if o.select_get()), ["Other"], "seleção após falha")
        for bad in ([], ["Inexistente"]):
            try:
                export_from_temporary_copies(bad, lambda copies: None, bpy_module=bpy)
            except TempCopyExportError:
                pass
            else:
                raise AssertionError(f"Esperava TempCopyExportError para {bad!r}")
        check_equal(counts(), before, "limpeza depois de entradas inválidas")
    finally:
        if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
    check(hero.name == "SM_Hero", "fixture")


@feature
def temp_copies_keep_hierarchy_between_copies():
    hero = add_cube("SM_Hero", location=(1.0, 0.0, 0.0))
    socket = add_empty("SOCKET_Hand", parent=hero, location=(0.5, 0.0, 0.5))
    bpy.context.view_layer.update()
    expected_world = tuple(round(v, 4) for v in socket.matrix_world.translation)
    seen = {}

    def export(copies):
        by_name = {c.name.split(".")[0]: c for c in copies}
        clone_socket = by_name["SOCKET_Hand"]
        seen["parent"] = clone_socket.parent
        seen["hero"] = by_name["SM_Hero"]
        bpy.context.view_layer.update()
        seen["world"] = tuple(round(v, 4) for v in clone_socket.matrix_world.translation)

    export_from_temporary_copies(["SM_Hero", "SOCKET_Hand"], export, bpy_module=bpy)
    check(seen["parent"] is seen["hero"], "o socket copiado deve ser filho da cópia do hero")
    check(seen["parent"] is not hero, "o socket copiado não pode ficar filho do original")
    check_equal(seen["world"], expected_world, "posição no mundo do socket copiado")
    check(socket.parent is hero, "hierarquia original intacta")


@feature
def temp_copies_pivot_modes_preserve_world_geometry():
    hero = add_cube("SM_Hero", size=2.0, location=(3.0, 4.0, 5.0))
    hero.rotation_euler = (0.0, 0.0, math.radians(30.0))
    hero.scale = (2.0, 1.0, 1.0)
    hero.data.transform(Matrix.Translation((0.5, 0.25, 0.75)))  # geometria fora do centro da origem
    socket = add_empty("SOCKET_Top", parent=hero, location=(0.0, 0.0, 1.0))
    bpy.context.view_layer.update()
    original_bbox = world_bbox(hero)
    socket_world = tuple(round(v, 4) for v in socket.matrix_world.translation)
    for mode in (PIVOT_BOTTOM_CENTER, PIVOT_BOUNDING_BOX_CENTER):
        seen = {}

        def export(copies, mode=mode):
            by_name = {c.name.split(".")[0]: c for c in copies}
            bpy.context.view_layer.update()
            seen["bbox"] = world_bbox(by_name["SM_Hero"])
            seen["socket"] = tuple(round(v, 4) for v in by_name["SOCKET_Top"].matrix_world.translation)
            seen["bounds"] = [tuple(c) for c in by_name["SM_Hero"].bound_box]

        export_from_temporary_copies(["SM_Hero", "SOCKET_Top"], export, pivot_mode=mode, bpy_module=bpy)
        check_equal(seen["bbox"], original_bbox, f"{mode}: o pivô muda, a geometria no mundo não")
        check_equal(seen["socket"], socket_world, f"{mode}: filhos ficam onde estavam no mundo")
        lows = [min(c[i] for c in seen["bounds"]) for i in range(3)]
        highs = [max(c[i] for c in seen["bounds"]) for i in range(3)]
        check_close((lows[0] + highs[0]) / 2, 0.0, f"{mode}: centro X local", 1e-4)
        check_close((lows[1] + highs[1]) / 2, 0.0, f"{mode}: centro Y local", 1e-4)
        if mode == PIVOT_BOTTOM_CENTER:
            check_close(lows[2], 0.0, "BOTTOM_CENTER: base na origem local", 1e-4)
        else:
            check_close((lows[2] + highs[2]) / 2, 0.0, "BOUNDING_BOX_CENTER: centro Z local", 1e-4)
    seen = {}

    def world_export(copies):
        by_name = {c.name.split(".")[0]: c for c in copies}
        bpy.context.view_layer.update()
        seen["root"] = tuple(round(v, 4) for v in by_name["SM_Hero"].matrix_world.translation)
        seen["child_local"] = tuple(round(v, 4) for v in by_name["SOCKET_Top"].location)

    export_from_temporary_copies(["SM_Hero", "SOCKET_Top"], world_export, pivot_mode=PIVOT_WORLD_ORIGIN, bpy_module=bpy)
    check_equal(seen["root"], (0.0, 0.0, 0.0), "WORLD_ORIGIN leva a raiz para a origem do mundo")
    check_equal(seen["child_local"], (0.0, 0.0, 1.0), "WORLD_ORIGIN não zera a posição local dos filhos")
    check_equal(tuple(hero.location), (3.0, 4.0, 5.0), "original intacto")


@feature
def temp_copies_handle_non_mesh_objects_without_leaks():
    add_cube("SM_Hero")
    curve_data = bpy.data.curves.new("Cable", "CURVE")
    spline = curve_data.splines.new("BEZIER")
    spline.bezier_points.add(1)
    cable = bpy.data.objects.new("Cable", curve_data)
    bpy.context.scene.collection.objects.link(cable)
    armature_data = bpy.data.armatures.new("Rig")
    rig = bpy.data.objects.new("Rig", armature_data)
    bpy.context.scene.collection.objects.link(rig)
    camera = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam"))
    bpy.context.scene.collection.objects.link(camera)
    before = {**counts(), "cameras": len(bpy.data.cameras)}
    seen = []
    export_from_temporary_copies(["SM_Hero", "Cable", "Rig", "Cam"], lambda copies: seen.extend(c.type for c in copies), bpy_module=bpy)
    check_equal(sorted(seen), ["ARMATURE", "CAMERA", "CURVE", "MESH"], "tipos copiados")
    check_equal({**counts(), "cameras": len(bpy.data.cameras)}, before, "dados de curva/armature/câmera não vazam")


@feature
def temp_copies_keep_names_export_end_to_end():
    hero = add_cube("SM_Hero", location=(0.0, 0.0, 2.0))
    add_empty("SOCKET_Hand", parent=hero, location=(0.0, 0.0, 1.0))
    select_only(hero)
    out = feature_dir("temp_export")
    before = counts()
    seen = {}

    def export(copies):
        seen["names"] = sorted(c.name for c in copies)
        seen["mesh"] = copies[0].data.name
        seen["parked"] = hero.name
        scene = collect_scene_facts(bpy.context)
        selected = [f.name for f in scene.objects if f.is_selected]
        seen["selected"] = sorted(selected)
        return execute_export(scene, target="godot", output_dir=out, basename="hero", selected_only=True,
                              require_valid=True, overwrite=True)

    result = export_from_temporary_copies(
        ["SM_Hero", "SOCKET_Hand"], export, pivot_mode=PIVOT_BOTTOM_CENTER, bpy_module=bpy, keep_names=True)
    export_result = result.value
    check(export_result.success, f"Exportação das cópias falhou: {export_result.message} {export_result.errors}")
    check_equal(seen["names"], ["SM_Hero", "SOCKET_Hand"], "as cópias assumem os nomes originais (naming válido)")
    check_equal(seen["mesh"], "SM_Hero", "dados da cópia com o nome original (sem NAME_DATA_MISMATCH)")
    check(seen["parked"].endswith(PARKED_NAME_SUFFIX), f"original estacionado: {seen['parked']}")
    check_equal(seen["selected"], ["SM_Hero", "SOCKET_Hand"], "exportação vê apenas as cópias selecionadas")
    check_equal(hero.name, "SM_Hero", "nome do original restaurado")
    check_equal(hero.data.name, "SM_Hero", "nome dos dados do original restaurado")
    check_equal(counts(), before, "sem vazamentos")
    document = glb_document(export_result.output_files[0])
    nodes = document["nodes"]
    names = [node.get("name") for node in nodes]
    check({"SM_Hero", "SOCKET_Hand"} <= set(names), f"nós do GLB: {names}")
    hero_node = nodes[names.index("SM_Hero")]
    check(names.index("SOCKET_Hand") in hero_node.get("children", []), "socket é filho do hero no GLB")
    check(tuple(hero.location) == (0.0, 0.0, 2.0), "o original não foi movido pelo ajuste de pivô")


# --------------------------------------------------------------------------- sidecar, preparação, snapshot


@feature
def material_sidecar_describes_real_materials():
    hero = add_cube("SM_Hero", material=False)
    constant = bpy.data.materials.new("M_Constant")
    constant.use_nodes = True
    bsdf = next(node for node in constant.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.25
    bsdf.inputs["Metallic"].default_value = 1.0
    linked = bpy.data.materials.new("M_Linked")
    linked.use_nodes = True
    node_tree = linked.node_tree
    bsdf2 = next(node for node in node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    texture = node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = bpy.data.images.new("rough", 4, 4)
    node_tree.links.new(texture.outputs["Color"], bsdf2.inputs["Roughness"])
    hero.data.materials.append(constant)
    hero.data.materials.append(linked)
    facts = facts_of()
    for engine in ("godot", "unity", "unreal"):
        result = export_material_sidecar(facts, engine, feature_dir("sidecar"), f"hero_{engine}")
        check(result.path.is_file() and result.path.name == f"hero_{engine}.{engine}.materials.json", result.path)
        document = json.loads(result.path.read_text(encoding="utf-8"))
        text = json.dumps(document)
        check("M_Constant" in text and "M_Linked" in text, f"materiais ausentes do sidecar {engine}")
        check_equal(result.material_count, 2, f"{engine}: materiais")
        check_equal(result.constant_materials, 1, f"{engine}: materiais constantes")
        check_equal(result.not_evaluated_materials, 1, f"{engine}: materiais com sockets ligados")
        check("not_evaluated" in text and "constant" in text, f"{engine}: estados de avaliação")
    check("0.25" in text or "0.250" in text, "roughness constante registrada")


def _messy_prep_mesh(name="SM_Prep"):
    obj = add_cube(name, size=1.0, location=(1.0, 2.0, 3.0), material=False)
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.new((10.0, 10.0, 10.0))  # vértice solto
    a = bm.verts.new((0.25, 0.25, 0.25))
    b = bm.verts.new((2.0, 2.0, 2.0))
    bm.edges.new((a, b))  # aresta solta
    bm.verts.ensure_lookup_table()
    bm.verts.new(tuple(bm.verts[0].co))  # vértice duplicado
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(None)
    mesh.materials.append(bpy.data.materials.new(f"M_{name}"))
    return obj


def _mesh_counts(mesh):
    return len(mesh.vertices), len(mesh.edges), len(mesh.polygons)


@feature
def assisted_prep_dry_run_is_pure_and_optin():
    obj = _messy_prep_mesh()
    select_only(obj)
    before = (_mesh_counts(obj.data), tuple(obj.location), counts())
    session = apply_preparation(["SM_Prep"], list(PREP_STEPS), bpy_module=bpy)
    check(session.dry_run and not session.applied, "dry-run por padrão")
    check_equal(len(session.actions), len(PREP_STEPS), "uma ação por passo")
    check(all(action.applicable for action in session.actions), [a for a in session.actions if not a.applicable])
    check_equal((_mesh_counts(obj.data), tuple(obj.location), counts()), before, "dry-run não altera a cena")
    try:
        apply_preparation(["SM_Prep"], ["ground_z0"], dry_run=False, bpy_module=bpy)
    except Exception as exc:
        check("opt-in" in str(exc), exc)
    else:
        raise AssertionError("A execução real sem enabled=True deveria falhar.")
    check_equal((_mesh_counts(obj.data), tuple(obj.location)), before[:2], "execução recusada não altera a cena")
    plan = plan_preparation(bpy, ["SM_Prep", "Inexistente"], ["ground_z0"])
    check(plan[0].applicable and not plan[1].applicable, plan)


@feature
def assisted_prep_each_step_effect_and_undo():
    obj = _messy_prep_mesh()
    select_only(obj)
    start = _mesh_counts(obj.data)

    def run(steps):
        return apply_preparation(["SM_Prep"], steps, enabled=True, dry_run=False, bpy_module=bpy)

    session = run(["merge_by_distance"])
    check_equal(_mesh_counts(obj.data)[0], start[0] - 1, "merge_by_distance remove só o vértice duplicado")
    undo_preparation(session, bpy_module=bpy)
    check_equal(_mesh_counts(obj.data), start, "undo do merge")

    session = run(["remove_loose"])
    after = _mesh_counts(obj.data)
    check_equal(after[0], 8, f"remove_loose: só os 8 vértices do cubo ficam (solto, duplicado e pontas da aresta saem) {after}")
    check_equal(after[1], 12, f"remove_loose remove também a aresta solta: {after}")
    check_equal(after[2], 6, "faces intactas")
    undo_preparation(session, bpy_module=bpy)

    session = run(["remove_empty_slots"])
    check(all(slot.material is not None for slot in obj.material_slots) and len(obj.material_slots) == 1,
          [s.material for s in obj.material_slots])
    undo_preparation(session, bpy_module=bpy)
    check_equal(len(obj.material_slots), 2, "undo restaura o slot vazio")

    obj.data.flip_normals()  # todas as faces para dentro
    session = run(["recalc_normals"])
    center = sum((obj.data.vertices[i].co for i in obj.data.polygons[0].vertices), Vector()) / 4.0
    check(obj.data.polygons[0].normal.dot(center) > 0, "normais apontando para fora depois de recalc_normals")
    undo_preparation(session, bpy_module=bpy)

    session = run(["smooth_by_angle"])
    check(all(poly.use_smooth for poly in obj.data.polygons), "smooth_by_angle marca as faces como suaves")
    undo_preparation(session, bpy_module=bpy)


@feature
def assisted_prep_transform_steps_and_undo_restore_everything():
    obj = _messy_prep_mesh()
    obj.rotation_euler = (0.0, 0.0, 0.5)
    obj.scale = (2.0, 2.0, 2.0)
    obj.data.transform(Matrix.Translation((2.0, 0.0, 1.0)))
    child = add_empty("SOCKET_C", parent=obj, location=(0.5, 0.5, 0.5))
    bpy.context.view_layer.update()
    select_only(obj)
    original_location, original_rotation, original_scale = tuple(obj.location), tuple(obj.rotation_euler), tuple(obj.scale)
    child_world = tuple(round(v, 4) for v in child.matrix_world.translation)
    child_local = tuple(round(v, 4) for v in child.location)
    start = _mesh_counts(obj.data)
    world_bbox_before = world_bbox(obj)
    for steps in (["origin_to_geometry"], ["apply_transforms"], ["ground_z0"],
                  ["origin_to_geometry", "ground_z0", "apply_transforms"]):
        session = apply_preparation(["SM_Prep"], steps, enabled=True, dry_run=False, bpy_module=bpy)
        bpy.context.view_layer.update()
        check_equal([a.step for a in session.applied], steps, "passos aplicados")
        if "ground_z0" in steps:
            check_close(world_bbox(obj)[0][2], 0.0, f"{steps}: base em Z=0", 1e-4)
        if steps == ["apply_transforms"]:
            check_equal(tuple(obj.scale), (1.0, 1.0, 1.0), "escala aplicada")
        if "ground_z0" not in steps:  # apoiar o pai no chão move o filho junto, como esperado
            check_equal(tuple(round(v, 4) for v in child.matrix_world.translation), child_world, f"{steps}: filho fica no lugar")
        check_equal(undo_preparation(session, bpy_module=bpy), 1, "um objeto restaurado")
        bpy.context.view_layer.update()
        check_equal((tuple(obj.location), tuple(obj.rotation_euler), tuple(obj.scale)),
                    (original_location, original_rotation, original_scale), f"{steps}: transformações restauradas")
        check_equal(_mesh_counts(obj.data), start, f"{steps}: geometria restaurada")
        check_equal(world_bbox(obj), world_bbox_before, f"{steps}: caixa no mundo restaurada")
        check_equal(tuple(round(v, 4) for v in child.matrix_world.translation), child_world, f"{steps}: filho no mundo após undo")
        check_equal(tuple(round(v, 4) for v in child.location), child_local, f"{steps}: posição local do filho após undo")
        check_equal(undo_preparation(session, bpy_module=bpy), 0, "segundo undo não faz nada")


@feature
def assisted_prep_undo_keeps_names_and_leaks_no_meshes():
    obj = _messy_prep_mesh()
    select_only(obj)
    meshes_before = sorted(mesh.name for mesh in bpy.data.meshes)
    session = apply_preparation(["SM_Prep"], ["merge_by_distance", "remove_loose"], enabled=True, dry_run=False, bpy_module=bpy)
    undo_preparation(session, bpy_module=bpy)
    check_equal(obj.data.name, "SM_Prep", "a malha restaurada volta com o nome original")
    check_equal(sorted(mesh.name for mesh in bpy.data.meshes), meshes_before, "nenhuma malha órfã depois do undo")
    check(not validate(facts_of()).has_code("NAME_DATA_MISMATCH"), "undo não pode causar NAME_DATA_MISMATCH")


@feature
def assisted_prep_refuses_shared_meshes():
    obj = _messy_prep_mesh()
    twin = bpy.data.objects.new("SM_Prep_Twin", obj.data)
    bpy.context.scene.collection.objects.link(twin)
    select_only(obj)
    plan = {a.step: a for a in plan_preparation(bpy, ["SM_Prep"], ["merge_by_distance", "ground_z0"])}
    check(not plan["merge_by_distance"].applicable and "compartilhada" in plan["merge_by_distance"].reason, plan)
    check(plan["ground_z0"].applicable, "mover o objeto não altera a malha compartilhada")
    shared_counts = _mesh_counts(obj.data)
    session = apply_preparation(["SM_Prep"], ["merge_by_distance"], enabled=True, dry_run=False, bpy_module=bpy)
    check(not session.applied, "passo recusado não é aplicado")
    check_equal(_mesh_counts(twin.data), shared_counts, "a malha compartilhada não foi alterada")
    twin.data = twin.data.copy()  # Make Single User: agora cada objeto tem a sua malha
    twin.data.name = "SM_Prep_Twin"
    session = apply_preparation(["SM_Prep"], ["merge_by_distance"], enabled=True, dry_run=False, bpy_module=bpy)
    check_equal(len(session.applied), 1, "com malha própria o passo é aplicado")
    check_equal(_mesh_counts(twin.data), shared_counts, "o outro objeto continua intocado")


@feature
def assisted_prep_failure_rolls_back_every_object():
    first = _messy_prep_mesh("SM_PrepA")
    second = _messy_prep_mesh("SM_PrepB")
    second.location = (5.0, 5.0, 5.0)
    select_only(first, second)
    states = {o.name: (_mesh_counts(o.data), tuple(o.location), o.data.name) for o in (first, second)}
    meshes_before = sorted(mesh.name for mesh in bpy.data.meshes)

    def broken_origin_set(**kwargs):
        raise RuntimeError("falha simulada do operador")

    real_ops = bpy.ops.object
    failing = type("FailingOps", (), {
        "origin_set": staticmethod(broken_origin_set),
        "transform_apply": staticmethod(real_ops.transform_apply),
        "shade_smooth_by_angle": staticmethod(real_ops.shade_smooth_by_angle),
    })
    wrapper = type("FailingBpy", (), {
        "data": bpy.data, "context": bpy.context, "app": bpy.app,
        "ops": type("Ops", (), {"ed": bpy.ops.ed, "object": failing}),
    })
    try:
        apply_preparation(["SM_PrepA", "SM_PrepB"], ["merge_by_distance", "ground_z0", "origin_to_geometry"],
                          enabled=True, dry_run=False, bpy_module=wrapper)
    except Exception as exc:
        check("revertida" in str(exc), f"mensagem de reversão: {exc}")
    else:
        raise AssertionError("A falha do operador deveria abortar a preparação.")
    for obj in (first, second):
        check_equal((_mesh_counts(obj.data), tuple(obj.location), obj.data.name), states[obj.name], f"{obj.name} restaurado")
    check_equal(sorted(mesh.name for mesh in bpy.data.meshes), meshes_before, "a reversão não deixa malhas órfãs")
    check_equal([o.name for o in bpy.context.view_layer.objects if o.select_get()], ["SM_PrepA", "SM_PrepB"], "seleção restaurada")


@feature
def pre_export_snapshot_real_blend_files():
    hero = add_cube("SM_Hero")
    folder = feature_dir("snapshot")
    blend = folder / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    first = create_pre_export_snapshot(bpy.data.filepath)
    check_equal(first.path.name, "scene_v001.blend", "primeira versão")
    check(first.path.parent == folder / "_snapshots" and not first.reused, first)
    header = first.path.read_bytes()[:7]
    check(header == b"BLENDER" or header[:4] == b"\x28\xb5\x2f\xfd" or header[:2] == b"\x1f\x8b",
          f"o snapshot é um .blend (puro, gzip ou zstd): {header!r}")
    check_equal(first.sha256, hashlib.sha256(first.path.read_bytes()).hexdigest(), "hash do snapshot")
    again = create_pre_export_snapshot(bpy.data.filepath)
    check(again.reused and again.path == first.path, "sem mudanças, o snapshot é reaproveitado")
    hero.location = (4.0, 4.0, 4.0)
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    second = create_pre_export_snapshot(bpy.data.filepath)
    check_equal(second.path.name, "scene_v002.blend", "mudança gera nova versão")
    check(second.sha256 != first.sha256, "hash muda")

    def save_copy(path):
        bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)

    hero.location = (5.0, 5.0, 5.0)  # estado não salvo: só ``save_copy`` captura
    third = create_pre_export_snapshot(bpy.data.filepath, save_copy=save_copy, mode="timestamp")
    check(re.fullmatch(r"scene_\d{8}-\d{6}\.blend", third.path.name), third.path.name)
    check_equal(bpy.data.filepath, str(blend), "save_copy não troca o arquivo da sessão")
    check(not list((folder / "_snapshots").glob("*.tmp")) and not list((folder / "_snapshots").glob(".*.tmp")), "sem temporários")
    fields = third.manifest_fields()["pre_export_snapshot"]
    check_equal(fields["sha256"], third.sha256, "campos do manifesto")
    with bpy.data.libraries.load(str(third.path)) as (source, _target):  # o snapshot abre e contém o objeto
        check("SM_Hero" in source.objects, source.objects)


# --------------------------------------------------------------------------- exportadores e manifesto


def _export_scene():
    hero = add_cube("SM_Hero", location=(0.0, 0.0, 1.0))
    select_only(hero)
    return facts_of()


@feature
def exporters_registry_lists_the_real_exporters():
    ids = {item.id for item in list_exporters()}
    check({"fbx", "gltf", "obj", "usd"} <= ids, ids)
    for exporter_id in ("obj", "usd"):
        exporter = get_exporter(exporter_id)
        check(exporter.extensions, f"{exporter_id} sem extensões")
    for module_path, operator in (("catalog_anchor.exporters.obj", bpy.ops.wm.obj_export),
                                  ("catalog_anchor.exporters.usd", bpy.ops.wm.usd_export)):
        module = sys.modules[module_path]
        names = module.operator_property_names(operator)
        check("filepath" in names, f"{module_path}: propriedades do operador real: {sorted(names)[:10]}")


@feature
def exporters_write_valid_files_for_every_format():
    facts = _export_scene()
    out = feature_dir("exporters")
    cases = (
        ("FBX", "fbx", "unreal", {".fbx"}), ("GLB", "gltf", "godot", {".glb"}),
        ("GLTF", "gltf", "godot", {".gltf", ".bin"}), ("OBJ", "obj", "godot", {".obj", ".mtl"}),
        ("USD", "usd", "godot", {".usd"}), ("USDA", "usd", "godot", {".usda"}),
        ("USDC", "usd", "godot", {".usdc"}), ("USDZ", "usd", "godot", {".usdz"}),
    )
    for fmt, exporter_id, target, expected in cases:
        result = execute_export(facts, target=target, output_dir=out / fmt, basename="hero", exporter_id=exporter_id,
                                export_format=fmt, overwrite=True, material_sidecar=True)
        check(result.success, f"{fmt}: {result.message} {[e.message for e in result.errors]}")
        suffixes = {Path(item).suffix.lower() for item in result.output_files}
        check(expected <= suffixes, f"{fmt}: extensões {suffixes} não cobrem {expected}")
        for item in result.output_files:
            check(Path(item).is_file() and Path(item).stat().st_size > 0, f"{fmt}: arquivo vazio {item}")
        manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
        check_equal(manifest["export"]["format"], fmt, f"{fmt}: formato no manifesto")
        check_equal(manifest["export"]["status"], "verified", f"{fmt}: status")
        check_manifest_schema(manifest)
        sidecar = out / fmt / f"hero.{target}.materials.json"
        check(sidecar.is_file(), f"{fmt}: sidecar de materiais ausente")
    usda = (out / "USDA" / "hero.usda").read_bytes()
    check(usda.startswith(b"#usda"), "USDA é texto")
    check((out / "USDC" / "hero.usdc").read_bytes().startswith(b"PXR-USDC"), "USDC é binário crate")
    check(zipfile_is_zip(out / "USDZ" / "hero.usdz"), "USDZ é um pacote zip")
    obj_text = (out / "OBJ" / "hero.obj").read_text(encoding="utf-8")
    check("o SM_Hero" in obj_text or "SM_Hero" in obj_text, "OBJ contém o objeto")
    document = glb_document(out / "GLB" / "hero.glb")
    check("SM_Hero" in {node.get("name") for node in document["nodes"]}, "GLB contém o nó")


def zipfile_is_zip(path):
    import zipfile
    return zipfile.is_zipfile(path)


@feature
def export_scope_respects_the_selection():
    inside = add_cube("SM_Inside")
    add_cube("SM_Outside", location=(4.0, 0.0, 0.0))
    select_only(inside)
    result = execute_export(facts_of(), target="godot", output_dir=feature_dir("scope"), basename="inside",
                            selected_only=True, overwrite=True)
    check(result.success, result.message)
    names = {node.get("name") for node in glb_document(result.output_files[0])["nodes"]}
    check("SM_Inside" in names and "SM_Outside" not in names, f"escopo do GLB: {names}")
    manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
    check_equal({m["name"] for m in manifest["meshes"]}, {"SM_Inside"}, "escopo do manifesto")


@feature
def manifest_v31_matches_schema_with_blend_hash_and_custom_props():
    hero = add_cube("SM_Hero", location=(0.0, 0.0, 1.0))
    outsider = add_cube("SM_Outsider", location=(5.0, 0.0, 1.0))
    add_empty("SOCKET_Grip", parent=hero, location=(0.0, 0.0, 0.5))
    hero["lod"] = 1
    hero["nested"] = {"a": [1, 2]}
    outsider["secret"] = "fora do escopo"
    blend = feature_dir("manifest") / "asset.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    select_only(hero)
    facts = facts_of()
    result = execute_export(facts, target="godot", output_dir=feature_dir("manifest") / "out", basename="hero",
                            selected_only=True, overwrite=True, source_blend=str(blend))
    check(result.success, result.message)
    manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
    check_manifest_schema(manifest)
    check_equal(manifest["asset"]["source_blend"], "asset.blend", "nome do .blend de origem")
    check_equal(manifest["asset"]["source_blend_sha256"], hashlib.sha256(blend.read_bytes()).hexdigest(), "hash do .blend")
    expected_version = f"{bpy.app.version[0]}.{bpy.app.version[1]}"
    check_equal(manifest["asset"]["source_blend_version"], expected_version, "versão gravada no cabeçalho do .blend")
    check_equal(manifest["custom_props"], {"SM_Hero": {"lod": 1, "nested": {"a": [1, 2]}}}, "custom_props só do escopo")
    check_equal(manifest["export"]["blender_version"], facts.blender_version, "versão do Blender no manifesto")
    check_equal(len(manifest["export"]["output_files"]), 1, "arquivos de saída")
    record = manifest["export"]["output_files"][0]
    artifact = Path(result.output_files[0])
    check_equal(record["sha256"], hashlib.sha256(artifact.read_bytes()).hexdigest(), "hash do artefato")
    check_equal(record["size_bytes"], artifact.stat().st_size, "tamanho do artefato")
    # Sem .blend salvo os campos são nulos, e continuam válidos no schema.
    unsaved = execute_export(facts, target="godot", output_dir=feature_dir("manifest") / "out2", basename="hero",
                             selected_only=True, overwrite=True)
    unsaved_manifest = json.loads(Path(unsaved.manifest_path).read_text(encoding="utf-8"))
    check(unsaved_manifest["asset"]["source_blend_sha256"] is None, unsaved_manifest["asset"])
    check_manifest_schema(unsaved_manifest)


@feature
def export_fails_explicitly_instead_of_publishing_invalid_assets():
    bad = add_cube("bad name!", material=False)
    select_only(bad)
    out = feature_dir("blocked")
    result = execute_export(facts_of(), target="godot", output_dir=out, basename="bad", selected_only=True, require_valid=True)
    check(not result.success and not list(out.glob("*.glb")), f"exportação inválida não pode publicar: {result.status}")
    check(not any(path.name.startswith(".") for path in out.iterdir()), "sem pastas temporárias órfãs")
    check(result.validation_report is not None and not result.validation_report.ok, "o relatório explica o bloqueio")


# --------------------------------------------------------------------------- operadores, painel e registro


@feature
def operators_validate_and_export_selection_end_to_end():
    hero = add_cube("SM_Hero", location=(0.0, 0.0, 1.0))
    select_only(hero)
    status, error = call_operator(bpy.ops.catalog_anchor.validate_scene, selection_only=True, target="UNITY")
    check("FINISHED" in status, error)
    report = json.loads(read_text("CatalogAnchor_LastReport"))
    check_equal(report["checked"], 1, "objetos verificados")
    status, error = call_operator(bpy.ops.catalog_anchor.validate_scene, deep_topology=True)
    check("FINISHED" in status and json.loads(read_text("CatalogAnchor_LastReport"))["deep_topology"] is True, error)

    out = feature_dir("operators")
    status, error = call_operator(bpy.ops.catalog_anchor.export_selection, target="GODOT", directory=str(out),
                                  basename="op_asset", overwrite=True, material_sidecar=True, report_html=True)
    check("FINISHED" in status, error)
    data = json.loads(read_text("CatalogAnchor_LastExport"))
    names = {Path(item).name for item in data["output_files"]}
    check({"op_asset.glb", "op_asset.godot.materials.json"} <= names, names)
    html = Path(data["report_html"])
    check(html.is_file() and "<html" in html.read_text(encoding="utf-8").lower(), "relatório HTML")
    check_equal(bpy.context.window_manager.catalog_anchor_last_report_html, str(html), "caminho do último relatório")
    status, error = call_operator(bpy.ops.catalog_anchor.export_selection, target="GODOT", directory=str(out),
                                  basename="op_asset", overwrite=False)
    check("CANCELLED" in status and "sobrescrita" in error, f"sem overwrite deve recusar: {status} {error}")
    select_only()
    status, error = call_operator(bpy.ops.catalog_anchor.export_selection, directory=str(out))
    check("CANCELLED" in status, "sem seleção a exportação é recusada")
    status, error = call_operator(bpy.ops.catalog_anchor.open_report, path=str(out / "nao_existe.html"))
    check("CANCELLED" in status, "relatório inexistente")


@feature
def operators_prepare_assets_and_undo():
    obj = add_cube("SM_PrepOp", location=(0.0, 0.0, 3.0))
    obj.scale = (2.0, 2.0, 2.0)
    select_only(obj)
    steps = {"apply_transforms", "ground_z0"}
    status, error = call_operator(bpy.ops.catalog_anchor.prepare_assets, steps=steps, dry_run=True)
    check("FINISHED" in status, error)
    preview = json.loads(read_text("CatalogAnchor_LastPrep"))
    check(preview["dry_run"] is True and preview["applied"] == 0 and len(preview["actions"]) == 2, preview)
    check_equal(tuple(obj.scale), (2.0, 2.0, 2.0), "dry-run não altera")
    status, _ = call_operator(bpy.ops.catalog_anchor.prepare_assets, steps=steps, dry_run=False, confirm_apply=False)
    check("CANCELLED" in status, "sem confirmação é recusado")
    status, error = call_operator(bpy.ops.catalog_anchor.prepare_assets, steps=steps, dry_run=False, confirm_apply=True)
    check("FINISHED" in status, error)
    check_equal(tuple(obj.scale), (1.0, 1.0, 1.0), "escala aplicada")
    status, error = call_operator(bpy.ops.catalog_anchor.undo_preparation)
    check("FINISHED" in status, error)
    check_equal(tuple(obj.scale), (2.0, 2.0, 2.0), "undo restaura a escala")
    check_close(obj.location.z, 3.0, "undo restaura a posição", 1e-5)
    status, _ = call_operator(bpy.ops.catalog_anchor.undo_preparation)
    check("CANCELLED" in status, "segundo undo")


@feature
def operators_export_collections_scope():
    for name in ("Alpha", "Beta"):
        collection = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(collection)
        obj = add_cube(f"SM_{name}", location=(len(collection.name) * 3.0, 0.0, 0.0))
        for linked in tuple(obj.users_collection):
            linked.objects.unlink(obj)
        collection.objects.link(obj)
    select_only()
    status, error = call_operator(bpy.ops.catalog_anchor.export_collections, target="GODOT",
                                  directory=str(feature_dir("batch")), require_valid=True, overwrite=True)
    check("FINISHED" in status, error)
    payload = json.loads(read_text("CatalogAnchor_LastBatchExport"))
    check(payload["succeeded"] == 2 and payload["failed"] == 0, payload)
    for entry in payload["results"]:
        manifest = json.loads(Path(entry["manifest_path"]).read_text(encoding="utf-8"))
        check_manifest_schema(manifest)
        check_equal(len(manifest["meshes"]), 1, "um mesh por arquivo de coleção")


class _RecordingOperator:
    def __init__(self, idname, log):
        object.__setattr__(self, "_idname", idname)
        object.__setattr__(self, "_log", log)

    def __setattr__(self, name, value):
        self._log.append(("set", self._idname, name, value))


class _RecordingLayout:
    def __init__(self, log):
        self._log = log
        self.enabled = True

    def _child(self):
        return _RecordingLayout(self._log)

    box = row = column = split = lambda self, **kwargs: self._child()

    def label(self, **kwargs):
        self._log.append(("label", kwargs))

    def separator(self, **kwargs):
        pass

    def prop(self, data, name, **kwargs):
        self._log.append(("prop", data, name, kwargs))

    def operator(self, idname, **kwargs):
        self._log.append(("operator", idname, kwargs))
        return _RecordingOperator(idname, self._log)


@feature
def panel_draw_uses_real_operators_properties_and_icons():
    log = []
    holder = type("Holder", (), {})()
    holder.layout = _RecordingLayout(log)
    bpy.types.CATALOG_PT_main_panel.draw(holder, bpy.context)
    icons = {item.identifier for item in bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"].enum_items}
    operators = [entry for entry in log if entry[0] == "operator"]
    check(len(operators) >= 12, f"o painel deveria expor todos os operadores: {len(operators)}")
    for entry in log:
        if entry[0] in ("operator", "label"):
            icon = (entry[2] if entry[0] == "operator" else entry[1]).get("icon")
            check(icon is None or icon in icons, f"Ícone inexistente no Blender {bpy.app.version_string}: {icon!r}")
    for entry in operators:
        module, name = entry[1].split(".")
        operator = getattr(getattr(bpy.ops, module), name)
        properties = operator.get_rna_type().properties
        for kind, idname, attribute, value in (item for item in log if item[0] == "set" and item[1] == entry[1]):
            check(attribute in properties.keys(), f"{idname} não tem a propriedade '{attribute}'")
            prop = properties[attribute]
            if prop.type == "ENUM" and not prop.is_enum_flag:
                valid = {item.identifier for item in prop.enum_items}
                check(value in valid, f"{idname}.{attribute}={value!r} fora de {sorted(valid)}")
    prop_entries = [entry for entry in log if entry[0] == "prop"]
    for _kind, data, name, _kwargs in prop_entries:
        check(hasattr(data, name), f"propriedade '{name}' inexistente em {data!r}")
    version = re.search(r"Catalog Anchor (\d+\.\d+\.\d+)", " ".join(
        str(entry[1].get("text", "")) for entry in log if entry[0] == "label"))
    manifest_text = (ADDON_DIR / "blender_manifest.toml").read_text(encoding="utf-8")
    declared = re.search(r'^version\s*=\s*"([^"]+)"', manifest_text, re.MULTILINE).group(1)
    check(version is not None and version.group(1) == declared, f"versão no painel {version} difere do manifesto {declared}")


@feature
def register_unregister_is_clean_and_idempotent():
    from catalog_anchor import i18n

    expected_operators = ("validate_scene", "export_selection", "export_collections", "open_report",
                          "prepare_assets", "undo_preparation")
    catalog_anchor.register()  # um segundo register() não pode falhar nem duplicar classes
    for name in expected_operators:
        check(hasattr(bpy.ops.catalog_anchor, name), f"operador {name} ausente")
    check("catalog_anchor" in i18n._REGISTERED, "traduções registradas")
    check(hasattr(bpy.types.WindowManager, "catalog_anchor_last_report_html"), "propriedade do relatório")
    catalog_anchor.unregister()
    check(not hasattr(bpy.types, "CATALOG_PT_main_panel"), "painel removido")
    check(not hasattr(bpy.types.WindowManager, "catalog_anchor_last_report_html"), "propriedade removida")
    check("catalog_anchor" not in i18n._REGISTERED, "traduções removidas")
    catalog_anchor.unregister()  # idempotente
    catalog_anchor.register()
    for _round in range(2):  # ciclos repetidos não acumulam estado
        catalog_anchor.unregister()
        catalog_anchor.register()
    check(hasattr(bpy.types, "CATALOG_PT_main_panel") and "catalog_anchor" in i18n._REGISTERED, "registro final")
    bpy.context.preferences.view.language = "pt_BR"
    try:
        check_equal(bpy.app.translations.pgettext_iface("Validate Scene"), "Validar cena", "tradução pt_BR registrada")
    finally:
        bpy.context.preferences.view.language = "en_US"


@feature
def extension_manifest_validates_and_builds_with_the_official_cli():
    binary = bpy.app.binary_path
    check(binary and Path(binary).exists(), "binário do Blender indisponível")
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    validation = subprocess.run([binary, "--command", "extension", "validate", str(ADDON_DIR)],
                                capture_output=True, text=True, env=environment, timeout=180)
    check(validation.returncode == 0, f"extension validate falhou:\n{validation.stdout}\n{validation.stderr}")
    package = feature_dir("extension") / "catalog_anchor.zip"
    build = subprocess.run([binary, "--command", "extension", "build", "--source-dir", str(ADDON_DIR),
                            "--output-filepath", str(package)],
                           capture_output=True, text=True, env=environment, timeout=300)
    check(build.returncode == 0 and package.is_file(), f"extension build falhou:\n{build.stdout}\n{build.stderr}")
    import zipfile
    with zipfile.ZipFile(package) as archive:
        members = set(archive.namelist())
    check({"blender_manifest.toml", "__init__.py"} <= members, sorted(members)[:20])
    check(not any("__pycache__" in name or name.endswith(".pyc") for name in members), "pacote sem caches")
    check(not any(name.startswith(("tests/", "host-tests/")) for name in members), "pacote sem testes")


# --------------------------------------------------------------------------- execução


def _project_warnings(records):
    """Avisos de API obsoleta disparados por código do projeto (não pelos testes nem por bibliotecas)."""
    prefix = str(ADDON_DIR)
    return [
        f"{Path(item.filename).name}:{item.lineno}: {item.category.__name__}: {item.message}"
        for item in records
        if issubclass(item.category, (DeprecationWarning, FutureWarning, PendingDeprecationWarning))
        and str(Path(item.filename)).startswith(prefix)
    ]


def run_feature(function):
    reset_scene()
    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        function()
    problems = _project_warnings(records)
    check(not problems, "API obsoleta usada pelo add-on:\n  " + "\n  ".join(problems))


def main():
    catalog_anchor.register()
    failures = []
    for function in FEATURES:
        try:
            run_feature(function)
        except Exception:  # noqa: BLE001 - toda falha deve ser listada com traceback
            failures.append(function.__name__)
            print(f"FAIL {function.__name__}\n{traceback.format_exc()}", flush=True)
        else:
            print(f"PASS {function.__name__}", flush=True)
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)
    if failures:
        print(f"CATALOG_ANCHOR_BLENDER_FEATURES_FAILED {len(failures)}/{len(FEATURES)}: {', '.join(failures)}", flush=True)
        sys.exit(1)
    catalog_anchor.unregister()
    check(not hasattr(bpy.types, "CATALOG_PT_main_panel"), "unregister() final não removeu o painel")
    print("CATALOG_ANCHOR_BLENDER_FEATURES_OK")


main()
