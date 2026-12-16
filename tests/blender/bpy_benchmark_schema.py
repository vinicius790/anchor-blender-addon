"""Esquema e comparação dos baselines de benchmark com ``bpy`` (item P9-4). Puro Python, sem Blender.

``tests/blender/bench_bpy.py`` (executado dentro do Blender) grava um JSON com este esquema. Os baselines ficam em
``tests/blender/baselines/bpy-<versão>.json``, um por versão do Blender, e são comparados em CI pelo mesmo módulo
(a suíte host o importa para validar a estrutura de cada baseline versionado).

Limites: os tempos dependem da máquina. O baseline é uma referência para detectar regressão grande na mesma classe
de máquina (``tolerance`` relativa); não é uma medida absoluta de desempenho.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping

SCHEMA = "catalog_anchor.bpy_benchmark/v1"
SCENARIOS = ("collect_objects", "foreach_get_vertices", "bmesh_grid_triangulate")
DEFAULT_TOLERANCE = 0.5
BASELINE_NAME_RE = re.compile(r"^bpy-(?P<version>\d+\.\d+\.\d+)\.json$")
_REQUIRED_SCENARIO_FIELDS = ("median_s", "min_s", "repeats", "size")


def baseline_filename(blender_version: str) -> str:
    """Nome do baseline de uma versão (``5.3.1`` -> ``bpy-5.3.1.json``)."""
    return f"bpy-{blender_version}.json"


def validate_payload(payload: Any) -> list[str]:
    """Lista de problemas estruturais de um resultado (lista vazia quando válido)."""
    if not isinstance(payload, Mapping):
        return ["o resultado deve ser um objeto JSON"]
    problems: list[str] = []
    if payload.get("schema") != SCHEMA:
        problems.append(f"schema deve ser {SCHEMA!r}")
    version = payload.get("blender_version")
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        problems.append("blender_version deve ser 'X.Y.Z'")
    scenarios = payload.get("scenarios")
    if not isinstance(scenarios, Mapping):
        return problems + ["'scenarios' deve ser um objeto"]
    for name in SCENARIOS:
        entry = scenarios.get(name)
        if not isinstance(entry, Mapping):
            problems.append(f"cenário ausente: {name}")
            continue
        for field_name in _REQUIRED_SCENARIO_FIELDS:
            if field_name not in entry:
                problems.append(f"{name}: campo ausente {field_name!r}")
        for field_name in ("median_s", "min_s"):
            value = entry.get(field_name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                problems.append(f"{name}: {field_name} deve ser um número positivo")
        if isinstance(entry.get("median_s"), (int, float)) and isinstance(entry.get("min_s"), (int, float)) \
                and entry["min_s"] > entry["median_s"] + 1e-12:
            problems.append(f"{name}: min_s maior que median_s")
    extras = sorted(set(scenarios) - set(SCENARIOS))
    if extras:
        problems.append(f"cenários desconhecidos: {extras}")
    return problems


def compare(current: Mapping[str, Any], baseline: Mapping[str, Any], *, tolerance: float = DEFAULT_TOLERANCE) -> list[str]:
    """Regressões de ``current`` em relação a ``baseline``: mediana acima de ``baseline * (1 + tolerance)``.

    Returns:
        Mensagens em português; lista vazia quando não há regressão. Versões diferentes são avisadas à parte,
        porque a comparação deixa de ser direta entre versões do Blender.

    Raises:
        ValueError: ``tolerance`` negativa ou algum payload inválido.
    """
    if tolerance < 0:
        raise ValueError("tolerance não pode ser negativa.")
    for label, payload in (("atual", current), ("baseline", baseline)):
        problems = validate_payload(payload)
        if problems:
            raise ValueError(f"resultado {label} inválido: {problems[0]}")
    messages: list[str] = []
    if current["blender_version"] != baseline["blender_version"]:
        messages.append(f"versões diferentes ({current['blender_version']} x {baseline['blender_version']}): "
                        "o baseline deve ser regenerado nesta versão.")
    for name in SCENARIOS:
        now = float(current["scenarios"][name]["median_s"])
        before = float(baseline["scenarios"][name]["median_s"])
        limit = before * (1.0 + tolerance)
        if now > limit:
            messages.append(f"{name}: {now:.4f}s acima do limite {limit:.4f}s (baseline {before:.4f}s).")
    return messages


__all__ = [
    "BASELINE_NAME_RE", "DEFAULT_TOLERANCE", "SCENARIOS", "SCHEMA", "baseline_filename", "compare",
    "validate_payload",
]
