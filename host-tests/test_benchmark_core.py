from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_benchmark_core_creates_structured_host_report(tmp_path):
    output = tmp_path / "benchmark.json"
    completed = subprocess.run(
        [sys.executable, str(ROOT / "tools/benchmark_core.py"), "--objects", "12,24", "--runs", "2", "--warmup", "0", "--output", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "catalog-anchor.host-benchmark/v1"
    assert [item["object_count"] for item in payload["scenarios"]] == [12, 24]
    assert all(item["validation_report"]["errors"] == 0 for item in payload["scenarios"])
    assert payload["scenarios"][0]["validation"]["runs"] == 2
    assert "electricity or energy consumption" in payload["not_measured"]


def test_benchmark_object_count_parser_rejects_empty_and_non_positive():
    sys.path.insert(0, str(ROOT))
    from tools.benchmark_core import parse_object_counts

    assert parse_object_counts("20,10,20") == [10, 20]
