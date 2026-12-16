"""P2-4: planejamento puro dos LODs (níveis, nomes, bloqueios e cadeia de triângulos), sem Blender."""

from __future__ import annotations

import pytest

from catalog_anchor.core.lod_plan import (
    DEFAULT_LOD_RATIOS,
    MAX_LOD_LEVELS,
    LodLevel,
    LodPlanError,
    default_lod_levels,
    expected_triangles,
    is_lod_name,
    lod_chain_problems,
    lod_object_name,
    plan_lod_generation,
    triangles_from_polygon_sizes,
    validate_lod_levels,
)
from catalog_anchor.core.models import ObjectFact
from catalog_anchor.core.profiles import MOBILE_BUDGET, PROFILES


def _mesh(name, triangles=1000, kind="MESH"):
    return ObjectFact(name=name, object_type=kind, triangle_count=triangles)


def test_default_levels_follow_the_documented_ratios_and_stay_under_the_mobile_step_limit():
    levels = default_lod_levels()
    assert [level.index for level in levels] == list(range(1, len(DEFAULT_LOD_RATIOS) + 1))
    assert [level.ratio for level in levels] == list(DEFAULT_LOD_RATIOS)
    previous = 1.0
    for level in levels:
        assert level.ratio / previous <= MOBILE_BUDGET.max_lod_ratio
        previous = level.ratio


@pytest.mark.parametrize("index", [0, 5, -1, True, 1.0, "1"])
def test_lod_level_rejects_invalid_indexes(index):
    with pytest.raises(LodPlanError):
        LodLevel(index=index, ratio=0.5)


@pytest.mark.parametrize("ratio", [0.0, 1.0, 0.001, 0.96, float("nan"), float("inf"), True, "0.5"])
def test_lod_level_rejects_out_of_range_or_non_finite_ratios(ratio):
    with pytest.raises(LodPlanError):
        LodLevel(index=1, ratio=ratio)


def test_validate_levels_requires_consecutive_indexes_and_strictly_decreasing_ratios():
    with pytest.raises(LodPlanError, match="Informe ao menos um"):
        validate_lod_levels(())
    with pytest.raises(LodPlanError, match="máximo"):
        validate_lod_levels([LodLevel(1, 0.5)] * (MAX_LOD_LEVELS + 1))
    with pytest.raises(LodPlanError, match="consecutivos"):
        validate_lod_levels([LodLevel(2, 0.5)])
    with pytest.raises(LodPlanError, match="menor"):
        validate_lod_levels([LodLevel(1, 0.3), LodLevel(2, 0.3)])
    assert validate_lod_levels([LodLevel(1, 0.5), LodLevel(2, 0.2)])[1].ratio == 0.2


def test_lod_object_name_appends_the_level_and_refuses_lods_or_empty_names():
    assert lod_object_name("SM_Hero", 2) == "SM_Hero_LOD2"
    with pytest.raises(LodPlanError, match="já é um LOD"):
        lod_object_name("SM_Hero_LOD1", 1)
    with pytest.raises(LodPlanError):
        lod_object_name("   ", 1)
    with pytest.raises(LodPlanError):
        lod_object_name("SM_Hero", 9)


def test_is_lod_name_is_case_insensitive_and_needs_the_suffix_at_the_end():
    assert is_lod_name("SM_Hero_lod3")
    assert not is_lod_name("SM_Hero_LOD")
    assert not is_lod_name("SM_Hero_LOD1_copy")


def test_triangles_from_polygon_sizes_uses_fan_triangulation_and_ignores_degenerate_faces():
    assert triangles_from_polygon_sizes([3, 4, 5]) == 1 + 2 + 3
    assert triangles_from_polygon_sizes([2, 1, 0]) == 0
    assert triangles_from_polygon_sizes([]) == 0


@pytest.mark.parametrize(
    ("source", "ratio", "expected"),
    [(1000, 0.5, 500), (1000, 0.2, 200), (3, 0.1, 1), (0, 0.5, 0), (None, 0.5, None)],
)
def test_expected_triangles_rounds_and_keeps_missing_counts_missing(source, ratio, expected):
    assert expected_triangles(source, ratio) == expected


def test_plan_reports_applicable_items_with_expected_counts_and_dedupes_bases():
    levels = default_lod_levels()
    items = plan_lod_generation([_mesh("SM_A", 1000), _mesh("SM_A", 1000)], levels, name_taken=lambda _: False)
    assert [item.lod_name for item in items] == ["SM_A_LOD1", "SM_A_LOD2"]
    assert all(item.applicable and item.reason == "" for item in items)
    assert [item.expected_triangles for item in items] == [500, 200]


@pytest.mark.parametrize(
    ("fact", "taken", "fragment"),
    [
        (ObjectFact(name="Helper", object_type="EMPTY"), (), "não é uma malha"),
        (_mesh("SM_A_LOD1"), (), "já é um LOD"),
        (_mesh("UCX_Hero_01"), (), "colisões"),
        (_mesh("SM_Zero", 0), (), "não tem triângulos"),
        (_mesh("SM_Taken"), ("SM_Taken_LOD1", "SM_Taken_LOD2"), "já existe"),
    ],
)
def test_plan_blocks_unsafe_bases_with_an_actionable_reason(fact, taken, fragment):
    items = plan_lod_generation([fact], [LodLevel(1, 0.5)], name_taken=lambda name: name in taken)
    assert len(items) == 1
    assert not items[0].applicable
    assert fragment in items[0].reason


def test_plan_does_not_block_missing_counts_but_reports_them_as_unknown():
    items = plan_lod_generation([_mesh("SM_Unknown", None)], [LodLevel(1, 0.5)], name_taken=lambda _: False)
    assert items[0].applicable
    assert items[0].source_triangles is None and items[0].expected_triangles is None


def test_plan_is_pure_and_only_reads_the_name_predicate():
    seen: list[str] = []

    def taken(name: str) -> bool:
        seen.append(name)
        return False

    plan_lod_generation([_mesh("SM_P")], [LodLevel(1, 0.5), LodLevel(2, 0.2)], name_taken=taken)
    assert seen == ["SM_P_LOD1", "SM_P_LOD2"]


def test_chain_problems_flag_non_monotonic_levels_and_steps_above_the_budget():
    assert lod_chain_problems([1000, 500, 200], max_step_ratio=0.5) == ()
    assert lod_chain_problems([1000, 500, 510])[0].startswith("LOD2")
    assert "acima do máximo" in lod_chain_problems([1000, 800, 500], max_step_ratio=0.5)[0]  # 62% > 50%
    assert lod_chain_problems([1000, None, 400]) == ()


def test_default_levels_produce_a_chain_that_satisfies_the_mobile_budget():
    levels = default_lod_levels()
    counts = [1000] + [expected_triangles(1000, level.ratio) for level in levels]
    assert lod_chain_problems(counts, max_step_ratio=PROFILES["mobile"].budget.max_lod_ratio) == ()
