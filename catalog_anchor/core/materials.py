"""Relatório de materiais PBR (bloco ``materials`` do manifesto 3.1) e JSON por engine (P2-15).

Propósito
    Converter os fatos de material coletados pelo adaptador Blender
    (:class:`~catalog_anchor.core.models.MaterialFact`) em:

    * entradas do bloco ``materials`` do manifesto 3.1 —
      ``{"name", "values", "evaluation", "warnings"}`` — via :func:`build_material_report`;
    * documentos JSON *sidecar* por engine (Unreal, Unity, Godot) com o mapeamento de cada
      canal PBR para a propriedade nativa da engine, documentado no próprio arquivo
      (:func:`build_engine_material_document`, :func:`write_engine_material_json`);
    * issues de validação estáveis (:func:`material_report_issues`).

Limites
    * O grafo de nós **não é avaliado**. Só constantes de sockets do Principled BSDF já
      coletadas pelo adaptador são usadas. Socket ligado a outro nó (textura, mix, node
      group...) produz ``evaluation: "not_evaluated"`` e um aviso explicando o motivo —
      nunca um valor inventado.
    * Valores do Blender estão em espaço linear de cena. Engines que guardam cores em sRGB
      (Unity, Godot) recebem a curva sRGB padrão (IEC 61966-2-1), estendida acima de 1 para
      cores HDR. Unreal recebe valores lineares.
    * Os mapeamentos são aproximações documentadas de um único Principled BSDF para o
      modelo de material padrão de cada engine; a aparência final deve ser conferida na engine.
    * Sem ``bpy``; nada aqui altera a cena. A única E/S é :func:`write_engine_material_json`
      (escrita atômica, opcionalmente confinada a um diretório).

Contrato de entrada (``MaterialFact.principled_pbr``)
    Mapeamento ``canal → valor``. Chaves aceitas: nomes canônicos (``base_color``,
    ``metallic``...), nomes de socket do Blender (``"Base Color"``, ``"Emission Strength"``)
    e nomes legados do Blender 3.x (``"Emission"``, ``"Specular"``, ``"Transmission"``,
    ``"Clearcoat"``). Cada valor pode ser:

    * um número ou sequência (cor RGB/RGBA) → constante;
    * um mapeamento ``{"value": ..., "is_linked": bool, "default_value": ...}`` — com
      ``is_linked=True`` o canal fica ``not_evaluated`` (``default_value`` é só informativo).

    Chaves de metadados reservadas: ``linked_inputs``/``linked_sockets``/``linked`` (lista de
    canais ligados), ``normal`` (estado do socket vetorial Normal), ``principled_found``/
    ``found`` (``bool`` explícito) e ``node``/``node_name``/``source_node`` (ignoradas).
    Chaves desconhecidas são ignoradas e listadas no aviso ``MATERIAL_CHANNEL_IGNORED``.

Formato de saída
    ``values`` sempre contém os canais de :data:`CORE_CHANNELS` (``None`` quando não
    coletado ou não avaliado) e, quando presentes na entrada, os canais extras de
    :data:`CHANNEL_SPECS`. Cores são listas RGBA de 4 floats; floats são arredondados a
    :data:`FLOAT_DECIMALS` casas para manter diffs estáveis. ``warnings`` é uma lista de
    textos ``"CÓDIGO: mensagem"`` (ver :data:`MATERIAL_WARNING_CODES`). A lista de materiais é
    ordenada por nome (``casefold`` e depois o nome exato).
"""

from __future__ import annotations

import json
import logging
import math
import numbers
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Final, Literal

from .models import ModelValidationError, SceneFacts
from .paths import confined_output_path, sanitize_basename
from .report import Issue, IssueLevel

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------


class MaterialReportError(ModelValidationError):
    """Entrada de material, engine ou caminho de saída inválidos."""

    prefix = "Relatório de materiais inválido"


class MaterialExportError(OSError):
    """Falha de E/S ao gravar o JSON de materiais (a causa original fica encadeada)."""


# ---------------------------------------------------------------------------
# Constantes públicas
# ---------------------------------------------------------------------------

#: Canal/material lido apenas de constantes de socket.
EVALUATION_CONSTANT: Final = "constant"
#: Canal/material que depende de nós ligados ou de valores inválidos: revisar na engine.
EVALUATION_NOT_EVALUATED: Final = "not_evaluated"
#: Estado de canal (nunca de material) que o adaptador não coletou.
CHANNEL_ABSENT: Final = "absent"
#: Avaliações válidas de um material no manifesto.
MATERIAL_EVALUATIONS: Final[tuple[str, ...]] = (EVALUATION_CONSTANT, EVALUATION_NOT_EVALUATED)

#: Casas decimais dos floats publicados (sockets do Blender são float32: ~7 dígitos úteis).
FLOAT_DECIMALS: Final = 6
#: Alpha a partir do qual o material é tratado como opaco.
OPAQUE_ALPHA_THRESHOLD: Final = 1.0 - 1e-6
#: IOR dielétrico neutro do Principled BSDF (F0 = 4 %).
NEUTRAL_IOR: Final = 1.5
#: ``Specular IOR Level`` neutro do Principled BSDF 4.x (sem ajuste de F0).
NEUTRAL_SPECULAR_IOR_LEVEL: Final = 0.5
#: Unreal: ``F0 = 0.08 × Specular`` (Specular 0,5 → F0 4 %).
UNREAL_SPECULAR_F0_SCALE: Final = 0.08
#: Godot/Filament: ``F0 = 0.16 × specular²`` (metallic_specular 0,5 → F0 4 %).
GODOT_SPECULAR_F0_SCALE: Final = 0.16

#: Identificador e versão do documento JSON por engine.
MATERIAL_MAPPING_SCHEMA: Final = "catalog_anchor.material_mapping/v1"
MATERIAL_MAPPING_SCHEMA_VERSION: Final = 1

# Códigos de aviso (estáveis; usados no manifesto e em ``material_report_issues``).
W_CHANNEL_LINKED: Final = "MATERIAL_CHANNEL_LINKED"
W_CHANNEL_IGNORED: Final = "MATERIAL_CHANNEL_IGNORED"
W_VALUE_INVALID: Final = "MATERIAL_VALUE_INVALID"
W_VALUE_NON_FINITE: Final = "MATERIAL_VALUE_NON_FINITE"
W_VALUE_CLAMPED: Final = "MATERIAL_VALUE_CLAMPED"
W_PRINCIPLED_MISSING: Final = "MATERIAL_PRINCIPLED_MISSING"
W_NO_NODES: Final = "MATERIAL_NO_NODES"
W_NODE_GROUPS: Final = "MATERIAL_NODE_GROUPS"
W_DUPLICATE_NAME: Final = "MATERIAL_DUPLICATE_NAME"
W_ENGINE_REVIEW_REQUIRED: Final = "MATERIAL_ENGINE_REVIEW_REQUIRED"
W_ENGINE_TRANSPARENCY: Final = "MATERIAL_ENGINE_TRANSPARENCY"
W_ENGINE_CHANNEL_UNSUPPORTED: Final = "MATERIAL_ENGINE_CHANNEL_UNSUPPORTED"

