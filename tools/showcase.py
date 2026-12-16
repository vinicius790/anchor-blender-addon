#!/usr/bin/env python3
"""Showcase do Catalog Anchor (F7): presets de vídeo, legendas, rótulos de passo, reveal e turntable.

Comandos sem Blender (somente biblioteca padrão e ``catalog_anchor.core``)::

    python tools/showcase.py preset
    python tools/showcase.py probe <arquivo.mp4> [...]
    python tools/showcase.py captions <roteiro.json> --output-dir <pasta> --basename <nome>
    python tools/showcase.py step-label <N> "<título>" [--locale pt_BR|en_US]
    python tools/showcase.py transcribe <audio.wav> --output-dir <pasta> --basename <nome> [--engine whisper]

Comandos que renderizam com o Blender real (``bpy``), executados dentro do Blender::

    blender --background --factory-startup --python tools/showcase.py -- reveal --output <pasta> --basename <nome> [--mode clay|wireframe]
    blender --background --factory-startup --python tools/showcase.py -- pair --output <pasta> --basename <nome>
    blender --background --factory-startup --python tools/showcase.py -- turntable --output <pasta> --basename <nome>
    blender --background --factory-startup --python tools/showcase.py -- still --output <arquivo.png> --label "Passo 1 – Título"
    blender --background --factory-startup --python tools/showcase.py -- template --output <arquivo.blend>
    blender --background --factory-startup --python tools/showcase.py -- end-card --output <arquivo.png> [--locale pt_BR]
    blender --background --factory-startup --python tools/showcase.py -- stress --output <pasta>

Entregas (P7-1 a P7-8, P7-10, P7-11): preset 720x1280 / 30 fps / H.264 + AAC; revelação "clay" ou "wireframe" -> render
por máscara (VSE, transição WIPE); par de vídeos de 8 s "white model" e final por asset; legendas SRT/JSON
com o validador de ``core.captions`` e, no vídeo, como faixas de texto da VSE; rótulo "Passo N – título", template
de cena e overlay de texto na câmera; cartão final; turntable e close-ups (``application.turntable``); quatro
cenas de estresse procedurais (sci-fi, estação, ruína, arcos paramétricos). Tudo usa o FFmpeg embutido no Blender:
nenhuma ferramenta externa. A transcrição (P7-10) é um adaptador para um STT local (``whisper``): este ambiente
não tem esse modelo, então o comando informa a ausência e não executa a transcrição.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from catalog_anchor.core.captions import (  # noqa: E402
    CAPTIONS_JSON_FORMAT,
    CaptionError,
    CaptionPolicy,
    CaptionTrack,
    ms_to_frame,
    parse_json_captions,
    to_json_captions,
    to_srt,
    validate_captions,
)

PRESET_NAME = "showcase_vertical_720x1280_30"
PRESET: dict[str, Any] = {
    "name": PRESET_NAME,
    "width": 720,
    "height": 1280,
    "fps": 30,
    "fps_base": 1.0,
    "container": "MPEG4",
    "video_codec": "H264",
    "audio_codec": "AAC",
    "audio_sample_rate": 44100,
    "constant_rate_factor": "MEDIUM",
    "ffmpeg_preset": "GOOD",
}
ASSET_SECONDS = 8
MAX_STEP_NUMBER = 99
MAX_TITLE_CHARS = 80
_CONTROL = frozenset(chr(code) for code in range(32)) | {chr(127)}
STEP_WORD = {"pt_BR": "Passo", "en_US": "Step"}
END_CARD_LABELS = {"pt_BR": ("Catalog Anchor", "Exportação verificada para engines"), "en_US": ("Catalog Anchor", "Verified exports for game engines")}
SUPPORTED_LOCALES = tuple(STEP_WORD)


class ShowcaseError(ValueError):
    """Entrada inválida ou resultado de vídeo fora do preset."""


# --------------------------------------------------------------------------- preset e vídeo (puro)


def preset_summary(preset: dict[str, Any] = PRESET) -> dict[str, Any]:
    """Preset validado com a duração de um asset (8 s) e o número de quadros correspondente."""
    validate_preset(preset)
    return {**preset, "asset_seconds": ASSET_SECONDS, "asset_frames": ASSET_SECONDS * int(preset["fps"])}


def validate_preset(preset: dict[str, Any]) -> None:
    """Confere os campos do preset de vídeo.

    Raises:
        ShowcaseError: Dimensões, fps ou codecs fora do que o preset documenta.
    """
    if (preset.get("width"), preset.get("height")) != (720, 1280):
        raise ShowcaseError("O preset de showcase é 720x1280 (9:16).")
    if preset.get("fps") not in (24, 25, 30, 60):
        raise ShowcaseError(f"fps do showcase inválido: {preset.get('fps')!r}; use 24, 25, 30 ou 60.")
    if preset.get("video_codec") != "H264" or preset.get("audio_codec") != "AAC" or preset.get("container") != "MPEG4":
        raise ShowcaseError("O preset exige contêiner MPEG4 com H.264 e AAC.")


@dataclass(frozen=True)
class Mp4Probe:
    """Metadados lidos das caixas do MP4 (sem decodificar o vídeo)."""

    width: int
    height: int
    fps: float
    frames: int
    duration_s: float
    video_codec: str
    audio_codec: str | None
    tracks: tuple[str, ...] = field(default_factory=tuple)

    def matches_preset(self, preset: dict[str, Any] = PRESET) -> list[str]:
        """Lista de divergências em relação ao preset; vazia quando conforme."""
        problems: list[str] = []
        if (self.width, self.height) != (preset["width"], preset["height"]):
            problems.append(f"dimensões {self.width}x{self.height} != {preset['width']}x{preset['height']}")
        if abs(self.fps - float(preset["fps"])) > 0.01:
            problems.append(f"fps {self.fps:.3f} != {preset['fps']}")
        if self.video_codec != "H.264":
            problems.append(f"vídeo {self.video_codec} != H.264")
        if self.audio_codec != "AAC":
            problems.append(f"áudio {self.audio_codec or 'ausente'} != AAC")
        return problems


_CODECS = {"avc1": "H.264", "avc3": "H.264", "hvc1": "H.265", "hev1": "H.265", "av01": "AV1", "mp4a": "AAC"}


def _boxes(data: bytes, start: int, end: int):
    offset = start
    while offset + 8 <= end:
        size, kind = struct.unpack(">I4s", data[offset:offset + 8])
        header = 8
        if size == 1:
            if offset + 16 > end:
                break
            (size,) = struct.unpack(">Q", data[offset + 8:offset + 16])
            header = 16
        elif size == 0:
            size = end - offset
        if size < header or offset + size > end:
            raise ShowcaseError(f"Caixa MP4 '{kind.decode('latin-1')}' inconsistente em {offset}.")
        yield kind.decode("latin-1"), offset + header, offset + size
        offset += size


def _child(data: bytes, start: int, end: int, kind: str) -> tuple[int, int] | None:
    for name, body_start, body_end in _boxes(data, start, end):
        if name == kind:
            return body_start, body_end
    return None


def probe_mp4(path: str | Path) -> Mp4Probe:
    """Lê dimensões, fps, duração e codecs de um MP4 pelas caixas ``moov``/``trak``.

    Raises:
        ShowcaseError: Arquivo ausente, não MP4 ou caixas inconsistentes.
    """
    target = Path(path)
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise ShowcaseError(f"Não foi possível ler '{target}': {exc}.") from exc
    try:
        moov = _child(data, 0, len(data), "moov")
        if moov is None:
            raise ShowcaseError(f"'{target.name}' não tem a caixa moov: MP4 incompleto ou não é MP4.")
        video: dict[str, Any] | None = None
        audio_codec: str | None = None
        tracks: list[str] = []
        for name, start, end in _boxes(data, *moov):
            if name != "trak":
                continue
            mdia = _child(data, start, end, "mdia")
            if mdia is None:
                continue
            handler = _child(data, *mdia, "hdlr")
            kind = data[handler[0] + 8:handler[0] + 12].decode("latin-1") if handler else ""
            mdhd = _child(data, *mdia, "mdhd")
            version = data[mdhd[0]] if mdhd else 0
            timescale = duration = 0
            if mdhd:
                if version == 1:
                    timescale, duration = struct.unpack(">IQ", data[mdhd[0] + 20:mdhd[0] + 32])
                else:
                    timescale, duration = struct.unpack(">II", data[mdhd[0] + 12:mdhd[0] + 20])
            minf = _child(data, *mdia, "minf")
            stbl = _child(data, *minf, "stbl") if minf else None
            stsd = _child(data, *stbl, "stsd") if stbl else None
            codec_fourcc = ""
            entry_start = None
            if stsd:
                first = next(_boxes(data, stsd[0] + 8, stsd[1]), None)
                if first:
                    codec_fourcc = data[first[1] - 4:first[1]].decode("latin-1")
                    entry_start = first[1]
            label = _CODECS.get(codec_fourcc, codec_fourcc or "?")
            tracks.append(f"{kind or '?'}:{label}")
            if kind == "vide" and video is None:
                width = height = 0
                if entry_start is not None:
                    width, height = struct.unpack(">HH", data[entry_start + 24:entry_start + 28])
                stts = _child(data, *stbl, "stts") if stbl else None
                frames = 0
                deltas: dict[int, int] = {}
                if stts:
                    (count,) = struct.unpack(">I", data[stts[0] + 4:stts[0] + 8])
                    for index in range(count):
                        samples, delta = struct.unpack(">II", data[stts[0] + 8 + index * 8:stts[0] + 16 + index * 8])
                        frames += samples
                        deltas[delta] = deltas.get(delta, 0) + samples
                delta = max(deltas, key=deltas.get) if deltas else 0
                fps = timescale / delta if delta else 0.0
                duration_s = duration / timescale if timescale else 0.0
                video = {"width": width, "height": height, "fps": fps, "frames": frames, "duration": duration_s, "codec": label}
            elif kind == "soun" and audio_codec is None:
                audio_codec = label
        if video is None:
            raise ShowcaseError(f"'{target.name}' não tem trilha de vídeo.")
    except (struct.error, IndexError) as exc:
        raise ShowcaseError(f"'{target.name}' está truncado ou corrompido: {exc}.") from exc
    return Mp4Probe(
        width=int(video["width"]), height=int(video["height"]), fps=float(video["fps"]), frames=int(video["frames"]),
        duration_s=float(video["duration"]), video_codec=str(video["codec"]), audio_codec=audio_codec, tracks=tuple(tracks),
    )


# --------------------------------------------------------------------------- legendas e rótulos (puro)


def build_caption_files(script: str, output_dir: str | Path, basename: str, *, policy: CaptionPolicy | None = None) -> dict[str, Any]:
    """Valida o roteiro de legendas (formato ``catalog-anchor-captions``) e grava SRT e JSON normalizados.

    Returns:
        Relatório com os caminhos gravados, contagem de legendas e issues do validador.

    Raises:
        ShowcaseError: Roteiro inválido, nome base inseguro, política inválida ou validação reprovada.
    """
    if not basename or any(sep in basename for sep in ("/", "\\", "\x00")):
        raise ShowcaseError(f"Nome base inválido: {basename!r}.")
    try:
        track = parse_json_captions(script)
    except CaptionError as exc:
        raise ShowcaseError(f"Roteiro de legendas inválido: {exc}") from exc
    report = validate_captions(track, policy or CaptionPolicy())
    if not report.ok:
        codes = ", ".join(sorted({issue.code for issue in report.errors}))
        raise ShowcaseError(f"Legendas reprovadas pelo validador ({codes}); corrija o roteiro e gere de novo.")
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    srt_path = folder / f"{basename}.srt"
    json_path = folder / f"{basename}.captions.json"
    srt_path.write_text(to_srt(track), encoding="utf-8", newline="\n")
    json_path.write_text(to_json_captions(track) + "\n", encoding="utf-8", newline="\n")
    return {
        "srt": str(srt_path),
        "json": str(json_path),
        "captions": len(track.captions),
        "warnings": len(report.warnings),
        "issues": [issue.to_dict() for issue in report.sorted_issues()],
    }


def step_label(number: int, title: str, locale: str = "pt_BR") -> str:
    """Rótulo do template de tutorial, por exemplo ``Passo 2 – Montar o módulo``.

    Raises:
        ShowcaseError: Número fora de 1..99, título vazio/longo/com controles, ou idioma não suportado.
    """
    if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= MAX_STEP_NUMBER:
        raise ShowcaseError(f"O número do passo deve estar entre 1 e {MAX_STEP_NUMBER}; recebido: {number!r}.")
    if locale not in STEP_WORD:
        raise ShowcaseError(f"Idioma de rótulo não suportado: {locale!r}; use {', '.join(SUPPORTED_LOCALES)}.")
    clean = " ".join(str(title).split())
    if not clean:
        raise ShowcaseError("O título do passo não pode ser vazio.")
    if len(clean) > MAX_TITLE_CHARS:
        raise ShowcaseError(f"O título do passo excede {MAX_TITLE_CHARS} caracteres.")
    if any(char in _CONTROL for char in clean):
        raise ShowcaseError("O título do passo contém caracteres de controle.")
    return f"{STEP_WORD[locale]} {number} – {clean}"


def end_card_lines(locale: str = "pt_BR", *, cta: str | None = None) -> tuple[str, ...]:
    """Linhas do cartão final padronizado (P7-5): marca, subtítulo e chamada opcional (sem dados pessoais)."""
    if locale not in END_CARD_LABELS:
        raise ShowcaseError(f"Idioma do cartão final não suportado: {locale!r}.")
    brand, subtitle = END_CARD_LABELS[locale]
    lines = [brand, subtitle]
    if cta:
        clean = " ".join(str(cta).split())
        if not clean or len(clean) > MAX_TITLE_CHARS or any(char in _CONTROL for char in clean):
            raise ShowcaseError("A chamada do cartão final deve ser um texto curto e sem controles.")
        lines.append(clean)
    return tuple(lines)


def write_silence_wav(path: str | Path, seconds: float, sample_rate: int = 44100) -> Path:
    """Grava um WAV mono de silêncio (trilha AAC silenciosa do preset). Puro, com ``wave``.

    Raises:
        ShowcaseError: Duração não positiva.
    """
    if seconds <= 0 or not math.isfinite(seconds):
        raise ShowcaseError(f"A duração do áudio silencioso deve ser positiva; recebido: {seconds}.")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    frames = int(math.ceil(seconds * sample_rate))
    with wave.open(str(target), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(sample_rate)
        stream.writeframes(b"\x00\x00" * frames)
    return target


def plan_pair_names(asset: str) -> dict[str, str]:
    """Nomes dos dois vídeos de 8 s por asset (P7-11): ``white_model`` (clay) e ``final``.

    Raises:
        ShowcaseError: Nome de asset com separadores ou caracteres de controle.
    """
    if not asset or any(sep in asset for sep in ("/", "\\", "\x00")) or any(char in _CONTROL for char in asset):
        raise ShowcaseError(f"Nome de asset inválido para o par de vídeos: {asset!r}.")
    return {"white_model": f"{asset}_white_model.mp4", "final": f"{asset}_final.mp4"}


# --------------------------------------------------------------------------- Blender (bpy tardio)


def apply_showcase_preset(scene: Any, preset: dict[str, Any] = PRESET) -> None:
    """Aplica resolução, fps e codecs do preset à cena (sem render)."""
    validate_preset(preset)
    render = scene.render
    render.resolution_x = int(preset["width"])
    render.resolution_y = int(preset["height"])
    render.resolution_percentage = 100
    render.fps = int(preset["fps"])
    render.fps_base = float(preset["fps_base"])
    settings = render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "VIDEO"
    settings.file_format = "FFMPEG"
    ffmpeg = render.ffmpeg
    ffmpeg.format = preset["container"]
    ffmpeg.codec = preset["video_codec"]
    ffmpeg.audio_codec = preset["audio_codec"]
    ffmpeg.constant_rate_factor = preset["constant_rate_factor"]
    ffmpeg.ffmpeg_preset = preset["ffmpeg_preset"]


def encode_sequence_mp4(
    frames: Sequence[str | Path],
    output: str | Path,
    *,
    fps: int = PRESET["fps"],
    reveal_with: Sequence[str | Path] | None = None,
    wipe_direction: str = "SINGLE",
    scratch: str | Path,
    preset: dict[str, Any] = PRESET,
    captions: CaptionTrack | None = None,
) -> Path:
    """Monta a sequência (e, opcionalmente, a revelação por WIPE e as legendas) na VSE e grava o MP4 H.264 + AAC.

    Args:
        frames: PNGs na ordem de reprodução (primeiro é o quadro 1).
        output: Arquivo ``.mp4`` de saída.
        fps: Quadros por segundo.
        reveal_with: PNGs da segunda sequência; quando dada, um WIPE percorre da primeira para a segunda.
        wipe_direction: ``transition_type`` do efeito WIPE (ex.: ``SINGLE``, ``DOUBLE``, ``IRIS``).
        scratch: Pasta para o WAV silencioso e arquivos auxiliares.
        preset: Preset de vídeo (resolução e codecs).
        captions: Legendas temporizadas (P7-6) desenhadas como faixas de texto da VSE, no canal 5.

    Returns:
        Caminho do MP4 gravado.

    Raises:
        ShowcaseError: Sequências vazias ou de tamanhos diferentes.
    """
    import bpy  # importação tardia: apenas dentro do Blender

    if not frames:
        raise ShowcaseError("A sequência de quadros está vazia.")
    if reveal_with is not None and len(reveal_with) != len(frames):
        raise ShowcaseError("As duas sequências da revelação precisam do mesmo número de quadros.")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    apply_showcase_preset(scene, preset)
    scene.render.fps = int(fps)
    count = len(frames)
    scene.frame_start = 1
    scene.frame_end = count
    scene.render.use_sequencer = True
    # Com a extensão no caminho, o Blender grava exatamente <output>; sem ela ele acrescenta o intervalo de quadros.
    scene.render.filepath = str(Path(output))
    sequence = scene.sequence_editor_create()
    for strip in list(sequence.strips_all):
        sequence.strips.remove(strip)
    base = _image_strip(sequence, "seq_a", frames, channel=1)
    if reveal_with is not None:
        second = _image_strip(sequence, "seq_b", reveal_with, channel=2)
        # A fração do WIPE sobe de 0 a 1 ao longo do clipe: a segunda sequência aparece por máscara.
        wipe = sequence.strips.new_effect(name="reveal", type="WIPE", channel=3, frame_start=1, length=count,
                                          input1=base, input2=second)
        wipe.transition_type = wipe_direction
        wipe.effect_fader = 0.0
        wipe.keyframe_insert(data_path="effect_fader", frame=1)
        wipe.effect_fader = 1.0
        wipe.keyframe_insert(data_path="effect_fader", frame=count)
    if captions is not None:
        add_caption_strips(sequence, captions, fps=fps, last_frame=count)
    audio = write_silence_wav(Path(scratch) / f"{Path(output).stem}_silence.wav", count / float(fps) + 0.05)
    sequence.strips.new_sound(name="silence", filepath=str(audio), channel=8, frame_start=1)
    scene.render.image_settings.file_format = "FFMPEG"
    bpy.ops.render.render(animation=True)
    return Path(output)


def _image_strip(sequence: Any, name: str, frames: Sequence[str | Path], *, channel: int):
    first = Path(frames[0])
    strip = sequence.strips.new_image(name=name, filepath=str(first), channel=channel, frame_start=1)
    strip.directory = str(first.parent)
    for extra in frames[1:]:
        strip.elements.append(Path(extra).name)
    return strip


def caption_strip_frames(caption_start_ms: int, caption_end_ms: int, fps: int, last_frame: int) -> tuple[int, int] | None:
    """Quadros (1-based, inclusivos) de uma legenda na VSE, limitados ao clipe; ``None`` se cai fora dele.

    O quadro 1 do clipe corresponde a 0 ms. A legenda termina no quadro anterior ao instante de fim.
    """
    start = 1 + ms_to_frame(max(0, caption_start_ms), fps)
    end = min(last_frame, ms_to_frame(max(0, caption_end_ms), fps))
    if start > last_frame or end < start:
        return None
    return start, end


def add_caption_strips(sequence: Any, track: CaptionTrack, *, fps: int, last_frame: int, channel: int = 5) -> int:
    """Cria uma faixa de texto da VSE por legenda (P7-6). Retorna quantas faixas foram criadas.

    Raises:
        ShowcaseError: Taxa de quadros inválida ou legenda sem texto.
    """
    if fps <= 0:
        raise ShowcaseError(f"A taxa de quadros das legendas deve ser positiva; recebido: {fps}.")
    created = 0
    for index, caption in enumerate(track.sorted().captions):
        if not caption.text.strip():
            raise ShowcaseError(f"A legenda {index + 1} não tem texto.")
        span = caption_strip_frames(caption.start_ms, caption.end_ms, fps, last_frame)
        if span is None:
            continue
        start, end = span
        strip = sequence.strips.new_effect(name=f"caption_{index + 1:03d}", type="TEXT", channel=channel,
                                           frame_start=start, length=end - start + 1)
        strip.text = caption.text
        strip.font_size = CAPTION_FONT_SIZE
        strip.location = (0.5, CAPTION_BOTTOM)
        strip.alignment_x = "CENTER"
        strip.anchor_x = "CENTER"
        strip.anchor_y = "BOTTOM"
        created += 1
    return created


def add_text_overlay(camera: Any, text: str, *, location: tuple[float, float, float] = (-0.14, -0.22, -1.0),
                     size: float = 0.045, color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)):
    """Cria um texto preso à câmera (overlay do template de passo). Retorna o objeto criado.

    Raises:
        ShowcaseError: Texto vazio ou tamanho fora de faixa.
    """
    import bpy

    if not text or not str(text).strip():
        raise ShowcaseError("O overlay precisa de um texto.")
    if not 0.005 <= size <= 0.5:
        raise ShowcaseError("O tamanho do texto do overlay deve estar entre 0.005 e 0.5 m.")
    curve = bpy.data.curves.new(name="CA_StepOverlay", type="FONT")
    curve.body = str(text)
    curve.size = size
    material = bpy.data.materials.new("CA_StepOverlay_material")
    material.diffuse_color = color
    curve.materials.append(material)
    overlay = bpy.data.objects.new("CA_StepOverlay", curve)
    overlay.parent = camera
    overlay.location = location
    overlay.color = color
    bpy.context.scene.collection.objects.link(overlay)
    return overlay


def render_still(output: str | Path, *, label: str | None = None, resolution: tuple[int, int] = (720, 1280),
                 engine: str = "BLENDER_WORKBENCH", label_location: tuple[float, float, float] | None = None,
                 label_size: float = 0.045) -> Path:
    """Renderiza um quadro de verificação com o rótulo sobre a cena (cena atual do Blender).

    ``label`` pode ter várias linhas separadas por ``\\n``. ``label_location`` é a posição local do texto em
    relação à câmera (padrão: canto inferior esquerdo, como o rótulo "Passo N").
    """
    import bpy

    scene = bpy.context.scene
    camera = scene.camera
    if camera is None:
        raise ShowcaseError("A cena não tem câmera ativa para o quadro de verificação.")
    overlay = None
    if label:
        overlay = add_text_overlay(camera, label, size=label_size,
                                   location=label_location or (-0.14, -0.22, -1.0))
    try:
        scene.render.engine = engine
        scene.render.resolution_x, scene.render.resolution_y = resolution
        scene.render.resolution_percentage = 100
        if hasattr(scene.render.image_settings, "media_type"):
            scene.render.image_settings.media_type = "IMAGE"
        scene.render.image_settings.file_format = "PNG"
        scene.render.filepath = str(Path(output))
        bpy.ops.render.render(write_still=True)
    finally:
        if overlay is not None:
            bpy.data.objects.remove(overlay, do_unlink=True)
    return Path(output)


def run_end_card(output: str | Path, *, locale: str = "pt_BR", cta: str | None = None,
                 resolution: tuple[int, int] = (720, 1280)) -> Path:
    """Cartão final padronizado (P7-5): PNG com marca, subtítulo e chamada, centralizado na cena atual.

    Raises:
        ShowcaseError: Idioma ou chamada inválidos, ou câmera ausente.
    """
    lines = end_card_lines(locale, cta=cta)
    return render_still(output, label="\n".join(lines), resolution=resolution, label_location=(-0.2, 0.0, -1.0),
                        label_size=0.06)


def run_template(output: str | Path) -> Path:
    """Gera o ``.blend`` de template de tutorial (P7-1): um asset de referência, chão, câmera e luz, com o preset.

    A cena é recriada do zero (apaga os objetos atuais) e salva como cópia, sem trocar o arquivo aberto.
    """
    import bpy
    from mathutils import Vector

    _clear_scene(bpy)
    scene = bpy.context.scene
    floor = _add_mesh(bpy, "Template_Floor", _grid_mesh(bpy, 4.0, 4.0))
    asset = _add_mesh(bpy, "Template_Asset", _box_mesh(bpy, (-0.5, -0.5, 0.0), (0.5, 0.5, 1.0)))
    asset.data.materials.append(_material(bpy, "Template_Asset_material", (0.62, 0.63, 0.65, 1.0)))
    floor.data.materials.append(_material(bpy, "Template_Floor_material", (0.2, 0.22, 0.25, 1.0)))
    camera_data = bpy.data.cameras.new("Template_Camera")
    camera = bpy.data.objects.new("Template_Camera", camera_data)
    scene.collection.objects.link(camera)
    camera.location = (2.6, -3.2, 1.9)
    camera.rotation_euler = (Vector(asset.location) + Vector((0, 0, 0.5)) - Vector(camera.location)).to_track_quat("-Z", "Y").to_euler()
    scene.camera = camera
    light_data = bpy.data.lights.new("Template_Light", type="SUN")
    light = bpy.data.objects.new("Template_Light", light_data)
    scene.collection.objects.link(light)
    light.rotation_euler = (math.radians(50), 0.0, math.radians(35))
    apply_showcase_preset(scene)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(target), copy=True)
    return target


def _clear_scene(bpy: Any) -> None:
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def _add_mesh(bpy: Any, name: str, mesh: Any) -> Any:
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _material(bpy: Any, name: str, color: tuple[float, float, float, float]) -> Any:
    material = bpy.data.materials.new(name)
    material.diffuse_color = color
    return material


def _box_mesh(bpy: Any, lo: tuple[float, float, float], hi: tuple[float, float, float], name: str = "Box") -> Any:
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    verts = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    return mesh


def _grid_mesh(bpy: Any, width: float, depth: float, name: str = "Grid") -> Any:
    hx, hy = width / 2.0, depth / 2.0
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-hx, -hy, 0.0), (hx, -hy, 0.0), (hx, hy, 0.0), (-hx, hy, 0.0)], [], [(0, 1, 2, 3)])
    mesh.update()
    return mesh


#: Cenas de estresse (P7-8): nome -> descrição curta (o gerador fica em ``build_stress_scene``).
STRESS_SCENES: dict[str, str] = {
    "scifi": "Nave de sci-fi: casco com anéis, aletas e antena",
    "station": "Estação orbital: anel central com raios e módulos",
    "ruin": "Ruína: paredes quebradas com blocos caídos (sementes fixas)",
    "arches": "Arcos paramétricos: sequência de arcos de seção quadrada",
}
STRESS_SEED = 20261215
STRESS_CATALOG_FORMAT = "catalog-anchor-stress-scenes"


def build_stress_scene(kind: str) -> dict[str, int]:
    """Constrói uma cena de estresse procedural na cena atual e devolve contagens (objetos e triângulos).

    Todas as formas são geradas por código e com sementes fixas: o mesmo ``kind`` sempre produz a mesma cena.

    Raises:
        ShowcaseError: Nome de cena desconhecido.
    """
    if kind not in STRESS_SCENES:
        raise ShowcaseError(f"Cena de estresse desconhecida: {kind!r}; use {', '.join(STRESS_SCENES)}.")
    import bpy
    import random

    _clear_scene(bpy)
    rng = random.Random(f"{STRESS_SEED}:{kind}")
    metal = _material(bpy, f"{kind}_metal", (0.55, 0.58, 0.62, 1.0))
    accent = _material(bpy, f"{kind}_accent", (0.9, 0.45, 0.1, 1.0))
    if kind == "scifi":
        hull = _add_mesh(bpy, "Hull", _tube_mesh(bpy, "Hull_mesh", [(0.0, 0.0, z) for z in _linspace(-2.0, 2.0, 9)], 0.6, 16))
        hull.data.materials.append(metal)
        for index, z in enumerate(_linspace(-1.6, 1.6, 5)):
            ring = _add_mesh(bpy, f"Ring_{index:02d}", _tube_mesh(bpy, f"Ring_{index:02d}_mesh", _circle(0.0, 0.0, z, 0.8, 24), 0.05, 8))
            ring.data.materials.append(accent)
        for index in range(4):
            angle = index * math.pi / 2.0
            fin_path = [(math.cos(angle) * r, math.sin(angle) * r, -1.8 + 0.3 * r) for r in _linspace(0.5, 1.4, 4)]
            fin = _add_mesh(bpy, f"Fin_{index}", _tube_mesh(bpy, f"Fin_{index}_mesh", fin_path, 0.08, 4))
            fin.data.materials.append(metal)
        antenna = _add_mesh(bpy, "Antenna", _tube_mesh(bpy, "Antenna_mesh", [(0.0, 0.0, 2.0 + t * 0.5) for t in _linspace(0, 1, 6)], 0.03, 8))
        antenna.data.materials.append(accent)
    elif kind == "station":
        ring = _add_mesh(bpy, "Ring", _tube_mesh(bpy, "Ring_mesh", _circle(0.0, 0.0, 0.0, 3.0, 48), 0.25, 16))
        ring.data.materials.append(metal)
        for index in range(8):
            angle = index * math.pi / 4.0
            spoke = _add_mesh(bpy, f"Spoke_{index}", _tube_mesh(bpy, f"Spoke_{index}_mesh",
                                                                [(math.cos(angle) * r, math.sin(angle) * r, 0.0) for r in _linspace(0.0, 3.0, 5)], 0.08, 8))
            spoke.data.materials.append(metal)
        for index in range(12):
            angle = index * 2.0 * math.pi / 12.0
            module = _add_mesh(bpy, f"Module_{index:02d}", _box_mesh(bpy, (-0.4, -0.3, -0.3), (0.4, 0.3, 0.3), f"Module_{index:02d}_mesh"))
            module.location = (math.cos(angle) * 3.0, math.sin(angle) * 3.0, 0.0)
            module.rotation_euler = (0.0, 0.0, angle)
            module.data.materials.append(accent if index % 3 == 0 else metal)
    elif kind == "ruin":
        for index in range(14):
            x = rng.uniform(-3.0, 3.0)
            y = rng.uniform(-3.0, 3.0)
            height = rng.uniform(0.4, 2.6)
            wall = _add_mesh(bpy, f"Wall_{index:02d}", _box_mesh(bpy, (-0.6, -0.12, 0.0), (0.6, 0.12, height), f"Wall_{index:02d}_mesh"))
            wall.location = (x, y, 0.0)
            wall.rotation_euler = (0.0, 0.0, rng.uniform(0.0, math.pi))
            wall.data.materials.append(metal)
        for index in range(20):
            size = rng.uniform(0.1, 0.35)
            block = _add_mesh(bpy, f"Rubble_{index:02d}", _box_mesh(bpy, (-size, -size, 0.0), (size, size, size), f"Rubble_{index:02d}_mesh"))
            block.location = (rng.uniform(-3.5, 3.5), rng.uniform(-3.5, 3.5), 0.0)
            block.rotation_euler = (rng.uniform(0, 1), rng.uniform(0, 1), rng.uniform(0, 3))
            block.data.materials.append(metal)
    else:  # arches
        for index in range(9):
            x = index * 1.4 - 5.6
            arc = [(x + 0.6 * math.cos(math.pi * t / 16.0) * -1.0, 0.0, 0.6 * math.sin(math.pi * t / 16.0) + 0.1) for t in range(17)]
            arch = _add_mesh(bpy, f"Arch_{index:02d}", _tube_mesh(bpy, f"Arch_{index:02d}_mesh", arc, 0.1, 4))
            arch.data.materials.append(metal if index % 2 else accent)
    counts = stress_counts(bpy)
    return counts


def stress_counts(bpy: Any) -> dict[str, int]:
    """Objetos de malha e triângulos da cena atual (usado para o catálogo de estresse)."""
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    triangles = 0
    for obj in meshes:
        mesh = obj.data
        mesh.calc_loop_triangles()
        triangles += len(mesh.loop_triangles)
    return {"objects": len(meshes), "triangles": triangles}


def _linspace(start: float, stop: float, count: int) -> list[float]:
    if count == 1:
        return [start]
    step = (stop - start) / (count - 1)
    return [start + step * index for index in range(count)]


def _circle(cx: float, cy: float, z: float, radius: float, segments: int) -> list[tuple[float, float, float]]:
    return [(cx + radius * math.cos(2 * math.pi * i / segments), cy + radius * math.sin(2 * math.pi * i / segments), z)
            for i in range(segments)] + [(cx + radius, cy, z)]


def _tube_mesh(bpy: Any, name: str, path: Sequence[tuple[float, float, float]], radius: float, sides: int) -> Any:
    """Tubo de seção poligonal ao longo de um caminho (anéis de vértices ligados por quadriláteros, sem tampas).

    Raises:
        ShowcaseError: Caminho com menos de dois pontos ou raio/lados inválidos.
    """
    if len(path) < 2 or radius <= 0 or sides < 3:
        raise ShowcaseError("O tubo precisa de pelo menos 2 pontos, raio positivo e 3 lados ou mais.")
    verts: list[tuple[float, float, float]] = []
    rings = []
    for index, point in enumerate(path):
        prev_pt = path[max(index - 1, 0)]
        next_pt = path[min(index + 1, len(path) - 1)]
        tx, ty, tz = (next_pt[0] - prev_pt[0], next_pt[1] - prev_pt[1], next_pt[2] - prev_pt[2])
        length = math.sqrt(tx * tx + ty * ty + tz * tz) or 1.0
        tx, ty, tz = tx / length, ty / length, tz / length
        ax, ay, az = (0.0, 0.0, 1.0) if abs(tz) < 0.9 else (1.0, 0.0, 0.0)
        ux, uy, uz = ay * tz - az * ty, az * tx - ax * tz, ax * ty - ay * tx
        ulen = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
        ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
        vx, vy, vz = ty * uz - tz * uy, tz * ux - tx * uz, tx * uy - ty * ux
        ring = []
        for side in range(sides):
            angle = 2 * math.pi * side / sides
            c, s = math.cos(angle) * radius, math.sin(angle) * radius
            ring.append((point[0] + c * ux + s * vx, point[1] + c * uy + s * vy, point[2] + c * uz + s * vz))
        rings.append(len(verts))
        verts.extend(ring)
    faces = []
    for ring_index in range(len(path) - 1):
        base_a, base_b = rings[ring_index], rings[ring_index + 1]
        for side in range(sides):
            nxt = (side + 1) % sides
            faces.append((base_a + side, base_a + nxt, base_b + nxt, base_b + side))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    return mesh


def run_stress(output: str | Path) -> dict[str, Any]:
    """Grava as quatro cenas de estresse como ``.blend`` (cópias) e devolve as contagens de cada uma (P7-8)."""
    import bpy

    folder = Path(output)
    folder.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"format": STRESS_CATALOG_FORMAT, "version": 1, "seed": STRESS_SEED, "scenes": {}}
    for kind in STRESS_SCENES:
        counts = build_stress_scene(kind)
        target = folder / f"stress_{kind}.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(target), copy=True)
        report["scenes"][kind] = {"description": STRESS_SCENES[kind], "file": target.name, **counts}
    (folder / "stress_catalog.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


# --------------------------------------------------------------------------- transcrição (P7-10, adaptador)

STT_ENGINES = ("whisper",)


def find_local_stt(which: Callable[[str], str | None] = shutil.which) -> str | None:
    """Primeiro motor de STT local encontrado no PATH (``whisper``); ``None`` quando não há nenhum.

    O parâmetro ``which`` permite testar a detecção sem o executável instalado.
    """
    for engine in STT_ENGINES:
        if which(engine):
            return engine
    return None


def captions_from_segments(segments: Sequence[dict[str, Any]], *, language: str, title: str) -> str:
    """Converte segmentos ``{start, end, text}`` (segundos) no documento ``catalog-anchor-captions``.

    Raises:
        ShowcaseError: Segmento sem tempos válidos ou sem texto.
    """
    captions = []
    for index, segment in enumerate(segments, start=1):
        try:
            start = float(segment["start"])
            end = float(segment["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ShowcaseError(f"Segmento {index} sem tempos numéricos 'start'/'end'.") from exc
        text = " ".join(str(segment.get("text", "")).split())
        if not text:
            continue
        if start < 0 or end <= start:
            raise ShowcaseError(f"Segmento {index} com intervalo inválido: {start}-{end} s.")
        captions.append({"start_ms": int(round(start * 1000)), "end_ms": int(round(end * 1000)), "text": text})
    document = {"format": CAPTIONS_JSON_FORMAT, "version": 1, "language": language, "title": title, "captions": captions}
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


def transcribe_audio(
    audio: str | Path,
    *,
    output_dir: str | Path,
    basename: str,
    engine: str | None = None,
    language: str = "pt",
    runner: Callable[[list[str]], str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Transcreve um áudio com um STT local e grava SRT/JSON validados (P7-10).

    Sem motor local, levanta :class:`ShowcaseError` dizendo o que falta (não há download nem rede).
    ``runner`` recebe o argv e devolve o texto JSON que o motor produz (permite testes com um fake).

    Raises:
        ShowcaseError: Áudio inexistente, motor ausente, saída do motor inválida ou legendas reprovadas.
    """
    source = Path(audio)
    if not source.is_file():
        raise ShowcaseError(f"Áudio não encontrado: '{source}'. Extraia a trilha antes (o showcase não usa FFmpeg externo).")
    chosen = engine or find_local_stt(which)
    if chosen is None:
        raise ShowcaseError("Nenhum STT local encontrado (esperado: whisper no PATH). A transcrição não foi executada.")
    if chosen not in STT_ENGINES:
        raise ShowcaseError(f"Motor de STT desconhecido: {chosen!r}; use {', '.join(STT_ENGINES)}.")
    with tempfile.TemporaryDirectory(prefix="ca-stt-") as scratch:
        argv = [chosen, str(source), "--language", language, "--output_format", "json", "--output_dir", scratch]
        raw = runner(argv) if runner is not None else _run_stt(argv)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ShowcaseError(f"Saída do STT não é JSON: {exc}.") from exc
    segments = payload.get("segments") if isinstance(payload, dict) else None
    if not isinstance(segments, list):
        raise ShowcaseError("A saída do STT não tem a lista 'segments'.")
    script = captions_from_segments(segments, language=language, title=source.stem)
    report = build_caption_files(script, output_dir, basename)
    report["engine"] = chosen
    return report


