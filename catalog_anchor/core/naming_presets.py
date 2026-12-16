"""Presets de convenção de nomes por engine — Unreal, Unity e Godot (P3-10), sem ``bpy``.

Propósito
    Verificar se os nomes de objetos (e, no Unreal, de materiais) seguem a convenção da
    engine de destino escolhida em ``RuleOptions.naming_preset``. Complementa
    :mod:`catalog_anchor.core.naming` (convenção nativa do projeto, que **não** é alterada)
    com :func:`check_names`, que devolve ``Issue`` (alias ``ValidationIssue``) estáveis.

Convenções cobertas
    * **Unreal** — ``SM_``/``SK_`` (malhas estática/esquelética), colisões ``UCX_`` (convexa),
      ``UBX_`` (caixa), ``USP_`` (esfera) e ``UCP_`` (cápsula) seguidas do nome da malha
      renderizada (``UCX_SM_Crate_01``), ``SOCKET_<nome>`` (Empty filho de uma malha/rig),
      LODs ``<malha>_LOD<n>`` (LOD0 obrigatório, até 8 níveis), materiais ``M_``/``MI_``.
    * **Unity** — LODs ``<malha>_LOD<n>`` (reconhecidos pelo importador de modelos para criar
      um ``LODGroup``; LOD0 obrigatório, até 8 níveis) e malhas de colisão ``<nome>_collider``.
      O importador padrão não gera colliders a partir do sufixo ``_collider``: ele é a
      convenção usada por pipelines/``AssetPostprocessor``, por isso o preset apenas o valida.
    * **Godot** — sufixos de importação de cena (separador ``-`` ou ``_``, sem diferenciar
      maiúsculas): ``-col``, ``-convcol``, ``-colonly``, ``-convcolonly``, ``-noimp``,
      ``-rigid``, ``-vehicle``, ``-wheel``, ``-navmesh``, ``-occ``, ``-occonly``.

Limites
    * Só nomes (``ObjectFact.name``/``MaterialFact.name``) e fatos de objeto já coletados
      são usados; nada é lido da engine e nada altera a cena.
    * Cobre objetos ``MESH``, ``EMPTY`` e ``ARMATURE``; câmeras, luzes e demais tipos são
      ignorados. Texturas e nomes de animação não são verificados.
    * As convenções refletem a documentação pública das engines (Unreal 5.x, Unity
      2022.3/6, Godot 4.x); versões futuras podem mudar. Severidades: ``ERROR`` apenas
      quando a engine interpretaria o nome de forma incorreta, ``WARNING`` para desvios de
      convenção e ``INFO`` para estilo.
    * A ordem das issues é determinística (``Issue.sort_key``) e não há duplicatas.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final

from .models import MaterialFact, ModelValidationError, ObjectFact, SceneFacts
from .report import Issue, IssueLevel, ValidationIssue

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exceção, papéis e constantes
# ---------------------------------------------------------------------------


class NamingPresetError(ModelValidationError):
    """Preset desconhecido ou entrada inválida para a verificação de nomes."""

    prefix = "Preset de nomes inválido"


class NameRole(str, Enum):
    """Papel de um nome dentro de um preset."""

    STATIC_MESH = "static_mesh"
    SKELETAL_MESH = "skeletal_mesh"
    COLLISION_CONVEX = "collision_convex"
    COLLISION_BOX = "collision_box"
    COLLISION_SPHERE = "collision_sphere"
    COLLISION_CAPSULE = "collision_capsule"
    SOCKET = "socket"
    COLLIDER = "collider"
    IMPORT_HINT = "import_hint"
    UNKNOWN = "unknown"


PRESET_UNREAL: Final = "unreal"
PRESET_UNITY: Final = "unity"
PRESET_GODOT: Final = "godot"

#: Tipos de objeto cujos nomes viram assets/nós na engine.
CHECKED_OBJECT_TYPES: Final[frozenset[str]] = frozenset({"MESH", "EMPTY", "ARMATURE"})
#: Máximo de níveis de LOD (LOD0..LOD7) em Unreal (``MAX_STATIC_MESH_LODS``) e Unity (``LODGroup``).
MAX_LOD_LEVELS: Final = 8

_UNREAL_PREFIXES: Final[Mapping[str, NameRole]] = MappingProxyType({
    "SOCKET_": NameRole.SOCKET,
    "UCX_": NameRole.COLLISION_CONVEX,
    "UBX_": NameRole.COLLISION_BOX,
    "USP_": NameRole.COLLISION_SPHERE,
    "UCP_": NameRole.COLLISION_CAPSULE,
    "SM_": NameRole.STATIC_MESH,
    "SK_": NameRole.SKELETAL_MESH,
})
_UNREAL_COLLISION_ROLES: Final[frozenset[NameRole]] = frozenset({
    NameRole.COLLISION_CONVEX, NameRole.COLLISION_BOX, NameRole.COLLISION_SPHERE, NameRole.COLLISION_CAPSULE,
})
#: Prefixos de material aceitos no Unreal (material, instância, material de função/parâmetro).
UNREAL_MATERIAL_PREFIXES: Final[tuple[str, ...]] = ("M_", "MI_", "MF_", "MM_")
UNITY_COLLIDER_SUFFIX: Final = "_collider"
GODOT_INVALID_NODE_CHARS: Final = '.:@/"%'

_UNREAL_VALID: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_UNITY_VALID: Final = re.compile(r"[A-Za-z0-9_-]+")
_DUPLICATE_SUFFIX: Final = re.compile(r"\.\d{3,}$")
_LOD_SUFFIX: Final = re.compile(r"(?P<base>.*?)_(?P<tag>lod)(?P<digits>\d+)", re.IGNORECASE)
_TRAILING_INDEX: Final = re.compile(r"_\d+$")
_UNSAFE_RUN: Final = re.compile(r"[^A-Za-z0-9_]+")
_UNSAFE_RUN_HYPHEN: Final = re.compile(r"[^A-Za-z0-9_-]+")

# Códigos de issue (estáveis).
NAMING_INVALID_CHARS: Final = "NAMING_INVALID_CHARS"
NAMING_DUPLICATE_SUFFIX: Final = "NAMING_DUPLICATE_SUFFIX"
NAMING_PREFIX_MISSING: Final = "NAMING_PREFIX_MISSING"
NAMING_PREFIX_MISMATCH: Final = "NAMING_PREFIX_MISMATCH"
NAMING_PREFIX_CASE: Final = "NAMING_PREFIX_CASE"
NAMING_EMPTY_BODY: Final = "NAMING_EMPTY_BODY"
NAMING_STYLE_BODY_CASE: Final = "NAMING_STYLE_BODY_CASE"
NAMING_COLLISION_TYPE: Final = "NAMING_COLLISION_TYPE"
NAMING_COLLISION_TARGET_MISSING: Final = "NAMING_COLLISION_TARGET_MISSING"
NAMING_SOCKET_TYPE: Final = "NAMING_SOCKET_TYPE"
NAMING_SOCKET_NO_PARENT: Final = "NAMING_SOCKET_NO_PARENT"
NAMING_LOD_CASE: Final = "NAMING_LOD_CASE"
NAMING_LOD_PADDING: Final = "NAMING_LOD_PADDING"
NAMING_LOD_RANGE: Final = "NAMING_LOD_RANGE"
NAMING_LOD_BASE_MISSING: Final = "NAMING_LOD_BASE_MISSING"
NAMING_LOD_SEQUENCE_GAP: Final = "NAMING_LOD_SEQUENCE_GAP"
NAMING_COLLIDER_CASE: Final = "NAMING_COLLIDER_CASE"
NAMING_FOREIGN_PREFIX: Final = "NAMING_FOREIGN_PREFIX"
NAMING_HINT_STACKED: Final = "NAMING_HINT_STACKED"
NAMING_HINT_TYPE: Final = "NAMING_HINT_TYPE"
NAMING_CASE_COLLISION: Final = "NAMING_CASE_COLLISION"
NAMING_MATERIAL_PREFIX: Final = "NAMING_MATERIAL_PREFIX"

#: Severidade padrão por código (``NAMING_INVALID_CHARS`` é ``ERROR`` no Unreal; ver ``_level``).
NAMING_ISSUE_LEVELS: Final[Mapping[str, IssueLevel]] = MappingProxyType({
    NAMING_INVALID_CHARS: IssueLevel.WARNING,
    NAMING_DUPLICATE_SUFFIX: IssueLevel.WARNING,
    NAMING_PREFIX_MISSING: IssueLevel.WARNING,
    NAMING_PREFIX_MISMATCH: IssueLevel.WARNING,
    NAMING_PREFIX_CASE: IssueLevel.WARNING,
    NAMING_EMPTY_BODY: IssueLevel.ERROR,
    NAMING_STYLE_BODY_CASE: IssueLevel.INFO,
    NAMING_COLLISION_TYPE: IssueLevel.ERROR,
    NAMING_COLLISION_TARGET_MISSING: IssueLevel.ERROR,
    NAMING_SOCKET_TYPE: IssueLevel.WARNING,
    NAMING_SOCKET_NO_PARENT: IssueLevel.ERROR,
    NAMING_LOD_CASE: IssueLevel.WARNING,
    NAMING_LOD_PADDING: IssueLevel.WARNING,
    NAMING_LOD_RANGE: IssueLevel.ERROR,
    NAMING_LOD_BASE_MISSING: IssueLevel.ERROR,
    NAMING_LOD_SEQUENCE_GAP: IssueLevel.WARNING,
    NAMING_COLLIDER_CASE: IssueLevel.WARNING,
    NAMING_FOREIGN_PREFIX: IssueLevel.WARNING,
    NAMING_HINT_STACKED: IssueLevel.WARNING,
    NAMING_HINT_TYPE: IssueLevel.WARNING,
    NAMING_CASE_COLLISION: IssueLevel.WARNING,
    NAMING_MATERIAL_PREFIX: IssueLevel.INFO,
})

# ---------------------------------------------------------------------------
# Descrição dos presets
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NameConvention:
    """Linha da tabela documentada de um preset.

    Attributes:
        pattern: Padrão do nome (``UCX_<Malha>_<NN>``).
        applies_to: Tipo de objeto/asset (``MESH``, ``EMPTY``, ``MATERIAL``...).
        description: Efeito/intenção em pt-BR.
        example: Nome de exemplo válido.
    """

    pattern: str
    applies_to: str
    description: str
    example: str

    def to_dict(self) -> dict[str, str]:
        """Forma JSON estável."""
        return {"pattern": self.pattern, "applies_to": self.applies_to,
                "description": self.description, "example": self.example}


@dataclass(frozen=True)
class GodotHint:
    """Sufixo de importação de cena do Godot.

    Attributes:
        suffix: Sufixo sem separador (``"colonly"``).
        node: Resultado na importação.
        needs_mesh: ``True`` quando só faz sentido em objetos ``MESH``.
    """

    suffix: str
    node: str
    needs_mesh: bool = True


GODOT_HINTS: Final[Mapping[str, GodotHint]] = MappingProxyType({
    hint.suffix: hint for hint in (
        GodotHint("noimp", "Nó não importado", needs_mesh=False),
        GodotHint("col", "Malha visível + StaticBody3D com colisão trimesh"),
        GodotHint("convcol", "Malha visível + StaticBody3D com colisão convexa"),
        GodotHint("colonly", "Somente StaticBody3D com colisão trimesh (malha removida)"),
        GodotHint("convcolonly", "Somente StaticBody3D com colisão convexa (malha removida)"),
        GodotHint("navmesh", "NavigationRegion3D com a malha de navegação"),
        GodotHint("rigid", "RigidBody3D a partir da malha"),
        GodotHint("vehicle", "VehicleBody3D a partir da malha"),
        GodotHint("wheel", "VehicleWheel3D a partir da malha"),
        GodotHint("occ", "OccluderInstance3D mantendo a malha"),
        GodotHint("occonly", "Somente OccluderInstance3D (malha removida)"),
    )
})


@dataclass(frozen=True)
class NamingPreset:
    """Convenção de uma engine.

    Attributes:
        id: ``"unreal"``, ``"unity"`` ou ``"godot"`` (igual a ``models.NAMING_PRESETS``).
        label: Nome legível.
        description: Resumo em pt-BR.
        conventions: Tabela documentada de padrões.
        max_lod_levels: Máximo de LODs (``None`` quando a engine não usa sufixo LOD).
        notes: Observações e limites.
    """

    id: str
    label: str
    description: str
    conventions: tuple[NameConvention, ...]
    max_lod_levels: int | None = None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Forma JSON estável para UI/documentação."""
        return {
            "id": self.id, "label": self.label, "description": self.description,
            "max_lod_levels": self.max_lod_levels,
            "conventions": [item.to_dict() for item in self.conventions],
            "notes": list(self.notes),
        }


