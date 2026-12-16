"""P4-11 e P7-7: planejamento puro do turntable e dos close-ups (sem Blender) e anexo ao manifesto."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import pytest

from catalog_anchor.application.turntable import (
    CLOSEUP_NAMES,
    Bounds,
    TurntableError,
    TurntableResult,
    attach_turntable,
    bounds_from_points,
    camera_distance,
    plan_closeups,
    plan_turntable,
    turntable_artifact,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "fixtures" / "manifest_v31_crate_expected.json"
BOX = Bounds((-1.0, -0.5, 0.0), (1.0, 0.5, 2.0))


def _dist(a, b):
    return math.dist(a, b)


def test_bounds_cover_all_points_and_expose_center_and_radius():
    bounds = bounds_from_points([(0, 0, 0), (2, 4, -6), (1, 1, 1)])
    assert bounds.minimum == (0.0, 0.0, -6.0)
    assert bounds.maximum == (2.0, 4.0, 1.0)
    assert bounds.center == (1.0, 2.0, -2.5)
    expected = math.sqrt(4 + 16 + 49) / 2.0
    assert bounds.radius == pytest.approx(expected)


def test_bounds_refuse_empty_and_non_finite_points():
    with pytest.raises(TurntableError, match="Nenhum ponto"):
        bounds_from_points([])
    with pytest.raises(TurntableError, match="Ponto inválido"):
        bounds_from_points([(0, 0, math.nan)])
    with pytest.raises(TurntableError, match="Ponto inválido"):
        bounds_from_points([(0, 0)])


def test_camera_distance_grows_with_radius_and_validates_fov_and_margin():
    near = camera_distance(1.0, 35.0)
    far = camera_distance(2.0, 35.0)
    assert far == pytest.approx(2 * near)
    assert near > 1.0  # a esfera precisa caber no campo de visão
    with pytest.raises(TurntableError, match="campo de visão"):
        camera_distance(1.0, 4.0)
    with pytest.raises(TurntableError, match="folga"):
        camera_distance(1.0, 35.0, margin=0.5)


def test_turntable_orbit_is_a_full_circle_at_constant_distance_and_height():
    frames = 12
    shots = plan_turntable(BOX, frames=frames, elevation_deg=15.0)
    assert [shot.name for shot in shots] == [f"{index:03d}" for index in range(1, frames + 1)]
    distance = camera_distance(BOX.radius, 35.0)
    cx, cy, cz = BOX.center
    radii = {round(math.hypot(s.location[0] - cx, s.location[1] - cy), 9) for s in shots}
    assert len(radii) == 1
    assert radii.pop() == pytest.approx(distance * math.cos(math.radians(15.0)))
    heights = {round(s.location[2] - cz, 9) for s in shots}
    assert heights == {round(distance * math.sin(math.radians(15.0)), 9)}
    for shot in shots:
        assert shot.target == BOX.center
    # Quadro 1 começa em azimute 0 (eixo +X) e os quadros se espaçam de 360/N graus.
    assert shots[0].location[0] > cx and abs(shots[0].location[1] - cy) < 1e-9
    step = math.atan2(shots[1].location[1] - cy, shots[1].location[0] - cx)
    assert step == pytest.approx(2 * math.pi / frames)


@pytest.mark.parametrize("bad", [0, 721, True, 1.5])
def test_turntable_rejects_invalid_frame_counts(bad):
    with pytest.raises(TurntableError, match="quadros"):
        plan_turntable(BOX, frames=bad)  # type: ignore[arg-type]


def test_turntable_rejects_extreme_elevation():
    with pytest.raises(TurntableError, match="elevação"):
        plan_turntable(BOX, elevation_deg=90.0)


def test_closeups_use_the_four_corners_with_stable_names_and_targets_inside_the_box():
    shots = plan_closeups(BOX)
    assert tuple(shot.name for shot in shots) == CLOSEUP_NAMES
    assert len(CLOSEUP_NAMES) == 4
    for shot in shots:
        tx, ty, tz = shot.target
        assert BOX.minimum[0] <= tx <= BOX.maximum[0]
        assert BOX.minimum[1] <= ty <= BOX.maximum[1]
        assert tz == pytest.approx(BOX.center[2])
        # A câmera fica acima do alvo (elevação de 20 graus).
        assert shot.location[2] > shot.target[2]
    with pytest.raises(TurntableError, match="folga"):
        plan_closeups(BOX, margin=0.0)


def test_closeup_cameras_face_different_quadrants():
    shots = {shot.name: shot for shot in plan_closeups(BOX)}
    front_left = shots["corner_front_left"]
    back_right = shots["corner_back_right"]
    assert front_left.location[0] < back_right.location[0]
    assert front_left.location[1] < back_right.location[1]


def test_turntable_artifact_uses_names_relative_to_the_manifest_folder(tmp_path):
    frames = [tmp_path / "crate_turntable_001.png", tmp_path / "crate_turntable_002.png"]
    closeups = [tmp_path / "crate_closeup_corner_front_left.png"]
    result = TurntableResult(frames=tuple(frames), closeups=tuple(closeups))
    block = turntable_artifact(result, tmp_path)
    assert block == {
        "frames": 2,
        "files": ["crate_turntable_001.png", "crate_turntable_002.png"],
        "closeups": ["crate_closeup_corner_front_left.png"],
    }
    outside = turntable_artifact(TurntableResult(frames=(Path("/elsewhere/a.png"),)), tmp_path / "pasta")
    assert outside["files"] == ["a.png"]


def test_attach_turntable_records_the_block_and_keeps_manifest_content(tmp_path):
    manifest = tmp_path / "crate.json"
    shutil.copy(MANIFEST, manifest)
    before = json.loads(MANIFEST.read_text(encoding="utf-8"))
    result = TurntableResult(frames=(tmp_path / "crate_turntable_001.png",), closeups=())
    attach_turntable(manifest, result)
    after = json.loads(manifest.read_text(encoding="utf-8"))
    assert after["artifacts"]["turntable"]["files"] == ["crate_turntable_001.png"]
    assert after["asset"] == before["asset"]
    assert after["meshes"] == before["meshes"]


def test_render_options_are_validated_before_any_blender_call():
    # Sem bpy disponível, as validações de opção rodam antes do import tardio do render.
    from catalog_anchor.application.turntable import _validate_render_options

    with pytest.raises(TurntableError, match="Resolução inválida"):
        _validate_render_options(4, (8, 512), "BLENDER_WORKBENCH")
    with pytest.raises(TurntableError, match="não permitido"):
        _validate_render_options(4, (512, 512), "BLENDER_CYCLES")
    _validate_render_options(4, (512, 512), "BLENDER_EEVEE")