def _run_stt(argv: list[str]) -> str:
    """Executa o motor de STT local e devolve o JSON escrito em ``--output_dir``."""
    output_dir = Path(argv[argv.index("--output_dir") + 1])
    try:
        subprocess.run(argv, check=True, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ShowcaseError(f"Falha ao executar o STT local ({argv[0]}): {exc}.") from exc
    produced = sorted(output_dir.glob("*.json"))
    if not produced:
        raise ShowcaseError("O STT local não gravou nenhum JSON de saída.")
    return produced[0].read_text(encoding="utf-8")


# Legendas da VSE: tamanho e posição (fração da altura do quadro).
CAPTION_FONT_SIZE = 44
CAPTION_BOTTOM = 0.12


def run_reveal(output: str | Path, basename: str, *, mode: str = "clay", seconds: float = ASSET_SECONDS, fps: int = 30,
               resolution: tuple[int, int] = (720, 1280), engine: str = "BLENDER_WORKBENCH",
               work: str | Path | None = None) -> dict[str, Any]:
    """Revelação "clay/wireframe -> render" por WIPE em um MP4 (P7-2 e P7-3). Roda dentro do Blender.

    Args:
        output: Pasta de saída.
        basename: Prefixo dos arquivos.
        mode: ``clay`` (white model) ou ``wireframe`` como primeira sequência.
        seconds: Duração total em segundos.
        fps: Quadros por segundo.
        resolution: Resolução por quadro.
        engine: Motor (Workbench por padrão, rápido e sem GPU dedicada).
        work: Pasta dos quadros intermediários (padrão: subpasta ``_work`` da saída).

    Raises:
        ShowcaseError: Modo ou parâmetros inválidos.
    """
    from catalog_anchor.application.turntable import render_turntable

    if mode not in ("clay", "wireframe"):
        raise ShowcaseError(f"Modo de revelação inválido: {mode!r}; use clay ou wireframe.")
    frames = int(round(seconds * fps))
    if frames < 2:
        raise ShowcaseError("A revelação precisa de pelo menos 2 quadros.")
    out = Path(output)
    scratch = Path(work) if work else out / "_work"
    first = render_turntable(_scene_meshes(), scratch / mode, f"{basename}_{mode}", frames=frames, resolution=resolution,
                             engine=engine, clay=mode == "clay", wireframe=mode == "wireframe")
    final = render_turntable(_scene_meshes(), scratch / "final", f"{basename}_final", frames=frames, resolution=resolution,
                             engine=engine)
    mp4 = encode_sequence_mp4(list(map(str, first.frames)), out / f"{basename}_reveal_{mode}.mp4", fps=fps,
                              reveal_with=list(map(str, final.frames)), scratch=scratch)
    return {"mp4": str(mp4), "frames": frames, "mode": mode}


def run_pair(output: str | Path, asset: str, *, seconds: float = ASSET_SECONDS, fps: int = 30,
             resolution: tuple[int, int] = (720, 1280), engine: str = "BLENDER_WORKBENCH",
             work: str | Path | None = None) -> dict[str, Any]:
    """Par de vídeos de 8 s por asset: ``white_model`` (clay) e ``final`` (P7-11). Roda dentro do Blender."""
    from catalog_anchor.application.turntable import render_turntable

    names = plan_pair_names(asset)
    frames = int(round(seconds * fps))
    out = Path(output)
    scratch = Path(work) if work else out / "_work"
    clay = render_turntable(_scene_meshes(), scratch / "white", f"{asset}_white", frames=frames, resolution=resolution,
                            engine=engine, clay=True)
    final = render_turntable(_scene_meshes(), scratch / "final", f"{asset}_final", frames=frames, resolution=resolution,
                             engine=engine)
    white_mp4 = encode_sequence_mp4(list(map(str, clay.frames)), out / names["white_model"], fps=fps, scratch=scratch)
    final_mp4 = encode_sequence_mp4(list(map(str, final.frames)), out / names["final"], fps=fps, scratch=scratch)
    return {"white_model": str(white_mp4), "final": str(final_mp4), "frames": frames}


def _scene_meshes() -> list[Any]:
    import bpy

    return [obj for obj in bpy.context.scene.objects if obj.type == "MESH" and obj.visible_get()]


# --------------------------------------------------------------------------- linha de comando


def _size(text: str) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in text.lower().split("x"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Resolução inválida {text!r}; use LARGURAxALTURA, ex.: 720x1280.") from exc
    return width, height


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Showcase do Catalog Anchor (preset, legendas, reveal, turntable).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preset", help="Imprime o preset de vídeo do showcase (720x1280, 30 fps, H.264 + AAC).")
    probe = sub.add_parser("probe", help="Lê dimensões, fps e codecs de MP4 e compara com o preset.")
    probe.add_argument("files", nargs="+")
    captions = sub.add_parser("captions", help="Valida um roteiro JSON de legendas e grava SRT/JSON.")
    captions.add_argument("script")
    captions.add_argument("--output-dir", required=True)
    captions.add_argument("--basename", required=True)
    label = sub.add_parser("step-label", help="Gera o rótulo 'Passo N – título'.")
    label.add_argument("number", type=int)
    label.add_argument("title")
    label.add_argument("--locale", default="pt_BR", choices=SUPPORTED_LOCALES)
    transcribe = sub.add_parser("transcribe", help="Transcreve um áudio com um STT local (P7-10); exige o motor instalado.")
    transcribe.add_argument("audio")
    transcribe.add_argument("--output-dir", required=True)
    transcribe.add_argument("--basename", required=True)
    transcribe.add_argument("--engine", default=None, choices=STT_ENGINES)
    transcribe.add_argument("--language", default="pt")
    for name, text in (("reveal", "Revelação clay/wireframe -> render (P7-2, P7-3)."),
                       ("pair", "Par white model + final de 8 s por asset (P7-11)."),
                       ("turntable", "Turntable e close-ups PNG por asset (P4-11, P7-7)."),
                       ("still", "Quadro de verificação com o rótulo do passo (P7-1)."),
                       ("template", "Gera o .blend de template de tutorial (P7-1)."),
                       ("end-card", "Cartão final padronizado em PNG (P7-5)."),
                       ("stress", "Gera as quatro cenas de estresse autorais (P7-8).")):
        blender_cmd = sub.add_parser(name, help=text)
        if name in ("reveal", "pair", "turntable"):
            blender_cmd.add_argument("--output", required=True)
            blender_cmd.add_argument("--basename", required=True)
            blender_cmd.add_argument("--seconds", type=float, default=float(ASSET_SECONDS))
            blender_cmd.add_argument("--fps", type=int, default=30)
            blender_cmd.add_argument("--size", type=_size, default=(720, 1280))
            blender_cmd.add_argument("--engine", default="BLENDER_WORKBENCH", choices=("BLENDER_WORKBENCH", "BLENDER_EEVEE"))
            blender_cmd.add_argument("--mode", default="clay", choices=("clay", "wireframe"))
        elif name in ("still", "end-card", "template", "stress"):
            blender_cmd.add_argument("--output", required=True)
        if name == "still":
            blender_cmd.add_argument("--label", default=None)
        if name == "end-card":
            blender_cmd.add_argument("--locale", default="pt_BR", choices=SUPPORTED_LOCALES)
            blender_cmd.add_argument("--cta", default=None)
    return parser


def _blender_argv(argv: Sequence[str]) -> list[str]:
    return list(argv[argv.index("--") + 1:]) if "--" in argv else []


def main(argv: Sequence[str] | None = None) -> int:
    """Executa um comando do showcase; devolve o código de saída (0 em sucesso)."""
    raw = list(sys.argv[1:] if argv is None else argv)
    if argv is None and "--" in sys.argv:
        raw = _blender_argv(sys.argv)
    args = build_parser().parse_args(raw)
    try:
        if args.command == "preset":
            print(json.dumps(preset_summary(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "probe":
            failures = 0
            for file in args.files:
                info = probe_mp4(file)
                problems = info.matches_preset()
                failures += bool(problems)
                print(json.dumps({"file": file, "width": info.width, "height": info.height, "fps": round(info.fps, 3),
                                  "frames": info.frames, "duration_s": round(info.duration_s, 3),
                                  "video": info.video_codec, "audio": info.audio_codec, "tracks": list(info.tracks),
                                  "matches_preset": not problems, "differences": problems}, ensure_ascii=False))
            return 1 if failures else 0
        if args.command == "captions":
            script = Path(args.script).read_text(encoding="utf-8")
            print(json.dumps(build_caption_files(script, args.output_dir, args.basename), ensure_ascii=False, indent=2))
            return 0
        if args.command == "step-label":
            print(step_label(args.number, args.title, args.locale))
            return 0
        if args.command == "transcribe":
            report = transcribe_audio(args.audio, output_dir=args.output_dir, basename=args.basename,
                                      engine=args.engine, language=args.language)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        return _run_blender_command(args)
    except (ShowcaseError, OSError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1


def _run_blender_command(args: argparse.Namespace) -> int:
    try:
        import bpy  # noqa: F401
    except ImportError:
        print("Erro: este comando precisa do Blender: execute com blender --background --python tools/showcase.py -- ...",
              file=sys.stderr)
        return 2
    if args.command == "reveal":
        result = run_reveal(args.output, args.basename, mode=args.mode, seconds=args.seconds, fps=args.fps,
                            resolution=args.size, engine=args.engine)
    elif args.command == "pair":
        result = run_pair(args.output, args.basename, seconds=args.seconds, fps=args.fps, resolution=args.size,
                          engine=args.engine)
    elif args.command == "turntable":
        from catalog_anchor.application.turntable import render_turntable

        turn = render_turntable(_scene_meshes(), args.output, args.basename, frames=int(round(args.seconds * args.fps)),
                                resolution=args.size, engine=args.engine, closeups=True)
        result = {"frames": [str(p) for p in turn.frames], "closeups": [str(p) for p in turn.closeups]}
    elif args.command == "template":
        result = {"blend": str(run_template(args.output))}
    elif args.command == "end-card":
        result = {"still": str(run_end_card(args.output, locale=args.locale, cta=args.cta))}
    elif args.command == "stress":
        result = run_stress(args.output)
    else:
        result = {"still": str(render_still(args.output, label=args.label))}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


__all__ = [
    "ASSET_SECONDS", "CAPTION_BOTTOM", "CAPTION_FONT_SIZE", "CaptionPolicy", "Mp4Probe", "PRESET", "PRESET_NAME",
    "STRESS_SCENES", "ShowcaseError", "add_caption_strips", "build_caption_files", "build_stress_scene",
    "caption_strip_frames", "captions_from_segments", "end_card_lines", "find_local_stt", "main", "plan_pair_names",
    "preset_summary", "probe_mp4", "step_label", "transcribe_audio", "validate_preset", "write_silence_wav",
]


if __name__ == "__main__":
    raise SystemExit(main())
