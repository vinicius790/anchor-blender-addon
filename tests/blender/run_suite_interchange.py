"""Suíte de intercâmbio real: import golden (P1-6), round-trip (P1-7) e cena animada (P1-8).

Execute com:

    blender --background --factory-startup --python tests/blender/run_suite_interchange.py

Para cada formato (FBX, glTF/GLB, OBJ e USD) a suíte exporta pelo registro de exportadores do add-on,
reimporta pelo importador oficial do Blender e compara a cena resultante com
``fixtures/golden/interchange_expected.json``: triângulos, slots de material e cores lineares, dimensões e
centro no mundo (eixos e escala) e UVs. Em seguida exporta uma cena animada (ações, NLA, rig e shape keys)
e confere, contra ``fixtures/golden/animation_capabilities.json``, quais tipos de animação sobrevivem ao
round-trip. Cada verificação imprime ``PASS`` ou ``FAIL``; a saída final é
``CATALOG_ANCHOR_BLENDER_INTERCHANGE_OK`` com código zero, ou ``CATALOG_ANCHOR_BLENDER_INTERCHANGE_FAILED``
com código 1.

Os arquivos temporários vão para um diretório curto (``TEMP``), porque o Windows limita caminhos a 260 caracteres.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import traceback
from typing import Any

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import bmesh  # noqa: E402
import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from catalog_anchor.exporters.registry import REGISTRY  # noqa: E402

GOLDEN_PATH = PROJECT_ROOT / "fixtures" / "golden" / "interchange_expected.json"
CAPABILITY_PATH = PROJECT_ROOT / "fixtures" / "golden" / "animation_capabilities.json"
MARKER_OK = "CATALOG_ANCHOR_BLENDER_INTERCHANGE_OK"
MARKER_FAILED = "CATALOG_ANCHOR_BLENDER_INTERCHANGE_FAILED"
#: Se definida, a suíte também grava a cena dourada em formato FBX/GLB/OBJ/USDA nesse diretório (para engines).
GOLDEN_OUT_ENV = "CATALOG_ANCHOR_GOLDEN_OUT"

#: Formatos cobertos, pelo id do exportador registrado em ``catalog_anchor.exporters.registry``.
FORMATS: tuple[str, ...] = ("fbx", "gltf", "obj", "usd")
FORMAT_SUFFIX = {"fbx": ".fbx", "gltf": ".glb", "obj": ".obj", "usd": ".usda"}
#: Opções que ligam animação em cada exportador (o padrão do registro não exporta animação).
ANIMATION_OPTIONS: dict[str, dict[str, Any]] = {
    "fbx": {"bake_anim": True},
    "gltf": {"export_animations": True},
    "obj": {},
    "usd": {"export_animation": True},
}
ANIMATION_KINDS = ("armature", "object", "shape_key")


class CheckFailed(AssertionError):
    """Verificação de intercâmbio que não confere com o golden."""


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def reset_scene() -> None:
    """Cena vazia nova; o Blender de fábrica mantém os importadores/exportadores oficiais habilitados."""
    bpy.ops.wm.read_factory_settings(use_empty=True)


# =============================================================================
# Cena dourada
# =============================================================================


def make_material(name: str, rgb: Sequence[float]) -> bpy.types.Material:
    """Material com cor base em ``diffuse_color`` e, quando há árvore de nós, no Principled BSDF."""
    material = bpy.data.materials.new(name)
    material.diffuse_color = (*rgb, 1.0)
    if hasattr(material, "use_nodes"):
        material.use_nodes = True
    tree = getattr(material, "node_tree", None)
    bsdf = next((node for node in tree.nodes if node.type == "BSDF_PRINCIPLED"), None) if tree is not None else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    return material


def material_rgb(material: bpy.types.Material) -> tuple[float, float, float]:
    """Cor base linear de um material (Principled BSDF quando existe; senão ``diffuse_color``)."""
    tree = getattr(material, "node_tree", None)
    bsdf = next((node for node in tree.nodes if node.type == "BSDF_PRINCIPLED"), None) if tree is not None else None
    value = bsdf.inputs["Base Color"].default_value if bsdf is not None else material.diffuse_color
    return (float(value[0]), float(value[1]), float(value[2]))


def make_box_mesh(name: str, dimensions: Sequence[float], material_for_normal: Callable[[Vector], int]) -> bpy.types.Mesh:
    """Caixa de dimensões exatas com UV ``UVMap`` e índice de material por normal."""
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for vert in bm.verts:
        vert.co.x *= dimensions[0]
        vert.co.y *= dimensions[1]
        vert.co.z *= dimensions[2]
    bm.normal_update()
    for face in bm.faces:
        face.material_index = material_for_normal(face.normal)
    uv_layer = bm.loops.layers.uv.new("UVMap")
    for face in bm.faces:
        for loop in face.loops:
            loop[uv_layer].uv = (loop.vert.co.x / dimensions[0] + 0.5, loop.vert.co.y / dimensions[1] + 0.5)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    return mesh


def build_golden_scene() -> dict[str, bpy.types.Object]:
    """Cena dourada de ``fixtures/golden/interchange_expected.json`` (cena vazia, sem animação)."""
    block_mesh = make_box_mesh("GOLD_BlockMesh", (1.0, 2.0, 3.0), lambda normal: 1 if normal.z > 0.5 else 0)
    block_mesh.materials.append(make_material("MAT_Red", (0.8, 0.1, 0.1)))
    block_mesh.materials.append(make_material("MAT_Blue", (0.1, 0.1, 0.8)))
    scaled_mesh = make_box_mesh("GOLD_ScaledMesh", (1.0, 1.0, 1.0), lambda normal: 0)
    scaled_mesh.materials.append(make_material("MAT_Green", (0.1, 0.8, 0.1)))
    block = bpy.data.objects.new("GOLD_Block", block_mesh)
    block.location = (1.0, -2.0, 0.5)
    scaled = bpy.data.objects.new("GOLD_Scaled", scaled_mesh)
    scaled.location = (-2.0, 0.0, 0.5)
    scaled.scale = (0.5, 0.5, 0.5)
    for obj in (block, scaled):
        bpy.context.scene.collection.objects.link(obj)
    return {"GOLD_Block": block, "GOLD_Scaled": scaled}


def measure_scene(objects: Iterable[bpy.types.Object]) -> dict[str, dict[str, Any]]:
    """Medidas de cada malha: triângulos, dimensões e centro no mundo, cores lineares e UVs."""
    measured: dict[str, dict[str, Any]] = {}
    for obj in objects:
        if obj.type != "MESH":
            continue
        mesh = obj.data
        mesh.calc_loop_triangles()
        corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
        low = Vector(tuple(min(corner[axis] for corner in corners) for axis in range(3)))
        high = Vector(tuple(max(corner[axis] for corner in corners) for axis in range(3)))
        measured[obj.name] = {
            "mesh_name": mesh.name,
            "triangles": len(mesh.loop_triangles),
            "dimensions_m": [round(float(high[axis] - low[axis]), 9) for axis in range(3)],
            "center_world_m": [round(float((high[axis] + low[axis]) / 2.0), 9) for axis in range(3)],
            "colors_linear": [
                [round(channel, 9) for channel in material_rgb(slot.material)]
                for slot in obj.material_slots if slot.material is not None
            ],
            "uv_layers": len(mesh.uv_layers),
        }
    return measured


def _close(first: Sequence[float], second: Sequence[float], tolerance: float) -> bool:
    return len(first) == len(second) and all(abs(a - b) <= tolerance for a, b in zip(first, second))


def _colors_match(expected: Sequence[Sequence[float]], actual: Sequence[Sequence[float]], tolerance: float) -> bool:
    """Compara conjuntos de cores (sem ordem): cada cor esperada precisa de uma correspondente dentro da tolerância."""
    if len(expected) != len(actual):
        return False
    remaining = [list(color) for color in actual]
    for wanted in expected:
        match = next((index for index, candidate in enumerate(remaining) if _close(wanted, candidate, tolerance)), None)
        if match is None:
            return False
        del remaining[match]
    return True


def match_golden(measured: dict[str, dict[str, Any]], golden: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Associa cada objeto do golden a uma malha importada pelo nome do objeto ou da malha (``names`` do golden).

    O USD, por exemplo, nomeia a malha importada pelo nome dos dados, não pelo do objeto. Devolve
    ``(golden -> chave medida, chaves medidas sem correspondência)``.
    """
    matches: dict[str, str] = {}
    for name, want in golden["objects"].items():
        accepted = set(want.get("names", [name]))
        key = next((item for item, value in measured.items() if item in accepted or value["mesh_name"] in accepted), None)
        if key is not None and key not in matches.values():
            matches[name] = key
    unmatched = sorted(set(measured) - set(matches.values()))
    return matches, unmatched


