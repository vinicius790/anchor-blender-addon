"""Testes do coletor de cena com ``bpy`` injetado (fakes), sem Blender."""

from __future__ import annotations

import math
import sys
from types import SimpleNamespace

import pytest

from catalog_anchor.adapters.blender.scene_collector import (
    CollectOptions,
    CollectorError,
    collect_object_fact,
    collect_scene_facts,
    is_convex_mesh,
    resolve_bpy,
)
from catalog_anchor.core.materials import build_material_report
from catalog_anchor.core.uv_math import UVAnalysisOptions

CUBE_VERTS = [(-.5, -.5, -.5), (.5, -.5, -.5), (.5, .5, -.5), (-.5, .5, -.5),
              (-.5, -.5, .5), (.5, -.5, .5), (.5, .5, .5), (-.5, .5, .5)]
CUBE_FACES = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


class Locked:
    """Fake somente leitura após ``lock()``: prova que a coleta não altera a cena."""

    def lock(self):
        object.__setattr__(self, "_locked", True)
        return self

    def __setattr__(self, key, value):
        if self.__dict__.get("_locked") and key != "_locked":
            raise AssertionError(f"coleta alterou a cena: {type(self).__name__}.{key}")
        object.__setattr__(self, key, value)


class Seq(list):
    """Coleção RNA com ``foreach_get``."""

    def __init__(self, items, getter=None):
        super().__init__(items)
        self.getter = getter

    def foreach_get(self, attribute, buffer):
        flat = self.getter(attribute)
        assert len(flat) == len(buffer), (attribute, len(flat), len(buffer))
        buffer[:] = flat


class Matrix:
    def __init__(self, translation=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0), euler=(0.0, 0.0, 0.0)):
        self.translation, self.scale, self.euler = translation, scale, euler

    def to_euler(self, order):
        return self.euler

    def to_translation(self):
        return self.translation

    def to_scale(self):
        return self.scale


def make_mesh(verts=CUBE_VERTS, faces=CUBE_FACES, uvs=None, shape_keys=(), users=1, fake_user=False):
    loops = [index for face in faces for index in face]
    starts, cursor = [], 0
    for face in faces:
        starts.append(cursor)
        cursor += len(face)
    uvs = uvs if uvs is not None else [(0.0, 0.0)] * len(loops)
    layer = Locked()
    layer.name = "UVMap"
    layer.data = Seq([None] * len(loops), lambda attr: [c for uv in uvs for c in uv])
    mesh = Locked()
    mesh.name = "Mesh"
    mesh.vertices = Seq(verts, lambda attr: [c for v in verts for c in v])
    mesh.edges = Seq([0] * 12)
    mesh.polygons = Seq(faces, lambda attr: starts if attr == "loop_start" else [len(f) for f in faces])
    mesh.loops = Seq(loops, lambda attr: loops)
    mesh.uv_layers = [layer] if uvs is not None and uvs else []
    mesh.loop_triangles = [0] * 12
    mesh.calc_loop_triangles = lambda: None
    mesh.shape_keys = SimpleNamespace(key_blocks=[SimpleNamespace(name=n) for n in shape_keys]) if shape_keys else None
    mesh.users, mesh.use_fake_user = users, fake_user
    return mesh


def make_object(name="Cube", mesh=None, props=None, modifiers=(), materials=(), obj_type="MESH", **extra):
    obj = Locked()
    obj.name, obj.type = name, obj_type
    obj.data = mesh
    obj.matrix_world = Matrix((1.0, 2.0, 3.0), (2.0, 2.0, 2.0), (0.0, 0.0, math.pi / 2))
    obj.location, obj.scale, obj.rotation_euler = (1.0, 2.0, 3.0), (2.0, 2.0, 2.0), (0.0, 0.0, math.pi / 2)
    obj.dimensions = (1.0, 1.0, 1.0)
    obj.parent = None
    obj.users_collection = [SimpleNamespace(name="Props")]
    obj.material_slots = [SimpleNamespace(material=m) for m in materials]
    obj.modifiers = [SimpleNamespace(name=n, type=t, show_viewport=v, show_render=r) for n, t, v, r in modifiers]
    obj.hide_viewport, obj.hide_render = False, False
    obj.hide_get = lambda: False
    obj.select_get = lambda: True
    properties = dict(props or {})
    obj.keys = lambda: list(properties)
    obj.__class__ = type("FakeObject", (Locked,), {"__getitem__": lambda self, key: properties[key]})
    for key, value in extra.items():
        setattr(obj, key, value)
    return obj