#: Severidade de cada código quando convertido em :class:`Issue`. Sockets ligados a
#: texturas são o caso comum, por isso são informativos; dados corrompidos são avisos.
MATERIAL_ISSUE_LEVELS: Final[Mapping[str, IssueLevel]] = MappingProxyType({
    W_CHANNEL_LINKED: IssueLevel.INFO,
    W_CHANNEL_IGNORED: IssueLevel.INFO,
    W_NO_NODES: IssueLevel.INFO,
    W_NODE_GROUPS: IssueLevel.INFO,
    W_VALUE_INVALID: IssueLevel.WARNING,
    W_VALUE_NON_FINITE: IssueLevel.WARNING,
    W_VALUE_CLAMPED: IssueLevel.WARNING,
    W_PRINCIPLED_MISSING: IssueLevel.WARNING,
    W_DUPLICATE_NAME: IssueLevel.WARNING,
    W_ENGINE_REVIEW_REQUIRED: IssueLevel.WARNING,
    W_ENGINE_TRANSPARENCY: IssueLevel.INFO,
    W_ENGINE_CHANNEL_UNSUPPORTED: IssueLevel.WARNING,
})

#: Todos os códigos de aviso que este módulo pode emitir.
MATERIAL_WARNING_CODES: Final[frozenset[str]] = frozenset(MATERIAL_ISSUE_LEVELS)

_WARNING_TEXT = re.compile(r"(?P<code>[A-Z][A-Z0-9_]*): (?P<message>.*)", re.DOTALL)

# ---------------------------------------------------------------------------
# Especificação dos canais
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChannelSpec:
    """Canal PBR publicado no bloco ``values``.

    Attributes:
        name: Chave canônica (``snake_case``).
        kind: ``"scalar"`` (float) ou ``"color"`` (lista RGBA).
        minimum: Menor valor aceito (componentes de cor incluídos); abaixo disso é limitado.
        maximum: Maior valor aceito ou ``None`` (sem teto, por exemplo cores HDR).
        blender_sockets: Nomes de socket do Blender (o primeiro é o atual).
        description: Descrição curta em pt-BR.
        core: ``True`` quando o canal aparece sempre em ``values``.
    """

    name: str
    kind: Literal["scalar", "color"]
    minimum: float
    maximum: float | None
    blender_sockets: tuple[str, ...]
    description: str
    core: bool = True

    def bounds_text(self) -> str:
        """Faixa legível, por exemplo ``[0, 1]`` ou ``[0, ∞)``."""
        upper = "∞)" if self.maximum is None else f"{self.maximum:g}]"
        return f"[{self.minimum:g}, {upper}"


# Faixas conferidas na declaração do nó Principled BSDF/Normal Map do Blender 4.2–5.x.
CHANNEL_SPECS: Final[tuple[ChannelSpec, ...]] = (
    ChannelSpec("base_color", "color", 0.0, 1.0, ("Base Color",), "Cor base (albedo) linear RGBA."),
    ChannelSpec("metallic", "scalar", 0.0, 1.0, ("Metallic",), "Metalicidade."),
    ChannelSpec("roughness", "scalar", 0.0, 1.0, ("Roughness",), "Rugosidade perceptual."),
    ChannelSpec("alpha", "scalar", 0.0, 1.0, ("Alpha",), "Opacidade."),
    ChannelSpec("emission_color", "color", 0.0, None, ("Emission Color", "Emission"), "Cor de emissão linear RGBA."),
    ChannelSpec("emission_strength", "scalar", 0.0, 1_000_000.0, ("Emission Strength",), "Intensidade de emissão."),
    ChannelSpec("normal_strength", "scalar", 0.0, 10.0, ("Normal Strength", "Normal Map Strength"),
                "Intensidade do nó Normal Map ligado ao socket Normal."),
    ChannelSpec("ior", "scalar", 1.0, 1000.0, ("IOR",), "Índice de refração.", core=False),
    ChannelSpec("specular_ior_level", "scalar", 0.0, 1.0, ("Specular IOR Level", "Specular"),
                "Ajuste de reflexão especular (0,5 = neutro).", core=False),
    ChannelSpec("transmission_weight", "scalar", 0.0, 1.0, ("Transmission Weight", "Transmission"),
                "Peso de transmissão (vidro).", core=False),
    ChannelSpec("coat_weight", "scalar", 0.0, 1.0, ("Coat Weight", "Clearcoat"), "Peso do verniz (clear coat).",
                core=False),
)

#: Especificação por nome canônico, em ordem estável.
CHANNELS: Final[Mapping[str, ChannelSpec]] = MappingProxyType({spec.name: spec for spec in CHANNEL_SPECS})
#: Canais sempre presentes em ``values``.
CORE_CHANNELS: Final[tuple[str, ...]] = tuple(spec.name for spec in CHANNEL_SPECS if spec.core)
#: Canais publicados somente quando coletados.
EXTRA_CHANNELS: Final[tuple[str, ...]] = tuple(spec.name for spec in CHANNEL_SPECS if not spec.core)


def _normalize_key(key: str) -> str:
    return re.sub(r"[\s\-]+", "_", key.strip().casefold())


_ALIASES: Final[Mapping[str, str]] = MappingProxyType({
    **{spec.name: spec.name for spec in CHANNEL_SPECS},
    **{_normalize_key(socket): spec.name for spec in CHANNEL_SPECS for socket in spec.blender_sockets},
    "coat": "coat_weight",
})
_LINKED_LIST_KEYS: Final = frozenset({"linked", "linked_inputs", "linked_sockets"})
_FOUND_KEYS: Final = frozenset({"principled_found", "found"})
_NORMAL_KEY: Final = "normal"
_IGNORED_META_KEYS: Final = frozenset({"node", "node_name", "source_node"})

# ---------------------------------------------------------------------------
# Resultados da análise
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MaterialWarning:
    """Aviso de um material com código estável.

    Attributes:
        code: Código em MAIÚSCULAS (ver :data:`MATERIAL_WARNING_CODES`).
        message: Texto acionável em pt-BR.
        channel: Canal relacionado, quando houver.
    """

    code: str
    message: str
    channel: str | None = None

    def to_text(self) -> str:
        """Forma publicada no manifesto: ``"CÓDIGO: mensagem"``."""
        return f"{self.code}: {self.message}"

    @classmethod
    def from_text(cls, text: str) -> MaterialWarning:
        """Reconstrói um aviso publicado por :meth:`to_text`.

        Raises:
            MaterialReportError: Texto fora do formato ``"CÓDIGO: mensagem"``.
        """
        match = _WARNING_TEXT.fullmatch(text) if isinstance(text, str) else None
        if match is None:
            raise MaterialReportError([f"Aviso de material fora do formato 'CÓDIGO: mensagem': {text!r}."])
        return cls(match.group("code"), match.group("message"))


@dataclass(frozen=True)
class ChannelReading:
    """Resultado da leitura de um canal.

    Attributes:
        channel: Nome canônico.
        value: Float, lista RGBA ou ``None`` (ausente/não avaliado).
        evaluation: ``"constant"``, ``"not_evaluated"`` ou ``"absent"``.
        source_key: Chave original em ``principled_pbr`` (``""`` quando ausente).
        linked: ``True`` quando o socket está ligado a outro nó.
        socket_default: Valor padrão do socket ligado (informativo; nunca publicado como valor).
    """

    channel: str
    value: Any
    evaluation: str
    source_key: str = ""
    linked: bool = False
    socket_default: Any = None

    @property
    def is_constant(self) -> bool:
        """``True`` quando ``value`` é utilizável."""
        return self.evaluation == EVALUATION_CONSTANT