def compare_with_golden(label: str, measured: dict[str, dict[str, Any]], golden: dict[str, Any]) -> list[str]:
    """Lista de divergências entre medidas e o golden (lista vazia quando tudo confere)."""
    tolerance = golden["tolerance"]
    problems: list[str] = []
    matches, unmatched = match_golden(measured, golden)
    for name, want in golden["objects"].items():
        if name not in matches:
            problems.append(f"{label}: objeto {name} ausente; malhas encontradas: {sorted(measured)}")
            continue
        got = measured[matches[name]]
        if got["triangles"] != want["triangles"]:
            problems.append(f"{label}: {name} tem {got['triangles']} triângulos, esperado {want['triangles']}")
        if not _close(got["dimensions_m"], want["dimensions_m"], tolerance["length_m"]):
            problems.append(f"{label}: {name} dimensões {got['dimensions_m']} != {want['dimensions_m']} (eixos ou escala)")
        if not _close(got["center_world_m"], want["center_world_m"], tolerance["length_m"]):
            problems.append(f"{label}: {name} centro {got['center_world_m']} != {want['center_world_m']}")
        if not _colors_match(want["colors_linear"], got["colors_linear"], tolerance["color_linear"]):
            problems.append(f"{label}: {name} cores {got['colors_linear']} != {want['colors_linear']}")
        if got["uv_layers"] < want["uv_layers"]:
            problems.append(f"{label}: {name} sem UV ({got['uv_layers']} camada(s))")
    if unmatched:
        problems.append(f"{label}: malhas inesperadas após o round-trip: {unmatched}")
    return problems