class FakeBmesh:
    """Mínimo de ``bmesh`` para a topologia profunda."""

    freed = 0

    def new(self):
        outer = self
        return SimpleNamespace(
            from_mesh=lambda mesh: None,
            edges=[SimpleNamespace(is_manifold=m) for m in (True, False, False)],
            faces=[SimpleNamespace(calc_area=lambda a=a: a) for a in (1.0, 0.0)],
            free=lambda: setattr(outer, "freed", outer.freed + 1),
        )


# ---------------------------------------------------------------------------


def test_object_fact_new_fields_without_scene_mutation():
    mesh = make_mesh(shape_keys=("Basis", "Smile"), users=2)
    obj = make_object(
        mesh=mesh,
        props={"lod": 1, "catalog_anchor_tags": "hero, prop;hero", "tags": ["a", "b"], "_RNA_UI": {}, "bad": object()},
        modifiers=[("Mirror", "MIRROR", True, False)],
    )
    fact = collect_object_fact(obj, bpy_module=SimpleNamespace())
    assert fact.custom_properties["lod"] == 1 and "_RNA_UI" not in fact.custom_properties
    assert fact.custom_properties["bad"].startswith("<não serializável") and "bad" in fact.rejected_custom_properties
    assert fact.tags == ("hero", "prop", "a", "b")
    assert fact.modifiers[0].type == "MIRROR" and fact.modifiers[0].visibility_mismatch
    assert fact.modifier_names == ("Mirror",)
    assert fact.shape_key_names == ("Basis", "Smile") and fact.shape_key_count == 1
    assert fact.is_linked_duplicate is True
    assert fact.uv_metrics == () and fact.is_convex is None  # opt-in
    assert fact.vertex_count == 8 and fact.polygon_count == 6


def test_linked_duplicate_ignores_fake_user_and_non_mesh():
    single = collect_object_fact(make_object(mesh=make_mesh(users=2, fake_user=True)))
    assert single.is_linked_duplicate is False
    empty = collect_object_fact(make_object("Empty", obj_type="EMPTY", mesh=None))
    assert empty.is_linked_duplicate is False and empty.shape_key_names == () and empty.vertex_count is None


def test_convexity_opt_in_and_filter():
    obj = make_object("UCX_Cube", mesh=make_mesh())
    assert collect_object_fact(obj, options=CollectOptions(convexity=True)).is_convex is True
    other = make_object("Wall", mesh=make_mesh())
    options = CollectOptions(convexity=True, convexity_filter=lambda name: name.startswith("UCX_"))
    assert collect_object_fact(other, options=options).is_convex is None
    assert collect_object_fact(obj, options=CollectOptions(convexity=True, max_convex_vertices=4)).is_convex is None


def test_convexity_is_not_judged_from_the_base_mesh_when_modifiers_are_active():
    """UCX modelada com Mirror/Bevel: a malha base é meio casco aberto; julgá-la reprovaria uma colisão válida."""
    options = CollectOptions(convexity=True)
    mirrored = make_object("UCX_Hull", mesh=make_mesh(), modifiers=[("Mirror", "MIRROR", True, True)])
    assert collect_object_fact(mirrored, options=options).is_convex is None
    render_only = make_object("UCX_Hull", mesh=make_mesh(), modifiers=[("Bevel", "BEVEL", False, True)])
    assert collect_object_fact(render_only, options=options).is_convex is None
    disabled = make_object("UCX_Hull", mesh=make_mesh(), modifiers=[("Mirror", "MIRROR", False, False)])
    assert collect_object_fact(disabled, options=options).is_convex is True  # desligado nos dois lugares não muda nada