@dataclass(frozen=True)
class MaterialAnalysis:
    """Análise completa de um material.

    Attributes:
        name: Nome do material.
        evaluation: ``"constant"`` ou ``"not_evaluated"``.
        channels: Leitura de cada canal de :data:`CHANNEL_SPECS`, na mesma ordem.
        warnings: Avisos em ordem determinística.
        users: Objetos que usam o material (ordenados).
    """

    name: str
    evaluation: str
    channels: tuple[ChannelReading, ...]
    warnings: tuple[MaterialWarning, ...] = ()
    users: tuple[str, ...] = ()

    def reading(self, channel: str) -> ChannelReading:
        """Leitura de ``channel``.

        Raises:
            MaterialReportError: Canal desconhecido.
        """
        for item in self.channels:
            if item.channel == channel:
                return item
        raise MaterialReportError([f"Canal desconhecido: {channel!r} (válidos: {', '.join(CHANNELS)})."])

    def value(self, channel: str) -> Any:
        """Valor publicado de ``channel`` (``None`` se ausente ou não avaliado)."""
        return self.reading(channel).value

    @property
    def not_evaluated_channels(self) -> tuple[str, ...]:
        """Canais que precisam de revisão manual."""
        return tuple(item.channel for item in self.channels if item.evaluation == EVALUATION_NOT_EVALUATED)

    @property
    def linked_channels(self) -> tuple[str, ...]:
        """Canais cujo socket está ligado a outro nó."""
        return tuple(item.channel for item in self.channels if item.linked)

    def to_manifest_entry(self) -> dict[str, Any]:
        """Entrada do bloco ``materials`` do manifesto 3.1."""
        values: dict[str, Any] = {}
        for item in self.channels:
            if CHANNELS[item.channel].core or item.evaluation != CHANNEL_ABSENT:
                values[item.channel] = _copy_value(item.value)
        return {
            "name": self.name,
            "values": values,
            "evaluation": self.evaluation,
            "warnings": [warning.to_text() for warning in self.warnings],
        }


# ---------------------------------------------------------------------------
# Normalização da entrada
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _MaterialInput:
    name: str
    principled_pbr: Mapping[Any, Any]
    principled_valid: bool
    use_nodes: bool | None
    diffuse_color: Any
    node_types: tuple[str, ...]
    node_group_names: tuple[str, ...]
    users: tuple[str, ...]


def _text_tuple(value: Any) -> tuple[str, ...]:
    if value is None or isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        return ()
    return tuple(sorted({str(item) for item in value if item is not None}))


def _coerce_material(item: Any, index: int) -> _MaterialInput:
    if isinstance(item, Mapping):
        getter: Callable[[str, Any], Any] = lambda key, default=None: item.get(key, default)  # noqa: E731
    elif hasattr(item, "name") and hasattr(item, "principled_pbr"):
        getter = lambda key, default=None: getattr(item, key, default)  # noqa: E731
    else:
        raise MaterialReportError([
            f"materials[{index}] deve ser MaterialFact ou dicionário com 'name'; recebido: {type(item).__name__}."
        ])
    name = getter("name", None)
    if not isinstance(name, str) or not name.strip():
        raise MaterialReportError([f"materials[{index}].name deve ser um texto não vazio; recebido: {name!r}."])
    principled = getter("principled_pbr", None)
    valid = principled is None or isinstance(principled, Mapping)
    use_nodes = getter("use_nodes", None)
    users = getter("users", None)
    if users is None:
        users = getter("used_by", ())
    return _MaterialInput(
        name=name,
        principled_pbr=principled if isinstance(principled, Mapping) else {},
        principled_valid=valid,
        use_nodes=use_nodes if isinstance(use_nodes, bool) else None,
        diffuse_color=getter("diffuse_color", None),
        node_types=_text_tuple(getter("node_types", ())),
        node_group_names=_text_tuple(getter("node_group_names", ())),
        users=_text_tuple(users),
    )


def _material_items(materials: Any) -> list[Any]:
    if isinstance(materials, SceneFacts):
        return list(materials.materials)
    if materials is None or isinstance(materials, (str, bytes, Mapping)) or not isinstance(materials, Iterable):
        raise MaterialReportError([
            "materials deve ser SceneFacts ou uma sequência de MaterialFact/dicionários; "
            f"recebido: {type(materials).__name__}."
        ])
    return list(materials)


# ---------------------------------------------------------------------------
# Conversões seguras
# ---------------------------------------------------------------------------


def _round(value: float) -> float:
    return round(float(value), FLOAT_DECIMALS) + 0.0  # ``+ 0.0`` normaliza -0.0


def _copy_value(value: Any) -> Any:
    return list(value) if isinstance(value, list) else value


def _is_number(value: Any) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool)


def _as_sequence(value: Any) -> list[Any] | None:
    """Converte sequências (inclusive ``bpy_prop_array``/``mathutils.Color``) em lista."""
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Iterable):
        return None
    try:
        return list(value)
    except TypeError:
        return None