def max_deviation(measured: dict[str, dict[str, Any]], golden: dict[str, Any]) -> float:
    """Maior desvio (metros) de dimensões e centro entre o importado e o golden; 0.0 sem objetos comparáveis."""
    deviations = [0.0]
    matches, _ = match_golden(measured, golden)
    for name, key in matches.items():
        got, want = measured[key], golden["objects"][name]
        for field in ("dimensions_m", "center_world_m"):
            deviations.extend(abs(a - b) for a, b in zip(got[field], want[field]))
    return max(deviations)


# =============================================================================
# Exportação e importação pelo registro do add-on e pelos importadores do Blender
# =============================================================================


def select_all_objects() -> None:
    bpy.ops.object.select_all(action="SELECT")


def export_with_registry(fmt: str, path: Path, operator_options: dict[str, Any] | None = None) -> None:
    """Exporta pelo exportador registrado (mesmo caminho usado pelo add-on) e valida o arquivo gerado."""
    exporter = REGISTRY.get(fmt)
    artifact = exporter.export(path, selected_only=True, operator_options=operator_options or None)
    expect(Path(artifact.path).is_file() and Path(artifact.path).stat().st_size > 0, f"{fmt}: arquivo ausente ou vazio: {path}")
    exporter.validate_file(path)


def import_with_blender(fmt: str, path: Path) -> None:
    """Importa com o operador oficial do Blender correspondente ao formato."""
    importers: dict[str, Callable[..., set[str]]] = {
        "fbx": bpy.ops.import_scene.fbx,
        "gltf": bpy.ops.import_scene.gltf,
        "obj": bpy.ops.wm.obj_import,
        "usd": bpy.ops.wm.usd_import,
    }
    status = importers[fmt](filepath=str(path))
    expect("FINISHED" in status, f"{fmt}: importador do Blender não concluiu: {status}")