_C = NameConvention

NAMING_PRESET_REGISTRY: Final[Mapping[str, NamingPreset]] = MappingProxyType({
    PRESET_UNREAL: NamingPreset(
        id=PRESET_UNREAL,
        label="Unreal Engine",
        description="Prefixos do guia de estilo da Epic e convenções de importação FBX (colisão, sockets, LODs).",
        max_lod_levels=MAX_LOD_LEVELS,
        conventions=(
            _C("SM_<Nome>", "MESH", "Static Mesh.", "SM_Crate"),
            _C("SK_<Nome>", "MESH", "Skeletal Mesh (malha skinned a um Armature).", "SK_Hero"),
            _C("UCX_<Malha>_<NN>", "MESH", "Colisão convexa da malha renderizada.", "UCX_SM_Crate_01"),
            _C("UBX_<Malha>_<NN>", "MESH", "Colisão em caixa.", "UBX_SM_Crate_01"),
            _C("USP_<Malha>_<NN>", "MESH", "Colisão em esfera.", "USP_SM_Ball_01"),
            _C("UCP_<Malha>_<NN>", "MESH", "Colisão em cápsula.", "UCP_SM_Pillar_01"),
            _C("SOCKET_<Nome>", "EMPTY", "Socket: Empty filho da malha ou do rig.", "SOCKET_Muzzle"),
            _C("<Malha>_LOD<n>", "MESH", "Nível de LOD; LOD0 obrigatório e sequência contínua (até LOD7).", "SM_Crate_LOD1"),
            _C("M_<Nome> | MI_<Nome>", "MATERIAL", "Material / instância de material.", "M_Wood"),
        ),
        notes=(
            "Nomes de asset aceitam apenas letras ASCII, dígitos e '_' e não diferenciam maiúsculas de minúsculas.",
            "Texturas (T_) e animações (A_) não são verificadas por este preset.",
        ),
    ),
    PRESET_UNITY: NamingPreset(
        id=PRESET_UNITY,
        label="Unity",
        description="LODs reconhecidos pelo importador de modelos e malhas de colisão com sufixo _collider.",
        max_lod_levels=MAX_LOD_LEVELS,
        conventions=(
            _C("<Malha>_LOD<n>", "MESH", "Nível de LOD (cria LODGroup); LOD0 obrigatório e sequência contínua.", "Crate_LOD1"),
            _C("<Nome>_collider", "MESH", "Malha usada somente como collider (convenção de pipeline).", "Crate_collider"),
        ),
        notes=(
            "O importador padrão não gera colliders a partir de _collider; use um AssetPostprocessor se necessário.",
            "Prefixos de colisão do Unreal (UCX_/UBX_/USP_/UCP_) não têm efeito no Unity.",
        ),
    ),
    PRESET_GODOT: NamingPreset(
        id=PRESET_GODOT,
        label="Godot",
        description="Sufixos de importação de cena (-col, -colonly, -convcol, -noimp, -rigid...) do Godot 4.",
        conventions=tuple(
            _C(f"<Nome>-{hint.suffix}", "MESH" if hint.needs_mesh else "QUALQUER", f"{hint.node}.", f"Wall-{hint.suffix}")
            for hint in GODOT_HINTS.values()
        ),
        notes=(
            "Aceita '-' ou '_' como separador, sem diferenciar maiúsculas; só o último sufixo é interpretado.",
            f"Os caracteres {' '.join(GODOT_INVALID_NODE_CHARS)} são removidos/substituídos pelo Godot em nomes de nó.",
        ),
    ),
})

