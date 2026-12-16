"""Baselines de benchmark com ``bpy`` por versão do Blender (item P9-4), validados sem Blender.

O benchmark roda dentro do Blender (``tests/blender/bench_bpy.py``); a suíte host confere o esquema, o nome do
arquivo de cada baseline versionado e a lógica de comparação de ``tests/blender/bpy_benchmark_schema.py``.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BLENDER_TESTS = ROOT / "tests" / "blender"
BASELINES = BLENDER_TESTS / "baselines"


def _load_schema():
    spec = importlib.util.spec_from_file_location("bpy_benchmark_schema_host", BLENDER_TESTS / "bpy_benchmark_schema.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


schema = _load_schema()


def _baseline_payloads() -> list[tuple[Path, dict]]:
    files = sorted(BASELINES.glob("bpy-*.json"))
    return [(path, json.loads(path.read_text(encoding="utf-8"))) for path in files]


def test_a_baseline_exists_for_the_blender_version_this_project_was_verified_with():
    names = {path.name for path, _ in _baseline_payloads()}
    assert "bpy-5.3.1.json" in names


@pytest.mark.parametrize(("path", "payload"), _baseline_payloads())
def test_each_baseline_is_valid_and_named_after_its_blender_version(path, payload):
    assert schema.validate_payload(payload) == []
    match = schema.BASELINE_NAME_RE.match(path.name)
    assert match is not None and match.group("version") == payload["blender_version"]
    assert path.name == schema.baseline_filename(payload["blender_version"])
    assert all(entry["repeats"] >= 1 for entry in payload["scenarios"].values())


def test_comparison_accepts_identical_and_faster_runs():
    _, baseline = _baseline_payloads()[0]
    assert schema.compare(baseline, baseline) == []
    faster = copy.deepcopy(baseline)
    for entry in faster["scenarios"].values():
        entry["median_s"] = entry["median_s"] / 2
        entry["min_s"] = min(entry["min_s"], entry["median_s"])
    assert schema.compare(faster, baseline) == []


def test_comparison_flags_regressions_beyond_the_tolerance():
    _, baseline = _baseline_payloads()[0]
    slower = copy.deepcopy(baseline)
    name = "bmesh_grid_triangulate"
    slower["scenarios"][name]["median_s"] = baseline["scenarios"][name]["median_s"] * 3
    messages = schema.compare(slower, baseline, tolerance=0.5)
    assert len(messages) == 1 and name in messages[0]
    assert schema.compare(slower, baseline, tolerance=5.0) == []


def test_comparison_warns_when_versions_differ_and_rejects_negative_tolerance():
    _, baseline = _baseline_payloads()[0]
    other = copy.deepcopy(baseline)
    other["blender_version"] = "9.9.9"
    assert any("versões diferentes" in item for item in schema.compare(other, baseline))
    with pytest.raises(ValueError):
        schema.compare(baseline, baseline, tolerance=-0.1)


def test_validation_reports_each_structural_problem():
    _, baseline = _baseline_payloads()[0]
    broken = copy.deepcopy(baseline)
    broken["schema"] = "outro/v1"
    del broken["scenarios"]["collect_objects"]
    broken["scenarios"]["foreach_get_vertices"]["median_s"] = -1
    broken["scenarios"]["bmesh_grid_triangulate"]["min_s"] = 99.0
    broken["scenarios"]["extra"] = {}
    problems = schema.validate_payload(broken)
    joined = "\n".join(problems)
    assert "schema deve ser" in joined and "cenário ausente: collect_objects" in joined
    assert "median_s deve ser um número positivo" in joined and "min_s maior que median_s" in joined
    assert "cenários desconhecidos" in joined
    assert schema.validate_payload("não é objeto") == ["o resultado deve ser um objeto JSON"]
    with pytest.raises(ValueError):
        schema.compare(broken, baseline)


def test_benchmark_script_measures_every_scenario_of_the_schema():
    source = (BLENDER_TESTS / "bench_bpy.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert any(isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "SCENARIO_BUILDERS" for t in node.targets)
               for node in tree.body)
    for name in schema.SCENARIOS:
        assert f'"{name}"' in source
    assert "CATALOG_ANCHOR_BPY_BENCHMARK_OK" in source