def iter_fcurves(action: bpy.types.Action) -> Iterator[Any]:
    """F-curves de uma ação, nas duas APIs: ações legadas (``fcurves``) e ações em camadas/slots (Blender 4.4+)."""
    if hasattr(action, "fcurves"):
        yield from action.fcurves
        return
    for layer in action.layers:
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", ()):
                yield from bag.fcurves


def animation_kinds() -> set[str]:
    """Tipos de animação com pelo menos duas chaves presentes no arquivo importado."""
    kinds: set[str] = set()
    for action in bpy.data.actions:
        for fcurve in iter_fcurves(action):
            if len(fcurve.keyframe_points) < 2:
                continue
            path = fcurve.data_path
            if path.startswith("pose.bones"):
                kinds.add("armature")
            elif "key_blocks" in path:
                kinds.add("shape_key")
            elif path.startswith(("location", "rotation_", "scale")):
                kinds.add("object")
    return kinds


# =============================================================================
# Verificações
# =============================================================================


def check_golden_fixture_is_consistent(golden: dict[str, Any]) -> None:
    """A cena construída pela suíte é a que o golden descreve (antes de qualquer exportação)."""
    reset_scene()
    objects = build_golden_scene()
    bpy.context.view_layer.update()
    measured = measure_scene(objects.values())
    problems = compare_with_golden("cena fonte", measured, golden)
    expect(not problems, "\n".join(problems))


def check_round_trip(fmt: str, golden: dict[str, Any], workdir: Path) -> None:
    """Exporta a cena dourada, reimporta e compara com o golden (P1-6) e com a fonte (P1-7)."""
    reset_scene()
    objects = build_golden_scene()
    bpy.context.view_layer.update()
    source = measure_scene(objects.values())
    select_all_objects()
    path = workdir / f"golden_{fmt}{FORMAT_SUFFIX[fmt]}"
    export_with_registry(fmt, path)
    reset_scene()
    import_with_blender(fmt, path)
    bpy.context.view_layer.update()
    imported = measure_scene(bpy.context.scene.objects)
    problems = compare_with_golden(f"{fmt} importado", imported, golden)
    expect(not problems, "\n".join(problems))
    round_trip_problems = []
    matches, _ = match_golden(imported, golden)
    for name, before in source.items():
        if name not in matches:
            round_trip_problems.append(f"{name}: malha da fonte sem correspondência após o import")
            continue
        after = imported[matches[name]]
        if after["triangles"] != before["triangles"] or len(after["colors_linear"]) != len(before["colors_linear"]):
            round_trip_problems.append(f"{name}: fonte {before['triangles']} tri/{len(before['colors_linear'])} mat; "
                                       f"importado {after['triangles']} tri/{len(after['colors_linear'])} mat")
    expect(not round_trip_problems, "\n".join(round_trip_problems))
    print(f"INFO {fmt}: desvio máximo de dimensões/centro = {max_deviation(imported, golden):.6f} m "
          f"(tolerância {golden['tolerance']['length_m']} m)", flush=True)


def build_animated_scene() -> None:
    """Rig com dois ossos e rotação animada, objeto com ação empurrada para NLA e shape key animada."""
    reset_scene()
    armature_data = bpy.data.armatures.new("GOLD_RigData")
    rig = bpy.data.objects.new("GOLD_Rig", armature_data)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    root = armature_data.edit_bones.new("Bone_Root")
    root.head, root.tail = (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)
    tip = armature_data.edit_bones.new("Bone_Tip")
    tip.head, tip.tail = (0.0, 0.0, 1.0), (0.0, 0.0, 2.0)
    tip.parent = root
    bpy.ops.object.mode_set(mode="OBJECT")
    bone = rig.pose.bones["Bone_Tip"]
    bone.rotation_mode = "XYZ"
    bone.rotation_euler = (0.0, 0.0, 0.0)
    bone.keyframe_insert(data_path="rotation_euler", frame=1)
    bone.rotation_euler = (0.0, 0.0, 1.0)
    bone.keyframe_insert(data_path="rotation_euler", frame=24)

    animated = build_box_for_animation()
    animated.location = (0.0, 0.0, 0.0)
    animated.keyframe_insert(data_path="location", frame=1)
    animated.location = (2.0, 0.0, 0.0)
    animated.keyframe_insert(data_path="location", frame=24)
    animation_data = animated.animation_data
    expect(animation_data is not None and animation_data.action is not None, "objeto animado sem ação")
    track = animation_data.nla_tracks.new()
    track.strips.new("Slide", 1, animation_data.action)
    animation_data.action = None

    basis = animated.shape_key_add(name="Basis", from_mix=False)
    smile = animated.shape_key_add(name="Smile", from_mix=False)
    for vert in smile.data:
        vert.co.z += 0.25
    smile.value = 0.0
    smile.keyframe_insert(data_path="value", frame=1)
    smile.value = 1.0
    smile.keyframe_insert(data_path="value", frame=24)
    expect(basis is not None, "shape key base não criada")