PRESET_IDS: Final[tuple[str, ...]] = tuple(sorted(NAMING_PRESET_REGISTRY))


def get_naming_preset(preset: str | NamingPreset) -> NamingPreset:
    """Resolve um preset por id ou devolve a própria instância.

    Args:
        preset: ``"unreal"``, ``"unity"``, ``"godot"`` (sem diferenciar maiúsculas) ou
            :class:`NamingPreset`.

    Returns:
        O preset registrado.

    Raises:
        NamingPresetError: Preset desconhecido ou tipo inválido.
    """
    if isinstance(preset, NamingPreset):
        return preset
    if not isinstance(preset, str):
        raise NamingPresetError([f"O preset deve ser texto ou NamingPreset; recebido: {type(preset).__name__}."])
    key = preset.strip().lower()
    try:
        return NAMING_PRESET_REGISTRY[key]
    except KeyError:
        raise NamingPresetError([f"Preset desconhecido: {preset!r} (válidos: {', '.join(PRESET_IDS)})."]) from None


# ---------------------------------------------------------------------------
# Classificação de nomes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PresetName:
    """Nome decomposto segundo um preset.

    Attributes:
        raw: Nome original.
        role: Papel detectado (:class:`NameRole`).
        prefix: Prefixo canônico detectado (``"SM_"``) ou ``""``.
        base: Nome sem prefixo/sufixo de papel e sem sufixo ``_LOD<n>``.
        lod_index: Índice de LOD ou ``None``.
        lod_tag: Texto original ``_LOD`` (maiúsculas/minúsculas preservadas) ou ``""``.
        lod_digits: Dígitos originais do índice de LOD (preserva zeros à esquerda).
        hint: Sufixo Godot/Unity detectado (``"colonly"``, ``"collider"``) ou ``""``.
        hint_text: Sufixo como escrito no nome (com separador).
        exact_case: ``False`` quando prefixo/sufixo foi reconhecido com outra caixa.
        foreign_prefix: Prefixo de colisão do Unreal presente em um preset que não o usa.
    """

    raw: str
    role: NameRole = NameRole.UNKNOWN
    prefix: str = ""
    base: str = ""
    lod_index: int | None = None
    lod_tag: str = ""
    lod_digits: str = ""
    hint: str = ""
    hint_text: str = ""
    exact_case: bool = True
    foreign_prefix: str = ""