def _describe(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def _clamp_component(spec: ChannelSpec, value: float) -> tuple[float, bool]:
    clamped = max(spec.minimum, value)
    if spec.maximum is not None:
        clamped = min(spec.maximum, clamped)
    return clamped, clamped != value


def _convert(spec: ChannelSpec, raw: Any, socket: str) -> tuple[Any, str, list[MaterialWarning]]:
    """Converte ``raw`` conforme ``spec``; retorna ``(valor, avaliação, avisos)``."""
    if spec.kind == "scalar":
        items = [raw] if _is_number(raw) else _as_sequence(raw)
        if items is None or len(items) != 1 or not _is_number(items[0]):
            return None, EVALUATION_NOT_EVALUATED, [MaterialWarning(
                W_VALUE_INVALID,
                f"'{socket}' deve ser um número; recebido: {_describe(raw)}. Revise o valor no Blender.",
                spec.name,
            )]
    else:
        items = _as_sequence(raw)
        if items is None or len(items) not in (3, 4) or not all(_is_number(item) for item in items):
            return None, EVALUATION_NOT_EVALUATED, [MaterialWarning(
                W_VALUE_INVALID,
                f"'{socket}' deve ser uma cor RGB/RGBA numérica; recebido: {_describe(raw)}.",
                spec.name,
            )]
        if len(items) == 3:
            items = [*items, 1.0]
    numbers_ = [float(item) for item in items]
    if not all(math.isfinite(item) for item in numbers_):
        return None, EVALUATION_NOT_EVALUATED, [MaterialWarning(
            W_VALUE_NON_FINITE,
            f"'{socket}' contém NaN ou infinito ({_describe(raw)}); corrija o valor no Blender.",
            spec.name,
        )]
    warnings: list[MaterialWarning] = []
    result: list[float] = []
    clamped_any = False
    for index, item in enumerate(numbers_):
        if spec.kind == "color" and index == 3:
            clamped, changed = min(1.0, max(0.0, item)), not 0.0 <= item <= 1.0
        else:
            clamped, changed = _clamp_component(spec, item)
        clamped_any = clamped_any or changed
        result.append(_round(clamped))
    if clamped_any:
        warnings.append(MaterialWarning(
            W_VALUE_CLAMPED,
            f"'{socket}' fora da faixa {spec.bounds_text()} ({_describe(raw)}); valor limitado para "
            f"{_describe(result if spec.kind == 'color' else result[0])}.",
            spec.name,
        ))
    return (result if spec.kind == "color" else result[0]), EVALUATION_CONSTANT, warnings


def _parse_linked_list(raw: Any) -> tuple[set[str], list[str]]:
    """Retorna ``(canais_ligados, entradas_não_reconhecidas)`` de uma lista de metadados."""
    entries = [raw] if isinstance(raw, str) else (_as_sequence(raw) or [])
    linked: set[str] = set()
    unknown: list[str] = []
    for entry in entries:
        if not isinstance(entry, str):
            unknown.append(_describe(entry))
            continue
        norm = _normalize_key(entry)
        if norm == _NORMAL_KEY:
            linked.add(_NORMAL_KEY)
        elif norm in _ALIASES:
            linked.add(_ALIASES[norm])
        else:
            unknown.append(entry)
    return linked, unknown


@dataclass(frozen=True)
class _RawEntry:
    key: str
    value: Any
    linked: bool
    has_value: bool
    socket_default: Any
    flag_valid: bool


def _split_entry(key: str, raw: Any) -> _RawEntry:
    if not isinstance(raw, Mapping):
        return _RawEntry(key, raw, False, True, None, True)
    flag = raw.get("is_linked", raw.get("linked", False))
    default = next((raw[name] for name in ("socket_default_value", "default_value", "default") if name in raw), None)
    return _RawEntry(
        key=key,
        value=raw.get("value"),
        linked=flag is True,
        has_value=raw.get("value") is not None,
        socket_default=default,
        flag_valid=isinstance(flag, bool),
    )


# ---------------------------------------------------------------------------
# Análise
# ---------------------------------------------------------------------------


def _collect_entries(
    pbr: Mapping[Any, Any],
) -> tuple[dict[str, _RawEntry], set[str], bool | None, bool, list[str]]:
    """Separa canais, metadados e chaves ignoradas de ``principled_pbr`` (ordem determinística)."""
    entries: dict[str, _RawEntry] = {}
    linked_meta: set[str] = set()
    found: bool | None = None
    normal_linked = False
    ignored: list[str] = []
    for key in sorted(pbr, key=lambda item: (str(type(item)), str(item))):
        raw = pbr[key]
        if not isinstance(key, str) or not key.strip():
            ignored.append(_describe(key))
            continue
        norm = _normalize_key(key)
        if norm in _LINKED_LIST_KEYS:
            channels, unknown = _parse_linked_list(raw)
            normal_linked = normal_linked or _NORMAL_KEY in channels
            linked_meta.update(channels - {_NORMAL_KEY})
            ignored.extend(f"{key}[{item}]" for item in unknown)
        elif norm in _FOUND_KEYS:
            if isinstance(raw, bool):
                found = raw
            else:
                ignored.append(key)
        elif norm == _NORMAL_KEY:
            normal_linked = normal_linked or raw is True or (isinstance(raw, Mapping) and _split_entry(key, raw).linked)
        elif norm in _IGNORED_META_KEYS:
            logger.debug("Metadado de material ignorado: %s", key)
        elif norm in _ALIASES:
            channel = _ALIASES[norm]
            previous = entries.get(channel)
            if previous is None:
                entries[channel] = _split_entry(key, raw)
            elif _normalize_key(previous.key) != channel and norm == channel:
                ignored.append(previous.key)  # a chave canônica prevalece sobre o alias
                entries[channel] = _split_entry(key, raw)
            else:
                ignored.append(key)
        else:
            ignored.append(key)
    return entries, linked_meta, found, normal_linked, ignored


def _read_channel(spec: ChannelSpec, entry: _RawEntry | None, linked_meta: set[str],
                  normal_linked: bool) -> tuple[ChannelReading, list[MaterialWarning]]:
    socket = spec.blender_sockets[0]
    if entry is None:
        if spec.name in linked_meta:
            return ChannelReading(spec.name, None, EVALUATION_NOT_EVALUATED, linked=True), [MaterialWarning(
                W_CHANNEL_LINKED,
                f"O socket '{socket}' está ligado a outro nó; o grafo não é avaliado — configure o valor na engine.",
                spec.name,
            )]
        if spec.name == "normal_strength" and normal_linked:
            return ChannelReading(spec.name, None, EVALUATION_NOT_EVALUATED, linked=True), [MaterialWarning(
                W_CHANNEL_LINKED,
                "O socket 'Normal' está ligado (mapa de normal), mas a intensidade do nó Normal Map não foi "
                "coletada; ajuste a escala do normal map na engine.",
                spec.name,
            )]
        return ChannelReading(spec.name, None, CHANNEL_ABSENT), []

    socket = spec.blender_sockets[0] if _normalize_key(entry.key) == spec.name else entry.key
    if not entry.flag_valid:
        return ChannelReading(spec.name, None, EVALUATION_NOT_EVALUATED, entry.key), [MaterialWarning(
            W_VALUE_INVALID,
            f"O indicador de ligação de '{socket}' deve ser booleano; o canal não pôde ser avaliado.",
            spec.name,
        )]
    if entry.linked or spec.name in linked_meta:
        default = None
        if entry.socket_default is not None:
            converted, evaluation, _ = _convert(spec, entry.socket_default, socket)
            default = converted if evaluation == EVALUATION_CONSTANT else None
        return ChannelReading(spec.name, None, EVALUATION_NOT_EVALUATED, entry.key, True, default), [MaterialWarning(
            W_CHANNEL_LINKED,
            f"O socket '{socket}' está ligado a outro nó; o grafo não é avaliado — configure o valor na engine.",
            spec.name,
        )]
    if not entry.has_value:
        return ChannelReading(spec.name, None, EVALUATION_NOT_EVALUATED, entry.key), [MaterialWarning(
            W_VALUE_INVALID,
            f"'{socket}' foi coletado sem valor; reexecute a coleta ou revise o material.",
            spec.name,
        )]
    value, evaluation, warnings = _convert(spec, entry.value, socket)
    return ChannelReading(spec.name, value, evaluation, entry.key), warnings


def analyze_material(material: Any) -> MaterialAnalysis:
    """Analisa um material sem avaliar o grafo de nós.

    Args:
        material: :class:`MaterialFact`, objeto equivalente (atributos ``name`` e
            ``principled_pbr``) ou dicionário — inclusive entradas de manifestos v2/v3
            (``used_by`` é aceito como sinônimo de ``users``).

    Returns:
        Análise imutável com leitura de cada canal, avaliação e avisos.

    Raises:
        MaterialReportError: Entrada sem nome textual ou de tipo não suportado.
    """
    return _analyze(_coerce_material(material, 0))


def _analyze(item: _MaterialInput) -> MaterialAnalysis:
    head: list[MaterialWarning] = []
    channel_warnings: list[MaterialWarning] = []
    tail: list[MaterialWarning] = []
    if not item.principled_valid:
        head.append(MaterialWarning(
            W_VALUE_INVALID, "principled_pbr deve ser um dicionário; os valores do material foram descartados."
        ))
    entries, linked_meta, found, normal_linked, ignored = _collect_entries(item.principled_pbr)
    has_principled = found if found is not None else bool(entries or linked_meta or normal_linked)
    if not has_principled and (entries or linked_meta):
        ignored.extend(entry.key for entry in entries.values())
        ignored.extend(sorted(linked_meta))
        entries, linked_meta = {}, set()

    readings: list[ChannelReading] = []
    fallback = False
    for spec in CHANNEL_SPECS:
        reading, warnings = _read_channel(spec, entries.get(spec.name), linked_meta, normal_linked)
        readings.append(reading)
        channel_warnings.extend(warnings)

    if not has_principled:
        if item.use_nodes is False and item.diffuse_color is not None:
            value, evaluation, warnings = _convert(CHANNELS["base_color"], item.diffuse_color, "Viewport Display Color")
            readings[0] = ChannelReading("base_color", value, evaluation, "diffuse_color")
            channel_warnings.extend(warnings)
            fallback = evaluation == EVALUATION_CONSTANT
            head.append(MaterialWarning(
                W_NO_NODES,
                "Material sem nós: a cor base vem da cor de exibição do viewport (diffuse_color); "
                "demais canais não foram coletados.",
            ))
        else:
            head.append(MaterialWarning(
                W_PRINCIPLED_MISSING,
                "Nenhum valor de Principled BSDF foi coletado; conecte um Principled BSDF à saída ativa do "
                "material ou configure o material manualmente na engine.",
            ))

    groups = item.node_group_names or (("<GROUP>",) if "GROUP" in item.node_types else ())
    if groups:
        tail.append(MaterialWarning(
            W_NODE_GROUPS,
            f"O material usa node groups ({', '.join(groups)}); valores ligados a eles não são avaliados e "
            "glTF não exporta node groups.",
        ))
    if ignored:
        unique = sorted(set(ignored), key=lambda text: (text.casefold(), text))
        logger.debug("Material %s: chaves ignoradas %s", item.name, unique)
        tail.append(MaterialWarning(
            W_CHANNEL_IGNORED,
            f"Chaves não mapeadas ou duplicadas foram ignoradas: {', '.join(unique)}.",
        ))

    any_not_evaluated = any(reading.evaluation == EVALUATION_NOT_EVALUATED for reading in readings)
    constant = (has_principled or fallback) and not any_not_evaluated
    return MaterialAnalysis(
        name=item.name,
        evaluation=EVALUATION_CONSTANT if constant else EVALUATION_NOT_EVALUATED,
        channels=tuple(readings),
        warnings=tuple(dict.fromkeys([*head, *channel_warnings, *tail])),
        users=item.users,
    )


def analyze_materials(materials: Any) -> tuple[MaterialAnalysis, ...]:
    """Analisa vários materiais com deduplicação e ordenação estável.

    Args:
        materials: :class:`SceneFacts` (usa ``materials``) ou sequência de
            :class:`MaterialFact`/dicionários. Sequência vazia é válida.

    Returns:
        Análises ordenadas por ``(nome.casefold(), nome)``. Nomes repetidos mantêm a
        primeira ocorrência e recebem o aviso ``MATERIAL_DUPLICATE_NAME``.

    Raises:
        MaterialReportError: ``materials`` não é uma sequência ou contém item inválido.
    """
    items = [_coerce_material(item, index) for index, item in enumerate(_material_items(materials))]
    first: dict[str, _MaterialInput] = {}
    counts: dict[str, int] = {}
    for item in items:
        first.setdefault(item.name, item)
        counts[item.name] = counts.get(item.name, 0) + 1
    analyses: list[MaterialAnalysis] = []
    for name, item in first.items():
        analysis = _analyze(item)
        if counts[name] > 1:
            duplicate = MaterialWarning(
                W_DUPLICATE_NAME,
                f"{counts[name]} entradas usam o nome '{name}'; somente a primeira foi considerada. "
                "Renomeie os materiais para nomes únicos.",
            )
            analysis = MaterialAnalysis(analysis.name, analysis.evaluation, analysis.channels,
                                        (duplicate, *analysis.warnings), analysis.users)
        analyses.append(analysis)
    return tuple(sorted(analyses, key=lambda item: (item.name.casefold(), item.name)))


def build_material_report(materials: Any) -> list[dict[str, Any]]:
    """Gera o bloco ``materials`` do manifesto 3.1.

    Args:
        materials: :class:`SceneFacts`, sequência de :class:`MaterialFact` ou dicionários
            (inclusive entradas ``materials`` de manifestos v2/v3 para migração).

    Returns:
        Lista JSON-serializável de ``{"name", "values", "evaluation", "warnings"}`` ordenada
        por nome; ``values`` contém sempre :data:`CORE_CHANNELS`.

    Raises:
        MaterialReportError: Entrada inválida (tipo ou nome).
    """
    return [analysis.to_manifest_entry() for analysis in analyze_materials(materials)]


def material_report_issues(materials: Any) -> list[Issue]:
    """Converte os avisos de material em issues de validação.

    Args:
        materials: Mesma entrada de :func:`analyze_materials` ou uma sequência de
            :class:`MaterialAnalysis` já calculadas.

    Returns:
        Issues com ``path`` igual ao nome do material e severidade de
        :data:`MATERIAL_ISSUE_LEVELS`, em ordem determinística (``Issue.sort_key``).

    Raises:
        MaterialReportError: Entrada inválida.
    """
    items = _material_items(materials)
    if items and all(isinstance(item, MaterialAnalysis) for item in items):
        analyses: tuple[MaterialAnalysis, ...] = tuple(items)
    else:
        analyses = analyze_materials(items)
    issues = {
        Issue(MATERIAL_ISSUE_LEVELS.get(warning.code, IssueLevel.WARNING), warning.code, warning.message, analysis.name)
        for analysis in analyses
        for warning in analysis.warnings
    }
    return sorted(issues, key=Issue.sort_key)


# ---------------------------------------------------------------------------
# Conversões fotométricas
# ---------------------------------------------------------------------------


def linear_to_srgb(value: float) -> float:
    """Codifica um componente linear na curva sRGB (IEC 61966-2-1), estendida acima de 1.

    Args:
        value: Componente linear; negativos viram 0.

    Returns:
        Componente codificado em sRGB (pode passar de 1 para cores HDR).

    Raises:
        ValueError: ``value`` não é finito.
    """
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Componente de cor não finito: {value!r}.")
    if number <= 0.0:
        return 0.0
    if number <= 0.0031308:
        return 12.92 * number
    return 1.055 * number ** (1.0 / 2.4) - 0.055


def dielectric_f0(ior: float = NEUTRAL_IOR, specular_ior_level: float = NEUTRAL_SPECULAR_IOR_LEVEL) -> float:
    """Reflectância especular em incidência normal (F0) de um dielétrico do Principled BSDF.

    ``F0 = ((ior − 1)/(ior + 1))² × 2 × specular_ior_level`` — 0,5 é neutro e 1 dobra F0
    (semântica do Blender 4.x).

    Args:
        ior: Índice de refração (≥ 1).
        specular_ior_level: Ajuste de nível especular em [0, 1].

    Returns:
        F0 em [0, 1].

    Raises:
        ValueError: Argumentos não finitos ou fora da faixa.
    """
    if not (math.isfinite(ior) and ior >= 1.0):
        raise ValueError(f"ior deve ser finito e ≥ 1; recebido: {ior!r}.")
    if not (math.isfinite(specular_ior_level) and 0.0 <= specular_ior_level <= 1.0):
        raise ValueError(f"specular_ior_level deve estar em [0, 1]; recebido: {specular_ior_level!r}.")
    return min(1.0, ((ior - 1.0) / (ior + 1.0)) ** 2 * 2.0 * specular_ior_level)


# ---------------------------------------------------------------------------
# Mapeamento por engine
# ---------------------------------------------------------------------------

#: Engines com mapeamento de material.
MATERIAL_ENGINES: Final[tuple[str, ...]] = ("godot", "unity", "unreal")


@dataclass(frozen=True)
class EnginePropertyMapping:
    """Documentação de uma propriedade de destino.

    Attributes:
        property: Nome da propriedade/configuração na engine.
        channels: Canais PBR de origem.
        conversion: Fórmula/regra de conversão em pt-BR.
        kind: ``"property"`` (valor numérico) ou ``"setting"`` (configuração do material).
    """

    property: str
    channels: tuple[str, ...]
    conversion: str
    kind: Literal["property", "setting"] = "property"

    def to_dict(self) -> dict[str, Any]:
        """Forma publicada no bloco ``mapping`` do documento."""
        return {"property": self.property, "kind": self.kind, "channels": list(self.channels),
                "conversion": self.conversion}


@dataclass(frozen=True)
class EngineMaterialProfile:
    """Modelo de material de destino e seu mapeamento documentado.

    Attributes:
        id: Identificador (``MATERIAL_ENGINES``).
        label: Nome legível.
        material_model: Shader/modelo de material de destino.
        color_space: Espaço de cor dos valores de cor publicados.
        engine_versions: Versões de referência do mapeamento.
        mappings: Propriedades e configurações, em ordem estável.
        notes: Observações gerais em pt-BR.
    """

    id: str
    label: str
    material_model: str
    color_space: str
    engine_versions: tuple[str, ...]
    mappings: tuple[EnginePropertyMapping, ...]
    notes: tuple[str, ...] = ()


_P = EnginePropertyMapping

ENGINE_MATERIAL_PROFILES: Final[Mapping[str, EngineMaterialProfile]] = MappingProxyType({
    "unreal": EngineMaterialProfile(
        id="unreal",
        label="Unreal Engine",
        material_model="Material Editor — Surface / Default Lit",
        color_space="linear",
        engine_versions=("5.3", "5.4", "5.5"),
        mappings=(
            _P("BaseColor", ("base_color",), "RGB linear de base_color (alpha descartado)."),
            _P("Metallic", ("metallic",), "Cópia direta."),
            _P("Specular", ("ior", "specular_ior_level"),
               "F0 = ((ior−1)/(ior+1))² × 2 × specular_ior_level; Specular = min(1, F0 / 0,08). "
               "Ausentes usam ior 1,5 e nível 0,5 (Specular 0,5)."),
            _P("Roughness", ("roughness",), "Cópia direta (rugosidade perceptual em ambos)."),
            _P("EmissiveColor", ("emission_color", "emission_strength"),
               "RGB linear de emission_color × emission_strength, sem compensação de exposição."),
            _P("Opacity", ("alpha",), "Cópia direta; só tem efeito com BlendMode Translucent/Masked."),
            _P("NormalStrength", ("normal_strength",),
               "Sem entrada nativa: use como parâmetro escalar de Material Instance (ex.: FlattenNormal)."),
            _P("BlendMode", ("alpha",), "Opaque se alpha ≥ 1; Translucent se alpha < 1; revisar se alpha ligado.",
               "setting"),
            _P("ShadingModel", (), "Sempre DefaultLit.", "setting"),
        ),
        notes=(
            "Cores em espaço linear, como no Blender.",
            "Transmissão e clear coat exigem outros shading models (Thin Translucent/Clear Coat) e são apenas sinalizados.",
        ),
    ),
    "unity": EngineMaterialProfile(
        id="unity",
        label="Unity (URP)",
        material_model="Universal Render Pipeline/Lit — workflow Metallic",
        color_space="sRGB",
        engine_versions=("2022.3", "6000.0"),
        mappings=(
            _P("_BaseColor", ("base_color", "alpha"),
               "RGB de base_color codificado em sRGB (Unity guarda Color em gama) + alpha (1 se ausente)."),
            _P("_Metallic", ("metallic",), "Cópia direta."),
            _P("_Smoothness", ("roughness",), "1 − roughness (smoothness perceptual)."),
            _P("_EmissionColor", ("emission_color", "emission_strength"),
               "emission_color × emission_strength (linear) codificado em sRGB estendido (cor HDR)."),
            _P("_BumpScale", ("normal_strength",), "Cópia direta (escala do normal map)."),
            _P("_Surface", ("alpha",), "0 (Opaque) se alpha ≥ 1; 1 (Transparent) se alpha < 1."),
            _P("shader", (), "Universal Render Pipeline/Lit.", "setting"),
            _P("keywords", ("emission_color", "emission_strength", "alpha"),
               "_EMISSION quando há emissão; _SURFACE_TYPE_TRANSPARENT quando transparente.", "setting"),
        ),
        notes=(
            "Valores de Color em sRGB (gama), como o Inspector e Material.SetColor esperam.",
            "URP Lit (Metallic) não expõe nível especular/IOR, transmissão nem clear coat; esses canais são sinalizados.",
            "Built-in (Standard) e HDRP usam outros nomes de propriedade (_Color/_Glossiness, _EmissiveColor).",
        ),
    ),
    "godot": EngineMaterialProfile(
        id="godot",
        label="Godot",
        material_model="StandardMaterial3D",
        color_space="sRGB",
        engine_versions=("4.2", "4.3", "4.4"),
        mappings=(
            _P("albedo_color", ("base_color", "alpha"), "RGB de base_color em sRGB + alpha (1 se ausente)."),
            _P("metallic", ("metallic",), "Cópia direta."),
            _P("metallic_specular", ("ior", "specular_ior_level"),
               "F0 = ((ior−1)/(ior+1))² × 2 × specular_ior_level; metallic_specular = min(1, √(F0 / 0,16))."),
            _P("roughness", ("roughness",), "Cópia direta."),
            _P("emission", ("emission_color",), "RGB de emission_color em sRGB."),
            _P("emission_energy_multiplier", ("emission_strength",), "Cópia direta."),
            _P("normal_scale", ("normal_strength",), "Cópia direta."),
            _P("clearcoat", ("coat_weight",), "Cópia direta."),
            _P("transparency", ("alpha",), "DISABLED se alpha ≥ 1; ALPHA se alpha < 1.", "setting"),
            _P("emission_enabled", ("emission_color", "emission_strength"),
               "true quando emission_strength > 0 e a cor não é preta.", "setting"),
            _P("clearcoat_enabled", ("coat_weight",), "true quando coat_weight > 0.", "setting"),
        ),
        notes=(
            "Cores em sRGB, como as propriedades Color com source_color do Godot.",
            "Transmissão do Blender não tem equivalente direto (refraction é outro efeito) e é sinalizada.",
        ),
    ),
})


def get_engine_material_profile(engine: str) -> EngineMaterialProfile:
    """Retorna o mapeamento de ``engine``.

    Raises:
        MaterialReportError: Engine desconhecida.
    """
    key = str(getattr(engine, "value", engine)).strip().lower()
    try:
        return ENGINE_MATERIAL_PROFILES[key]
    except KeyError:
        raise MaterialReportError([
            f"Engine sem mapeamento de material: {engine!r} (válidas: {', '.join(MATERIAL_ENGINES)})."
        ]) from None


class _EngineContext:
    """Acumula propriedades, configurações, revisões e avisos de um material."""

    def __init__(self, analysis: MaterialAnalysis) -> None:
        self.analysis = analysis
        self.properties: dict[str, Any] = {}
        self.settings: dict[str, Any] = {}
        self.review: list[str] = []
        self.warnings: list[MaterialWarning] = []

    def state(self, channel: str) -> str:
        return self.analysis.reading(channel).evaluation

    def const(self, channel: str) -> Any:
        reading = self.analysis.reading(channel)
        return reading.value if reading.is_constant else None

    def pending(self, *channels: str) -> bool:
        return any(self.state(channel) == EVALUATION_NOT_EVALUATED for channel in channels)

    def put(self, name: str, value: Any, *channels: str, setting: bool = False) -> None:
        """Publica ``value``; marca revisão quando algum canal não foi avaliado."""
        target = self.settings if setting else self.properties
        target[name] = value
        if value is None and self.pending(*channels) and name not in self.review:
            self.review.append(name)

    def copy(self, name: str, channel: str) -> None:
        self.put(name, self.const(channel), channel)

    def flag_review(self, name: str) -> None:
        if name not in self.review:
            self.review.append(name)


def _rgb(color: list[float] | None, encode: bool) -> list[float] | None:
    if color is None:
        return None
    return [_round(linear_to_srgb(component) if encode else component) for component in color[:3]]


def _with_alpha(ctx: _EngineContext, name: str) -> None:
    """``Color`` RGBA em sRGB combinando base_color e alpha (Unity/Godot)."""
    rgb = _rgb(ctx.const("base_color"), encode=True)
    if rgb is None:
        ctx.put(name, None, "base_color")
        return
    alpha = ctx.const("alpha")
    if alpha is None:
        if ctx.state("alpha") == EVALUATION_NOT_EVALUATED:
            ctx.flag_review(name)
        alpha = 1.0
    ctx.put(name, [*rgb, _round(alpha)], "base_color", "alpha")


def _opacity_state(ctx: _EngineContext) -> bool | None:
    """``True`` transparente, ``False`` opaco, ``None`` indeterminado."""
    alpha = ctx.const("alpha")
    if alpha is None:
        return None
    return alpha < OPAQUE_ALPHA_THRESHOLD


def _emission_linear(ctx: _EngineContext) -> tuple[list[float] | None, bool]:
    """Emissão linear (cor × intensidade) e se depende de canal não avaliado."""
    color, strength = ctx.const("emission_color"), ctx.const("emission_strength")
    if strength == 0.0 or (color is not None and not any(color[:3])):
        return [0.0, 0.0, 0.0], False
    if ctx.pending("emission_color", "emission_strength"):
        return None, True
    if color is None or strength is None:
        return None, False
    return [_round(component * strength) for component in color[:3]], False


def _f0(ctx: _EngineContext) -> float | None:
    if ctx.pending("ior", "specular_ior_level"):
        return None  # um socket ligado/inválido torna o F0 indeterminado: nunca preencher o outro com o neutro
    ior, level = ctx.const("ior"), ctx.const("specular_ior_level")
    if ior is None and level is None:
        return None
    return dielectric_f0(NEUTRAL_IOR if ior is None else ior,
                         NEUTRAL_SPECULAR_IOR_LEVEL if level is None else level)


def _flag_unsupported(ctx: _EngineContext, engine_label: str, channels: Iterable[str]) -> None:
    for channel in channels:
        value, state = ctx.const(channel), ctx.state(channel)
        neutral = {"ior": NEUTRAL_IOR, "specular_ior_level": NEUTRAL_SPECULAR_IOR_LEVEL}.get(channel, 0.0)
        if state == EVALUATION_NOT_EVALUATED or (value is not None and abs(value - neutral) > 1e-6):
            shown = "não avaliado" if value is None else f"{value:g}"
            ctx.warnings.append(MaterialWarning(
                W_ENGINE_CHANNEL_UNSUPPORTED,
                f"{engine_label}: o canal {channel} ({shown}) não tem propriedade equivalente no modelo de "
                "material de destino e foi ignorado.",
                channel,
            ))


def _transparency_warning(ctx: _EngineContext, engine_label: str, mode: str) -> None:
    if _opacity_state(ctx):
        ctx.warnings.append(MaterialWarning(
            W_ENGINE_TRANSPARENCY,
            f"{engine_label}: alpha {ctx.const('alpha'):g} < 1 exige o modo {mode}; confira ordenação e sombras.",
            "alpha",
        ))


def _map_unreal(ctx: _EngineContext) -> None:
    ctx.put("BaseColor", _rgb(ctx.const("base_color"), encode=False), "base_color")
    ctx.copy("Metallic", "metallic")
    f0 = _f0(ctx)
    ctx.put("Specular", None if f0 is None else _round(min(1.0, f0 / UNREAL_SPECULAR_F0_SCALE)),
            "ior", "specular_ior_level")
    ctx.copy("Roughness", "roughness")
    emission, pending = _emission_linear(ctx)
    ctx.put("EmissiveColor", emission, *(("emission_color", "emission_strength") if pending else ()))
    ctx.copy("Opacity", "alpha")
    ctx.copy("NormalStrength", "normal_strength")
    transparent = _opacity_state(ctx)
    ctx.put("BlendMode", None if transparent is None else ("Translucent" if transparent else "Opaque"),
            "alpha", setting=True)
    ctx.put("ShadingModel", "DefaultLit", setting=True)
    _transparency_warning(ctx, "Unreal", "Translucent")
    _flag_unsupported(ctx, "Unreal (Default Lit)", ("transmission_weight", "coat_weight"))


def _map_unity(ctx: _EngineContext) -> None:
    _with_alpha(ctx, "_BaseColor")
    ctx.copy("_Metallic", "metallic")
    roughness = ctx.const("roughness")
    ctx.put("_Smoothness", None if roughness is None else _round(1.0 - roughness), "roughness")
    emission, pending = _emission_linear(ctx)
    ctx.put("_EmissionColor", _rgb(emission, encode=True),
            *(("emission_color", "emission_strength") if pending else ()))
    ctx.copy("_BumpScale", "normal_strength")
    transparent = _opacity_state(ctx)
    ctx.put("_Surface", None if transparent is None else (1.0 if transparent else 0.0), "alpha")
    ctx.put("shader", "Universal Render Pipeline/Lit", setting=True)
    keywords = []
    if emission is not None and any(emission):
        keywords.append("_EMISSION")
    if transparent:
        keywords.append("_SURFACE_TYPE_TRANSPARENT")
    ctx.put("keywords", sorted(keywords), setting=True)
    if pending or ctx.pending("alpha"):
        ctx.flag_review("keywords")
    _transparency_warning(ctx, "Unity", "Surface Type = Transparent")
    _flag_unsupported(ctx, "Unity URP Lit", ("ior", "specular_ior_level", "transmission_weight", "coat_weight"))


def _map_godot(ctx: _EngineContext) -> None:
    _with_alpha(ctx, "albedo_color")
    ctx.copy("metallic", "metallic")
    f0 = _f0(ctx)
    ctx.put("metallic_specular", None if f0 is None else _round(min(1.0, math.sqrt(f0 / GODOT_SPECULAR_F0_SCALE))),
            "ior", "specular_ior_level")
    ctx.copy("roughness", "roughness")
    ctx.put("emission", _rgb(ctx.const("emission_color"), encode=True), "emission_color")
    ctx.copy("emission_energy_multiplier", "emission_strength")
    ctx.copy("normal_scale", "normal_strength")
    ctx.copy("clearcoat", "coat_weight")
    transparent = _opacity_state(ctx)
    ctx.put("transparency", None if transparent is None else ("ALPHA" if transparent else "DISABLED"),
            "alpha", setting=True)
    emission, pending = _emission_linear(ctx)
    ctx.put("emission_enabled", None if emission is None else any(emission),
            *(("emission_color", "emission_strength") if pending else ()), setting=True)
    coat = ctx.const("coat_weight")
    ctx.put("clearcoat_enabled", None if coat is None else coat > 0.0, "coat_weight", setting=True)
    _transparency_warning(ctx, "Godot", "transparency = ALPHA")
    _flag_unsupported(ctx, "Godot StandardMaterial3D", ("transmission_weight",))


_ENGINE_MAPPERS: Final[Mapping[str, Callable[[_EngineContext], None]]] = MappingProxyType({
    "unreal": _map_unreal,
    "unity": _map_unity,
    "godot": _map_godot,
})


def _engine_entry(analysis: MaterialAnalysis, profile: EngineMaterialProfile) -> dict[str, Any]:
    ctx = _EngineContext(analysis)
    _ENGINE_MAPPERS[profile.id](ctx)
    order = [item.property for item in profile.mappings]
    review = sorted(ctx.review, key=lambda name: order.index(name) if name in order else len(order))
    warnings = list(analysis.warnings) + ctx.warnings
    if review:
        warnings.append(MaterialWarning(
            W_ENGINE_REVIEW_REQUIRED,
            f"{profile.label}: configure manualmente {', '.join(review)} — dependem de sockets ligados ou "
            "valores não avaliados.",
        ))
    return {
        "name": analysis.name,
        "evaluation": analysis.evaluation,
        "properties": ctx.properties,
        "settings": ctx.settings,
        "review_required": review,
        "warnings": [warning.to_text() for warning in dict.fromkeys(warnings)],
    }


def build_engine_material_document(materials: Any, engine: str, *, blender_version: str = "") -> dict[str, Any]:
    """Monta o documento JSON de materiais para uma engine.

    O documento é determinístico (sem data/hora) e autoexplicativo: inclui o bloco
    ``mapping`` com a regra de conversão de cada propriedade. ``null`` em uma propriedade
    significa "use o padrão da engine", exceto quando ela aparece em ``review_required``.

    Args:
        materials: Mesma entrada de :func:`analyze_materials`.
        engine: ``"unreal"``, ``"unity"`` ou ``"godot"`` (sem diferenciar maiúsculas).
        blender_version: Versão do Blender de origem (opcional, apenas informativa).

    Returns:
        Dicionário JSON-serializável com ``schema``, ``engine``, ``source``, ``mapping``,
        ``notes``, ``materials`` e ``summary``.

    Raises:
        MaterialReportError: Engine desconhecida ou materiais inválidos.
    """
    profile = get_engine_material_profile(engine)
    if not isinstance(blender_version, str):
        raise MaterialReportError([f"blender_version deve ser texto; recebido: {type(blender_version).__name__}."])
    entries = [_engine_entry(analysis, profile) for analysis in analyze_materials(materials)]
    document = {
        "schema": MATERIAL_MAPPING_SCHEMA,
        "schema_version": MATERIAL_MAPPING_SCHEMA_VERSION,
        "engine": {
            "id": profile.id,
            "label": profile.label,
            "material_model": profile.material_model,
            "color_space": profile.color_space,
            "engine_versions": list(profile.engine_versions),
        },
        "source": {"application": "Blender", "color_space": "linear", "blender_version": blender_version},
        "mapping": [item.to_dict() for item in profile.mappings],
        "notes": list(profile.notes),
        "materials": entries,
        "summary": {
            "materials": len(entries),
            "constant": sum(1 for entry in entries if entry["evaluation"] == EVALUATION_CONSTANT),
            "not_evaluated": sum(1 for entry in entries if entry["evaluation"] == EVALUATION_NOT_EVALUATED),
            "review_required": sum(1 for entry in entries if entry["review_required"]),
            "warnings": sum(len(entry["warnings"]) for entry in entries),
        },
    }
    # Garante JSON estrito (sem NaN) e desacopla o resultado de estruturas internas.
    return json.loads(json.dumps(document, ensure_ascii=False, allow_nan=False))


def render_engine_material_json(materials: Any, engine: str, *, blender_version: str = "") -> str:
    """Serializa :func:`build_engine_material_document` (UTF-8, indentação 2, ``\\n`` final).

    Raises:
        MaterialReportError: Engine desconhecida ou materiais inválidos.
    """
    document = build_engine_material_document(materials, engine, blender_version=blender_version)
    return json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def engine_material_filename(basename: str, engine: str) -> str:
    """Nome padrão do sidecar: ``<basename>.<engine>.materials.json``.

    Raises:
        MaterialReportError: Engine desconhecida ou basename inseguro/vazio.
    """
    profile = get_engine_material_profile(engine)
    try:
        safe = sanitize_basename(basename)
    except ValueError as exc:
        raise MaterialReportError([f"basename inválido para o JSON de materiais: {exc}"]) from exc
    return f"{safe}.{profile.id}.materials.json"


def write_engine_material_json(
    materials: Any,
    engine: str,
    path: str | os.PathLike[str],
    *,
    root_dir: str | os.PathLike[str] | None = None,
    blender_version: str = "",
) -> Path:
    """Grava o JSON de materiais de forma atômica (temporário + ``fsync`` + ``os.replace``).

    Args:
        materials: Mesma entrada de :func:`analyze_materials`.
        engine: ``"unreal"``, ``"unity"`` ou ``"godot"``.
        path: Arquivo ``.json`` de destino; relativo a ``root_dir`` quando informado.
        root_dir: Quando informado, o destino resolvido deve ficar dentro dele.
        blender_version: Versão do Blender (informativa).

    Returns:
        Caminho absoluto gravado.

    Raises:
        MaterialReportError: Engine/materiais inválidos, extensão diferente de ``.json`` ou
            destino fora de ``root_dir``.
        MaterialExportError: Falha de E/S (permissão, disco cheio...); o arquivo anterior,
            se existir, permanece intacto.
    """
    text = render_engine_material_json(materials, engine, blender_version=blender_version)
    raw = Path(path)
    if raw.suffix.lower() != ".json":
        raise MaterialReportError([f"O JSON de materiais deve ter extensão .json; recebido: {raw.name!r}."])
    if root_dir is not None:
        try:
            target = confined_output_path(root_dir, str(raw))
        except ValueError as exc:
            raise MaterialReportError([f"{exc} Destino: {raw}."]) from exc
    else:
        target = raw.expanduser().resolve()
    temp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=target.parent,
                                         prefix=f".{target.name}.", suffix=".tmp", delete=False) as stream:
            temp_name = stream.name
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        temp_name = None
    except OSError as exc:
        raise MaterialExportError(
            f"Não foi possível gravar o JSON de materiais em '{target}': {exc.strerror or exc}. "
            "Verifique permissões e espaço em disco."
        ) from exc
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
            except OSError as cleanup_error:
                logger.warning("Temporário não removido (%s): %s", temp_name, cleanup_error)
    logger.info("JSON de materiais (%s) gravado em %s", engine, target)
    return target