def build_box_for_animation() -> bpy.types.Object:
    mesh = make_box_mesh("GOLD_AnimMesh", (1.0, 1.0, 1.0), lambda normal: 0)
    mesh.materials.append(make_material("MAT_Anim", (0.5, 0.5, 0.5)))
    obj = bpy.data.objects.new("GOLD_Anim", mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def check_animation_round_trip(fmt: str, capabilities: dict[str, Any], workdir: Path) -> None:
    """Exporta a cena animada e confere os tipos de animação que sobrevivem ao reimportar."""
    build_animated_scene()
    select_all_objects()
    path = workdir / f"anim_{fmt}{FORMAT_SUFFIX[fmt]}"
    export_with_registry(fmt, path, ANIMATION_OPTIONS[fmt])
    reset_scene()
    import_with_blender(fmt, path)
    observed = animation_kinds()
    expected = set(capabilities["formats"][fmt])
    print(f"INFO {fmt}: animação observada após reimportar = {sorted(observed) or 'nenhuma'}", flush=True)
    expect(observed == expected,
           f"{fmt}: animação após reimportar = {sorted(observed)}; golden = {sorted(expected)}. "
           "Atualize fixtures/golden/animation_capabilities.json somente com evidência de execução real.")


# =============================================================================
# Runner
# =============================================================================


def run_check(name: str, check: Callable[[], None], failures: list[str]) -> None:
    try:
        check()
    except Exception:  # noqa: BLE001 - a suíte lista todas as falhas, não só a primeira
        failures.append(name)
        print(f"FAIL {name}\n{traceback.format_exc()}", flush=True)
    else:
        print(f"PASS {name}", flush=True)


def export_golden_artifacts(directory: Path) -> None:
    """Grava a cena dourada em cada formato em ``directory`` (entrada dos checklists de engine em ``tests/blender/checklists``)."""
    directory.mkdir(parents=True, exist_ok=True)
    reset_scene()
    build_golden_scene()
    bpy.context.view_layer.update()
    select_all_objects()
    for fmt in FORMATS:
        export_with_registry(fmt, directory / f"golden_scene{FORMAT_SUFFIX[fmt]}")
    print(f"INFO cena dourada exportada em {directory}", flush=True)


def main() -> int:
    golden = _load_json(GOLDEN_PATH)
    capabilities = _load_json(CAPABILITY_PATH)
    golden_out = os.environ.get(GOLDEN_OUT_ENV, "").strip()
    if golden_out:
        export_golden_artifacts(Path(golden_out))
    workdir = Path(tempfile.mkdtemp(prefix="ca-ix-"))
    failures: list[str] = []
    total = 1 + 2 * len(FORMATS)
    try:
        run_check("golden_fixture_matches_declared_scene", lambda: check_golden_fixture_is_consistent(golden), failures)
        for fmt in FORMATS:
            run_check(f"round_trip_{fmt}", lambda fmt=fmt: check_round_trip(fmt, golden, workdir), failures)
            run_check(f"animation_{fmt}", lambda fmt=fmt: check_animation_round_trip(fmt, capabilities, workdir), failures)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if failures:
        print(f"{MARKER_FAILED} {len(failures)}/{total}: {', '.join(failures)}", flush=True)
        return 1
    print(MARKER_OK, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
