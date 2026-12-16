"""P4-9: prévia técnica ortográfica (rasterizador puro, PNG e anexo ao manifesto)."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from catalog_anchor.application.preview_manifest import ManifestAttachError, attach_artifacts
from catalog_anchor.application.preview_ortho import (
    DEFAULT_SIZE,
    OrthoView,
    PreviewEntry,
    PreviewError,
    attach_previews,
    parse_views,
    rasterize_triangles,
    render_technical_previews,
)
from catalog_anchor.application.preview_png import PngError, decode_png, encode_png, png_dimensions, read_png, write_png

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "fixtures" / "manifest_v31_crate_expected.json"

# Cubo unitário com 12 triângulos (duas faces por eixo), fora de ordem para provar que a ordem não importa.
CUBE = [
    ((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 0, 0), (1, 1, 0), (0, 1, 0)),
    ((0, 0, 1), (1, 1, 1), (1, 0, 1)), ((0, 0, 1), (0, 1, 1), (1, 1, 1)),
    ((0, 0, 0), (0, 0, 1), (1, 0, 1)), ((0, 0, 0), (1, 0, 1), (1, 0, 0)),
    ((0, 1, 0), (1, 1, 1), (0, 1, 1)), ((0, 1, 0), (1, 1, 0), (1, 1, 1)),
    ((0, 0, 0), (0, 1, 1), (0, 0, 1)), ((0, 0, 0), (0, 1, 0), (0, 1, 1)),
    ((1, 0, 0), (1, 0, 1), (1, 1, 1)), ((1, 0, 0), (1, 1, 1), (1, 1, 0)),
]


def _pixel(raster, x: int, y: int) -> tuple[int, int, int]:
    index = (y * raster.width + x) * 3
    return tuple(raster.pixels[index:index + 3])


def test_default_views_and_order_and_duplicates_are_handled():
    assert parse_views(None) == (OrthoView.FRONT, OrthoView.RIGHT, OrthoView.TOP)
    assert parse_views(["TOP", "top", OrthoView.FRONT]) == (OrthoView.TOP, OrthoView.FRONT)


def test_unknown_or_empty_views_are_actionable_errors():
    with pytest.raises(PreviewError, match="Vista desconhecida: 'diagonal'"):
        parse_views(["diagonal"])
    with pytest.raises(PreviewError, match="pelo menos uma"):
        parse_views([])


def _box(lo, hi):
    """12 triângulos de uma caixa alinhada aos eixos (faces em pares)."""
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    p = {
        "000": (x0, y0, z0), "100": (x1, y0, z0), "010": (x0, y1, z0), "110": (x1, y1, z0),
        "001": (x0, y0, z1), "101": (x1, y0, z1), "011": (x0, y1, z1), "111": (x1, y1, z1),
    }
    quads = [
        ("000", "100", "110", "010"), ("001", "011", "111", "101"),  # z = baixo / cima
        ("000", "001", "101", "100"), ("010", "110", "111", "011"),  # y = frente / trás
        ("000", "010", "011", "001"), ("100", "101", "111", "110"),  # x = esquerda / direita
    ]
    triangles = []
    for a, b, c, d in quads:
        triangles.append((p[a], p[b], p[c]))
        triangles.append((p[a], p[c], p[d]))
    return triangles


def test_cube_front_view_is_square_with_background_corners_and_shaded_centre():
    raster = rasterize_triangles(CUBE, OrthoView.FRONT, size=128)
    assert (raster.width, raster.height) == (128, 128)
    # Só as faces paralelas ao plano da vista projetam área; as outras são degeneradas e puladas.
    assert raster.triangles_drawn == 4
    assert raster.triangles_skipped == 8
    assert _pixel(raster, 0, 0) == (236, 238, 241)  # canto: fundo
    assert _pixel(raster, 64, 64) != (236, 238, 241)  # centro: malha


def test_depth_buffer_keeps_the_nearest_surface_regardless_of_draw_order():
    # Vista FRONT: o observador fica em -Y. ``near`` está em Y=0 e ``far`` em Y=3, sobre o mesmo recorte
    # (x, z) em (0,0),(1,0),(0,1). ``far`` é inclinado, então sombreia com outra cor se for desenhado.
    near = ((0, 0.0, 0), (1, 0.0, 0), (0, 0.0, 1))
    far = ((0, 3.0, 0), (1, 3.0, 0), (0, 4.0, 1))
    only_near = rasterize_triangles([near], OrthoView.FRONT, size=64).pixels
    only_far = rasterize_triangles([far], OrthoView.FRONT, size=64).pixels
    assert only_far != only_near, "a cor do plano inclinado deve diferir para o teste ser significativo"
    assert rasterize_triangles([near, far], OrthoView.FRONT, size=64).pixels == only_near
    assert rasterize_triangles([far, near], OrthoView.FRONT, size=64).pixels == only_near


def test_views_follow_the_declared_axes_for_a_tall_box():
    # Caixa 1 (X) x 1 (Y) x 3 (Z): a vista frontal (X,Z) é alta; a superior (X,Y) é quadrada.
    tall = _box((0, 0, 0), (1, 1, 3))
    front = rasterize_triangles(tall, OrthoView.FRONT, size=120)
    top = rasterize_triangles(tall, OrthoView.TOP, size=120)
    right = rasterize_triangles(tall, OrthoView.RIGHT, size=120)
    assert front.height > front.width
    assert (top.width, top.height) == (120, 120)
    assert right.height > right.width  # a vista lateral (Y,Z) também é alta
    assert top.pixels != front.pixels


def test_limits_and_empty_inputs_are_refused_with_guidance():
    with pytest.raises(PreviewError, match="limite da prévia é 5"):
        rasterize_triangles(CUBE, OrthoView.FRONT, size=64, max_triangles=5)
    with pytest.raises(PreviewError, match="Nenhum triângulo para desenhar"):
        rasterize_triangles([], OrthoView.FRONT, size=64)
    degenerate = [((0, 0, 0), (1, 0, 0), (2, 0, 0))]
    with pytest.raises(PreviewError, match="todos degenerados"):
        rasterize_triangles(degenerate, OrthoView.FRONT, size=64)
    for bad_size in (63, 2049, True, 64.0):
        with pytest.raises(PreviewError, match="tamanho da prévia"):
            rasterize_triangles(CUBE, OrthoView.FRONT, size=bad_size)  # type: ignore[arg-type]


def test_non_square_models_keep_their_proportion():
    tall = [((0, 0, 0), (1, 0, 0), (0, 0, 4)), ((0, 0, 4), (1, 0, 0), (1, 0, 4))]  # 1 x 4 em X/Z
    raster = rasterize_triangles(tall, OrthoView.FRONT, size=DEFAULT_SIZE)
    assert raster.height == DEFAULT_SIZE and raster.width < raster.height


def test_png_round_trip_and_dimension_probe():
    pixels = bytes([10, 20, 30] * 4 * 2)
    encoded = encode_png(4, 2, pixels)
    assert encoded.startswith(b"\x89PNG\r\n\x1a\n")
    assert png_dimensions(encoded) == (4, 2)
    image = decode_png(encoded)
    assert (image.width, image.height) == (4, 2)
    assert bytes(image.pixels) == pixels
    with pytest.raises(PngError):
        decode_png(b"nao-e-png")


def test_write_png_and_read_png_agree(tmp_path):
    path = write_png(tmp_path / "x.png", 3, 3, bytes(range(27)))
    image = read_png(path)
    assert (image.width, image.height) == (3, 3)
    assert bytes(image.pixels) == bytes(range(27))


def test_render_technical_previews_writes_one_png_per_view_with_matching_hash(tmp_path):
    entries = render_technical_previews(CUBE, tmp_path, "crate", views=["front", "top"], size=96)
    assert [entry.view for entry in entries] == [OrthoView.FRONT, OrthoView.TOP]
    for entry in entries:
        assert entry.path.name.startswith("crate.preview.") and entry.path.suffix == ".png"
        data = entry.path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry.sha256
        assert png_dimensions(data) == (entry.width, entry.height)
    # Em cada vista, só as 4 faces paralelas ao plano da imagem são desenhadas.
    assert [entry.triangles for entry in entries] == [4, 4]


def test_render_technical_previews_rejects_path_like_basenames(tmp_path):
    with pytest.raises(PreviewError, match="Nome base inválido"):
        render_technical_previews(CUBE, tmp_path, "../fora", size=64)


def test_attach_previews_records_relative_names_and_keeps_other_manifest_keys(tmp_path):
    manifest = tmp_path / "crate.manifest.json"
    shutil.copy(MANIFEST, manifest)
    entries = render_technical_previews(CUBE, tmp_path, "crate", views=["front"], size=64)
    attach_previews(manifest, entries)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["asset"] == json.loads(MANIFEST.read_text(encoding="utf-8"))["asset"]
    previews = data["artifacts"]["previews"]
    assert previews[0]["path"] == "crate.preview.front.png"
    assert previews[0]["kind"] == "technical_ortho"
    assert previews[0]["sha256"] == entries[0].sha256


def test_attach_previews_refuses_empty_lists_and_unknown_artifacts(tmp_path):
    manifest = tmp_path / "m.json"
    shutil.copy(MANIFEST, manifest)
    with pytest.raises(PreviewError, match="Nenhuma prévia"):
        attach_previews(manifest, [])
    with pytest.raises(ManifestAttachError, match="Artefato desconhecido"):
        attach_artifacts(manifest, {"outra_coisa": []})


def test_preview_entry_uses_name_only_when_outside_manifest_folder(tmp_path):
    outside = PreviewEntry(
        view=OrthoView.LEFT, path=(tmp_path / "x" / "y.png").resolve(), sha256="0" * 64, width=8, height=8, triangles=1,
    )
    block = outside.manifest_entry(tmp_path / "other")
    assert block["path"] == "y.png"
    assert block["view"] == "left"