def _split_prefix(name: str) -> tuple[str, NameRole, bool]:
    for prefix, role in _UNREAL_PREFIXES.items():
        if name.startswith(prefix):
            return prefix, role, True
    lowered = name.casefold()
    for prefix, role in _UNREAL_PREFIXES.items():
        if lowered.startswith(prefix.casefold()):
            return prefix, role, False
    return "", NameRole.UNKNOWN, True


def _split_lod(text: str) -> tuple[str, int | None, str, str]:
    match = _LOD_SUFFIX.fullmatch(text)
    if match is None:
        return text, None, "", ""
    digits = match.group("digits")
    try:
        index = int(digits)
    except ValueError:  # milhares de dígitos excedem o limite de conversão de int (mesmo guard de core.naming)
        return text, None, "", ""
    return match.group("base"), index, match.group("tag"), digits


def _split_godot_hint(name: str) -> tuple[str, str, str]:
    lowered = name.casefold()
    for suffix in GODOT_HINTS:
        for separator in ("-", "_"):
            token = separator + suffix
            if lowered.endswith(token) and len(name) > len(token):
                return name[: -len(token)], suffix, name[-len(token):]
    return name, "", ""


def parse_preset_name(name: str, preset: str | NamingPreset) -> PresetName:
    """Decompõe ``name`` conforme as convenções de ``preset``.

    Args:
        name: Nome de objeto.
        preset: Id do preset ou :class:`NamingPreset`.

    Returns:
        :class:`PresetName` (papel ``UNKNOWN`` quando nenhuma convenção casa).

    Raises:
        NamingPresetError: Preset desconhecido ou ``name`` não textual.
    """
    resolved = get_naming_preset(preset)
    if not isinstance(name, str):
        raise NamingPresetError([f"O nome deve ser texto; recebido: {type(name).__name__}."])
    if resolved.id == PRESET_UNREAL:
        prefix, role, exact = _split_prefix(name)
        body = name[len(prefix):]
        base, index, tag, digits = _split_lod(body)
        return PresetName(name, role, prefix, base, index, tag, digits, exact_case=exact)
    prefix, role, _ = _split_prefix(name)
    foreign = prefix if role in _UNREAL_COLLISION_ROLES else ""
    if resolved.id == PRESET_UNITY:
        lowered = name.casefold()
        if lowered.endswith(UNITY_COLLIDER_SUFFIX) and len(name) > len(UNITY_COLLIDER_SUFFIX):
            stem = name[: -len(UNITY_COLLIDER_SUFFIX)]
            written = name[-len(UNITY_COLLIDER_SUFFIX):]
            base, index, tag, digits = _split_lod(stem)
            return PresetName(name, NameRole.COLLIDER, "", base, index, tag, digits, "collider", written,
                              written == UNITY_COLLIDER_SUFFIX, foreign)
        base, index, tag, digits = _split_lod(name)
        return PresetName(name, NameRole.UNKNOWN, "", base, index, tag, digits, foreign_prefix=foreign)
    stem, hint, written = _split_godot_hint(name)
    if hint:
        return PresetName(name, NameRole.IMPORT_HINT, "", stem, hint=hint, hint_text=written, foreign_prefix=foreign)
    return PresetName(name, NameRole.UNKNOWN, "", name, foreign_prefix=foreign)