def test_is_convex_mesh_cases():
    assert is_convex_mesh(CUBE_VERTS, CUBE_FACES) is True
    flipped = [list(reversed(face)) for face in CUBE_FACES]
    assert is_convex_mesh(CUBE_VERTS, flipped) is True  # independe do enrolamento
    assert is_convex_mesh(CUBE_VERTS, CUBE_FACES[:5]) is False  # malha aberta
    tris = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    dented = list(CUBE_VERTS)
    dented[6] = (0.1, 0.1, 0.1)
    assert is_convex_mesh(dented, tris) is False
    assert is_convex_mesh(CUBE_VERTS, tris) is True
    assert is_convex_mesh(CUBE_VERTS[:3], [[0, 1, 2]]) is None


def test_uv_metrics_texel_density_and_islands():
    verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
    uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    mesh = make_mesh(verts, [[0, 1, 2, 3]], uvs=uvs)
    obj = make_object("Plane", mesh=mesh)
    obj.matrix_world = Matrix()
    options = CollectOptions(uv_metrics=True, uv_options=UVAnalysisOptions(texture_size_px=1024))
    fact = collect_object_fact(obj, options=options)
    metrics = fact.uv_metrics_for("UVMap")
    assert metrics is not None and metrics.island_count == 1
    assert metrics.texel_density_px_per_m == pytest.approx(1024.0)
    assert metrics.overlap_ratio == 0.0 and metrics.out_of_bounds_ratio == 0.0
    # Escala do mundo entra na densidade (2x de escala = metade da densidade).
    obj.matrix_world = Matrix(scale=(2.0, 2.0, 2.0))
    scaled = collect_object_fact(obj, options=options).uv_metrics_for("UVMap")
    assert scaled.texel_density_px_per_m == pytest.approx(512.0)


def test_uv_metrics_respects_face_cap():
    obj = make_object(mesh=make_mesh(uvs=[(0.0, 0.0)] * 24))
    fact = collect_object_fact(obj, options=CollectOptions(uv_metrics=True, max_uv_faces=2))
    assert len(fact.uv_metrics) == 1 and not fact.uv_metrics[0].has_metrics


def test_deep_topology_with_injected_bmesh():
    bmesh = FakeBmesh()
    fact = collect_object_fact(make_object(mesh=make_mesh()), deep_topology=True, bmesh_module=bmesh)
    assert (fact.non_manifold_edge_count, fact.degenerate_face_count) == (2, 1)
    assert bmesh.freed == 1


def _socket(value, linked=False, links=()):
    return SimpleNamespace(default_value=value, is_linked=linked, links=list(links))


class Inputs(dict):
    pass


def _node(kind, inputs=None, **extra):
    return SimpleNamespace(type=kind, inputs=Inputs(inputs or {}), **extra)


def _material(name, nodes, use_nodes=True):
    tree = SimpleNamespace(nodes=nodes, name=f"{name}Tree")
    return SimpleNamespace(name=name, use_nodes=use_nodes, node_tree=tree, diffuse_color=(0.8, 0.8, 0.8, 1.0))


