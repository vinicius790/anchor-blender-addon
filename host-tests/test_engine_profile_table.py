"""P3-6: tabela versionada de convenções por engine (Unreal 5.x, Unity 2022/6, Godot 4.x)."""

from __future__ import annotations

import json

import pytest

from catalog_anchor.core.profiles import (
    ENGINE_PROFILE_TABLE_REVISION,
    ENGINE_VERSION_PROFILES,
    PROFILES,
    EngineVersionProfile,
    UnknownEngineVersionError,
    engine_profile_for,
    engine_profile_table,
)


@pytest.mark.parametrize(
    ("engine", "version", "expected_row"),
    [
        ("unreal", "5.4.2", "5.4"),
        ("unreal", "5.3", "5.3"),
        ("unreal", "5.9.1", "5"),           # 5.x sem linha própria cai na genérica
        ("unity", "6000.0.23f1", "6000.0"),
        ("unity", "2022.3.10f1", "2022.3"),
        ("godot", "v4.3", "4.3"),
        ("godot", "4.7", "4"),
    ],
)
def test_lookup_picks_the_most_specific_row(engine, version, expected_row):
    assert engine_profile_for(engine, version).version == expected_row


def test_prefix_matching_respects_component_boundaries():
    # "4.30" não é "4.3": o casamento exige ponto depois do prefixo.
    assert engine_profile_for("godot", "4.30").version == "4"
    assert engine_profile_for("unreal", "5.30").version == "5"


@pytest.mark.parametrize(("engine", "version"), [("cryengine", "5.0"), ("unity", "2019.4"), ("unreal", "4.27"), ("godot", "3.5")])
def test_unknown_engine_or_version_is_refused_with_the_known_rows(engine, version):
    with pytest.raises(UnknownEngineVersionError, match="sem convenções registradas"):
        engine_profile_for(engine, version)


def test_every_version_declared_in_the_target_profiles_has_a_row():
    for profile in PROFILES.values():
        engine = {"unreal": "unreal", "unity": "unity", "godot": "godot"}.get(profile.id)
        if engine is None or not profile.engine_versions:
            continue
        for version in profile.engine_versions:
            row = engine_profile_for(engine, version)
            assert row.engine == engine
            assert row.version == version, f"{engine} {version} deveria ter linha própria"


def test_conventions_match_the_documented_engine_facts():
    unreal = engine_profile_for("unreal", "5.4")
    assert (unreal.up_axis, unreal.handedness) == ("Z", "left")
    assert unreal.meters_per_unit == pytest.approx(0.01)  # 1 unidade = 1 cm
    assert unreal.collision_style == "prefix" and set(unreal.collision_markers) == {"UCX_", "UBX_", "USP_", "UCP_"}
    assert unreal.socket_prefix == "SOCKET_" and unreal.lod_naming == "_LOD{n}"
    unity = engine_profile_for("unity", "6000.0")
    assert (unity.up_axis, unity.meters_per_unit) == ("Y", 1.0)
    assert unity.collision_style == "none" and unity.collision_markers == ()
    godot = engine_profile_for("godot", "4.4")
    assert (godot.up_axis, godot.handedness) == ("Y", "right")
    assert godot.collision_style == "suffix" and "-col" in godot.collision_markers
    assert godot.preferred_format == "GLB"


def test_rows_are_valid_and_declared_as_unverified_conventions():
    assert len(ENGINE_VERSION_PROFILES) == len({(row.engine, row.version) for row in ENGINE_VERSION_PROFILES})
    for row in ENGINE_VERSION_PROFILES:
        assert isinstance(row, EngineVersionProfile)
        assert row.up_axis in {"X", "Y", "Z"} and row.forward_axis.lstrip("+-") in {"X", "Y", "Z"}
        assert row.handedness in {"left", "right"}
        assert row.meters_per_unit > 0
        assert row.status == "declared"
        assert row.collision_style in {"prefix", "suffix", "none"}
        assert (row.collision_style == "none") == (not row.collision_markers)
        assert row.morph_targets in {"supported", "skeletal_only", "unverified"}
        assert row.notes, f"{row.engine} {row.version} sem notas de importação"


def test_table_is_serialisable_sorted_and_revisioned():
    rows = engine_profile_table()
    keys = [(row["engine"], row["version"]) for row in rows]
    assert keys == sorted(keys)
    json.dumps(rows)
    assert rows[0]["engine"] == "godot"
    assert ENGINE_PROFILE_TABLE_REVISION.count("-") == 2


def test_version_is_normalised_before_lookup():
    assert engine_profile_for("  Unreal ", "V5.5.0").version == "5.5"
    assert engine_profile_for("UNITY", "2022.3").engine == "unity"