# ---------------------------------------------------------------------------
# Verificação
# ---------------------------------------------------------------------------


def _level(code: str, preset: NamingPreset) -> IssueLevel:
    if code == NAMING_INVALID_CHARS and preset.id == PRESET_UNREAL:
        return IssueLevel.ERROR
    return NAMING_ISSUE_LEVELS[code]


def _sanitize(text: str, *, keep_hyphen: bool = False) -> str:
    cleaned = _DUPLICATE_SUFFIX.sub("", text)
    return (_UNSAFE_RUN_HYPHEN if keep_hyphen else _UNSAFE_RUN).sub("_", cleaned).strip("_")


def _is_skinned(fact: ObjectFact) -> bool:
    return fact.parent_type == "ARMATURE" or any(item.type.upper() == "ARMATURE" for item in fact.modifiers)


class _Checker:
    """Acumula issues de uma execução de :func:`check_names`."""

    def __init__(self, preset: NamingPreset, objects: tuple[ObjectFact, ...], materials: tuple[MaterialFact, ...]) -> None:
        self.preset = preset
        self.objects = objects
        self.materials = materials
        self.by_name = {item.name: item for item in objects}
        self.issues: set[Issue] = set()

    def emit(self, code: str, message: str, path: str, *, level: IssueLevel | None = None) -> None:
        self.issues.add(Issue(level or _level(code, self.preset), code, message, path))

    # -- verificações comuns -------------------------------------------------

    def check_characters(self, name: str, *, level: IssueLevel | None = None) -> None:
        """Sufixo duplicado do Blender (``.001``) e caracteres fora do conjunto da engine."""
        stem = name
        if _DUPLICATE_SUFFIX.search(name):
            stem = _DUPLICATE_SUFFIX.sub("", name)
            self.emit(
                NAMING_DUPLICATE_SUFFIX,
                f"O nome '{name}' termina com o sufixo de duplicata do Blender; renomeie para um nome único "
                f"como '{stem}_02' — a engine converteria o '.' ou geraria nomes inesperados.",
                name,
            )
        bad = self._invalid_characters(stem)
        if bad:
            shown = ", ".join(repr(char) for char in bad)
            suggestion = _sanitize(stem, keep_hyphen=self.preset.id != PRESET_UNREAL)
            hint = f" Sugestão: '{suggestion}'." if suggestion and suggestion != stem else ""
            self.emit(
                NAMING_INVALID_CHARS,
                f"O nome '{name}' contém caracteres não suportados pela convenção {self.preset.label}: {shown}.{hint}",
                name,
                level=level,
            )
        elif stem and self.preset.id == PRESET_UNREAL and not _UNREAL_VALID.fullmatch(stem):
            self.emit(
                NAMING_INVALID_CHARS,
                f"O nome '{name}' deve começar com uma letra ASCII (assets do Unreal não aceitam '{stem[0]}' no início).",
                name,
                level=level,
            )

    def _invalid_characters(self, stem: str) -> list[str]:
        if self.preset.id == PRESET_GODOT:
            return sorted({char for char in stem if char in GODOT_INVALID_NODE_CHARS or not char.isprintable()})
        allowed = r"A-Za-z0-9_" if self.preset.id == PRESET_UNREAL else r"A-Za-z0-9_-"
        return sorted(set(re.findall(f"[^{allowed}]", stem)))

    def check_lod_name(self, fact: ObjectFact, parsed: PresetName) -> None:
        """Caixa, zeros à esquerda e faixa do sufixo ``_LOD<n>``."""
        if parsed.lod_index is None or fact.object_type.upper() != "MESH":
            return
        if parsed.lod_tag != "LOD":
            self.emit(
                NAMING_LOD_CASE,
                f"O sufixo '_{parsed.lod_tag}{parsed.lod_digits}' de '{fact.name}' deve usar '_LOD' em maiúsculas "
                f"({self.preset.label} só reconhece '_LOD{parsed.lod_index}').",
                fact.name,
            )
        if len(parsed.lod_digits) > 1 and parsed.lod_digits.startswith("0"):
            self.emit(
                NAMING_LOD_PADDING,
                f"O índice de LOD de '{fact.name}' tem zeros à esquerda; use '_LOD{parsed.lod_index}'.",
                fact.name,
            )
        limit = self.preset.max_lod_levels
        if limit is not None and parsed.lod_index >= limit:
            self.emit(
                NAMING_LOD_RANGE,
                f"'{fact.name}' usa LOD{parsed.lod_index}, mas {self.preset.label} aceita no máximo {limit} níveis "
                f"(LOD0 a LOD{limit - 1}).",
                fact.name,
            )

    def check_lod_groups(self, parsed_by_name: Mapping[str, PresetName]) -> None:
        """LOD0 obrigatório e sequência contínua por grupo de malha."""
        groups: dict[str, dict[int, str]] = defaultdict(dict)
        for fact in self.objects:
            parsed = parsed_by_name.get(fact.name)
            if parsed is None or parsed.lod_index is None or fact.object_type.upper() != "MESH":
                continue
            if parsed.role in _UNREAL_COLLISION_ROLES or parsed.role in (NameRole.SOCKET, NameRole.COLLIDER):
                continue
            key = f"{parsed.prefix}{parsed.base}"
            groups[key].setdefault(parsed.lod_index, fact.name)
        for key, members in sorted(groups.items()):
            indices = sorted(members)
            if indices[0] != 0:
                self.emit(
                    NAMING_LOD_BASE_MISSING,
                    f"O grupo de LODs '{key}' não possui LOD0 (menor nível: LOD{indices[0]}); "
                    f"{self.preset.label} exige '{key}_LOD0'.",
                    members[indices[0]],
                )
            for previous, current in zip(indices, indices[1:]):
                if current != previous + 1:
                    self.emit(
                        NAMING_LOD_SEQUENCE_GAP,
                        f"O grupo de LODs '{key}' pula de LOD{previous} para LOD{current}; "
                        f"crie '{key}_LOD{previous + 1}' ou renumere os níveis.",
                        members[current],
                    )
                    break

    def check_foreign_prefix(self, fact: ObjectFact, parsed: PresetName) -> None:
        if not parsed.foreign_prefix:
            return
        body = parsed.raw[len(parsed.foreign_prefix):]
        base = _TRAILING_INDEX.sub("", body) or body
        if self.preset.id == PRESET_UNITY:
            suggestion = f"{base}{UNITY_COLLIDER_SUFFIX}"
        else:
            suggestion = f"{base}-convcolonly"
        self.emit(
            NAMING_FOREIGN_PREFIX,
            f"O prefixo '{parsed.foreign_prefix}' é uma convenção do Unreal e não gera colisão no {self.preset.label}; "
            f"renomeie para '{suggestion}'.",
            fact.name,
        )

    # -- Unreal --------------------------------------------------------------

    def check_unreal_object(self, fact: ObjectFact, parsed: PresetName) -> None:
        kind = fact.object_type.upper()
        if not parsed.exact_case:
            self.emit(
                NAMING_PREFIX_CASE,
                f"O prefixo de '{fact.name}' deve usar a caixa exata '{parsed.prefix}'.",
                fact.name,
            )
        if parsed.role is NameRole.UNKNOWN:
            if kind == "MESH":
                prefix = "SK_" if _is_skinned(fact) else "SM_"
                suggestion = f"{prefix}{_sanitize(fact.name) or fact.name}"
                self.emit(
                    NAMING_PREFIX_MISSING,
                    f"A malha '{fact.name}' não tem prefixo de asset do Unreal; renomeie para '{suggestion}'.",
                    fact.name,
                )
            return
        if not parsed.base or parsed.base.startswith("_") or parsed.base.endswith("_"):
            self.emit(
                NAMING_EMPTY_BODY,
                f"'{fact.name}' deve conter um identificador válido após o prefixo '{parsed.prefix}'.",
                fact.name,
            )
            return
        if parsed.role in (NameRole.STATIC_MESH, NameRole.SKELETAL_MESH):
            self._check_unreal_mesh_role(fact, parsed)
        elif parsed.role in _UNREAL_COLLISION_ROLES:
            self._check_unreal_collision(fact, parsed)
        elif parsed.role is NameRole.SOCKET:
            self._check_unreal_socket(fact)

    def _check_unreal_mesh_role(self, fact: ObjectFact, parsed: PresetName) -> None:
        skinned = _is_skinned(fact)
        if fact.object_type.upper() == "MESH":
            if parsed.role is NameRole.STATIC_MESH and skinned:
                self.emit(
                    NAMING_PREFIX_MISMATCH,
                    f"'{fact.name}' usa 'SM_' mas está skinned a um Armature; renomeie para "
                    f"'SK_{fact.name[len(parsed.prefix):]}'.",
                    fact.name,
                )
            elif parsed.role is NameRole.SKELETAL_MESH and not skinned:
                self.emit(
                    NAMING_PREFIX_MISMATCH,
                    f"'{fact.name}' usa 'SK_' mas não foi detectado Armature (parent ou modifier); "
                    "confirme o skinning ou use 'SM_'.",
                    fact.name,
                    level=IssueLevel.INFO,
                )
        if parsed.base[0].islower():
            self.emit(
                NAMING_STYLE_BODY_CASE,
                f"Após o prefixo, '{fact.name}' deveria começar com maiúscula (PascalCase, ex.: "
                f"'{parsed.prefix}{parsed.base[0].upper()}{parsed.base[1:]}').",
                fact.name,
            )

    def _check_unreal_collision(self, fact: ObjectFact, parsed: PresetName) -> None:
        if fact.object_type.upper() != "MESH":
            self.emit(
                NAMING_COLLISION_TYPE,
                f"'{fact.name}' usa o prefixo de colisão '{parsed.prefix}' mas é do tipo {fact.object_type}; "
                "colisões do Unreal devem ser malhas.",
                fact.name,
            )
        body = fact.name[len(parsed.prefix):]
        candidates = list(dict.fromkeys((body, _TRAILING_INDEX.sub("", body))))
        candidates += [f"{item}_LOD0" for item in candidates]
        render_roles = (NameRole.STATIC_MESH, NameRole.SKELETAL_MESH)
        for candidate in candidates:
            target = self.by_name.get(candidate)
            if target is not None and target.object_type.upper() == "MESH" and _split_prefix(candidate)[1] in render_roles:
                return
        lowered = {name.casefold(): name for name in self.by_name if _split_prefix(name)[1] in render_roles}
        near = next((lowered[item.casefold()] for item in candidates if item.casefold() in lowered), None)
        hint = f" Existe '{near}' (confira maiúsculas)." if near else (
            f" Use '{parsed.prefix}<NomeDaMalha>_01' com o nome exato da malha renderizada."
        )
        self.emit(
            NAMING_COLLISION_TARGET_MISSING,
            f"A colisão '{fact.name}' não referencia nenhuma malha SM_/SK_ existente na cena; "
            f"o Unreal a importaria como malha comum.{hint}",
            fact.name,
        )

    def _check_unreal_socket(self, fact: ObjectFact) -> None:
        if fact.object_type.upper() != "EMPTY":
            self.emit(
                NAMING_SOCKET_TYPE,
                f"O socket '{fact.name}' deve ser um Empty; tipo atual: {fact.object_type}.",
                fact.name,
            )
        if fact.parent_name is None:
            self.emit(
                NAMING_SOCKET_NO_PARENT,
                f"O socket '{fact.name}' não tem parent; faça-o filho da malha ou do osso que receberá o socket.",
                fact.name,
            )

    def check_unreal_scene(self) -> None:
        by_fold: dict[str, list[str]] = defaultdict(list)
        for fact in self.objects:
            if fact.object_type.upper() in CHECKED_OBJECT_TYPES:
                by_fold[fact.name.casefold()].append(fact.name)
        for names in by_fold.values():
            if len(names) > 1:
                shown = ", ".join(sorted(names))
                for name in names:
                    self.emit(
                        NAMING_CASE_COLLISION,
                        f"Nomes que diferem apenas por maiúsculas/minúsculas colidem no Unreal: {shown}.",
                        name,
                    )
        for material in self.materials:
            self.check_characters(material.name, level=IssueLevel.WARNING)
            if not material.name.startswith(UNREAL_MATERIAL_PREFIXES):
                self.emit(
                    NAMING_MATERIAL_PREFIX,
                    f"O material '{material.name}' não usa prefixo do Unreal ({', '.join(UNREAL_MATERIAL_PREFIXES)}); "
                    f"sugestão: 'M_{_sanitize(material.name) or material.name}'.",
                    material.name,
                )

    # -- Unity ---------------------------------------------------------------

    def check_unity_object(self, fact: ObjectFact, parsed: PresetName) -> None:
        if parsed.role is not NameRole.COLLIDER:
            return
        if not parsed.exact_case:
            self.emit(
                NAMING_COLLIDER_CASE,
                f"O sufixo '{parsed.hint_text}' de '{fact.name}' deve ser '{UNITY_COLLIDER_SUFFIX}' em minúsculas.",
                fact.name,
            )
        if fact.object_type.upper() != "MESH":
            self.emit(
                NAMING_COLLISION_TYPE,
                f"'{fact.name}' usa o sufixo de collider mas é do tipo {fact.object_type}; use uma malha.",
                fact.name,
            )

    # -- Godot ---------------------------------------------------------------

    def check_godot_object(self, fact: ObjectFact, parsed: PresetName) -> None:
        if parsed.role is not NameRole.IMPORT_HINT:
            return
        hint = GODOT_HINTS[parsed.hint]
        if hint.needs_mesh and fact.object_type.upper() != "MESH":
            self.emit(
                NAMING_HINT_TYPE,
                f"O sufixo '{parsed.hint_text}' de '{fact.name}' só tem efeito em malhas, mas o objeto é "
                f"{fact.object_type}; mova o sufixo para a malha ou remova-o.",
                fact.name,
            )
        _, earlier, earlier_text = _split_godot_hint(parsed.base)
        if earlier:
            self.emit(
                NAMING_HINT_STACKED,
                f"'{fact.name}' acumula os sufixos '{earlier_text}' e '{parsed.hint_text}'; o Godot interpreta "
                f"apenas o último ('{parsed.hint_text}'). Mantenha somente um sufixo.",
                fact.name,
            )


