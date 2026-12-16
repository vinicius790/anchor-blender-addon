"""P7-1 a P7-8, P7-10 e P7-11 (partes sem Blender): preset, probe de MP4, legendas, rótulos, STT e CLI."""

from __future__ import annotations

import importlib.util
import json
import struct
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("showcase_tool", ROOT / "tools" / "showcase.py")
showcase = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(showcase)


# --------------------------------------------------------------------------- MP4 sintético (caixas mínimas)

def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _track(kind: bytes, codec: bytes, *, timescale: int, delta: int, samples: int, width: int = 0, height: int = 0) -> bytes:
    handler = _box(b"hdlr", struct.pack(">II", 0, 0) + kind + b"\x00" * 12 + b"\x00")
    mdhd = _box(b"mdhd", struct.pack(">IIIII", 0, 0, 0, timescale, samples * delta) + struct.pack(">HH", 0, 0))
    if kind == b"vide":
        entry = _box(codec, b"\x00" * 24 + struct.pack(">HH", width, height) + b"\x00" * 50)
    else:
        entry = _box(codec, b"\x00" * 28)
    stsd = _box(b"stsd", struct.pack(">II", 0, 1) + entry)
    stts = _box(b"stts", struct.pack(">IIII", 0, 1, samples, delta))
    stbl = _box(b"stbl", stsd + stts)
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", mdhd + handler + minf)
    return _box(b"trak", mdia)


def _mp4(*, fps: int = 30, width: int = 720, height: int = 1280, frames: int = 240, audio: bool = True,
         video_codec: bytes = b"avc1", audio_codec: bytes = b"mp4a") -> bytes:
    timescale = 30000 if fps == 30 else fps * 1000
    delta = timescale // fps
    tracks = _track(b"vide", video_codec, timescale=timescale, delta=delta, samples=frames, width=width, height=height)
    if audio:
        tracks += _track(b"soun", audio_codec, timescale=44100, delta=1024, samples=frames)
    return _box(b"ftyp", b"isom\x00\x00\x02\x00isomavc1") + _box(b"moov", tracks)


def _write(tmp_path: Path, data: bytes, name: str = "clip.mp4") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_preset_is_the_documented_vertical_30fps_h264_aac_profile():
    summary = showcase.preset_summary()
    assert (summary["width"], summary["height"], summary["fps"]) == (720, 1280, 30)
    assert (summary["container"], summary["video_codec"], summary["audio_codec"]) == ("MPEG4", "H264", "AAC")
    assert summary["asset_seconds"] == 8 and summary["asset_frames"] == 240


@pytest.mark.parametrize("change, message", [
    ({"width": 1280, "height": 720}, "720x1280"),
    ({"fps": 29}, "fps do showcase inválido"),
    ({"video_codec": "H265"}, "H.264 e AAC"),
])
def test_preset_validation_rejects_profiles_outside_the_documented_contract(change, message):
    preset = {**showcase.PRESET, **change}
    with pytest.raises(showcase.ShowcaseError, match=message):
        showcase.validate_preset(preset)


def test_probe_reads_dimensions_fps_frames_and_codecs_from_boxes(tmp_path):
    info = showcase.probe_mp4(_write(tmp_path, _mp4()))
    assert (info.width, info.height) == (720, 1280)
    assert info.fps == pytest.approx(30.0)
    assert info.frames == 240
    assert info.duration_s == pytest.approx(8.0)
    assert (info.video_codec, info.audio_codec) == ("H.264", "AAC")
    assert info.matches_preset() == []
    assert info.tracks == ("vide:H.264", "soun:AAC")


def test_probe_lists_each_divergence_from_the_preset(tmp_path):
    wrong_fps = showcase.probe_mp4(_write(tmp_path, _mp4(fps=25), "fps25.mp4"))
    assert any(text.startswith("fps 25.000") for text in wrong_fps.matches_preset())
    no_audio = showcase.probe_mp4(_write(tmp_path, _mp4(audio=False), "mudo.mp4"))
    assert "áudio ausente != AAC" in no_audio.matches_preset()
    hevc = showcase.probe_mp4(_write(tmp_path, _mp4(video_codec=b"hvc1"), "hevc.mp4"))
    assert "vídeo H.265 != H.264" in hevc.matches_preset()
    wide = showcase.probe_mp4(_write(tmp_path, _mp4(width=1280, height=720), "wide.mp4"))
    assert any(text.startswith("dimensões 1280x720") for text in wide.matches_preset())


