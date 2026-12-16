"""Suíte Blender real para P4-5 (snapshot pré-export), P4-9 (prévia ortográfica), P4-11/P7-7 (turntable),
P7-1 a P7-8 (template, reveal, preset, cartão final, legendas na VSE, cenas de estresse), P7-10 (adaptador
de STT, sem motor) e P7-11 (par de vídeos por asset).

Execute com::

    blender --background --factory-startup --python tests/blender/run_suite_showcase.py

Os arquivos vão para uma pasta temporária curta (limite de 260 caracteres no Windows). Nada do projeto é
alterado: o catálogo ``docs/showcase/stress_catalog.json`` só é lido e comparado com as contagens geradas.

O script imprime ``CATALOG_ANCHOR_BLENDER_SHOWCASE_OK`` e sai com código 0 somente se todas as funcionalidades
passarem; qualquer falha lista o traceback e sai com código 1.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import json
import tempfile
import traceback
from pathlib import Path

import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "tools"))

from catalog_anchor.application.pre_export_snapshot import create_pre_export_snapshot, restore_snapshot  # noqa: E402
from catalog_anchor.application.preview_ortho import (  # noqa: E402
    OrthoView,
    collect_blender_triangles,
    render_technical_previews,
)
from catalog_anchor.application.preview_png import read_png  # noqa: E402
from catalog_anchor.application.turntable import TurntableError, render_turntable  # noqa: E402
from catalog_anchor.core.captions import parse_json_captions  # noqa: E402

import showcase  # noqa: E402

TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ca-show-"))
FEATURES: list = []
CATALOG = PROJECT_ROOT / "docs" / "showcase" / "stress_catalog.json"


def feature(function):
    FEATURES.append(function)
    return function


# --------------------------------------------------------------------------- harness

def check(condition, message):
    if not condition:
        raise AssertionError(message)


def check_equal(actual, expected, label=""):
    if actual != expected:
        raise AssertionError(f"{label}: esperado {expected!r}, obtido {actual!r}")


def scene_fingerprint():
    """Estado observável da cena: objetos, malhas, materiais, câmera, motor e caminho de saída."""
    scene = bpy.context.scene
    render = scene.render
    return {
        "objects": sorted(o.name for o in bpy.data.objects),
        "meshes": sorted((m.name, len(m.vertices)) for m in bpy.data.meshes),
        "materials": sorted(m.name for m in bpy.data.materials),
        "camera": scene.camera.name if scene.camera else None,
        "engine": render.engine,
        "resolution": (render.resolution_x, render.resolution_y, render.resolution_percentage),
        "filepath": render.filepath,
        "file_format": render.image_settings.file_format,
        "frame": scene.frame_current,
        "override": bpy.context.view_layer.material_override.name if bpy.context.view_layer.material_override else None,
    }


def cube_scene():
    """Cena de referência: o cubo padrão do Blender (malha única de 8 vértices) com câmera e luz."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    cube = bpy.data.meshes.new("Crate")
    verts = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    cube.from_pydata(verts, [], faces)
    cube.update()
    obj = bpy.data.objects.new("Crate", cube)
    bpy.context.scene.collection.objects.link(obj)
    camera_data = bpy.data.cameras.new("Cam")
    camera = bpy.data.objects.new("Cam", camera_data)
    bpy.context.scene.collection.objects.link(camera)
    bpy.context.scene.camera = camera
    light_data = bpy.data.lights.new("Sun", type="SUN")
    light = bpy.data.objects.new("Sun", light_data)
    bpy.context.scene.collection.objects.link(light)
    return obj


@feature
def ortho_previews_read_the_evaluated_mesh_and_leave_the_scene_untouched():
    crate = cube_scene()
    before = scene_fingerprint()
    triangles = collect_blender_triangles([crate])
    check_equal(len(triangles), 12, "triângulos do cubo")
    folder = TEMP_ROOT / "preview"
    entries = render_technical_previews(triangles, folder, "crate", views=["front", "top", "right"], size=128)
    check_equal([e.view for e in entries], [OrthoView.FRONT, OrthoView.TOP, OrthoView.RIGHT], "vistas")
    for entry in entries:
        image = read_png(entry.path)
        check((image.width, image.height) == (entry.width, entry.height), f"dimensões de {entry.path.name}")
        check(len(set(bytes(image.pixels))) > 1, f"PNG sem variação de cor: {entry.path.name}")
    check_equal(scene_fingerprint(), before, "a prévia não pode alterar a cena")