def _scene_parts(facts: SceneFacts | Iterable[ObjectFact]) -> tuple[tuple[ObjectFact, ...], tuple[MaterialFact, ...]]:
    if isinstance(facts, SceneFacts):
        return facts.objects, facts.materials
    if facts is None or isinstance(facts, (str, bytes, Mapping)) or not isinstance(facts, Iterable):
        raise NamingPresetError([
            f"facts deve ser SceneFacts ou sequência de ObjectFact; recebido: {type(facts).__name__}."
        ])
    objects = tuple(facts)
    for index, item in enumerate(objects):
        if not isinstance(item, ObjectFact):
            raise NamingPresetError([f"facts[{index}] deve ser ObjectFact; recebido: {type(item).__name__}."])
    return objects, ()


def check_names(facts: SceneFacts | Iterable[ObjectFact], preset: str | NamingPreset | None) -> list[ValidationIssue]:
    """Verifica os nomes da cena contra a convenção de uma engine.

    Args:
        facts: :class:`SceneFacts` (verifica também materiais no Unreal) ou sequência de
            :class:`ObjectFact`.
        preset: ``"unreal"``, ``"unity"``, ``"godot"``, um :class:`NamingPreset` ou ``None``
            (convenção nativa: nada a verificar).

    Returns:
        Issues sem duplicatas em ordem determinística (``Issue.sort_key``); lista vazia
        quando ``preset`` é ``None`` ou os nomes estão conformes. ``path`` é o nome do
        objeto/material afetado.

    Raises:
        NamingPresetError: Preset desconhecido ou ``facts`` fora do contrato.
    """
    if preset is None:
        return []
    resolved = get_naming_preset(preset)
    objects, materials = _scene_parts(facts)
    checker = _Checker(resolved, objects, materials)
    parsed_by_name: dict[str, PresetName] = {}
    for fact in sorted(objects, key=lambda item: item.name):
        if fact.object_type.upper() not in CHECKED_OBJECT_TYPES:
            continue
        parsed = parse_preset_name(fact.name, resolved)
        parsed_by_name[fact.name] = parsed
        checker.check_characters(fact.name)
        if resolved.id == PRESET_UNREAL:
            checker.check_unreal_object(fact, parsed)
        else:
            checker.check_foreign_prefix(fact, parsed)
            if resolved.id == PRESET_UNITY:
                checker.check_unity_object(fact, parsed)
            else:
                checker.check_godot_object(fact, parsed)
        if resolved.max_lod_levels is not None:
            checker.check_lod_name(fact, parsed)
    if resolved.max_lod_levels is not None:
        checker.check_lod_groups(parsed_by_name)
    if resolved.id == PRESET_UNREAL:
        checker.check_unreal_scene()
    issues = sorted(checker.issues, key=Issue.sort_key)
    logger.debug("Preset %s: %d issue(s) em %d objeto(s)", resolved.id, len(issues), len(objects))
    return issues


