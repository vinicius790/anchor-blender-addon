"""DTOs imutáveis do domínio do Catalog Anchor.

Propósito
    Representar, sem qualquer dependência de ``bpy``, os *fatos* coletados de uma cena
    Blender (objetos, materiais, texturas, UVs, modifiers) e a *configuração* das regras
    de validação (``Budget`` e ``RuleOptions``).

Limites e contratos
    * Fatos (``ObjectFact``, ``UVFacts``, ``SceneFacts``...) **não** validam valores de
      domínio no construtor: dados vindos do Blender podem estar inconsistentes e cabe às
      regras reportá-los como issues com códigos estáveis. Eles apenas normalizam tipos
      (tuplas imutáveis, propriedades customizadas JSON-serializáveis) para continuarem
      hasháveis e determinísticos.
    * Uma propriedade customizada que não cabe em JSON (por exemplo um ponteiro para
      datablock) **nunca derruba a coleta**: o valor vira um marcador textual e a chave
      fica registrada em ``ObjectFact.rejected_custom_properties`` para que as regras a
      reportem. As funções ``normalize_custom_properties`` (estrita) e
      ``partition_custom_properties`` continuam disponíveis para quem prefere exceções.
    * Configuração (``Budget``, ``RuleOptions``) é validada no construtor e lança
      subclasses de :class:`ModelValidationError` com mensagens acionáveis em pt-BR.
    * Todos os campos adicionados após a versão 1.2 têm valor padrão, preservando a
      construção posicional e por palavra-chave existente.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, fields, replace
from types import MappingProxyType
from typing import Any, Optional, TypedDict, Union

try:  # Python 3.10+: TypeAlias vive em typing.
    from typing import TypeAlias
except ImportError:  # pragma: no cover - Blender 4.2 já usa Python 3.11.
    TypeAlias = Any  # type: ignore[misc,assignment]

# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------


class ModelValidationError(ValueError):
    """Base das falhas de validação de DTOs de configuração.

    Attributes:
        errors: Cada problema encontrado, já formatado em pt-BR.
    """

    prefix = "Modelo inválido"

    def __init__(self, errors: Iterable[str]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        super().__init__(f"{self.prefix}: " + "; ".join(self.errors))


class BudgetError(ModelValidationError):
    """Orçamento técnico (``Budget``) com campo desconhecido ou fora da faixa."""

    prefix = "Orçamento inválido"


class RuleOptionsError(ModelValidationError):
    """Opções de regras (``RuleOptions``) com grupo, formato ou limite inválido."""

    prefix = "Opções de regras inválidas"


class CustomPropertyError(ModelValidationError):
    """Propriedade customizada que não pode ser representada em JSON."""

    prefix = "Propriedade customizada inválida"


# ---------------------------------------------------------------------------
# Constantes públicas
# ---------------------------------------------------------------------------

#: Maior inteiro aceito por ``bpy.props.IntProperty`` (int32); usado como teto de limites.
MAX_INT32 = 2_147_483_647
#: Blender armazena índices de slot de material em ``short``.
MAX_MATERIAL_SLOTS = 32_767
#: Teto de sanidade para resoluções de textura (nenhuma GPU atual passa de 32768 px).
MAX_TEXTURE_SIZE_PX_LIMIT = 65_536
#: Teto de sanidade para tamanho de arquivo: 1 TiB expresso em MB.
MAX_FILE_SIZE_MB_LIMIT = 1_048_576.0
#: Teto de sanidade para densidade de texel (px/m).
MAX_TEXEL_DENSITY_LIMIT = 1_000_000.0
#: Profundidade máxima de aninhamento aceita em propriedades customizadas.
CUSTOM_PROPERTY_MAX_DEPTH = 16

RULE_GROUP_ANIMATION = "animation"
RULE_GROUP_BUDGET = "budget"
RULE_GROUP_CAD = "cad"
RULE_GROUP_COLLECTIONS = "collections"
RULE_GROUP_COLLISION = "collision"
RULE_GROUP_CUSTOM_PROPS = "custom_props"
RULE_GROUP_LOD = "lod"
RULE_GROUP_MATERIALS = "materials"
RULE_GROUP_MODIFIERS = "modifiers"
RULE_GROUP_NAMING = "naming"
RULE_GROUP_SHAPE_KEYS = "shape_keys"
RULE_GROUP_TEXTURES = "textures"
RULE_GROUP_TOPOLOGY = "topology"
RULE_GROUP_UV = "uv"

#: Descrição (pt-BR) de cada grupo de regras, em ordem alfabética estável; serve à UI e à CLI.
RULE_GROUP_DESCRIPTIONS: Mapping[str, str] = MappingProxyType({
    RULE_GROUP_ANIMATION: "Actions, NLA e compatibilidade de animação com o formato de destino.",
    RULE_GROUP_BUDGET: "Orçamentos técnicos: triângulos, materiais, texturas e tamanho de arquivo.",
    RULE_GROUP_CAD: "Assets vindos de CAD: unidades, escala e densidade de malha.",
    RULE_GROUP_COLLECTIONS: "Layout de Collections aninhadas e escopo de exportação.",
    RULE_GROUP_COLLISION: "Colisões UCX/UBX/USP/UCP: correspondência e convexidade.",
    RULE_GROUP_CUSTOM_PROPS: "Propriedades customizadas levadas ao manifesto.",
    RULE_GROUP_LOD: "Cadeias de LOD: razão de redução, monotonicidade e alinhamento.",
    RULE_GROUP_MATERIALS: "Materiais e node groups exportáveis no formato de destino.",
    RULE_GROUP_MODIFIERS: "Modifiers, avaliação e duplicatas vinculadas.",
    RULE_GROUP_NAMING: "Convenções de nome objeto ↔ mesh ↔ material ↔ armature.",
    RULE_GROUP_SHAPE_KEYS: "Shape keys e in-betweens suportados pelo formato.",
    RULE_GROUP_TEXTURES: "Imagens: arquivos ausentes, resolução e espaço de cor.",
    RULE_GROUP_TOPOLOGY: "Topologia: non-manifold, n-gons e análises com limite de custo.",
    RULE_GROUP_UV: "UVs: texel density, sobreposição, fora de [0,1] e distorção.",
})

#: Todos os grupos de regras conhecidos; ``RuleOptions`` habilita todos por padrão.
RULE_GROUPS: frozenset[str] = frozenset(RULE_GROUP_DESCRIPTIONS)

#: Formatos de exportação reconhecidos pela configuração (perfis declaram o subconjunto suportado).
KNOWN_EXPORT_FORMATS: tuple[str, ...] = ("FBX", "GLB", "GLTF", "GLTF_SEPARATE", "OBJ", "USD", "USDZ")

#: Convenções de nome externas (P3-10); ``None`` em ``RuleOptions`` usa a convenção nativa.
NAMING_PRESETS: tuple[str, ...] = ("godot", "unity", "unreal")

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")

# ---------------------------------------------------------------------------
# Tipos JSON e propriedades customizadas
# ---------------------------------------------------------------------------

JSONScalar: TypeAlias = Optional[Union[bool, int, float, str]]
JSONValue: TypeAlias = Union[JSONScalar, list["JSONValue"], dict[str, "JSONValue"]]


def _json_value(value: object, path: str, depth: int, max_depth: int) -> JSONValue:
    if depth > max_depth:
        raise CustomPropertyError([f"{path}: aninhamento excede {max_depth} níveis."])
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CustomPropertyError([f"{path}: números NaN/infinito não são representáveis em JSON."])
        return float(value)
    # Duck typing para IDPropertyGroup/IDPropertyArray do Blender sem importar bpy.
    to_dict = getattr(value, "to_dict", None)
    if not isinstance(value, Mapping) and callable(to_dict):
        value = to_dict()
    if isinstance(value, Mapping):
        result: dict[str, JSONValue] = {}
        for key in value:
            if not isinstance(key, str) or not key:
                raise CustomPropertyError([f"{path}: chaves devem ser textos não vazios; recebido: {key!r}."])
        for key in sorted(value):
            result[key] = _json_value(value[key], f"{path}.{key}", depth + 1, max_depth)
        return result
    to_list = getattr(value, "to_list", None)
    if not isinstance(value, (list, tuple)) and callable(to_list):
        value = to_list()
    if isinstance(value, (list, tuple)):
        return [_json_value(item, f"{path}[{index}]", depth + 1, max_depth) for index, item in enumerate(value)]
    raise CustomPropertyError([
        f"{path}: o tipo {type(value).__name__} não é serializável em JSON "
        "(use texto, número, booleano, lista ou dicionário)."
    ])


def normalize_custom_properties(
    values: Mapping[str, Any] | None,
    *,
    max_depth: int = CUSTOM_PROPERTY_MAX_DEPTH,
) -> dict[str, JSONValue]:
    """Converte propriedades customizadas em um dicionário JSON determinístico.

    Tuplas viram listas, chaves são ordenadas e objetos com ``to_dict``/``to_list``
    (``IDPropertyGroup``/``IDPropertyArray`` do Blender) são convertidos sem importar ``bpy``.

    Args:
        values: Mapeamento nome → valor; ``None`` equivale a vazio.
        max_depth: Profundidade máxima de aninhamento aceita.

    Returns:
        Novo dicionário com chaves ordenadas e apenas tipos JSON.

    Raises:
        CustomPropertyError: Chave não textual, valor não serializável, NaN/infinito ou
            aninhamento acima de ``max_depth``.
    """
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise CustomPropertyError([f"custom_properties deve ser um dicionário; recebido: {type(values).__name__}."])
    normalized = _json_value(values, "custom_properties", 0, max_depth)
    assert isinstance(normalized, dict)  # garantido pelo ramo Mapping
    return normalized


def partition_custom_properties(
    values: Mapping[str, Any] | None,
    *,
    max_depth: int = CUSTOM_PROPERTY_MAX_DEPTH,
) -> tuple[dict[str, JSONValue], tuple[str, ...]]:
    """Separa propriedades serializáveis das rejeitadas, sem descartar nada em silêncio.

    Útil para adaptadores que devem coletar o que for possível e reportar o restante.

    Args:
        values: Mapeamento nome → valor (``None`` equivale a vazio).
        max_depth: Profundidade máxima de aninhamento aceita.

    Returns:
        ``(aceitas, chaves_rejeitadas)``; ambos em ordem alfabética.

    Raises:
        CustomPropertyError: Quando ``values`` não é um mapeamento.
    """
    if values is None:
        return {}, ()
    if not isinstance(values, Mapping):
        raise CustomPropertyError([f"custom_properties deve ser um dicionário; recebido: {type(values).__name__}."])
    accepted: dict[str, JSONValue] = {}
    rejected: list[str] = []
    for key in sorted(values, key=str):
        if not isinstance(key, str) or not key:
            rejected.append(str(key))
            continue
        try:
            accepted[key] = _json_value(values[key], f"custom_properties.{key}", 1, max_depth)
        except CustomPropertyError:
            rejected.append(key)
    return accepted, tuple(rejected)


#: Prefixo do marcador gravado no lugar de valores não serializáveis em ``ObjectFact``.
UNSERIALIZABLE_MARKER_PREFIX = "<não serializável: "


def sanitize_custom_properties(
    values: Mapping[str, Any] | None,
    *,
    max_depth: int = CUSTOM_PROPERTY_MAX_DEPTH,
) -> tuple[dict[str, JSONValue], tuple[str, ...]]:
    """Normaliza propriedades customizadas sem jamais falhar por causa de um valor.

    Valores serializáveis são convertidos como em :func:`normalize_custom_properties`;
    os demais são trocados por ``"<não serializável: TipoPython>"`` e entradas com chave
    não textual ou vazia são descartadas. Em ambos os casos a chave fica registrada no
    segundo item do retorno, de modo que nada se perde em silêncio.

    Args:
        values: Mapeamento nome → valor (``None`` equivale a vazio).
        max_depth: Profundidade máxima de aninhamento aceita.

    Returns:
        ``(propriedades, chaves_rejeitadas)``; ambos em ordem alfabética.

    Raises:
        CustomPropertyError: ``values`` não é um mapeamento.
    """
    if values is None:
        return {}, ()
    if not isinstance(values, Mapping):
        raise CustomPropertyError([f"custom_properties deve ser um dicionário; recebido: {type(values).__name__}."])
    accepted: dict[str, JSONValue] = {}
    rejected: list[str] = []
    for key in sorted(values, key=str):
        if not isinstance(key, str) or not key:
            rejected.append(f"<chave inválida: {key!r}>")
            continue
        value = values[key]
        try:
            accepted[key] = _json_value(value, f"custom_properties.{key}", 1, max_depth)
        except CustomPropertyError:
            accepted[key] = f"{UNSERIALIZABLE_MARKER_PREFIX}{type(value).__name__}>"
            rejected.append(key)
    return accepted, tuple(sorted(rejected))


def _as_tuple(owner: str, name: str, value: Any, item_type: type | tuple[type, ...]) -> tuple[Any, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError(f"{owner}.{name} deve ser uma sequência; recebido: {type(value).__name__}.")
    items = tuple(value)
    for index, item in enumerate(items):
        if not isinstance(item, item_type):
            expected = item_type.__name__ if isinstance(item_type, type) else "/".join(t.__name__ for t in item_type)
            raise TypeError(f"{owner}.{name}[{index}] deve ser {expected}; recebido: {type(item).__name__}.")
    return items


# ---------------------------------------------------------------------------
# Fatos de cena
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UVFacts:
    """Métricas de uma UV layer calculadas pelo adaptador.

    ``None`` indica métrica não calculada (custo, malha ausente ou análise desligada),
    o que é diferente de um valor zero medido. Os valores não são validados aqui: as
    regras de UV reportam métricas inválidas com códigos próprios.

    Attributes:
        layer_name: Nome da UV layer no Blender.
        texel_density_px_per_m: Densidade média em pixels por metro para ``texture_size_px``.
        overlap_ratio: Fração (0–1) da área UV coberta por mais de uma face.
        out_of_bounds_ratio: Fração (0–1) da área UV fora do quadrado [0, 1]².
        island_count: Quantidade de ilhas UV conectadas.
        texture_size_px: Resolução de referência usada no cálculo da densidade.
        distortion_ratio: Distorção média área/ângulo (0 = sem distorção).
    """

    layer_name: str
    texel_density_px_per_m: float | None = None
    overlap_ratio: float | None = None
    out_of_bounds_ratio: float | None = None
    island_count: int | None = None
    texture_size_px: int | None = None
    distortion_ratio: float | None = None

    @property
    def has_metrics(self) -> bool:
        """Indica se ao menos uma métrica foi calculada."""
        return any(getattr(self, item.name) is not None for item in fields(self) if item.name != "layer_name")


@dataclass(frozen=True)
class ModifierFact:
    """Snapshot de um modifier, na ordem da pilha do objeto.

    Attributes:
        name: Nome do modifier.
        type: Tipo RNA (``"MIRROR"``, ``"ARRAY"``...).
        show_viewport: Ativo no viewport (afeta exportadores que avaliam o depsgraph de viewport).
        show_render: Ativo no render.
    """

    name: str
    type: str
    show_viewport: bool = True
    show_render: bool = True

    @property
    def visibility_mismatch(self) -> bool:
        """``True`` quando viewport e render divergem (resultado exportado depende do modo)."""
        return self.show_viewport != self.show_render


@dataclass(frozen=True)
class ObjectFact:
    """Snapshot serializável de um objeto Blender.

    Contagens geométricas são ``None`` quando o adaptador não as calculou, o que
    diferencia ausência de inspeção de uma malha realmente vazia.

    ``custom_properties`` é normalizado no construtor (cópia defensiva, chaves ordenadas,
    apenas tipos JSON) e fica fora do hash para manter o DTO hashável. Valores que não
    cabem em JSON viram marcadores textuais e suas chaves vão para
    ``rejected_custom_properties`` (ver :func:`sanitize_custom_properties`).

    Attributes:
        custom_properties: Propriedades customizadas do objeto, apenas tipos JSON.
        uv_metrics: Métricas por UV layer (``UVFacts``), vazio quando não calculadas.
        is_convex: Convexidade da malha (colisões); ``None`` quando não analisada.
        modifiers: Pilha de modifiers na ordem do objeto.
        shape_key_names: Nomes das shape keys (a ``Basis`` inclusive).
        is_linked_duplicate: A malha é compartilhada com outro objeto (``Alt+D``).
        tags: Marcadores livres para regras e relatórios.
        rejected_custom_properties: Chaves cujo valor não pôde ser serializado.

    Raises:
        CustomPropertyError: ``custom_properties`` não é um mapeamento.
        TypeError: Campos de tupla novos recebem itens de tipo incorreto.
    """

    name: str
    object_type: str
    location: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_euler_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    has_uv_map: bool = False
    uv_count: int = 0
    material_names: tuple[str, ...] = ()
    parent_name: str | None = None
    collection_names: tuple[str, ...] = ()
    is_selected: bool = False
    scene_forward: str = "-Y"
    scene_up: str = "Z"
    dimensions: tuple[float, float, float] | None = None
    world_location: tuple[float, float, float] | None = None
    world_rotation_euler_deg: tuple[float, float, float] | None = None
    world_scale: tuple[float, float, float] | None = None
    uv_layer_names: tuple[str, ...] = ()
    parent_type: str | None = None
    data_name: str | None = None
    vertex_count: int | None = None
    edge_count: int | None = None
    polygon_count: int | None = None
    triangle_count: int | None = None
    non_manifold_edge_count: int | None = None
    degenerate_face_count: int | None = None
    material_slot_count: int | None = None
    empty_material_slots: int = 0
    modifier_names: tuple[str, ...] = ()
    shape_key_count: int = 0
    hidden_viewport: bool = False
    hidden_render: bool = False
    custom_properties: dict[str, Any] = field(default_factory=dict, hash=False)
    uv_metrics: tuple[UVFacts, ...] = ()
    is_convex: bool | None = None
    modifiers: tuple[ModifierFact, ...] = ()
    shape_key_names: tuple[str, ...] = ()
    is_linked_duplicate: bool = False
    tags: tuple[str, ...] = ()
    rejected_custom_properties: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        properties, rejected = sanitize_custom_properties(self.custom_properties)
        previous = _as_tuple("ObjectFact", "rejected_custom_properties", self.rejected_custom_properties, str)
        object.__setattr__(self, "custom_properties", properties)
        object.__setattr__(self, "rejected_custom_properties", tuple(sorted({*previous, *rejected})))
        object.__setattr__(self, "uv_metrics", _as_tuple("ObjectFact", "uv_metrics", self.uv_metrics, UVFacts))
        object.__setattr__(self, "modifiers", _as_tuple("ObjectFact", "modifiers", self.modifiers, ModifierFact))
        object.__setattr__(self, "shape_key_names", _as_tuple("ObjectFact", "shape_key_names", self.shape_key_names, str))
        object.__setattr__(self, "tags", _as_tuple("ObjectFact", "tags", self.tags, str))

    def uv_metrics_for(self, layer_name: str) -> UVFacts | None:
        """Retorna as métricas da UV layer ``layer_name`` ou ``None`` se não coletadas."""
        return next((item for item in self.uv_metrics if item.layer_name == layer_name), None)


@dataclass(frozen=True)
class MaterialFact:
    """Snapshot de um material e dos nós relevantes para exportação.

    ``principled_pbr`` recebe cópia defensiva e fica fora do hash, de modo que o DTO
    (e ``SceneFacts`` que o contém) continua hashável.

    Attributes:
        name: Nome do material.
        users: Objetos que usam o material.
        diffuse_color: Cor de viewport (RGBA) quando não há nós.
        use_nodes: Indica árvore de nós ativa.
        principled_pbr: Valores constantes do Principled BSDF coletados pelo adaptador.
        image_names: Imagens referenciadas pela árvore.
        node_types: Tipos RNA dos nós presentes (``"BSDF_PRINCIPLED"``...).
        node_group_names: Node groups usados pela árvore do material (glTF não os exporta).

    Raises:
        TypeError: ``node_group_names`` não é sequência de textos ou ``principled_pbr``
            não é um mapeamento.
    """

    name: str
    users: tuple[str, ...] = ()
    diffuse_color: tuple[float, float, float, float] | None = None
    use_nodes: bool = False
    principled_pbr: dict[str, Any] = field(default_factory=dict, hash=False)
    image_names: tuple[str, ...] = ()
    node_types: tuple[str, ...] = ()
    node_group_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.principled_pbr, Mapping):
            raise TypeError(
                f"MaterialFact.principled_pbr deve ser um dicionário; recebido: {type(self.principled_pbr).__name__}."
            )
        object.__setattr__(self, "principled_pbr", dict(self.principled_pbr))
        object.__setattr__(
            self, "node_group_names", _as_tuple("MaterialFact", "node_group_names", self.node_group_names, str)
        )


@dataclass(frozen=True)
class TextureFact:
    """Snapshot de uma imagem usada por materiais."""

    name: str
    image_name: str
    path_hint: str = ""
    packed: bool = False
    file_exists: bool | None = None
    users_materials: tuple[str, ...] = ()
    color_space: str = ""
    generated: bool = False
    tiled: bool = False


@dataclass(frozen=True)
class CollectionFact:
    """Snapshot de uma Collection e de suas relações diretas."""

    name: str
    parent_name: str | None = None
    object_names: tuple[str, ...] = ()
    child_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class SceneFacts:
    """Snapshot completo de uma cena.

    Attributes:
        source_blend_path: Caminho do ``.blend`` de origem ou ``""`` quando não salvo;
            usado para localizar ``catalog_anchor.toml``. Não deve ser copiado para
            manifestos sem a política de privacidade de caminhos do exportador.
    """

    objects: tuple[ObjectFact, ...] = ()
    unit_scale: float = 1.0
    system: str = "METRIC"
    forward_axis: str = "-Y"
    up_axis: str = "Z"
    blender_version: str = ""
    scene_name: str = ""
    materials: tuple[MaterialFact, ...] = ()
    textures: tuple[TextureFact, ...] = ()
    collections: tuple[CollectionFact, ...] = ()
    frame_start: int | None = None
    frame_end: int | None = None
    fps: float | None = None
    source_blend_path: str = ""


# ---------------------------------------------------------------------------
# Orçamento técnico
# ---------------------------------------------------------------------------


def _format_number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


@dataclass(frozen=True)
class BudgetFieldSpec:
    """Faixa válida e documentação de um campo de ``Budget`` (fonte única de verdade).

    Usada por ``Budget``, pelo carregador de configuração e para manter o JSON Schema
    sincronizado com o runtime.
    """

    name: str
    integer: bool
    minimum: float
    minimum_inclusive: bool
    maximum: float
    unit: str
    description: str

    def range_text(self) -> str:
        """Faixa legível, por exemplo ``[1, 32767]`` ou ``(0, 1]``."""
        left = "[" if self.minimum_inclusive else "("
        return f"{left}{_format_number(self.minimum)}, {_format_number(self.maximum)}]"

    def error_for(self, value: object, label: str | None = None) -> str | None:
        """Valida ``value``; retorna a mensagem de erro (pt-BR) ou ``None`` se válido."""
        name = label or self.name
        kind = "um inteiro" if self.integer else "um número"
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"{name} deve ser {kind}; recebido: {value!r}."
        if self.integer and not isinstance(value, int):
            return f"{name} deve ser {kind}; recebido: {value!r}."
        if not math.isfinite(value):
            return f"{name} deve ser finito; recebido: {value!r}."
        above_minimum = value >= self.minimum if self.minimum_inclusive else value > self.minimum
        if not above_minimum or value > self.maximum:
            return f"{name} deve estar em {self.range_text()} {self.unit}; recebido: {value!r}."
        return None


_BUDGET_SPECS: tuple[BudgetFieldSpec, ...] = (
    BudgetFieldSpec("max_triangles", True, 1, True, MAX_INT32, "triângulos",
                    "Máximo de triângulos por objeto exportado (LOD0)."),
    BudgetFieldSpec("max_materials", True, 1, True, MAX_MATERIAL_SLOTS, "materiais",
                    "Máximo de materiais distintos por objeto; cada um gera ao menos uma draw call."),
    BudgetFieldSpec("max_texture_size_px", True, 1, True, MAX_TEXTURE_SIZE_PX_LIMIT, "px",
                    "Maior lado aceito para imagens usadas pelos materiais."),
    BudgetFieldSpec("max_file_size_mb", False, 0.0, False, MAX_FILE_SIZE_MB_LIMIT, "MB",
                    "Tamanho máximo do arquivo exportado."),
    BudgetFieldSpec("max_uv_overlap_ratio", False, 0.0, True, 1.0, "(razão)",
                    "Fração máxima da área UV sobreposta; 1 desativa o limite na prática."),
    BudgetFieldSpec("min_texel_density_px_per_m", False, 0.0, False, MAX_TEXEL_DENSITY_LIMIT, "px/m",
                    "Densidade de texel mínima aceita."),
    BudgetFieldSpec("max_texel_density_px_per_m", False, 0.0, False, MAX_TEXEL_DENSITY_LIMIT, "px/m",
                    "Densidade de texel máxima aceita."),
    BudgetFieldSpec("max_lod_ratio", False, 0.0, False, 1.0, "(razão)",
                    "Razão máxima de triângulos LODn/LODn-1 (0,5 = cada nível com no máximo metade)."),
)

#: Especificação de cada campo de ``Budget`` em ordem de declaração.
BUDGET_FIELD_SPECS: Mapping[str, BudgetFieldSpec] = MappingProxyType({spec.name: spec for spec in _BUDGET_SPECS})


class BudgetDict(TypedDict, total=False):
    """Forma serializada de ``Budget`` (somente limites definidos)."""

    max_triangles: int
    max_materials: int
    max_texture_size_px: int
    max_file_size_mb: float
    max_uv_overlap_ratio: float
    min_texel_density_px_per_m: float
    max_texel_density_px_per_m: float
    max_lod_ratio: float


@dataclass(frozen=True)
class Budget:
    """Orçamento técnico opcional; ``None`` em um campo significa limite não definido.

    Campos de ponto flutuante recebem ``int`` e são normalizados para ``float``, mantendo a
    serialização determinística.

    Raises:
        BudgetError: Valor fora da faixa de ``BUDGET_FIELD_SPECS`` ou densidade mínima
            maior que a máxima.
    """

    max_triangles: int | None = None
    max_materials: int | None = None
    max_texture_size_px: int | None = None
    max_file_size_mb: float | None = None
    max_uv_overlap_ratio: float | None = None
    min_texel_density_px_per_m: float | None = None
    max_texel_density_px_per_m: float | None = None
    max_lod_ratio: float | None = None

    def __post_init__(self) -> None:
        errors = self.validation_errors({item.name: getattr(self, item.name) for item in fields(self)})
        if errors:
            raise BudgetError(errors)
        for spec in _BUDGET_SPECS:
            value = getattr(self, spec.name)
            if value is not None and not spec.integer:
                object.__setattr__(self, spec.name, float(value))

    @classmethod
    def field_names(cls) -> tuple[str, ...]:
        """Nomes dos campos em ordem estável de declaração."""
        return tuple(spec.name for spec in _BUDGET_SPECS)

    @classmethod
    def validation_errors(cls, data: Mapping[str, Any], *, prefix: str = "") -> list[str]:
        """Valida um mapeamento bruto sem construir o objeto.

        Args:
            data: Campos do orçamento; valores ``None`` são ignorados (limite não definido).
            prefix: Prefixo dos nomes nas mensagens (por exemplo ``"budget."``).

        Returns:
            Lista de mensagens em pt-BR, vazia quando válido; ordem determinística.
        """
        errors = [
            f"{prefix}{key} não é um campo de orçamento reconhecido (válidos: {', '.join(cls.field_names())})."
            for key in sorted(set(data) - set(BUDGET_FIELD_SPECS), key=str)
        ]
        for spec in _BUDGET_SPECS:
            value = data.get(spec.name)
            if value is not None:
                message = spec.error_for(value, f"{prefix}{spec.name}")
                if message:
                    errors.append(message)
        low, high = data.get("min_texel_density_px_per_m"), data.get("max_texel_density_px_per_m")
        numeric = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (low, high))
        if numeric and low > high:  # type: ignore[operator]
            errors.append(
                f"{prefix}min_texel_density_px_per_m ({low}) é maior que {prefix}max_texel_density_px_per_m ({high})."
            )
        return errors

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> Budget:
        """Constrói um orçamento a partir de um mapeamento.

        Raises:
            BudgetError: Campos desconhecidos ou valores inválidos.
        """
        unknown = sorted(set(data) - set(BUDGET_FIELD_SPECS), key=str)
        if unknown:
            raise BudgetError([f"Campos de orçamento desconhecidos: {', '.join(map(str, unknown))}."])
        return cls(**dict(data))

    def merged(self, override: Budget | None) -> Budget:
        """Retorna novo orçamento em que os campos definidos em ``override`` prevalecem.

        Raises:
            BudgetError: A combinação resultante é inconsistente (densidade mín. > máx.).
        """
        if override is None:
            return self
        values = {name: getattr(self, name) for name in self.field_names()}
        values.update(override.to_dict())
        return Budget(**values)

    def without(self, names: Iterable[str]) -> Budget:
        """Retorna novo orçamento com os campos ``names`` redefinidos para ``None``.

        Raises:
            BudgetError: Algum nome não é campo de orçamento.
        """
        names = tuple(names)
        unknown = sorted(set(names) - set(BUDGET_FIELD_SPECS))
        if unknown:
            raise BudgetError([f"Campos de orçamento desconhecidos: {', '.join(unknown)}."])
        return replace(self, **{name: None for name in names})

    def to_dict(self) -> BudgetDict:
        """Somente limites definidos, em ordem estável de declaração."""
        result: dict[str, Any] = {}
        for name in self.field_names():
            value = getattr(self, name)
            if value is not None:
                result[name] = value
        return result  # type: ignore[return-value]

    @property
    def is_empty(self) -> bool:
        """``True`` quando nenhum limite está definido."""
        return all(getattr(self, name) is None for name in self.field_names())


# ---------------------------------------------------------------------------
# Opções de regras
# ---------------------------------------------------------------------------


class RuleOptionsDict(TypedDict):
    """Forma serializada (JSON) de ``RuleOptions``."""

    budget: BudgetDict | None
    enabled_groups: list[str]
    uv_distortion_check: bool
    deep_topology_limit: int | None
    export_format: str | None
    cad_source: bool
    naming_preset: str | None
    inherit_profile_budget: bool


def _all_rule_groups() -> frozenset[str]:
    return RULE_GROUPS


@dataclass(frozen=True)
class RuleOptions:
    """Opções resolvidas entregues aos módulos de regras (ver ``core.config``).

    Attributes:
        budget: Orçamento explícito; ``None`` usa apenas o do perfil.
        enabled_groups: Grupos de regras ativos (todos de ``RULE_GROUPS`` por padrão).
        uv_distortion_check: Ativa o aviso de UV distorcida/trapezoidal (P2-2, desligado por padrão).
        deep_topology_limit: Máximo de faces por objeto nas análises topológicas profundas;
            ``None`` usa o padrão do módulo e ``0`` desativa a análise profunda.
        export_format: Formato pretendido (normalizado em maiúsculas) ou ``None``.
        cad_source: Indica assets vindos de CAD (ativa regras como ``CAD_SCALE``).
        naming_preset: Convenção de nomes externa (``NAMING_PRESETS``) ou ``None`` (nativa).
        inherit_profile_budget: Quando ``True``, limites ausentes em ``budget`` herdam o
            orçamento do perfil. ``core.config`` produz opções já resolvidas com ``False``.

    Raises:
        RuleOptionsError: Grupo desconhecido, formato/convenção inválidos, limite fora da
            faixa ou tipo incorreto.
    """

    budget: Budget | None = None
    enabled_groups: frozenset[str] = field(default_factory=_all_rule_groups)
    uv_distortion_check: bool = False
    deep_topology_limit: int | None = None
    export_format: str | None = None
    cad_source: bool = False
    naming_preset: str | None = None
    inherit_profile_budget: bool = True

    def __post_init__(self) -> None:
        errors: list[str] = []
        if self.budget is not None and not isinstance(self.budget, Budget):
            errors.append(f"budget deve ser Budget ou None; recebido: {type(self.budget).__name__}.")

        groups = self.enabled_groups
        if isinstance(groups, (str, bytes)) or not isinstance(groups, Iterable):
            errors.append("enabled_groups deve ser uma coleção de nomes de grupos, não um texto isolado.")
        else:
            items = tuple(groups)
            invalid = sorted({repr(item) for item in items if not isinstance(item, str)})
            unknown = sorted({item for item in items if isinstance(item, str)} - RULE_GROUPS)
            if invalid:
                errors.append(f"enabled_groups contém itens não textuais: {', '.join(invalid)}.")
            if unknown:
                errors.append(
                    f"enabled_groups contém grupos desconhecidos: {', '.join(unknown)} "
                    f"(válidos: {', '.join(sorted(RULE_GROUPS))})."
                )
            if not invalid and not unknown:
                object.__setattr__(self, "enabled_groups", frozenset(items))

        for name in ("uv_distortion_check", "cad_source", "inherit_profile_budget"):
            if not isinstance(getattr(self, name), bool):
                errors.append(f"{name} deve ser booleano; recebido: {getattr(self, name)!r}.")

        limit = self.deep_topology_limit
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= MAX_INT32):
            errors.append(f"deep_topology_limit deve ser um inteiro em [0, {MAX_INT32}] ou None; recebido: {limit!r}.")

        if self.export_format is not None:
            if not isinstance(self.export_format, str):
                errors.append(f"export_format deve ser texto; recebido: {self.export_format!r}.")
            else:
                fmt = self.export_format.strip().upper() or None
                if fmt is not None and fmt not in KNOWN_EXPORT_FORMATS:
                    errors.append(f"export_format desconhecido: {self.export_format!r} (válidos: {', '.join(KNOWN_EXPORT_FORMATS)}).")
                else:
                    object.__setattr__(self, "export_format", fmt)

        if self.naming_preset is not None:
            if not isinstance(self.naming_preset, str):
                errors.append(f"naming_preset deve ser texto; recebido: {self.naming_preset!r}.")
            else:
                preset = self.naming_preset.strip().lower() or None
                if preset is not None and preset not in NAMING_PRESETS:
                    errors.append(f"naming_preset desconhecido: {self.naming_preset!r} (válidos: {', '.join(NAMING_PRESETS)}).")
                else:
                    object.__setattr__(self, "naming_preset", preset)

        if errors:
            raise RuleOptionsError(errors)

    @property
    def disabled_groups(self) -> frozenset[str]:
        """Grupos conhecidos que estão desativados."""
        return RULE_GROUPS - self.enabled_groups

    def is_group_enabled(self, group: str) -> bool:
        """Indica se ``group`` está ativo.

        Raises:
            RuleOptionsError: ``group`` não pertence a ``RULE_GROUPS`` (evita que um erro de
                digitação desative regras em silêncio).
        """
        if group not in RULE_GROUPS:
            raise RuleOptionsError([f"Grupo de regras desconhecido: {group!r} (válidos: {', '.join(sorted(RULE_GROUPS))})."])
        return group in self.enabled_groups

    def with_groups(self, *, enable: Iterable[str] = (), disable: Iterable[str] = ()) -> RuleOptions:
        """Retorna cópia com grupos ativados/desativados (``disable`` prevalece).

        Raises:
            RuleOptionsError: Algum grupo é desconhecido.
        """
        enable = (enable,) if isinstance(enable, str) else tuple(enable)
        disable = (disable,) if isinstance(disable, str) else tuple(disable)
        unknown = sorted((set(enable) | set(disable)) - RULE_GROUPS)
        if unknown:
            raise RuleOptionsError([f"Grupos de regras desconhecidos: {', '.join(unknown)}."])
        return replace(self, enabled_groups=(self.enabled_groups | set(enable)) - set(disable))

    def to_dict(self) -> RuleOptionsDict:
        """Serialização JSON determinística (grupos ordenados)."""
        return {
            "budget": self.budget.to_dict() if self.budget is not None else None,
            "enabled_groups": sorted(self.enabled_groups),
            "uv_distortion_check": self.uv_distortion_check,
            "deep_topology_limit": self.deep_topology_limit,
            "export_format": self.export_format,
            "cad_source": self.cad_source,
            "naming_preset": self.naming_preset,
            "inherit_profile_budget": self.inherit_profile_budget,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RuleOptions:
        """Reconstrói opções a partir de ``to_dict`` (por exemplo, vindas de um subprocesso).

        Raises:
            RuleOptionsError: Chaves desconhecidas ou valores inválidos.
            BudgetError: Orçamento inválido.
        """
        if not isinstance(data, Mapping):
            raise RuleOptionsError([f"Esperado um dicionário; recebido: {type(data).__name__}."])
        known = {item.name for item in fields(cls)}
        unknown = sorted(set(data) - known, key=str)
        if unknown:
            raise RuleOptionsError([f"Chaves desconhecidas: {', '.join(map(str, unknown))}."])
        values = dict(data)
        budget = values.get("budget")
        if isinstance(budget, Mapping):
            values["budget"] = Budget.from_mapping(budget)
        if "enabled_groups" in values and isinstance(values["enabled_groups"], list):
            values["enabled_groups"] = frozenset(values["enabled_groups"])
        return cls(**values)


def is_identifier(value: object) -> bool:
    """``True`` para identificadores ``snake_case`` ASCII iniciados por letra minúscula."""
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


__all__ = [
    "BUDGET_FIELD_SPECS", "CUSTOM_PROPERTY_MAX_DEPTH", "KNOWN_EXPORT_FORMATS", "MAX_FILE_SIZE_MB_LIMIT",
    "MAX_INT32", "MAX_MATERIAL_SLOTS", "MAX_TEXEL_DENSITY_LIMIT", "MAX_TEXTURE_SIZE_PX_LIMIT", "NAMING_PRESETS",
    "RULE_GROUPS", "RULE_GROUP_ANIMATION", "RULE_GROUP_BUDGET", "RULE_GROUP_CAD", "RULE_GROUP_COLLECTIONS",
    "RULE_GROUP_COLLISION", "RULE_GROUP_CUSTOM_PROPS", "RULE_GROUP_DESCRIPTIONS", "RULE_GROUP_LOD",
    "RULE_GROUP_MATERIALS", "RULE_GROUP_MODIFIERS", "RULE_GROUP_NAMING", "RULE_GROUP_SHAPE_KEYS",
    "RULE_GROUP_TEXTURES", "RULE_GROUP_TOPOLOGY", "RULE_GROUP_UV",
    "Budget", "BudgetDict", "BudgetError", "BudgetFieldSpec", "CollectionFact", "CustomPropertyError",
    "JSONScalar", "JSONValue", "MaterialFact", "ModelValidationError", "ModifierFact", "ObjectFact",
    "RuleOptions", "RuleOptionsDict", "RuleOptionsError", "SceneFacts", "TextureFact", "UNSERIALIZABLE_MARKER_PREFIX",
    "UVFacts", "is_identifier", "normalize_custom_properties", "partition_custom_properties",
    "sanitize_custom_properties",
]
