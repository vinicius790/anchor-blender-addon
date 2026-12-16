#!/usr/bin/env python3
"""Benchmark host-side validation and manifest construction using synthetic SceneFacts.

This tool does not start Blender, measure rendering, inspect BMesh topology or measure
energy consumption. It is intended for repeatable before/after measurements of the
pure-Python domain pipeline on the same machine and Python environment.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
from time import perf_counter_ns
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from catalog_anchor.core.manifest import build_export_manifest  # noqa: E402
from catalog_anchor.core.models import CollectionFact, MaterialFact, ObjectFact, SceneFacts  # noqa: E402
from catalog_anchor.core.profiles import get_profile  # noqa: E402
from catalog_anchor.core.rules import validate_scene_facts  # noqa: E402


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("o valor deve ser inteiro positivo")
    return parsed


def parse_object_counts(value: str) -> list[int]:
    values = sorted({ _positive_int(part.strip()) for part in value.split(",") if part.strip() })
    if not values:
        raise argparse.ArgumentTypeError("informe pelo menos uma contagem, por exemplo 100,1000,5000")
    return values


def make_scene(object_count: int) -> SceneFacts:
    """Create valid and deterministic DTOs; no Blender runtime or random module required."""
    objects = tuple(
        ObjectFact(
            name=f"SM_Benchmark_{index:06d}",
            object_type="MESH",
            has_uv_map=True,
            uv_count=1,
            material_names=("M_Benchmark",),
            collection_names=("BenchmarkAssets",),
            is_selected=True,
            dimensions=(1.0, 1.0, 1.0),
            world_location=(float(index), 0.0, 0.0),
            world_rotation_euler_deg=(0.0, 0.0, 0.0),
            world_scale=(1.0, 1.0, 1.0),
            uv_layer_names=("UVMap",),
            data_name=f"MeshData_{index:06d}",
            vertex_count=8,
            edge_count=12,
            polygon_count=6,
            triangle_count=12,
            material_slot_count=1,
            empty_material_slots=0,
        )
        for index in range(object_count)
    )
    return SceneFacts(
        objects=objects,
        unit_scale=1.0,
        system="METRIC",
        forward_axis="-Y",
        up_axis="Z",
        blender_version="synthetic-host-fixture",
        scene_name=f"Benchmark_{object_count}",
        materials=(MaterialFact(name="M_Benchmark", users=tuple(obj.name for obj in objects), use_nodes=False),),
        collections=(CollectionFact(name="BenchmarkAssets", object_names=tuple(obj.name for obj in objects)),),
    )


def _measure(operation: Callable[[], object], warmup: int, runs: int) -> dict[str, float | int]:
    for _ in range(warmup):
        operation()
    samples_ms: list[float] = []
    for _ in range(runs):
        started = perf_counter_ns()
        operation()
        samples_ms.append((perf_counter_ns() - started) / 1_000_000)
    ordered = sorted(samples_ms)
    p95_index = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    median = statistics.median(samples_ms)
    return {
        "runs": runs,
        "min_ms": round(min(samples_ms), 4),
        "median_ms": round(median, 4),
        "p95_ms": round(ordered[p95_index], 4),
        "max_ms": round(max(samples_ms), 4),
    }


def run_benchmarks(
    object_counts: list[int], *, runs: int = 5, warmup: int = 1, target: str = "godot"
) -> dict:
    profile = get_profile(target)
    scenarios = []
    for count in object_counts:
        scene = make_scene(count)
        report = validate_scene_facts(scene, profile=profile)
        if report.checked != count:
            raise RuntimeError(f"Benchmark fixture inconsistente: {report.checked} objetos validados, esperado {count}.")
        if not report.ok:
            raise RuntimeError(f"Benchmark fixture produziu erros de validação: {report.summary()}")

        validation = _measure(lambda: validate_scene_facts(scene, profile=profile), warmup, runs)
        manifest = _measure(
            lambda: build_export_manifest(
                scene,
                target=target,
                asset_basename=f"benchmark_{count}",
                profile=profile,
                addon_version="1.2.0",
                export_format=profile.default_format,
                verification_level="benchmark_fixture",
            ),
            warmup,
            runs,
        )
        median_s = validation["median_ms"] / 1000
        scenarios.append({
            "object_count": count,
            "validation": validation,
            "manifest_construction": manifest,
            "validation_objects_per_second_median": round(count / median_s, 2) if median_s else None,
            "validation_report": {
                "checked": report.checked,
                "errors": len(report.errors),
                "warnings": len(report.warnings),
                "infos": len(report.infos),
            },
        })
    return {
        "schema": "catalog-anchor.host-benchmark/v1",
        "project": "Catalog Anchor",
        "project_version": "1.2.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "benchmark_scope": "pure_python_host_validation_and_manifest_construction",
        "not_measured": [
            "Blender bpy collection and scene extraction",
            "BMesh deep topology inspection",
            "FBX or glTF serialization",
            "engine import or runtime performance",
            "GPU rendering",
            "electricity or energy consumption",
        ],
        "methodology": {
            "warmup_runs": warmup,
            "measured_runs": runs,
            "timing_clock": "time.perf_counter_ns",
            "summary_statistics": ["min", "median", "p95_nearest_rank", "max"],
            "comparison_rule": "Compare only on the same machine, Python version, power mode and workload. Do not compare these host metrics with Cycles rendering benchmarks.",
            "synthetic_fixture": "object names and facts are generated deterministically from the object index; no pseudo-random values are used",
        },
        "environment": {
            "python": sys.version.split()[0],
            "implementation": platform.python_implementation(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor() or None,
            "cpu_count_logical": os.cpu_count(),
        },
        "target_profile": profile.id,
        "scenarios": scenarios,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--objects", type=parse_object_counts, default=parse_object_counts("100,1000,5000"))
    parser.add_argument("--runs", type=_positive_int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--target", choices=("unreal", "unity", "godot", "web"), default="godot")
    parser.add_argument("--output", type=Path, default=ROOT / "benchmarks/results/latest.json")
    args = parser.parse_args(argv)
    if args.warmup < 0:
        parser.error("--warmup não pode ser negativo")
    result = run_benchmarks(args.objects, runs=args.runs, warmup=args.warmup, target=args.target)
    output = args.output.expanduser()
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "scenarios": len(result["scenarios"]), "status": "passed"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