def test_materials_linked_sockets_node_groups_and_report():
    normal_map = _node("NORMAL_MAP", {"Strength": _socket(0.5)})
    image = _node("TEX_IMAGE", image=SimpleNamespace(name="albedo", filepath="//t/a.png", packed_file=None, source="FILE",
                                                  colorspace_settings=SimpleNamespace(name="sRGB")))
    principled = _node("BSDF_PRINCIPLED", {
        "Base Color": _socket((0.1, 0.2, 0.3, 1.0), linked=True, links=[SimpleNamespace(from_node=image)]),
        "Metallic": _socket(1.0), "Roughness": _socket(0.4), "Alpha": _socket(1.0), "IOR": _socket(1.45),
        "Emission Color": _socket((0.0, 0.0, 0.0, 1.0)), "Emission Strength": _socket(0.0),
        "Normal": _socket((0.0, 0.0, 1.0), linked=True, links=[SimpleNamespace(from_node=normal_map)]),
    })
    surface = _socket(None, linked=True, links=[SimpleNamespace(from_node=principled)])
    output = _node("OUTPUT_MATERIAL", {"Surface": surface}, is_active_output=True)
    inner = SimpleNamespace(name="Inner", nodes=[_node("GROUP", node_tree=SimpleNamespace(name="Deep", nodes=[]))])
    group = _node("GROUP", node_tree=inner)
    material = _material("M_Metal", [output, principled, normal_map, image, group])
    plain = _material("M_Plain", [], use_nodes=False)
    obj = make_object(mesh=make_mesh(), materials=[material, plain, None])

    class Data:
        filepath = "C:/proj/scene.blend"

    bpy = SimpleNamespace(
        context=SimpleNamespace(scene=SimpleNamespace(
            name="Scene", objects=[obj], collection=SimpleNamespace(name="Master", children=[], objects=[obj]),
            unit_settings=SimpleNamespace(scale_length=1.0, system="METRIC"),
            frame_start=1, frame_end=10, render=SimpleNamespace(fps=24, fps_base=1.0))),
        app=SimpleNamespace(version_string="4.5.0"),
        path=SimpleNamespace(abspath=lambda p: "Z:/definitely/missing/" + p.lstrip("/")),
        data=Data(),
    )
    facts = collect_scene_facts(bpy_module=bpy)
    assert facts.source_blend_path == "C:/proj/scene.blend" and facts.blender_version == "4.5.0"
    by_name = {m.name: m for m in facts.materials}
    metal = by_name["M_Metal"]
    assert metal.node_group_names == ("Deep", "Inner")
    pbr = metal.principled_pbr
    assert pbr["principled_found"] is True and pbr["metallic"] == 1.0 and pbr["normal_strength"] == 0.5
    assert pbr["base_color"]["is_linked"] is True and pbr["base_color"]["default_value"][0] == 0.1
    report = {entry["name"]: entry for entry in build_material_report(facts)}
    assert report["M_Metal"]["evaluation"] == "not_evaluated"
    assert report["M_Metal"]["values"]["metallic"] == 1.0 and report["M_Metal"]["values"]["base_color"] is None
    assert any("node groups" in w for w in report["M_Metal"]["warnings"])
    assert by_name["M_Plain"].principled_pbr == {} and facts.textures[0].file_exists is False
    assert facts.objects[0].empty_material_slots == 1


def test_resolve_bpy_requires_blender_when_not_injected(monkeypatch):
    monkeypatch.setitem(sys.modules, "bpy", None)
    with pytest.raises(CollectorError, match="bpy"):
        resolve_bpy()
    sentinel = object()
    assert resolve_bpy(sentinel) is sentinel


def test_is_convex_mesh_refuses_to_judge_non_finite_positions():
    broken = list(CUBE_VERTS)
    broken[3] = (float("nan"), 0.0, 0.0)
    assert is_convex_mesh(broken, CUBE_FACES) is None
    broken[3] = (float("inf"), 0.0, 0.0)
    assert is_convex_mesh(broken, CUBE_FACES) is None


def test_collector_shape_key_facts_do_not_trigger_false_count_error():
    from catalog_anchor.core.rules import validate_scene_facts
    from catalog_anchor.core.models import SceneFacts

    mesh = make_mesh(shape_keys=("Basis", "Smile", "Frown"))
    fact = collect_object_fact(make_object(mesh=mesh), bpy_module=SimpleNamespace())
    assert fact.shape_key_names == ("Basis", "Smile", "Frown") and fact.shape_key_count == 2
    report = validate_scene_facts(SceneFacts(objects=(fact,)))
    assert "SHAPE_KEY_COUNT_INCONSISTENT" not in {issue.code for issue in report.issues}