__all__ = [
    "CHANNELS", "CHANNEL_ABSENT", "CHANNEL_SPECS", "CORE_CHANNELS", "ENGINE_MATERIAL_PROFILES",
    "EVALUATION_CONSTANT", "EVALUATION_NOT_EVALUATED", "EXTRA_CHANNELS", "FLOAT_DECIMALS",
    "GODOT_SPECULAR_F0_SCALE", "MATERIAL_ENGINES", "MATERIAL_EVALUATIONS", "MATERIAL_ISSUE_LEVELS",
    "MATERIAL_MAPPING_SCHEMA", "MATERIAL_MAPPING_SCHEMA_VERSION", "MATERIAL_WARNING_CODES", "NEUTRAL_IOR",
    "NEUTRAL_SPECULAR_IOR_LEVEL", "OPAQUE_ALPHA_THRESHOLD", "UNREAL_SPECULAR_F0_SCALE",
    "W_CHANNEL_IGNORED", "W_CHANNEL_LINKED", "W_DUPLICATE_NAME", "W_ENGINE_CHANNEL_UNSUPPORTED",
    "W_ENGINE_REVIEW_REQUIRED", "W_ENGINE_TRANSPARENCY", "W_NODE_GROUPS", "W_NO_NODES",
    "W_PRINCIPLED_MISSING", "W_VALUE_CLAMPED", "W_VALUE_INVALID", "W_VALUE_NON_FINITE",
    "ChannelReading", "ChannelSpec", "EngineMaterialProfile", "EnginePropertyMapping", "MaterialAnalysis",
    "MaterialExportError", "MaterialReportError", "MaterialWarning",
    "analyze_material", "analyze_materials", "build_engine_material_document", "build_material_report",
    "dielectric_f0", "engine_material_filename", "get_engine_material_profile", "linear_to_srgb",
    "material_report_issues", "render_engine_material_json", "write_engine_material_json",
]
