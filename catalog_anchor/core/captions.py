"""Legendas temporizadas puras: parse, validação, quebra de linha e serialização SRT/JSON.

Propósito
    Dar ao *showcase* (``tools/showcase.py``) e a qualquer outra ferramenta do Catalog
    Anchor uma representação imutável e determinística de legendas **autorais**, com:

    * parser SRT tolerante (modo padrão) ou estrito (``strict=True``) que aponta a linha
      exata do problema;
    * parser/serializador JSON próprio (``catalog-anchor-captions`` versão 1);
    * validação não destrutiva que devolve um :class:`~.report.ValidationReport` com
      códigos estáveis (``CAPTION_*``) para tempos, sobreposição, duração mínima/máxima,
      velocidade de leitura (caracteres por segundo) e comprimento/quantidade de linhas;
    * quebra de linha balanceada (mínimo de linhas e, entre elas, menor irregularidade);
    * conversão de milissegundos para quadros com ``fractions.Fraction`` (sem drift em
      29,97/59,94 fps).

Limites e contratos
    * Módulo puro: nunca importa ``bpy`` nem faz I/O de arquivos; quem lê/grava arquivos
      (com ``utf-8-sig``) é a camada de ferramenta.
    * Tempos são inteiros em milissegundos no intervalo ``[0, MAX_TIMESTAMP_MS]``; o
      formato de saída SRT é sempre ``HH:MM:SS,mmm``.
    * Os dataclasses são ``frozen``; operações como ``sorted``/``shifted``/``rewrapped``
      devolvem novas instâncias.
    * O texto é normalizado no construtor (quebras ``\\r\\n``/``\\r`` viram ``\\n``, espaços
      nas pontas de cada linha e linhas vazias internas são removidos), porque o SRT não
      consegue representar linhas em branco dentro de uma legenda.
    * Marcação SRT conhecida (``<i>``, ``<b>``, ``<u>``, ``<font ...>`` e ``{\\an8}``) é
      preservada no texto, mas ignorada nas contagens de caracteres e em
      :attr:`Caption.plain_text`.
    * Validação nunca altera a trilha; ela apenas relata.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Literal, Optional, Union

from .report import Issue, IssueLevel, ValidationReport

# ---------------------------------------------------------------------------
# Constantes públicas
# ---------------------------------------------------------------------------

#: Identificador do formato JSON próprio de legendas.
CAPTIONS_JSON_FORMAT = "catalog-anchor-captions"
#: Versão atual (e única suportada) do formato JSON.
CAPTIONS_JSON_VERSION = 1
#: Maior tempo representável em ``HH:MM:SS,mmm`` com duas casas de hora (99:59:59,999).
MAX_TIMESTAMP_MS = 99 * 3_600_000 + 59 * 60_000 + 59 * 1000 + 999
#: Teto defensivo do texto de entrada (caracteres) aceito pelos parsers.
MAX_INPUT_CHARS = 16 * 1024 * 1024
#: Teto defensivo da quantidade de legendas em uma trilha.
MAX_CAPTION_COUNT = 100_000
#: Teto defensivo do texto de uma única legenda (caracteres).
MAX_CAPTION_TEXT_CHARS = 2_000
#: Teto do título de uma trilha.
MAX_TITLE_CHARS = 200

#: Duração mínima recomendada (≈ 20 quadros a 24 fps).
DEFAULT_MIN_DURATION_MS = 833
#: Duração máxima recomendada de uma legenda.
DEFAULT_MAX_DURATION_MS = 7_000
#: Velocidade de leitura máxima recomendada para adultos (caracteres por segundo).
DEFAULT_MAX_CHARS_PER_SECOND = 17.0
#: Comprimento máximo recomendado de linha (caracteres visíveis).
DEFAULT_MAX_LINE_LENGTH = 42
#: Quantidade máxima recomendada de linhas por legenda.
DEFAULT_MAX_LINES = 2
#: Intervalo mínimo recomendado entre legendas consecutivas (≈ 2 quadros a 24 fps).
DEFAULT_MIN_GAP_MS = 83

#: Tolerância numérica usada na comparação de velocidade de leitura.
_CPS_TOLERANCE = 1e-9

CaptionFormat = Literal["srt", "json"]
FpsLike = Union[int, float, Fraction, tuple[int, int]]

# Códigos estáveis de issue -------------------------------------------------
CAPTION_TRACK_EMPTY = "CAPTION_TRACK_EMPTY"
CAPTION_EMPTY_TEXT = "CAPTION_EMPTY_TEXT"
CAPTION_CONTROL_CHARACTER = "CAPTION_CONTROL_CHARACTER"
CAPTION_NON_POSITIVE_DURATION = "CAPTION_NON_POSITIVE_DURATION"
CAPTION_DURATION_TOO_SHORT = "CAPTION_DURATION_TOO_SHORT"
CAPTION_DURATION_TOO_LONG = "CAPTION_DURATION_TOO_LONG"
CAPTION_READING_SPEED = "CAPTION_READING_SPEED"
CAPTION_LINE_TOO_LONG = "CAPTION_LINE_TOO_LONG"
CAPTION_TOO_MANY_LINES = "CAPTION_TOO_MANY_LINES"
CAPTION_OUT_OF_ORDER = "CAPTION_OUT_OF_ORDER"
CAPTION_OVERLAP = "CAPTION_OVERLAP"
CAPTION_GAP_TOO_SHORT = "CAPTION_GAP_TOO_SHORT"
CAPTION_DUPLICATE = "CAPTION_DUPLICATE"
CAPTION_EXCEEDS_TIMELINE = "CAPTION_EXCEEDS_TIMELINE"
CAPTION_TRUNCATED_BY_TIMELINE = "CAPTION_TRUNCATED_BY_TIMELINE"

#: Todos os códigos emitidos por :func:`validate_captions`.
CAPTION_ISSUE_CODES: tuple[str, ...] = (
    CAPTION_TRACK_EMPTY,
    CAPTION_EMPTY_TEXT,
    CAPTION_CONTROL_CHARACTER,
    CAPTION_NON_POSITIVE_DURATION,
    CAPTION_DURATION_TOO_SHORT,
    CAPTION_DURATION_TOO_LONG,
    CAPTION_READING_SPEED,
    CAPTION_LINE_TOO_LONG,
    CAPTION_TOO_MANY_LINES,
    CAPTION_OUT_OF_ORDER,
    CAPTION_OVERLAP,
    CAPTION_GAP_TOO_SHORT,
    CAPTION_DUPLICATE,
    CAPTION_EXCEEDS_TIMELINE,
    CAPTION_TRUNCATED_BY_TIMELINE,
)

_STRICT_TIMESTAMP = re.compile(r"(?P<h>\d{2}):(?P<m>\d{2}):(?P<s>\d{2}),(?P<f>\d{3})")
_LENIENT_TIMESTAMP = re.compile(r"(?P<h>\d{1,2}):(?P<m>\d{1,2}):(?P<s>\d{1,2})(?:[,.](?P<f>\d{1,3}))?")
_TIMING_LINE = re.compile(
    r"^\s*(?P<start>\d+:\d+:\d+(?:[,.]\d+)?)\s*-->\s*(?P<end>\d+:\d+:\d+(?:[,.]\d+)?)(?P<rest>.*)$"
)
_ARROW = re.compile(r"-->")
_INDEX_LINE = re.compile(r"^\s*(?P<index>\d+)\s*$")
_MARKUP = re.compile(r"</?(?:i|b|u|s|font)(?:\s[^<>]*)?>|\{\\[^{}]*\}", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_LANGUAGE_TAG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")
_NTSC_BASES = (24, 30, 48, 60, 120)
_JSON_TOP_KEYS = frozenset({"format", "version", "language", "title", "captions"})
_JSON_CUE_KEYS = frozenset({"index", "start", "end", "start_ms", "end_ms", "text"})


# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------


class CaptionError(ValueError):
    """Base de todas as falhas do módulo de legendas (dados ou parâmetros inválidos)."""


class CaptionParseError(CaptionError):
    """Texto SRT/JSON malformado.

    Attributes:
        detail: Descrição do problema sem o prefixo de formato/linha.
        line: Linha (1-based) do problema, quando conhecida.
        source_format: ``"srt"`` ou ``"json"``.
    """

    def __init__(self, message: str, *, line: Optional[int] = None, source_format: str = "srt") -> None:
        self.detail = message
        self.line = line
        self.source_format = source_format
        location = f" (linha {line})" if line is not None else ""
        super().__init__(f"Legendas {source_format.upper()} inválidas{location}: {message}")


class CaptionPolicyError(CaptionError):
    """Política de validação (:class:`CaptionPolicy`) com limites incoerentes.

    Attributes:
        errors: Problemas encontrados, em pt-BR.
    """

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        super().__init__("Política de legendas inválida: " + "; ".join(self.errors))


class CaptionValidationError(CaptionError):
    """Trilha reprovada por :func:`ensure_valid_captions`.

    Attributes:
        report: Relatório completo com todas as issues.
    """

    def __init__(self, report: ValidationReport, *, strict: bool) -> None:
        self.report = report
        blocking = [*report.errors, *report.warnings] if strict else report.errors
        detail = "; ".join(f"{issue.code} em {issue.path}: {issue.message}" for issue in blocking[:5])
        more = f" (+{len(blocking) - 5} outras)" if len(blocking) > 5 else ""
        super().__init__(f"Legendas reprovadas na validação: {detail}{more}")


# ---------------------------------------------------------------------------
# Tempos e quadros
# ---------------------------------------------------------------------------


def _require_ms(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CaptionError(f"{label} deve ser um inteiro em milissegundos; recebido: {value!r}.")
    if value < 0 or value > MAX_TIMESTAMP_MS:
        raise CaptionError(f"{label} fora da faixa 0..{MAX_TIMESTAMP_MS} ms: {value}.")
    return value


def parse_timestamp(value: str, *, strict: bool = False) -> int:
    """Converte ``HH:MM:SS,mmm`` em milissegundos.

    No modo tolerante também aceita ``.`` como separador decimal, horas/minutos/segundos
    com um dígito e fração com 1–3 dígitos (``"0:00:01.5"`` = 1500 ms) ou ausente.

    Args:
        value: Texto do carimbo de tempo.
        strict: Exige exatamente ``HH:MM:SS,mmm``.

    Returns:
        Tempo em milissegundos.

    Raises:
        CaptionParseError: Formato inválido ou minutos/segundos ≥ 60.
    """
    if not isinstance(value, str):
        raise CaptionParseError(f"carimbo de tempo deve ser texto; recebido {type(value).__name__}.")
    text = value.strip()
    pattern = _STRICT_TIMESTAMP if strict else _LENIENT_TIMESTAMP
    match = pattern.fullmatch(text)
    if match is None:
        expected = "HH:MM:SS,mmm" if strict else "H:MM:SS[,mmm]"
        raise CaptionParseError(f"carimbo de tempo {value!r} não segue o formato {expected}.")
    hours, minutes, seconds = int(match["h"]), int(match["m"]), int(match["s"])
    if minutes >= 60 or seconds >= 60:
        raise CaptionParseError(f"carimbo de tempo {value!r} tem minutos ou segundos ≥ 60.")
    fraction = match["f"] or "0"
    millis = int(fraction.ljust(3, "0"))
    return hours * 3_600_000 + minutes * 60_000 + seconds * 1000 + millis


def format_timestamp(ms: int, *, separator: str = ",") -> str:
    """Formata milissegundos como ``HH:MM:SS,mmm`` (SRT) ou com outro separador decimal.

    Args:
        ms: Tempo em milissegundos (``0..MAX_TIMESTAMP_MS``).
        separator: ``","`` (SRT) ou ``"."`` (WebVTT/JSON legível).

    Returns:
        Texto com largura fixa.

    Raises:
        CaptionError: Tempo fora da faixa ou separador desconhecido.
    """
    _require_ms(ms, "Tempo")
    if separator not in {",", "."}:
        raise CaptionError(f"Separador decimal inválido: {separator!r}; use ',' ou '.'.")
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


def fps_fraction(fps: FpsLike) -> Fraction:
    """Normaliza uma taxa de quadros para ``Fraction`` exata.

    Valores ``float`` próximos de taxas NTSC (23,976; 29,97; 59,94...) viram ``N*1000/1001``.

    Args:
        fps: Inteiro, ``float``, ``Fraction`` ou par ``(numerador, denominador)``.

    Returns:
        Taxa positiva como ``Fraction``.

    Raises:
        CaptionError: Valor não finito, não positivo ou de tipo inesperado.
    """
    if isinstance(fps, bool):
        raise CaptionError(f"Taxa de quadros inválida: {fps!r}.")
    if isinstance(fps, tuple):
        if len(fps) != 2 or any(isinstance(v, bool) or not isinstance(v, int) for v in fps) or fps[1] == 0:
            raise CaptionError(f"Taxa de quadros (numerador, denominador) inválida: {fps!r}.")
        result = Fraction(fps[0], fps[1])
    elif isinstance(fps, Fraction):
        result = fps
    elif isinstance(fps, int):
        result = Fraction(fps)
    elif isinstance(fps, float):
        if not math.isfinite(fps):
            raise CaptionError(f"Taxa de quadros não finita: {fps!r}.")
        result = Fraction(fps).limit_denominator(1001)
        for base in _NTSC_BASES:
            ntsc = Fraction(base * 1000, 1001)
            if abs(fps - float(ntsc)) < 0.005:
                result = ntsc
                break
    else:
        raise CaptionError(f"Taxa de quadros de tipo inesperado: {type(fps).__name__}.")
    if result <= 0:
        raise CaptionError(f"Taxa de quadros deve ser positiva; recebido: {fps!r}.")
    return result


def _round_half_up(value: Fraction) -> int:
    return math.floor(value + Fraction(1, 2))


def ms_to_frame(ms: int, fps: FpsLike) -> int:
    """Quadro (0-based) mais próximo de ``ms``, com arredondamento meio-para-cima exato.

    Raises:
        CaptionError: Tempo ou taxa inválidos.
    """
    _require_ms(ms, "Tempo")
    return _round_half_up(Fraction(ms, 1000) * fps_fraction(fps))


def frame_to_ms(frame: int, fps: FpsLike) -> int:
    """Instante (ms, arredondado) do início do quadro 0-based ``frame``.

    Raises:
        CaptionError: Quadro negativo ou taxa inválida.
    """
    if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0:
        raise CaptionError(f"Quadro deve ser inteiro não negativo; recebido: {frame!r}.")
    return _round_half_up(Fraction(frame * 1000) / fps_fraction(fps))


# ---------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------


def strip_markup(text: str) -> str:
    """Remove marcação SRT conhecida (``<i>``, ``<b>``, ``<u>``, ``<s>``, ``<font>``, ``{\\an8}``)."""
    return _MARKUP.sub("", text)


def _normalize_text(text: str) -> str:
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in unified.split("\n")]
    return "\n".join(line for line in lines if line)


def _split_long_word(word: str, width: int) -> list[str]:
    return [word[i : i + width] for i in range(0, len(word), width)]


def wrap_text(text: str, max_line_length: int, *, max_lines: Optional[int] = None) -> tuple[str, ...]:
    """Quebra ``text`` em linhas balanceadas de até ``max_line_length`` caracteres.

    O algoritmo (programação dinâmica) escolhe primeiro a menor quantidade de linhas e,
    entre as alternativas com essa quantidade, a de menor soma dos quadrados das sobras
    (inclusive da última linha), o que produz linhas de tamanhos parecidos — a convenção
    de legendas. Quebras de linha existentes são tratadas como espaço. Palavras maiores
    que a largura são fatiadas.

    Args:
        text: Texto puro (marcação conta como caracteres; remova antes se necessário).
        max_line_length: Largura máxima (≥ 1).
        max_lines: Limite informativo; se o texto não couber, o resultado tem mais linhas e
            cabe à validação reportar ``CAPTION_TOO_MANY_LINES``.

    Returns:
        Linhas resultantes (tupla vazia para texto em branco).

    Raises:
        CaptionError: Largura ou limite de linhas inválidos.
    """
    if isinstance(max_line_length, bool) or not isinstance(max_line_length, int) or max_line_length < 1:
        raise CaptionError(f"max_line_length deve ser inteiro ≥ 1; recebido: {max_line_length!r}.")
    if max_lines is not None and (isinstance(max_lines, bool) or not isinstance(max_lines, int) or max_lines < 1):
        raise CaptionError(f"max_lines deve ser inteiro ≥ 1; recebido: {max_lines!r}.")
    words: list[str] = []
    for word in str(text).split():
        words.extend(_split_long_word(word, max_line_length) if len(word) > max_line_length else [word])
    count = len(words)
    if count == 0:
        return ()
    # best[i] = (linhas, custo, início da última linha) para as primeiras i palavras.
    infinity = (math.inf, math.inf, -1)
    best: list[tuple[float, float, int]] = [(0, 0, -1)] + [infinity] * count
    for end in range(1, count + 1):
        width = -1
        for start in range(end - 1, -1, -1):
            width += len(words[start]) + 1
            if width > max_line_length:
                break
            previous = best[start]
            slack = max_line_length - width
            candidate = (previous[0] + 1, previous[1] + slack * slack, start)
            if candidate[:2] < best[end][:2]:
                best[end] = candidate
    lines: list[str] = []
    cursor = count
    while cursor > 0:
        start = best[cursor][2]
        lines.append(" ".join(words[start:cursor]))
        cursor = start
    lines.reverse()
    return tuple(lines)


def wrap_caption_text(text: str, max_line_length: int, *, max_lines: Optional[int] = None) -> str:
    """Igual a :func:`wrap_text`, mas devolve as linhas unidas por ``\\n``."""
    return "\n".join(wrap_text(text, max_line_length, max_lines=max_lines))


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Caption:
    """Uma legenda temporizada.

    Attributes:
        start_ms: Início (inclusive), em milissegundos.
        end_ms: Fim (exclusivo), em milissegundos. Pode ser ≤ ``start_ms`` em dados vindos
            de arquivos; a validação reporta ``CAPTION_NON_POSITIVE_DURATION``.
        text: Texto normalizado (linhas separadas por ``\\n``).
        index: Número original no arquivo (1-based) ou ``0`` quando não numerada.

    Raises:
        CaptionError: Tipos inválidos, tempos fora da faixa ou texto grande demais.
    """

    start_ms: int
    end_ms: int
    text: str
    index: int = 0

    def __post_init__(self) -> None:
        _require_ms(self.start_ms, "Início da legenda")
        _require_ms(self.end_ms, "Fim da legenda")
        if not isinstance(self.text, str):
            raise CaptionError(f"Texto da legenda deve ser str; recebido: {type(self.text).__name__}.")
        if isinstance(self.index, bool) or not isinstance(self.index, int) or self.index < 0:
            raise CaptionError(f"Índice da legenda deve ser inteiro ≥ 0; recebido: {self.index!r}.")
        normalized = _normalize_text(self.text)
        if len(normalized) > MAX_CAPTION_TEXT_CHARS:
            raise CaptionError(
                f"Legenda {self.index or '?'} tem {len(normalized)} caracteres; o limite é {MAX_CAPTION_TEXT_CHARS}."
            )
        object.__setattr__(self, "text", normalized)

    @property
    def duration_ms(self) -> int:
        """Duração (pode ser negativa em dados inválidos)."""
        return self.end_ms - self.start_ms

    @property
    def lines(self) -> tuple[str, ...]:
        """Linhas do texto, com marcação."""
        return tuple(self.text.split("\n")) if self.text else ()

    @property
    def plain_text(self) -> str:
        """Texto sem marcação SRT."""
        return _normalize_text(strip_markup(self.text))

    @property
    def plain_lines(self) -> tuple[str, ...]:
        """Linhas visíveis (sem marcação)."""
        plain = self.plain_text
        return tuple(plain.split("\n")) if plain else ()

    @property
    def character_count(self) -> int:
        """Caracteres visíveis, incluindo espaços e excluindo quebras de linha."""
        return sum(len(line) for line in self.plain_lines)

    @property
    def chars_per_second(self) -> float:
        """Velocidade de leitura; ``inf`` quando há texto e a duração não é positiva."""
        characters = self.character_count
        if characters == 0:
            return 0.0
        if self.duration_ms <= 0:
            return math.inf
        return characters * 1000.0 / self.duration_ms

    def to_dict(self) -> dict[str, Any]:
        """Forma JSON (tempos em ms e em texto legível)."""
        return {
            "index": self.index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "start": format_timestamp(self.start_ms),
            "end": format_timestamp(self.end_ms),
            "text": self.text,
        }

    def frame_range(self, fps: FpsLike) -> tuple[int, int]:
        """Quadros ``(início, fim_exclusivo)`` arredondados; garante pelo menos 1 quadro.

        Raises:
            CaptionError: Taxa inválida.
        """
        first = ms_to_frame(self.start_ms, fps)
        last = ms_to_frame(self.end_ms, fps) if self.end_ms > self.start_ms else first
        return first, max(last, first + 1)


@dataclass(frozen=True)
class CaptionTrack:
    """Trilha ordenada de legendas com metadados opcionais.

    Attributes:
        captions: Legendas na ordem da fonte (pode estar fora de ordem; veja
            :meth:`sorted`).
        language: Etiqueta BCP 47 simples (``"pt-BR"``) ou vazio.
        title: Título livre (≤ ``MAX_TITLE_CHARS``).

    Raises:
        CaptionError: Itens que não são :class:`Caption`, idioma/título inválidos ou
            trilha grande demais.
    """

    captions: tuple[Caption, ...] = ()
    language: str = ""
    title: str = ""

    def __post_init__(self) -> None:
        items = tuple(self.captions)
        if len(items) > MAX_CAPTION_COUNT:
            raise CaptionError(f"A trilha tem {len(items)} legendas; o limite é {MAX_CAPTION_COUNT}.")
        for position, item in enumerate(items, 1):
            if not isinstance(item, Caption):
                raise CaptionError(f"Item {position} da trilha não é Caption: {type(item).__name__}.")
        if not isinstance(self.language, str) or (self.language and not _LANGUAGE_TAG.fullmatch(self.language)):
            raise CaptionError(f"Idioma inválido: {self.language!r}; use uma etiqueta como 'pt-BR' ou deixe vazio.")
        if (
            not isinstance(self.title, str)
            or len(self.title) > MAX_TITLE_CHARS
            or _CONTROL_CHARS.search(self.title)
            or "\n" in self.title
        ):
            raise CaptionError(f"Título inválido: use texto sem caracteres de controle e com até {MAX_TITLE_CHARS} caracteres.")
        object.__setattr__(self, "captions", items)

    def __len__(self) -> int:
        return len(self.captions)

    def __iter__(self) -> Iterator[Caption]:
        return iter(self.captions)

    @property
    def end_ms(self) -> int:
        """Maior instante final da trilha (0 para trilha vazia)."""
        return max((caption.end_ms for caption in self.captions), default=0)

    def sorted(self) -> CaptionTrack:
        """Nova trilha ordenada por (início, fim, índice original) e renumerada 1..n."""
        ordered = sorted(self.captions, key=lambda c: (c.start_ms, c.end_ms, c.index))
        return replace(self, captions=tuple(replace(c, index=i) for i, c in enumerate(ordered, 1)))

    def shifted(self, offset_ms: int) -> CaptionTrack:
        """Desloca todas as legendas por ``offset_ms`` (positivo ou negativo).

        Raises:
            CaptionError: Algum tempo ficaria fora da faixa válida.
        """
        if isinstance(offset_ms, bool) or not isinstance(offset_ms, int):
            raise CaptionError(f"Deslocamento deve ser inteiro em ms; recebido: {offset_ms!r}.")
        shifted: list[Caption] = []
        for caption in self.captions:
            start, end = caption.start_ms + offset_ms, caption.end_ms + offset_ms
            if start < 0 or end < 0 or start > MAX_TIMESTAMP_MS or end > MAX_TIMESTAMP_MS:
                raise CaptionError(
                    f"Deslocar a legenda {caption.index or '?'} em {offset_ms} ms a levaria para fora da faixa 0..{MAX_TIMESTAMP_MS} ms."
                )
            shifted.append(replace(caption, start_ms=start, end_ms=end))
        return replace(self, captions=tuple(shifted))

    def clipped(self, timeline_ms: int) -> CaptionTrack:
        """Remove legendas que começam após ``timeline_ms`` e encurta as que ultrapassam.

        Raises:
            CaptionError: ``timeline_ms`` inválido.
        """
        _require_ms(timeline_ms, "Duração da linha do tempo")
        kept = tuple(
            replace(c, end_ms=min(c.end_ms, timeline_ms)) for c in self.captions if c.start_ms < timeline_ms
        )
        return replace(self, captions=kept)

    def rewrapped(self, max_line_length: int, *, max_lines: Optional[int] = None, plain: bool = False) -> CaptionTrack:
        """Nova trilha com o texto de cada legenda quebrado por :func:`wrap_text`.

        Args:
            max_line_length: Largura máxima por linha.
            max_lines: Limite informativo repassado a :func:`wrap_text`.
            plain: Remove a marcação antes de quebrar (recomendado para renderização).
        """
        wrapped = []
        for caption in self.captions:
            source = caption.plain_text if plain else caption.text
            wrapped.append(replace(caption, text=wrap_caption_text(source, max_line_length, max_lines=max_lines)))
        return replace(self, captions=tuple(wrapped))

    def to_dict(self) -> dict[str, Any]:
        """Documento JSON ``catalog-anchor-captions`` v1."""
        return {
            "format": CAPTIONS_JSON_FORMAT,
            "version": CAPTIONS_JSON_VERSION,
            "language": self.language,
            "title": self.title,
            "captions": [caption.to_dict() for caption in self.captions],
        }


@dataclass(frozen=True)
class CaptionPolicy:
    """Limites usados por :func:`validate_captions`.

    Attributes:
        min_duration_ms: Abaixo disso → ``CAPTION_DURATION_TOO_SHORT``.
        max_duration_ms: Acima disso → ``CAPTION_DURATION_TOO_LONG``.
        max_chars_per_second: Acima disso → ``CAPTION_READING_SPEED``.
        max_line_length: Linha visível maior → ``CAPTION_LINE_TOO_LONG``.
        max_lines: Mais linhas → ``CAPTION_TOO_MANY_LINES``.
        min_gap_ms: Intervalo menor entre legendas consecutivas → ``CAPTION_GAP_TOO_SHORT``.
        allow_overlap: Quando ``True``, sobreposição vira informação em vez de erro.

    Raises:
        CaptionPolicyError: Limites fora de faixa ou incoerentes.
    """

    min_duration_ms: int = DEFAULT_MIN_DURATION_MS
    max_duration_ms: int = DEFAULT_MAX_DURATION_MS
    max_chars_per_second: float = DEFAULT_MAX_CHARS_PER_SECOND
    max_line_length: int = DEFAULT_MAX_LINE_LENGTH
    max_lines: int = DEFAULT_MAX_LINES
    min_gap_ms: int = DEFAULT_MIN_GAP_MS
    allow_overlap: bool = False

    def __post_init__(self) -> None:
        errors: list[str] = []

        def integer(name: str, minimum: int) -> None:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                errors.append(f"{name} deve ser inteiro ≥ {minimum}; recebido: {value!r}")

        integer("min_duration_ms", 0)
        integer("max_duration_ms", 1)
        integer("max_line_length", 1)
        integer("max_lines", 1)
        integer("min_gap_ms", 0)
        cps = self.max_chars_per_second
        if isinstance(cps, bool) or not isinstance(cps, (int, float)) or not math.isfinite(cps) or cps <= 0:
            errors.append(f"max_chars_per_second deve ser número finito > 0; recebido: {cps!r}")
        else:
            object.__setattr__(self, "max_chars_per_second", float(cps))
        if not isinstance(self.allow_overlap, bool):
            errors.append(f"allow_overlap deve ser booleano; recebido: {self.allow_overlap!r}")
        if not errors and self.min_duration_ms > self.max_duration_ms:
            errors.append(
                f"min_duration_ms ({self.min_duration_ms}) não pode exceder max_duration_ms ({self.max_duration_ms})"
            )
        if errors:
            raise CaptionPolicyError(errors)


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------


def _guard_input(text: Any, source_format: str) -> str:
    if not isinstance(text, str):
        raise CaptionParseError(f"entrada deve ser str; recebido {type(text).__name__}.", source_format=source_format)
    if len(text) > MAX_INPUT_CHARS:
        raise CaptionParseError(
            f"entrada com {len(text)} caracteres excede o limite de {MAX_INPUT_CHARS}.", source_format=source_format
        )
    return text[1:] if text.startswith("﻿") else text


def parse_srt(text: str, *, strict: bool = False, language: str = "", title: str = "") -> CaptionTrack:
    """Lê legendas SubRip (``.srt``).

    O modo tolerante aceita: índice ausente, índices fora de sequência (preservados em
    :attr:`Caption.index`; :func:`to_srt` e :meth:`CaptionTrack.sorted` renumeram),
    ``.`` como separador decimal, coordenadas/estilos após o tempo final e blocos sem linha
    em branco separadora quando o próximo bloco é inequívoco (índice seguido de tempo).
    O modo estrito rejeita todos esses desvios.

    Args:
        text: Conteúdo do arquivo (BOM UTF-8 inicial é ignorado).
        strict: Aplica a especificação estritamente.
        language: Etiqueta de idioma para a trilha resultante.
        title: Título da trilha resultante.

    Returns:
        Trilha na ordem do arquivo (use :meth:`CaptionTrack.sorted` para ordenar).

    Raises:
        CaptionParseError: Estrutura inválida, com a linha do problema.
        CaptionError: Metadados inválidos ou limites defensivos excedidos.
    """
    source = _guard_input(text, "srt")
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    total = len(lines)
    captions: list[Caption] = []
    cursor = 0

    def is_timing(position: int) -> bool:
        return 0 <= position < total and _TIMING_LINE.match(lines[position]) is not None

    while cursor < total:
        if not lines[cursor].strip():
            cursor += 1
            continue
        block_line = cursor + 1
        index = 0
        index_match = _INDEX_LINE.match(lines[cursor])
        if index_match is not None and is_timing(cursor + 1):
            index = int(index_match["index"])
            cursor += 1
        elif is_timing(cursor):
            if strict:
                raise CaptionParseError("bloco sem número de sequência antes da linha de tempo.", line=block_line)
        elif index_match is not None and cursor + 1 < total and _ARROW.search(lines[cursor + 1]):
            raise CaptionParseError(
                f"linha de tempo malformada {lines[cursor + 1].strip()[:60]!r}; use 'HH:MM:SS,mmm --> HH:MM:SS,mmm'.",
                line=block_line + 1,
            )
        else:
            raise CaptionParseError(
                f"esperado número de sequência seguido de 'início --> fim'; encontrado {lines[cursor].strip()[:60]!r}.",
                line=block_line,
            )
        timing_line = cursor + 1
        timing = _TIMING_LINE.match(lines[cursor])
        assert timing is not None  # garantido por is_timing
        if strict and timing["rest"].strip():
            raise CaptionParseError(
                f"conteúdo inesperado após o tempo final: {timing['rest'].strip()[:40]!r}.", line=timing_line
            )
        try:
            start = parse_timestamp(timing["start"], strict=strict)
            end = parse_timestamp(timing["end"], strict=strict)
        except CaptionParseError as exc:
            raise CaptionParseError(exc.detail, line=timing_line) from exc
        cursor += 1
        text_lines: list[str] = []
        while cursor < total and lines[cursor].strip():
            if _INDEX_LINE.match(lines[cursor]) and is_timing(cursor + 1):
                if strict:
                    raise CaptionParseError("falta a linha em branco entre dois blocos.", line=cursor + 1)
                break
            if is_timing(cursor):
                raise CaptionParseError("linha de tempo dentro do texto de uma legenda.", line=cursor + 1)
            text_lines.append(lines[cursor])
            cursor += 1
        expected_index = len(captions) + 1
        if strict and index != expected_index:
            raise CaptionParseError(f"número de sequência {index}; esperado {expected_index}.", line=block_line)
        if len(captions) >= MAX_CAPTION_COUNT:
            raise CaptionParseError(f"mais de {MAX_CAPTION_COUNT} legendas.", line=block_line)
        try:
            captions.append(Caption(start, end, "\n".join(text_lines), index=index or expected_index))
        except CaptionError as exc:
            raise CaptionParseError(str(exc), line=timing_line) from exc
    return CaptionTrack(tuple(captions), language=language, title=title)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CaptionParseError(f"chave duplicada {key!r}.", source_format="json")
        result[key] = value
    return result


def _json_time(cue: Mapping[str, Any], bound: str, position: int, strict: bool) -> int:
    ms_key = f"{bound}_ms"
    label = f"legenda {position}, campo {bound!r}"
    has_ms, has_text = ms_key in cue, bound in cue
    if not has_ms and not has_text:
        raise CaptionParseError(f"{label}: informe '{ms_key}' (ms) ou '{bound}' (texto/segundos).", source_format="json")
    values: list[int] = []
    if has_ms:
        raw = cue[ms_key]
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise CaptionParseError(f"{label}: '{ms_key}' deve ser inteiro; recebido {raw!r}.", source_format="json")
        values.append(raw)
    if has_text:
        raw = cue[bound]
        if isinstance(raw, str):
            try:
                values.append(parse_timestamp(raw, strict=strict))
            except CaptionParseError as exc:
                raise CaptionParseError(f"{label}: {exc.detail}", source_format="json") from exc
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
            if not math.isfinite(raw) or raw < 0:
                raise CaptionParseError(f"{label}: segundos devem ser finitos e ≥ 0; recebido {raw!r}.", source_format="json")
            values.append(_round_half_up(Fraction(raw) * 1000))
        else:
            raise CaptionParseError(f"{label}: tipo inválido {type(raw).__name__}.", source_format="json")
    if len(set(values)) > 1:
        raise CaptionParseError(f"{label}: '{ms_key}' e '{bound}' discordam ({values[0]} ms × {values[1]} ms).", source_format="json")
    return values[0]


def parse_json_captions(data: Union[str, Mapping[str, Any], Sequence[Any]], *, strict: bool = False) -> CaptionTrack:
    """Lê legendas no formato JSON ``catalog-anchor-captions`` v1.

    Formato::

        {"format": "catalog-anchor-captions", "version": 1, "language": "pt-BR",
         "title": "...", "captions": [{"start_ms": 0, "end_ms": 1500, "text": "Olá"}]}

    Cada legenda informa o tempo por ``start_ms``/``end_ms`` (inteiros) **ou**
    ``start``/``end`` (texto ``HH:MM:SS,mmm`` ou número em segundos); se ambos vierem,
    precisam concordar. ``text`` pode ser texto ou lista de linhas. No modo tolerante
    também se aceita uma lista de legendas como documento e chaves desconhecidas são
    ignoradas.

    Args:
        data: Texto JSON ou objeto já decodificado.
        strict: Exige o envelope completo e rejeita chaves desconhecidas.

    Returns:
        Trilha na ordem do documento.

    Raises:
        CaptionParseError: JSON inválido ou fora do formato.
        CaptionError: Metadados inválidos.
    """
    if isinstance(data, str):
        source = _guard_input(data, "json")
        try:
            document: Any = json.loads(source, object_pairs_hook=_reject_duplicate_keys)
        except json.JSONDecodeError as exc:
            raise CaptionParseError(exc.msg, line=exc.lineno, source_format="json") from exc
        except RecursionError as exc:  # aninhamento hostil estoura a pilha do parser
            raise CaptionParseError("JSON aninhado demais.", source_format="json") from exc
    else:
        document = data
    if isinstance(document, Mapping):
        unknown = sorted(set(document) - _JSON_TOP_KEYS, key=str)
        if strict and unknown:
            raise CaptionParseError(f"chaves desconhecidas no documento: {unknown}.", source_format="json")
        declared = document.get("format")
        if declared is None and strict:
            raise CaptionParseError(f"campo 'format' ausente; use {CAPTIONS_JSON_FORMAT!r}.", source_format="json")
        if declared is not None and declared != CAPTIONS_JSON_FORMAT:
            raise CaptionParseError(f"formato {declared!r} não suportado; esperado {CAPTIONS_JSON_FORMAT!r}.", source_format="json")
        version = document.get("version", None if strict else CAPTIONS_JSON_VERSION)
        if isinstance(version, bool) or version != CAPTIONS_JSON_VERSION:
            raise CaptionParseError(
                f"versão {version!r} não suportada; esta ferramenta lê a versão {CAPTIONS_JSON_VERSION}.", source_format="json"
            )
        cues = document.get("captions")
        language, title = document.get("language", ""), document.get("title", "")
        if not isinstance(language, str) or not isinstance(title, str):
            raise CaptionParseError("'language' e 'title' devem ser texto.", source_format="json")
    elif isinstance(document, Sequence) and not isinstance(document, (str, bytes)) and not strict:
        cues, language, title = document, "", ""
    else:
        raise CaptionParseError("o documento deve ser um objeto com a lista 'captions'.", source_format="json")
    if not isinstance(cues, Sequence) or isinstance(cues, (str, bytes)):
        raise CaptionParseError("'captions' deve ser uma lista.", source_format="json")
    if len(cues) > MAX_CAPTION_COUNT:
        raise CaptionParseError(f"mais de {MAX_CAPTION_COUNT} legendas.", source_format="json")
    captions: list[Caption] = []
    for position, cue in enumerate(cues, 1):
        if not isinstance(cue, Mapping):
            raise CaptionParseError(f"legenda {position} deve ser um objeto.", source_format="json")
        unknown = sorted(set(cue) - _JSON_CUE_KEYS, key=str)
        if strict and unknown:
            raise CaptionParseError(f"legenda {position}: chaves desconhecidas {unknown}.", source_format="json")
        start = _json_time(cue, "start", position, strict)
        end = _json_time(cue, "end", position, strict)
        raw_text = cue.get("text")
        if isinstance(raw_text, list) and all(isinstance(line, str) for line in raw_text):
            raw_text = "\n".join(raw_text)
        if not isinstance(raw_text, str):
            raise CaptionParseError(f"legenda {position}: 'text' deve ser texto ou lista de textos.", source_format="json")
        index = cue.get("index", position)
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise CaptionParseError(f"legenda {position}: 'index' deve ser inteiro ≥ 0.", source_format="json")
        try:
            captions.append(Caption(start, end, raw_text, index=index))
        except CaptionError as exc:
            raise CaptionParseError(f"legenda {position}: {exc}", source_format="json") from exc
    try:
        return CaptionTrack(tuple(captions), language=language, title=title)
    except CaptionParseError:
        raise
    except CaptionError as exc:
        raise CaptionParseError(str(exc), source_format="json") from exc


def detect_caption_format(text: str, *, filename: Optional[str] = None) -> CaptionFormat:
    """Descobre o formato pela extensão (``.srt``/``.json``) ou pelo primeiro caractere útil.

    Raises:
        CaptionError: Extensão conhecida como não suportada (por exemplo ``.vtt``/``.ass``).
    """
    if filename:
        lowered = filename.lower()
        if lowered.endswith(".srt"):
            return "srt"
        if lowered.endswith(".json"):
            return "json"
        if lowered.endswith((".vtt", ".ass", ".ssa", ".sub", ".sbv", ".ttml", ".dfxp")):
            raise CaptionError(f"Formato de legenda não suportado: {filename!r}; converta para .srt ou .json.")
    stripped = (text or "").lstrip("﻿ \t\r\n")
    return "json" if stripped[:1] in {"{", "["} else "srt"


def parse_captions(
    text: str,
    fmt: Literal["srt", "json", "auto"] = "auto",
    *,
    filename: Optional[str] = None,
    strict: bool = False,
) -> CaptionTrack:
    """Ponto de entrada único: lê SRT ou JSON (detectando o formato quando ``fmt="auto"``).

    Raises:
        CaptionParseError: Conteúdo malformado.
        CaptionError: Formato desconhecido.
    """
    if fmt not in {"srt", "json", "auto"}:
        raise CaptionError(f"Formato de legenda desconhecido: {fmt!r}; use 'srt', 'json' ou 'auto'.")
    resolved = detect_caption_format(text if isinstance(text, str) else "", filename=filename) if fmt == "auto" else fmt
    return parse_srt(text, strict=strict) if resolved == "srt" else parse_json_captions(text, strict=strict)


# ---------------------------------------------------------------------------
# Serialização
# ---------------------------------------------------------------------------


def to_srt(track: CaptionTrack, *, normalize: bool = True, newline: str = "\n") -> str:
    """Serializa a trilha em SRT (numeração sequencial 1..n).

    Args:
        track: Trilha de origem.
        normalize: Ordena por tempo antes de serializar (recomendado; players exigem).
        newline: ``"\\n"`` ou ``"\\r\\n"``.

    Returns:
        Texto SRT terminado por quebra de linha (vazio para trilha vazia).

    Raises:
        CaptionError: Legenda sem texto (o SRT não a representa) ou ``newline`` inválido.
    """
    if newline not in {"\n", "\r\n"}:
        raise CaptionError(f"Quebra de linha inválida: {newline!r}; use '\\n' ou '\\r\\n'.")
    source = track.sorted() if normalize else track
    blocks: list[str] = []
    for position, caption in enumerate(source.captions, 1):
        if not caption.text:
            raise CaptionError(f"A legenda {position} não tem texto e não pode ser gravada em SRT.")
        timing = f"{format_timestamp(caption.start_ms)} --> {format_timestamp(caption.end_ms)}"
        blocks.append(newline.join((str(position), timing, *caption.lines)) + newline)
    return newline.join(blocks)


def to_json_captions(track: CaptionTrack, *, normalize: bool = False, indent: Optional[int] = 2) -> str:
    """Serializa no formato JSON ``catalog-anchor-captions`` v1 (chaves ordenadas, UTF-8).

    Args:
        track: Trilha de origem.
        normalize: Ordena e renumera antes de serializar.
        indent: Indentação (``None`` para compacto).

    Returns:
        Texto JSON determinístico terminado por ``\\n``.
    """
    source = track.sorted() if normalize else track
    return json.dumps(source.to_dict(), ensure_ascii=False, sort_keys=True, indent=indent) + "\n"


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------


def _path(position: int) -> str:
    return f"caption#{position}"


def validate_captions(
    track: CaptionTrack,
    policy: Optional[CaptionPolicy] = None,
    *,
    timeline_ms: Optional[int] = None,
) -> ValidationReport:
    """Valida uma trilha sem alterá-la.

    Códigos (``path`` = ``caption#N``, posição 1-based na trilha recebida):

    * erros: ``CAPTION_EMPTY_TEXT``, ``CAPTION_CONTROL_CHARACTER``,
      ``CAPTION_NON_POSITIVE_DURATION``, ``CAPTION_OVERLAP`` (informação se
      ``allow_overlap``), ``CAPTION_EXCEEDS_TIMELINE``;
    * avisos: ``CAPTION_TRACK_EMPTY``, ``CAPTION_DURATION_TOO_SHORT``,
      ``CAPTION_DURATION_TOO_LONG``, ``CAPTION_READING_SPEED``, ``CAPTION_LINE_TOO_LONG``,
      ``CAPTION_TOO_MANY_LINES``, ``CAPTION_OUT_OF_ORDER``, ``CAPTION_DUPLICATE``,
      ``CAPTION_TRUNCATED_BY_TIMELINE``;
    * informação: ``CAPTION_GAP_TOO_SHORT``.

    Args:
        track: Trilha a validar.
        policy: Limites (padrão: :class:`CaptionPolicy`).
        timeline_ms: Duração do vídeo de destino; habilita as regras de linha do tempo.

    Returns:
        Relatório com ``checked`` igual à quantidade de legendas.

    Raises:
        CaptionError: ``track``/``policy``/``timeline_ms`` de tipo inválido.
    """
    if not isinstance(track, CaptionTrack):
        raise CaptionError(f"Esperado CaptionTrack; recebido: {type(track).__name__}.")
    rules = policy if policy is not None else CaptionPolicy()
    if not isinstance(rules, CaptionPolicy):
        raise CaptionError(f"Esperado CaptionPolicy; recebido: {type(rules).__name__}.")
    if timeline_ms is not None:
        _require_ms(timeline_ms, "Duração da linha do tempo")
    report = ValidationReport(checked=len(track))
    if not track.captions:
        report.add(Issue(IssueLevel.WARNING, CAPTION_TRACK_EMPTY, "A trilha não tem legendas.", "<captions>"))
        return report

    seen: dict[tuple[int, int, str], int] = {}
    previous_start = -1
    for position, caption in enumerate(track.captions, 1):
        path = _path(position)
        label = f"Legenda {position} ({format_timestamp(caption.start_ms)})"
        if not caption.plain_text:
            report.add(Issue(IssueLevel.ERROR, CAPTION_EMPTY_TEXT, f"{label} não tem texto visível; escreva o texto ou remova o bloco.", path))
        if _CONTROL_CHARS.search(caption.text):
            report.add(Issue(IssueLevel.ERROR, CAPTION_CONTROL_CHARACTER, f"{label} contém caracteres de controle; remova-os do texto.", path))
        duration = caption.duration_ms
        if duration <= 0:
            report.add(Issue(
                IssueLevel.ERROR, CAPTION_NON_POSITIVE_DURATION,
                f"{label} termina em {format_timestamp(caption.end_ms)}, antes ou no mesmo instante do início; corrija o tempo final.",
                path,
            ))
        else:
            if duration < rules.min_duration_ms:
                report.add(Issue(
                    IssueLevel.WARNING, CAPTION_DURATION_TOO_SHORT,
                    f"{label} dura {duration} ms; o mínimo recomendado é {rules.min_duration_ms} ms.", path,
                ))
            if duration > rules.max_duration_ms:
                report.add(Issue(
                    IssueLevel.WARNING, CAPTION_DURATION_TOO_LONG,
                    f"{label} dura {duration} ms; divida-a em blocos de até {rules.max_duration_ms} ms.", path,
                ))
            cps = caption.chars_per_second
            if cps > rules.max_chars_per_second + _CPS_TOLERANCE:
                report.add(Issue(
                    IssueLevel.WARNING, CAPTION_READING_SPEED,
                    f"{label} exige {cps:.1f} caracteres/s; o limite é {rules.max_chars_per_second:g}. Encurte o texto ou aumente a duração.",
                    path,
                ))
        plain_lines = caption.plain_lines
        longest = max((len(line) for line in plain_lines), default=0)
        if longest > rules.max_line_length:
            report.add(Issue(
                IssueLevel.WARNING, CAPTION_LINE_TOO_LONG,
                f"{label} tem linha com {longest} caracteres; o limite é {rules.max_line_length} (use wrap_text).", path,
            ))
        if len(plain_lines) > rules.max_lines:
            report.add(Issue(
                IssueLevel.WARNING, CAPTION_TOO_MANY_LINES,
                f"{label} tem {len(plain_lines)} linhas; o limite é {rules.max_lines}.", path,
            ))
        if caption.start_ms < previous_start:
            report.add(Issue(
                IssueLevel.WARNING, CAPTION_OUT_OF_ORDER,
                f"{label} começa antes da legenda anterior; ordene a trilha por tempo.", path,
            ))
        previous_start = max(previous_start, caption.start_ms)
        key = (caption.start_ms, caption.end_ms, caption.plain_text)
        if key in seen:
            report.add(Issue(
                IssueLevel.WARNING, CAPTION_DUPLICATE,
                f"{label} repete exatamente a legenda {seen[key]}; remova a duplicata.", path,
            ))
        else:
            seen[key] = position
        if timeline_ms is not None:
            if caption.start_ms >= timeline_ms:
                report.add(Issue(
                    IssueLevel.ERROR, CAPTION_EXCEEDS_TIMELINE,
                    f"{label} começa após o fim do vídeo ({format_timestamp(timeline_ms)}); remova-a ou ajuste o deslocamento.",
                    path,
                ))
            elif caption.end_ms > timeline_ms:
                report.add(Issue(
                    IssueLevel.WARNING, CAPTION_TRUNCATED_BY_TIMELINE,
                    f"{label} termina após o fim do vídeo e será encurtada para {format_timestamp(timeline_ms)}.",
                    path,
                ))

    _check_overlaps_and_gaps(track, rules, report)
    return report


def _check_overlaps_and_gaps(track: CaptionTrack, rules: CaptionPolicy, report: ValidationReport) -> None:
    ordered = sorted(
        ((caption, position) for position, caption in enumerate(track.captions, 1) if caption.duration_ms > 0),
        key=lambda item: (item[0].start_ms, item[0].end_ms, item[1]),
    )
    overlap_level = IssueLevel.INFO if rules.allow_overlap else IssueLevel.ERROR
    furthest_end, furthest_position = -1, 0
    for caption, position in ordered:
        if furthest_position and caption.start_ms < furthest_end:
            report.add(Issue(
                overlap_level, CAPTION_OVERLAP,
                f"Legenda {position} começa em {format_timestamp(caption.start_ms)}, antes do fim da legenda "
                f"{furthest_position} ({format_timestamp(furthest_end)}); ajuste os tempos para não se sobreporem.",
                _path(position),
            ))
        elif furthest_position and 0 < caption.start_ms - furthest_end < rules.min_gap_ms:
            gap = caption.start_ms - furthest_end
            report.add(Issue(
                IssueLevel.INFO, CAPTION_GAP_TOO_SHORT,
                f"Intervalo de {gap} ms entre as legendas {furthest_position} e {position}; o recomendado é "
                f"0 ms (contíguas) ou ≥ {rules.min_gap_ms} ms.",
                _path(position),
            ))
        if caption.end_ms > furthest_end:
            furthest_end, furthest_position = caption.end_ms, position


def ensure_valid_captions(
    track: CaptionTrack,
    policy: Optional[CaptionPolicy] = None,
    *,
    timeline_ms: Optional[int] = None,
    strict: bool = False,
) -> ValidationReport:
    """Valida e lança exceção se houver erros (ou avisos, com ``strict=True``).

    Returns:
        O relatório, quando aprovado.

    Raises:
        CaptionValidationError: Trilha reprovada.
    """
    report = validate_captions(track, policy, timeline_ms=timeline_ms)
    if report.errors or (strict and report.warnings):
        raise CaptionValidationError(report, strict=strict)
    return report


__all__ = [
    "CAPTIONS_JSON_FORMAT", "CAPTIONS_JSON_VERSION", "CAPTION_ISSUE_CODES", "Caption", "CaptionError",
    "CaptionFormat", "CaptionParseError", "CaptionPolicy", "CaptionPolicyError", "CaptionTrack",
    "CaptionValidationError", "DEFAULT_MAX_CHARS_PER_SECOND", "DEFAULT_MAX_DURATION_MS",
    "DEFAULT_MAX_LINES", "DEFAULT_MAX_LINE_LENGTH", "DEFAULT_MIN_DURATION_MS", "DEFAULT_MIN_GAP_MS",
    "MAX_CAPTION_COUNT", "MAX_CAPTION_TEXT_CHARS", "MAX_INPUT_CHARS", "MAX_TIMESTAMP_MS",
    "detect_caption_format", "ensure_valid_captions", "format_timestamp", "fps_fraction", "frame_to_ms",
    "ms_to_frame", "parse_captions", "parse_json_captions", "parse_srt", "parse_timestamp",
    "strip_markup", "to_json_captions", "to_srt", "validate_captions", "wrap_caption_text", "wrap_text",
    *CAPTION_ISSUE_CODES,
]
