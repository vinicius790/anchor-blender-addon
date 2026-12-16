"""Notificação ao fim de um lote (P4-2), parte pura: modos, texto e som sem ``bpy``.

Propósito
    Decidir **o que** avisar quando um lote termina (toast, som ou ambos), montar o texto no
    idioma da interface e gerar o arquivo de áudio do aviso. Quem toca o som e mostra o toast é
    :mod:`catalog_anchor.operators.feedback`, que depende do Blender.

Opt-in
    O padrão é ``NONE``: nada é avisado, nada é tocado e nenhuma rede é usada. Push externo
    (serviço de notificação na internet) não faz parte deste módulo; o webhook opt-in
    (``integrations/webhook.py``) continua sendo o caminho para isso e exige a permissão
    ``network`` declarada no manifesto.

Limites
    * Sem ``bpy``, sem I/O de rede e sem efeitos colaterais além de gravar o WAV quando pedido.
    * O WAV é gerado com a biblioteca padrão (``wave``), mono, 16 bits, sem arquivos binários no pacote.
"""

from __future__ import annotations

import io
import math
import struct
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ..i18n import DEFAULT_LOCALE, translate

#: Nada é avisado (padrão).
MODE_NONE: Final[str] = "NONE"
#: Mensagem na barra de status e popup breve ao fim.
MODE_TOAST: Final[str] = "TOAST"
#: Som curto ao fim.
MODE_SOUND: Final[str] = "SOUND"
#: Toast e som.
MODE_BOTH: Final[str] = "BOTH"
NOTIFY_MODES: Final[tuple[str, ...]] = (MODE_NONE, MODE_TOAST, MODE_SOUND, MODE_BOTH)

SAMPLE_RATE: Final[int] = 22050
_TONE_SECONDS: Final[float] = 0.14
_FADE_SECONDS: Final[float] = 0.02
_PEAK: Final[float] = 0.28
#: Notas do aviso: sobe (sucesso) ou desce (falha/parcial).
_SUCCESS_NOTES: Final[tuple[float, ...]] = (660.0, 880.0)
_FAILURE_NOTES: Final[tuple[float, ...]] = (330.0, 220.0)


class NotifyError(ValueError):
    """Modo de notificação inválido."""


@dataclass(frozen=True)
class FinishNotice:
    """Texto do aviso de fim de lote.

    Attributes:
        level: ``INFO``, ``WARNING`` ou ``ERROR`` (mesmos níveis de ``self.report``).
        text: Mensagem no idioma pedido.
        success: ``True`` quando o lote exportou tudo (ou tudo que devia); escolhe o som.
    """

    level: str
    text: str
    success: bool


def validate_mode(mode: str) -> str:
    """Devolve ``mode`` se for um dos :data:`NOTIFY_MODES`.

    Raises:
        NotifyError: Modo desconhecido.
    """
    if mode not in NOTIFY_MODES:
        raise NotifyError(f"Modo de notificação desconhecido: {mode!r}; use um de {', '.join(NOTIFY_MODES)}.")
    return mode


def wants_toast(mode: str) -> bool:
    """``True`` se o modo inclui toast."""
    return validate_mode(mode) in (MODE_TOAST, MODE_BOTH)


def wants_sound(mode: str) -> bool:
    """``True`` se o modo inclui som."""
    return validate_mode(mode) in (MODE_SOUND, MODE_BOTH)


def finish_notice(
    outcome: str,
    *,
    total: int,
    succeeded: int,
    skipped: int,
    cancelled: int = 0,
    locale: str = DEFAULT_LOCALE,
) -> FinishNotice:
    """Texto do fim de lote para um ``outcome`` de :class:`~catalog_anchor.application.batch_service.BatchTracker`.

    Args:
        outcome: ``succeeded``, ``partial``, ``failed`` ou ``cancelled``.
        total: Collections no lote.
        succeeded: Collections exportadas.
        skipped: Collections ignoradas (sem malha exportável).
        cancelled: Collections não executadas por cancelamento.
        locale: Idioma da mensagem.

    Raises:
        NotifyError: ``outcome`` desconhecido.
    """
    if outcome == "succeeded":
        return FinishNotice("INFO", translate(
            "Batch concluído: {succeeded}/{total} Collections exportadas; {skipped} ignorada(s).", locale,
            succeeded=succeeded, total=total, skipped=skipped,
        ), True)
    if outcome == "partial":
        return FinishNotice("WARNING", translate(
            "Batch parcial: {succeeded}/{total} Collections exportadas. Consulte CatalogAnchor_LastBatchExport.", locale,
            succeeded=succeeded, total=total,
        ), False)
    if outcome == "cancelled":
        return FinishNotice("WARNING", translate(
            "Batch cancelado: {succeeded}/{total} Collections exportadas; {cancelled} não foram executadas.", locale,
            succeeded=succeeded, total=total, cancelled=cancelled,
        ), False)
    if outcome == "failed":
        return FinishNotice("ERROR", translate(
            "Nenhuma Collection foi exportada. Consulte CatalogAnchor_LastBatchExport.", locale,
        ), False)
    raise NotifyError(f"Resultado de lote desconhecido para aviso: {outcome!r}.")


def _tone_samples(frequency: float, seconds: float, rate: int) -> list[float]:
    count = max(1, int(round(seconds * rate)))
    fade = max(1, int(round(_FADE_SECONDS * rate)))
    samples: list[float] = []
    for index in range(count):
        envelope = min(1.0, index / fade, (count - 1 - index) / fade)
        samples.append(_PEAK * envelope * math.sin(2.0 * math.pi * frequency * index / rate))
    return samples


def chime_samples(success: bool, rate: int = SAMPLE_RATE) -> list[float]:
    """Amostras (-1.0 a 1.0) do aviso: dois tons ascendentes (sucesso) ou descendentes (falha)."""
    if rate < 8000:
        raise NotifyError("Taxa de amostragem abaixo de 8 kHz não é suportada.")
    notes = _SUCCESS_NOTES if success else _FAILURE_NOTES
    samples: list[float] = []
    for note in notes:
        samples.extend(_tone_samples(note, _TONE_SECONDS, rate))
    return samples


def chime_wav_bytes(success: bool, rate: int = SAMPLE_RATE) -> bytes:
    """Arquivo WAV (mono, 16 bits) do aviso, em memória."""
    frames = b"".join(struct.pack("<h", int(round(sample * 32767))) for sample in chime_samples(success, rate))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames)
    return buffer.getvalue()


def write_chime_file(directory: str | Path, success: bool) -> Path:
    """Grava o WAV do aviso em ``directory`` (cria a pasta) e devolve o caminho.

    Sobrescreve o arquivo existente: o conteúdo é determinístico, então isso é idempotente.
    """
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("chime_success.wav" if success else "chime_failure.wav")
    target.write_bytes(chime_wav_bytes(success))
    return target


__all__ = [
    "FinishNotice", "MODE_BOTH", "MODE_NONE", "MODE_SOUND", "MODE_TOAST", "NOTIFY_MODES", "NotifyError",
    "SAMPLE_RATE", "chime_samples", "chime_wav_bytes", "finish_notice", "validate_mode", "wants_sound",
    "wants_toast", "write_chime_file",
]