def test_probe_refuses_files_that_are_not_mp4_or_are_truncated(tmp_path):
    # Texto puro é lido como caixas: o primeiro "tamanho" é gigante e o parser recusa a estrutura.
    with pytest.raises(showcase.ShowcaseError, match="inconsistente|moov"):
        showcase.probe_mp4(_write(tmp_path, b"nao e mp4 nenhum", "texto.mp4"))
    with pytest.raises(showcase.ShowcaseError, match="moov"):
        showcase.probe_mp4(_write(tmp_path, _box(b"ftyp", b"isom"), "so-ftyp.mp4"))
    with pytest.raises(showcase.ShowcaseError, match="inconsistente"):
        showcase.probe_mp4(_write(tmp_path, b"\x00\x00\x01\x00moov" + b"\x00" * 8, "truncado.mp4"))
    with pytest.raises(showcase.ShowcaseError, match="Não foi possível ler"):
        showcase.probe_mp4(tmp_path / "ausente.mp4")


def test_step_labels_follow_the_template_and_reject_bad_input():
    assert showcase.step_label(2, "  Montar   o módulo ") == "Passo 2 – Montar o módulo"
    assert showcase.step_label(3, "Fix", "en_US") == "Step 3 – Fix"
    for bad_number in (0, 100, True, 1.5):
        with pytest.raises(showcase.ShowcaseError, match="número do passo"):
            showcase.step_label(bad_number, "x")  # type: ignore[arg-type]
    with pytest.raises(showcase.ShowcaseError, match="não pode ser vazio"):
        showcase.step_label(1, "   ")
    with pytest.raises(showcase.ShowcaseError, match="excede 80"):
        showcase.step_label(1, "x" * 81)
    with pytest.raises(showcase.ShowcaseError, match="controle"):
        showcase.step_label(1, "alerta\x07")  # quebras de linha viram espaço; o BEL não é espaço
    with pytest.raises(showcase.ShowcaseError, match="Idioma de rótulo"):
        showcase.step_label(1, "x", "fr_FR")


def test_end_card_is_a_short_standard_block_with_optional_call_to_action():
    assert showcase.end_card_lines() == ("Catalog Anchor", "Exportação verificada para engines")
    assert showcase.end_card_lines("en_US", cta="Read the docs")[-1] == "Read the docs"
    with pytest.raises(showcase.ShowcaseError, match="Idioma do cartão"):
        showcase.end_card_lines("de_DE")
    with pytest.raises(showcase.ShowcaseError, match="texto curto"):
        showcase.end_card_lines(cta="x" * 90)


def test_pair_names_are_fixed_and_path_separators_are_refused():
    assert showcase.plan_pair_names("crate") == {"white_model": "crate_white_model.mp4", "final": "crate_final.mp4"}
    for bad in ("", "a/b", "a\\b", "x\x00y"):
        with pytest.raises(showcase.ShowcaseError, match="inválido"):
            showcase.plan_pair_names(bad)


def test_silence_track_matches_the_requested_duration(tmp_path):
    path = showcase.write_silence_wav(tmp_path / "pasta" / "silencio.wav", 2.5)
    with wave.open(str(path), "rb") as stream:
        assert stream.getnchannels() == 1
        assert stream.getframerate() == 44100
        assert stream.getnframes() == 110250
    with pytest.raises(showcase.ShowcaseError, match="positiva"):
        showcase.write_silence_wav(tmp_path / "x.wav", 0)


def test_caption_strip_frames_map_milliseconds_to_the_clip_and_drop_outside_captions():
    assert showcase.caption_strip_frames(0, 400, 30, 15) == (1, 12)
    assert showcase.caption_strip_frames(500, 900, 30, 30) == (16, 27)
    assert showcase.caption_strip_frames(0, 100000, 30, 30) == (1, 30), "fim cortado no fim do clipe"
    assert showcase.caption_strip_frames(5000, 5400, 30, 15) is None


def test_build_caption_files_writes_srt_and_json_and_rejects_bad_scripts(tmp_path):
    script = json.dumps({
        "format": "catalog-anchor-captions", "version": 1, "language": "pt-BR", "title": "Teste",
        "captions": [{"start_ms": 0, "end_ms": 1500, "text": "Olá"}, {"start_ms": 1600, "end_ms": 3000, "text": "Mundo"}],
    })
    report = showcase.build_caption_files(script, tmp_path / "legendas", "roteiro")
    assert report["captions"] == 2
    assert (tmp_path / "legendas" / "roteiro.srt").read_text(encoding="utf-8").startswith("1\n00:00:00,000 --> 00:00:01,500")
    assert json.loads((tmp_path / "legendas" / "roteiro.captions.json").read_text(encoding="utf-8"))["format"] == (
        "catalog-anchor-captions")
    with pytest.raises(showcase.ShowcaseError, match="Nome base inválido"):
        showcase.build_caption_files(script, tmp_path, "a/b")
    with pytest.raises(showcase.ShowcaseError, match="Roteiro de legendas inválido"):
        showcase.build_caption_files("{nao json", tmp_path, "x")