@feature
def turntable_renders_frames_and_closeups_and_restores_the_scene():
    crate = cube_scene()
    before = scene_fingerprint()
    folder = TEMP_ROOT / "turntable"
    result = render_turntable([crate], folder, "crate", frames=4, resolution=(128, 128), closeups=True)
    check_equal(len(result.frames), 4, "quadros")
    check_equal(len(result.closeups), 4, "close-ups")
    for path in result.frames + result.closeups:
        check(path.is_file() and path.stat().st_size > 0, f"PNG ausente: {path.name}")
        check((read_png(path).width, read_png(path).height) == (128, 128), f"resolução de {path.name}")
    check_equal(scene_fingerprint(), before, "o turntable deve restaurar a cena")


@feature
def clay_and_wireframe_overrides_render_distinct_images_and_leave_no_material_behind():
    crate = cube_scene()
    before = scene_fingerprint()
    clay = render_turntable([crate], TEMP_ROOT / "clay", "crate", frames=1, resolution=(96, 96), clay=True)
    wire = render_turntable([crate], TEMP_ROOT / "wire", "crate", frames=1, resolution=(96, 96), wireframe=True)
    check(clay.frames[0].read_bytes() != wire.frames[0].read_bytes(), "clay e wireframe devem diferir")
    check_equal(wire.engine, "BLENDER_EEVEE", "o modo wireframe usa EEVEE")
    check_equal(scene_fingerprint(), before, "overrides devem sair da cena")
    try:
        render_turntable([crate], TEMP_ROOT / "both", "crate", frames=1, clay=True, wireframe=True)
    except TurntableError as exc:
        check("não os dois" in str(exc), f"mensagem: {exc}")
    else:
        raise AssertionError("clay e wireframe juntos deveriam ser recusados")


@feature
def pair_and_reveal_videos_are_h264_aac_at_the_showcase_preset():
    crate = cube_scene()
    out = TEMP_ROOT / "video"
    scratch = TEMP_ROOT / "video_work"
    pair = showcase.run_pair(out, "crate", seconds=0.5, fps=30, resolution=(720, 1280), work=scratch)
    for key, name in (("white_model", "crate_white_model.mp4"), ("final", "crate_final.mp4")):
        probe = showcase.probe_mp4(pair[key])
        check(Path(pair[key]).name == name, f"nome do par: {Path(pair[key]).name}")
        check_equal(probe.matches_preset(), [], f"preset de {name}")
        check_equal(probe.frames, 15, f"quadros de {name}")
    engine_before = bpy.context.scene.render.engine
    reveal = showcase.run_reveal(TEMP_ROOT / "reveal", "crate", mode="wireframe", seconds=0.5, fps=30,
                                 resolution=(360, 640), engine="BLENDER_WORKBENCH", work=TEMP_ROOT / "reveal_work")
    check(Path(reveal["mp4"]).is_file(), "revelação wireframe sem MP4")
    check(showcase.probe_mp4(reveal["mp4"]).video_codec == "H.264", "codec da revelação")
    check_equal(bpy.context.scene.render.engine, engine_before, "o motor deve voltar ao original após o wireframe")
    del crate


@feature
def captions_become_text_strips_in_the_video_sequencer_with_timing():
    cube_scene()
    script = json.dumps({
        "format": "catalog-anchor-captions", "version": 1, "language": "pt-BR", "title": "Teste",
        "captions": [
            {"start_ms": 0, "end_ms": 400, "text": "Passo um"},
            {"start_ms": 500, "end_ms": 900, "text": "Passo dois"},
            {"start_ms": 5000, "end_ms": 5400, "text": "Fora do clipe"},
        ],
    })
    track = parse_json_captions(script)
    check_equal(showcase.caption_strip_frames(0, 400, 30, 15), (1, 12), "quadros da primeira legenda")
    check(showcase.caption_strip_frames(5000, 5400, 30, 15) is None, "legenda fora do clipe deve ser descartada")
    frames_dir = TEMP_ROOT / "caption_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    scene.render.resolution_x, scene.render.resolution_y = 180, 320
    scene.render.resolution_percentage = 100
    images = []
    for index in range(30):  # 30 quadros a 30 fps = 1 s: cobre as duas legendas do roteiro
        target = frames_dir / f"frame_{index + 1:04d}.png"
        scene.render.filepath = str(target)
        bpy.ops.render.render(write_still=True)
        images.append(target)
    mp4 = showcase.encode_sequence_mp4(images, TEMP_ROOT / "captions" / "captioned.mp4", fps=30,
                                       scratch=TEMP_ROOT / "captions_work", captions=track)
    sequence = bpy.context.scene.sequence_editor
    texts = sorted(s.text for s in sequence.strips_all if s.type == "TEXT")
    check_equal(texts, ["Passo dois", "Passo um"], "faixas de texto da VSE (a legenda de 5 s fica fora do clipe)")
    timed = sorted((s.frame_final_start, s.frame_final_end) for s in sequence.strips_all if s.type == "TEXT")
    # frame_final_end é exclusivo: 0-400 ms -> quadros 1..12; 500-900 ms -> quadros 16..27.
    check_equal(timed, [(1, 13), (16, 28)], "quadros das faixas de texto a 30 fps")
    check_equal(showcase.probe_mp4(mp4).matches_preset(), [], "preset do vídeo legendado")