def suggest_name(fact: ObjectFact, preset: str | NamingPreset) -> str | None:
    """Sugere um nome conforme o preset ou ``None`` quando o atual já está conforme.

    Corrige prefixo ausente de malhas no Unreal (``SM_``/``SK_``), sufixo ``.001`` e
    caracteres inválidos, e converte prefixos de colisão do Unreal para ``_collider``
    (Unity) ou ``-convcolonly`` (Godot).

    Args:
        fact: Objeto a renomear.
        preset: Id do preset ou :class:`NamingPreset`.

    Returns:
        Nome sugerido (diferente do atual) ou ``None``.

    Raises:
        NamingPresetError: Preset desconhecido.
    """
    resolved = get_naming_preset(preset)
    parsed = parse_preset_name(fact.name, resolved)
    name = fact.name
    if parsed.foreign_prefix:
        body = name[len(parsed.foreign_prefix):]
        base = _TRAILING_INDEX.sub("", body) or body
        name = f"{base}{UNITY_COLLIDER_SUFFIX}" if resolved.id == PRESET_UNITY else f"{base}-convcolonly"
    if resolved.id == PRESET_GODOT:
        name = "".join("_" if char in GODOT_INVALID_NODE_CHARS else char for char in _DUPLICATE_SUFFIX.sub("", name))
    else:
        keep_hyphen = resolved.id == PRESET_UNITY
        allowed = _UNITY_VALID if keep_hyphen else _UNREAL_VALID
        if _DUPLICATE_SUFFIX.search(name) or not allowed.fullmatch(name):
            name = _sanitize(name, keep_hyphen=keep_hyphen)
        if resolved.id == PRESET_UNREAL and name and not name[0].isalpha():
            name = name.lstrip("_")
    is_mesh = fact.object_type.upper() == "MESH"
    if resolved.id == PRESET_UNREAL and name and is_mesh and parse_preset_name(name, resolved).role is NameRole.UNKNOWN:
        name = f"{'SK_' if _is_skinned(fact) else 'SM_'}{name}"
    if not name or name == fact.name:
        return None
    return name