def test_transcription_is_refused_without_a_local_engine_and_never_downloads(tmp_path):
    audio = tmp_path / "fala.wav"
    audio.write_bytes(b"RIFF")
    assert showcase.find_local_stt(which=lambda name: None) is None
    assert showcase.find_local_stt(which=lambda name: "C:/bin/whisper.exe" if name == "whisper" else None) == "whisper"
    with pytest.raises(showcase.ShowcaseError, match="Nenhum STT local"):
        showcase.transcribe_audio(audio, output_dir=tmp_path / "out", basename="fala", which=lambda name: None)
    with pytest.raises(showcase.ShowcaseError, match="Áudio não encontrado"):
        showcase.transcribe_audio(tmp_path / "nao.wav", output_dir=tmp_path, basename="x", engine="whisper")


def test_transcription_adapter_turns_engine_segments_into_validated_captions(tmp_path):
    audio = tmp_path / "fala.wav"
    audio.write_bytes(b"RIFF")
    seen: list[list[str]] = []

    def fake_engine(argv: list[str]) -> str:
        seen.append(argv)
        return json.dumps({"segments": [
            {"start": 0.0, "end": 1.5, "text": "  Passo   um "},
            {"start": 2.0, "end": 2.5, "text": "   "},
            {"start": 2.5, "end": 4.0, "text": "Passo dois"},
        ]})

    report = showcase.transcribe_audio(audio, output_dir=tmp_path / "legendas", basename="voz", engine="whisper",
                                       runner=fake_engine)
    assert report["engine"] == "whisper" and report["captions"] == 2
    assert seen and seen[0][0] == "whisper" and "--output_format" in seen[0] and "json" in seen[0]
    srt = (tmp_path / "legendas" / "voz.srt").read_text(encoding="utf-8")
    assert "Passo um" in srt and "Passo dois" in srt


def test_transcription_adapter_reports_bad_engine_output(tmp_path):
    audio = tmp_path / "fala.wav"
    audio.write_bytes(b"RIFF")
    with pytest.raises(showcase.ShowcaseError, match="não é JSON"):
        showcase.transcribe_audio(audio, output_dir=tmp_path, basename="x", engine="whisper", runner=lambda argv: "oi")
    with pytest.raises(showcase.ShowcaseError, match="lista 'segments'"):
        showcase.transcribe_audio(audio, output_dir=tmp_path, basename="x", engine="whisper",
                                  runner=lambda argv: json.dumps({"texto": "x"}))
    with pytest.raises(showcase.ShowcaseError, match="intervalo inválido"):
        showcase.transcribe_audio(audio, output_dir=tmp_path, basename="x", engine="whisper",
                                  runner=lambda argv: json.dumps({"segments": [{"start": 3, "end": 1, "text": "x"}]}))
    with pytest.raises(showcase.ShowcaseError, match="Motor de STT desconhecido"):
        showcase.transcribe_audio(audio, output_dir=tmp_path, basename="x", engine="outro")


def test_stress_scenes_are_four_named_original_scenes():
    assert tuple(showcase.STRESS_SCENES) == ("scifi", "station", "ruin", "arches")
    with pytest.raises(showcase.ShowcaseError, match="desconhecida"):
        showcase.build_stress_scene("castelo")  # falha antes de qualquer chamada ao Blender


def test_cli_prints_the_preset_and_maps_errors_to_exit_codes(tmp_path, capsys):
    assert showcase.main(["preset"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == showcase.PRESET_NAME
    assert showcase.main(["step-label", "4", "Teste"]) == 0
    assert capsys.readouterr().out.strip() == "Passo 4 – Teste"
    good = _write(tmp_path, _mp4(), "ok.mp4")
    bad = _write(tmp_path, _mp4(fps=24), "24fps.mp4")
    assert showcase.main(["probe", str(good)]) == 0
    assert showcase.main(["probe", str(bad)]) == 1
    capsys.readouterr()
    assert showcase.main(["step-label", "0", "x"]) == 1
    assert "Erro" in capsys.readouterr().err


def test_cli_blender_commands_need_bpy_and_say_so(tmp_path, capsys):
    code = showcase.main(["still", "--output", str(tmp_path / "a.png"), "--label", "Passo 1"])
    assert code == 2
    assert "precisa do Blender" in capsys.readouterr().err
    assert showcase.main(["transcribe", str(tmp_path / "x.wav"), "--output-dir", str(tmp_path), "--basename", "x"]) == 1