@feature
def step_template_end_card_and_still_use_the_preset_resolution():
    before_path = bpy.data.filepath
    template = showcase.run_template(TEMP_ROOT / "template" / "showcase_step.blend")
    check(template.is_file() and template.stat().st_size > 1000, "o .blend de template não foi gravado")
    check_equal(bpy.data.filepath, before_path, "o template não pode trocar o arquivo aberto")
    names = {o.name for o in bpy.data.objects}
    check({"Template_Asset", "Template_Camera", "Template_Light"} <= names, f"objetos do template: {sorted(names)}")
    check_equal((bpy.context.scene.render.resolution_x, bpy.context.scene.render.resolution_y), (720, 1280), "preset")
    still = showcase.render_still(TEMP_ROOT / "stills" / "step_02.png", label=showcase.step_label(2, "Montar o módulo"))
    image = read_png(still)
    check_equal((image.width, image.height), (720, 1280), "resolução do passo")
    card = showcase.run_end_card(TEMP_ROOT / "stills" / "end_card.png", locale="pt_BR", cta="Veja a documentação")
    check((read_png(card).width, read_png(card).height) == (720, 1280), "resolução do cartão final")


@feature
def stress_scenes_match_the_committed_catalog():
    report = showcase.run_stress(TEMP_ROOT / "stress")
    check_equal(sorted(report["scenes"]), sorted(showcase.STRESS_SCENES), "cenas geradas")
    for kind, data in report["scenes"].items():
        check((TEMP_ROOT / "stress" / f"stress_{kind}.blend").stat().st_size > 1000, f"{kind}: .blend pequeno demais")
        check(data["objects"] >= 8 and data["triangles"] >= 100, f"{kind}: cena pequena demais: {data}")
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    for kind, data in report["scenes"].items():
        expected = catalog["scenes"][kind]
        check_equal((data["objects"], data["triangles"]), (expected["objects"], expected["triangles"]), f"catálogo {kind}")


@feature
def pre_export_snapshot_versions_and_store_work_with_real_save_copy():
    blend_dir = TEMP_ROOT / "snap" / "projeto"
    blend_dir.mkdir(parents=True, exist_ok=True)
    source = blend_dir / "crate.blend"
    cube_scene()
    bpy.ops.wm.save_as_mainfile(filepath=str(source), copy=True)
    copy_saver = lambda target: bpy.ops.wm.save_as_mainfile(filepath=str(target), copy=True)  # noqa: E731
    open_path = bpy.data.filepath
    first = create_pre_export_snapshot(source, save_copy=copy_saver)
    check(first.path.name == "crate_v001.blend" and first.path.is_file(), f"versão 1: {first.path}")
    again = create_pre_export_snapshot(source, save_copy=copy_saver)
    check(again.reused and again.path == first.path, "conteúdo idêntico deve reutilizar a versão")
    check_equal(bpy.data.filepath, open_path, "o snapshot não pode trocar o arquivo aberto")
    store_dir = TEMP_ROOT / "snap" / "store"
    stored = create_pre_export_snapshot(source, store_dir, store=True, save_copy=copy_saver)
    stored_twice = create_pre_export_snapshot(source, store_dir, store=True, save_copy=copy_saver)
    check(stored_twice.reused and stored.sha256 == stored_twice.sha256, "store deve deduplicar")
    restored = restore_snapshot(store_dir, "crate", stored.version, TEMP_ROOT / "snap" / "restaurado.blend")
    check(restored.is_file() and restored.stat().st_size == stored.size_bytes, "restauração do store")


def run_all():
    failures = []
    for function in FEATURES:
        name = function.__name__
        try:
            function()
            print(f"OK   {name}")
        except Exception:  # noqa: BLE001 - a suíte lista todas as falhas, não só a primeira
            failures.append(name)
            print(f"FAIL {name}\n{traceback.format_exc()}")
    return failures


if __name__ == "__main__":
    failed = run_all()
    if failed:
        print(f"CATALOG_ANCHOR_BLENDER_SHOWCASE_FAILED: {', '.join(failed)}")
        sys.exit(1)
    print("CATALOG_ANCHOR_BLENDER_SHOWCASE_OK")
    sys.exit(0)