__all__ = [
    "CHECKED_OBJECT_TYPES", "GODOT_HINTS", "GODOT_INVALID_NODE_CHARS", "MAX_LOD_LEVELS", "NAMING_CASE_COLLISION",
    "NAMING_COLLIDER_CASE", "NAMING_COLLISION_TARGET_MISSING", "NAMING_COLLISION_TYPE", "NAMING_DUPLICATE_SUFFIX",
    "NAMING_EMPTY_BODY", "NAMING_FOREIGN_PREFIX", "NAMING_HINT_STACKED", "NAMING_HINT_TYPE", "NAMING_INVALID_CHARS",
    "NAMING_ISSUE_LEVELS", "NAMING_LOD_BASE_MISSING", "NAMING_LOD_CASE", "NAMING_LOD_PADDING", "NAMING_LOD_RANGE",
    "NAMING_LOD_SEQUENCE_GAP", "NAMING_MATERIAL_PREFIX", "NAMING_PREFIX_CASE", "NAMING_PREFIX_MISMATCH",
    "NAMING_PREFIX_MISSING", "NAMING_PRESET_REGISTRY", "NAMING_SOCKET_NO_PARENT", "NAMING_SOCKET_TYPE",
    "NAMING_STYLE_BODY_CASE", "PRESET_GODOT", "PRESET_IDS", "PRESET_UNITY", "PRESET_UNREAL",
    "UNITY_COLLIDER_SUFFIX", "UNREAL_MATERIAL_PREFIXES",
    "GodotHint", "NameConvention", "NameRole", "NamingPreset", "NamingPresetError", "PresetName",
    "check_names", "get_naming_preset", "parse_preset_name", "suggest_name",
]
