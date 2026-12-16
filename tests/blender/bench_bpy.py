"""Benchmark de ``bpy`` (coleta de objetos, leitura em lote e BMesh) para baseline por versão do Blender (item P9-4).

Execute com (a saída vai para o JSON indicado depois do ``--``):

    blender --background --factory-startup --python tests/blender/bench_bpy.py -- tests/blender/baselines/bpy-X.Y.Z.json

Sem argumento depois do ``--``, imprime o JSON no stdout. Cada cenário faz um aquecimento e ``REPEATS`` medições;
grava a mediana e o mínimo em segundos. Os tamanhos são fixos (``SIZES``) para que a comparação seja entre
execuções iguais. A cena não é salva em lugar nenhum: a suíte apaga tudo com ``read_factory_settings``.

A saída final é ``CATALOG_ANCHOR_BPY_BENCHMARK_OK`` quando o esquema de ``bpy_benchmark_schema`` confere.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time
from typing import Callable

sys.dont_write_bytecode = True  # não criar __pycache__ dentro do projeto

import bmesh
import bpy

TESTS_BLENDER = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_BLENDER))
import bpy_benchmark_schema as schema  # noqa: E402

REPEATS = 5
WARMUP = 1
SIZES = {"collect_objects": 2000, "foreach_get_vertices": 200, "bmesh_grid_triangulate": 200}


def _measure(run: Callable[[], None], repeats: int = REPEATS) -> tuple[float, float]:
    """Aquece uma vez e devolve ``(mediana, mínimo)`` em segundos de ``repeats`` execuções."""
    for _ in range(WARMUP):
        run()
    samples: list[float] = []
    for _ in range(repeats):
        started = time.perf_counter()
        run()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples), min(samples)


def _fresh_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def scenario_collect_objects() -> Callable[[], None]:
    """Coleta: itera ``bpy.data.objects`` e lê tipo, nome e matriz de cada um (como o coletor da cena faz)."""
    _fresh_scene()
    collection = bpy.context.scene.collection
    for index in range(SIZES["collect_objects"]):
        mesh = bpy.data.meshes.new(f"bench_mesh_{index}")
        obj = bpy.data.objects.new(f"bench_obj_{index}", mesh)
        collection.objects.link(obj)

    def run() -> None:
        meshes = 0
        for obj in bpy.data.objects:
            meshes += 1 if obj.type == "MESH" else 0
            obj.name  # noqa: B018 - leitura via RNA, o custo que o coletor paga
            obj.matrix_world.translation.x  # noqa: B018
        if meshes != SIZES["collect_objects"]:
            raise RuntimeError(f"contagem inesperada de malhas: {meshes}")

    return run


def scenario_foreach_get_vertices() -> Callable[[], None]:
    """Leitura em lote: ``foreach_get`` das coordenadas de uma malha com ``SIZES`` x ``SIZES`` vértices."""
    _fresh_scene()
    mesh = bpy.data.meshes.new("bench_grid")
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=SIZES["foreach_get_vertices"], y_segments=SIZES["foreach_get_vertices"],
                          size=1.0)
    bm.to_mesh(mesh)
    bm.free()
    count = len(mesh.vertices)
    buffer = [0.0] * (3 * count)

    def run() -> None:
        mesh.vertices.foreach_get("co", buffer)

    return run


def scenario_bmesh_grid_triangulate() -> Callable[[], None]:
    """BMesh: cria a grade, triangula, recalcula normais e grava de volta na malha."""
    _fresh_scene()
    size = SIZES["bmesh_grid_triangulate"]
    mesh = bpy.data.meshes.new("bench_bmesh")

    def run() -> None:
        bm = bmesh.new()
        bmesh.ops.create_grid(bm, x_segments=size, y_segments=size, size=1.0)
        faces = bm.faces[:]
        bmesh.ops.triangulate(bm, faces=faces)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.to_mesh(mesh)
        bm.free()

    return run


SCENARIO_BUILDERS = {
    "collect_objects": scenario_collect_objects,
    "foreach_get_vertices": scenario_foreach_get_vertices,
    "bmesh_grid_triangulate": scenario_bmesh_grid_triangulate,
}


def collect_payload() -> dict:
    """Executa todos os cenários e monta o payload no esquema ``bpy_benchmark_schema``."""
    version = ".".join(str(part) for part in bpy.app.version)
    scenarios: dict[str, dict] = {}
    for name in schema.SCENARIOS:
        run = SCENARIO_BUILDERS[name]()
        median_s, min_s = _measure(run)
        scenarios[name] = {"median_s": round(median_s, 6), "min_s": round(min_s, 6), "repeats": REPEATS,
                           "size": SIZES[name]}
    return {
        "schema": schema.SCHEMA,
        "blender_version": version,
        "python": platform.python_version(),
        "platform": platform.system().lower(),
        "scenarios": scenarios,
    }


def main() -> int:
    """Grava o baseline (se houver destino depois do ``--``) e valida o esquema."""
    tail = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    payload = collect_payload()
    problems = schema.validate_payload(payload)
    if problems:
        print("FAIL: payload inválido: " + "; ".join(problems))
        return 1
    text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if tail:
        destination = Path(tail[0])
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, destination)
        print(f"Baseline gravado: {destination.name}")
    else:
        print(text)
    print("CATALOG_ANCHOR_BPY_BENCHMARK_OK")
    return 0


if __name__ == "__main__":
    EXIT = main()
    if EXIT:
        sys.exit(EXIT)
