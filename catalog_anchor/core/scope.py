"""Resolução de escopo avançado de exportação/validação (P3-8), sem ``bpy``.

Propósito
    Escolher, a partir de fatos já coletados (:class:`~catalog_anchor.core.models.SceneFacts`
    ou uma sequência de :class:`~catalog_anchor.core.models.ObjectFact`), quais objetos
    participam de uma operação, por *tag*, *collection* (inclusive subcollections),
    *propriedade customizada* e *seleção* — além de predicados extensíveis registrados por
    código (:func:`register_scope_predicate`). O resultado explica **por que** cada objeto
    entrou (:attr:`ScopeSelection.reasons`) e quais critérios não casaram com nada.

Semântica
    * *Seletores* (``tags``, ``collections``, ``custom_property``, ``predicates``): dentro de
      cada seletor vale "qualquer item" (``tags_match="all"`` exige todas as tags); entre
      seletores vale ``combine="all"`` (interseção, padrão) ou ``"any"`` (união).
    * *Restrições* (``selected_only``, ``object_types``, ``include_hidden=False``) sempre
      estreitam o resultado (E lógico), independentemente de ``combine``.
    * Sem seletores nem restrições, o escopo é a cena inteira.
    * ``include_children`` adiciona os descendentes por parentesco e ``include_related``
      adiciona colisões, LODs e sockets reconhecidos por convenção (reaproveita
      :func:`~catalog_anchor.core.dependencies.resolve_export_scope`). Objetos incluídos
      assim ficam em :attr:`ScopeSelection.auto_included_names`.
    * Padrões com ``*`` ou ``?`` em tags/collections usam :func:`fnmatch.fnmatchcase`.

Especificação de propriedade customizada (``custom_property``)
    ``"chave"`` (presente e verdadeira), ``"chave=valor"``, ``"chave!=valor"`` (ausente conta
    como diferente), uma tupla ``(chave, valor)``, um dicionário de um item ``{chave: valor}``
    ou um :class:`CustomPropertyMatch`. Chaves aninhadas usam ``a.b.c`` quando a chave
    literal não existe. Comparação de texto com booleano/número é tolerante
    (``"true"``/``"1"`` ↔ ``True``); listas casam por pertinência.

Limites
    * Nunca altera a cena nem os fatos; a ordem do resultado é a ordem de entrada.
    * O registro de predicados é global ao processo (protegido por *lock*); os predicados
      embutidos não podem ser removidos.
"""

from __future__ import annotations

import fnmatch
import logging
import math
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final, Literal

from .dependencies import resolve_export_scope
from .models import CollectionFact, ModelValidationError, ObjectFact, SceneFacts
from .report import Issue, IssueLevel

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exceção e constantes
# ---------------------------------------------------------------------------


class ScopeError(ModelValidationError):
    """Critério de escopo inválido ou predicado que falhou."""

    prefix = "Escopo inválido"


#: Operadores de comparação de propriedade customizada.
OP_TRUTHY: Final = "truthy"
OP_EQUALS: Final = "="
OP_NOT_EQUALS: Final = "!="
PROPERTY_OPERATORS: Final[tuple[str, ...]] = (OP_TRUTHY, OP_EQUALS, OP_NOT_EQUALS)

#: Modos de combinação.
COMBINE_MODES: Final[tuple[str, ...]] = ("all", "any")
TAG_MATCH_MODES: Final[tuple[str, ...]] = ("any", "all")

#: Motivos publicados em ``ScopeSelection.reasons``.
REASON_TAG: Final = "tag"
REASON_COLLECTION: Final = "collection"
REASON_PROPERTY: Final = "custom_property"
REASON_PREDICATE: Final = "predicate"
REASON_ALL: Final = "scene"
REASON_CHILD: Final = "child"
REASON_RELATED: Final = "related"

#: Códigos de issue (estáveis).
SCOPE_EMPTY: Final = "SCOPE_EMPTY"
SCOPE_NOTHING_SELECTED: Final = "SCOPE_NOTHING_SELECTED"
SCOPE_TAG_UNMATCHED: Final = "SCOPE_TAG_UNMATCHED"
SCOPE_COLLECTION_UNKNOWN: Final = "SCOPE_COLLECTION_UNKNOWN"
SCOPE_COLLECTION_EMPTY: Final = "SCOPE_COLLECTION_EMPTY"
SCOPE_PROPERTY_UNMATCHED: Final = "SCOPE_PROPERTY_UNMATCHED"

SCOPE_ISSUE_LEVELS: Final[Mapping[str, IssueLevel]] = MappingProxyType({
    SCOPE_EMPTY: IssueLevel.WARNING,
    SCOPE_NOTHING_SELECTED: IssueLevel.WARNING,
    SCOPE_TAG_UNMATCHED: IssueLevel.INFO,
    SCOPE_COLLECTION_UNKNOWN: IssueLevel.WARNING,
    SCOPE_COLLECTION_EMPTY: IssueLevel.INFO,
    SCOPE_PROPERTY_UNMATCHED: IssueLevel.INFO,
})

_SCOPE_PATH: Final = "<scope>"
_WILDCARDS: Final = ("*", "?")
_TRUE_WORDS: Final = frozenset({"true", "1", "yes", "y", "on", "sim"})
_FALSE_WORDS: Final = frozenset({"false", "0", "no", "n", "off", "nao", "não"})
_NULL_WORDS: Final = frozenset({"", "none", "null"})
_NUMBER_REL_TOL: Final = 1e-9

# ---------------------------------------------------------------------------
# Propriedade customizada
# ---------------------------------------------------------------------------

_MISSING: Final = object()


@dataclass(frozen=True)
class CustomPropertyMatch:
    """Condição sobre uma propriedade customizada.

    Attributes:
        key: Nome da propriedade (ou caminho ``a.b`` em dicionários aninhados).
        operator: ``"truthy"``, ``"="`` ou ``"!="`` (:data:`PROPERTY_OPERATORS`).
        expected: Valor esperado (texto, número, booleano...); ignorado em ``"truthy"``.

    Raises:
        ScopeError: Chave vazia ou operador desconhecido.
    """

    key: str
    operator: str = OP_TRUTHY
    expected: Any = None

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise ScopeError([f"A chave da propriedade customizada deve ser um texto não vazio; recebido: {self.key!r}."])
        object.__setattr__(self, "key", self.key.strip())
        if self.operator not in PROPERTY_OPERATORS:
            raise ScopeError([
                f"Operador de propriedade desconhecido: {self.operator!r} (válidos: {', '.join(PROPERTY_OPERATORS)})."
            ])
        if isinstance(self.expected, (dict, list, tuple, set)):
            raise ScopeError([f"O valor esperado de '{self.key}' deve ser escalar; recebido: {type(self.expected).__name__}."])

    def describe(self) -> str:
        """Forma textual canônica (``chave``, ``chave=valor`` ou ``chave!=valor``)."""
        if self.operator == OP_TRUTHY:
            return self.key
        return f"{self.key}{self.operator}{self.expected}"

    def matches(self, properties: Mapping[str, Any]) -> bool:
        """Avalia a condição em ``properties`` (``ObjectFact.custom_properties``)."""
        actual = _lookup_property(properties, self.key)
        if self.operator == OP_TRUTHY:
            return actual is not _MISSING and _is_truthy(actual)
        if self.operator == OP_EQUALS:
            return actual is not _MISSING and _values_equal(actual, self.expected)
        return actual is _MISSING or not _values_equal(actual, self.expected)

    def present_in(self, properties: Mapping[str, Any]) -> bool:
        """``True`` quando a chave existe, independentemente do valor."""
        return _lookup_property(properties, self.key) is not _MISSING


def _lookup_property(properties: Mapping[str, Any], key: str) -> Any:
    if key in properties:
        return properties[key]
    current: Any = properties
    for part in key.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return _MISSING
    return current


def _is_truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() not in (_FALSE_WORDS | _NULL_WORDS)
    return bool(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _values_equal(actual: Any, expected: Any) -> bool:
    """Comparação tolerante entre o valor armazenado e o esperado."""
    if isinstance(actual, (list, tuple)):
        return any(_values_equal(item, expected) for item in actual)
    if isinstance(actual, Mapping):
        return False
    if isinstance(expected, str):
        word = expected.strip().casefold()
        if isinstance(actual, bool):
            return word in (_TRUE_WORDS if actual else _FALSE_WORDS)
        if _is_number(actual):
            try:
                return math.isclose(float(actual), float(word), rel_tol=_NUMBER_REL_TOL, abs_tol=_NUMBER_REL_TOL)
            except ValueError:  # texto não numérico
                return False
            except OverflowError:  # inteiro grande demais para float: compara o texto exato
                return str(actual) == word
        if actual is None:
            return word in _NULL_WORDS
        return isinstance(actual, str) and actual.strip().casefold() == word
    if isinstance(expected, bool):
        if isinstance(actual, bool):
            return actual is expected
        return _is_number(actual) and actual in (0, 1) and bool(actual) is expected
    if _is_number(expected):
        if not _is_number(actual):
            return False
        try:
            return math.isclose(float(actual), float(expected), rel_tol=_NUMBER_REL_TOL, abs_tol=_NUMBER_REL_TOL)
        except OverflowError:  # inteiros além do alcance de float: compara exatamente
            return actual == expected
    return actual == expected


def parse_custom_property(spec: Any) -> CustomPropertyMatch:
    """Converte a especificação aceita por :func:`resolve_scope` em :class:`CustomPropertyMatch`.

    Args:
        spec: ``"chave"``, ``"chave=valor"``, ``"chave!=valor"``, ``(chave, valor)``,
            ``{chave: valor}`` (um item) ou :class:`CustomPropertyMatch`.

    Returns:
        A condição normalizada.

    Raises:
        ScopeError: Formato não reconhecido, chave vazia ou valor não escalar.
    """
    if isinstance(spec, CustomPropertyMatch):
        return spec
    if isinstance(spec, str):
        text = spec.strip()
        # O operador é o PRIMEIRO "=": ``a=b!=c`` é ``a`` igual a ``b!=c`` (e não ``a=b`` diferente de ``c``).
        index = text.find("=")
        if index >= 0:
            if index > 0 and text[index - 1] == "!":
                key, token = text[:index - 1], OP_NOT_EQUALS
            else:
                key, token = text[:index], OP_EQUALS
            return CustomPropertyMatch(key, token, _unquote(text[index + 1:].strip()))
        return CustomPropertyMatch(text)
    if isinstance(spec, Mapping):
        if len(spec) != 1:
            raise ScopeError([f"custom_property como dicionário deve ter exatamente um item; recebido: {len(spec)}."])
        ((key, value),) = spec.items()
        return CustomPropertyMatch(key, OP_EQUALS, value)
    if isinstance(spec, tuple) and len(spec) == 2:
        return CustomPropertyMatch(spec[0], OP_EQUALS, spec[1])
    raise ScopeError([
        "custom_property deve ser texto ('chave', 'chave=valor', 'chave!=valor'), tupla (chave, valor), "
        f"dicionário de um item ou CustomPropertyMatch; recebido: {type(spec).__name__}."
    ])


def _unquote(text: str) -> str:
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1]
    return text


# ---------------------------------------------------------------------------
# Contexto e predicados extensíveis
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScopeContext:
    """Visão somente leitura da cena entregue aos predicados.

    Attributes:
        objects: Todos os objetos da cena, na ordem de entrada.
        collections: Hierarquia de collections (vazia quando só há objetos).
        by_name: Objeto por nome.
    """

    objects: tuple[ObjectFact, ...]
    collections: tuple[CollectionFact, ...] = ()
    by_name: Mapping[str, ObjectFact] = field(default_factory=dict, hash=False)

    def collection_closure(self, name: str) -> frozenset[str]:
        """``name`` e todas as collections descendentes (seguro contra ciclos)."""
        children = {item.name: item.child_names for item in self.collections}
        seen: set[str] = set()
        stack = [name]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(children.get(current, ()))
        return frozenset(seen)


#: Assinatura de um predicado: ``(objeto, contexto) -> bool``.
ScopePredicate = Callable[[ObjectFact, ScopeContext], bool]

_PREDICATES_LOCK = threading.Lock()
_BUILTIN_PREDICATES: Final[Mapping[str, ScopePredicate]] = MappingProxyType({
    "meshes": lambda obj, ctx: obj.object_type.upper() == "MESH",
    "visible": lambda obj, ctx: not (obj.hidden_viewport or obj.hidden_render),
    "has_materials": lambda obj, ctx: bool(obj.material_names),
    "has_uv": lambda obj, ctx: obj.has_uv_map or obj.uv_count > 0,
    "has_modifiers": lambda obj, ctx: bool(obj.modifiers or obj.modifier_names),
    "has_shape_keys": lambda obj, ctx: bool(obj.shape_key_count or obj.shape_key_names),
    "unparented": lambda obj, ctx: obj.parent_name is None,
})
_registry: dict[str, ScopePredicate] = dict(_BUILTIN_PREDICATES)


def register_scope_predicate(name: str, predicate: ScopePredicate, *, replace: bool = False) -> None:
    """Registra um predicado nomeado, utilizável em ``resolve_scope(predicates=[name])``.

    Args:
        name: Identificador ``[a-z][a-z0-9_]*``.
        predicate: ``(ObjectFact, ScopeContext) -> bool``; deve ser puro e rápido.
        replace: Permite substituir um predicado **não embutido** já registrado.

    Raises:
        ScopeError: Nome inválido, predicado não chamável, nome já registrado sem ``replace``
            ou tentativa de substituir um predicado embutido.
    """
    if not isinstance(name, str) or not _is_identifier(name):
        raise ScopeError([f"Nome de predicado inválido: {name!r} (use minúsculas, dígitos e '_', iniciando por letra)."])
    if not callable(predicate):
        raise ScopeError([f"O predicado '{name}' deve ser chamável; recebido: {type(predicate).__name__}."])
    with _PREDICATES_LOCK:
        if name in _BUILTIN_PREDICATES:
            raise ScopeError([f"'{name}' é um predicado embutido e não pode ser substituído."])
        if name in _registry and not replace:
            raise ScopeError([f"O predicado '{name}' já está registrado; use replace=True para substituí-lo."])
        _registry[name] = predicate


def unregister_scope_predicate(name: str) -> bool:
    """Remove um predicado registrado.

    Returns:
        ``True`` se existia e foi removido; ``False`` se não estava registrado.

    Raises:
        ScopeError: Tentativa de remover um predicado embutido.
    """
    with _PREDICATES_LOCK:
        if name in _BUILTIN_PREDICATES:
            raise ScopeError([f"'{name}' é um predicado embutido e não pode ser removido."])
        return _registry.pop(name, None) is not None


def registered_scope_predicates() -> tuple[str, ...]:
    """Nomes de todos os predicados disponíveis, em ordem alfabética."""
    with _PREDICATES_LOCK:
        return tuple(sorted(_registry))


def _is_identifier(name: str) -> bool:
    return bool(name) and name[0].isascii() and name[0].islower() and all(
        char.isascii() and (char.islower() or char.isdigit() or char == "_") for char in name
    )


def _resolve_predicate(item: str | ScopePredicate) -> tuple[str, ScopePredicate]:
    if isinstance(item, str):
        with _PREDICATES_LOCK:
            predicate = _registry.get(item)
            known = ", ".join(sorted(_registry))
        if predicate is None:
            raise ScopeError([f"Predicado de escopo desconhecido: {item!r} (registrados: {known})."])
        return item, predicate
    if callable(item):
        return getattr(item, "__name__", "predicado"), item
    raise ScopeError([f"Predicado deve ser nome registrado ou chamável; recebido: {type(item).__name__}."])


# ---------------------------------------------------------------------------
# Resultado
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScopeCriteria:
    """Critérios normalizados usados na resolução (eco do pedido).

    Attributes:
        tags: Tags (ou padrões) pedidas.
        tags_match: ``"any"`` ou ``"all"``.
        collections: Collections (ou padrões) pedidas.
        custom_property: Condição de propriedade, quando houver.
        predicates: Nomes dos predicados aplicados.
        combine: ``"all"`` ou ``"any"`` entre seletores.
        selected_only: Restringe a objetos selecionados.
        object_types: Tipos permitidos (vazio = todos), em maiúsculas.
        include_hidden: ``False`` exclui objetos ocultos no viewport/render.
        include_children: Inclui descendentes por parentesco.
        include_related: Inclui colisões/LODs/sockets por convenção.
    """

    tags: tuple[str, ...] = ()
    tags_match: str = "any"
    collections: tuple[str, ...] = ()
    custom_property: CustomPropertyMatch | None = None
    predicates: tuple[str, ...] = ()
    combine: str = "all"
    selected_only: bool = False
    object_types: tuple[str, ...] = ()
    include_hidden: bool = True
    include_children: bool = False
    include_related: bool = False

    @property
    def has_selectors(self) -> bool:
        """``True`` quando algum seletor (tag/collection/propriedade/predicado) foi informado."""
        return bool(self.tags or self.collections or self.custom_property or self.predicates)

    def to_dict(self) -> dict[str, Any]:
        """Forma JSON estável (para manifestos e relatórios)."""
        return {
            "tags": list(self.tags),
            "tags_match": self.tags_match,
            "collections": list(self.collections),
            "custom_property": None if self.custom_property is None else self.custom_property.describe(),
            "predicates": list(self.predicates),
            "combine": self.combine,
            "selected_only": self.selected_only,
            "object_types": list(self.object_types),
            "include_hidden": self.include_hidden,
            "include_children": self.include_children,
            "include_related": self.include_related,
        }


@dataclass(frozen=True)
class ScopeSelection:
    """Resultado de :func:`resolve_scope`.

    Attributes:
        objects: Objetos resolvidos, na ordem de entrada.
        matched_names: Objetos que casaram diretamente com os critérios.
        auto_included_names: Objetos adicionados por ``include_children``/``include_related``.
        reasons: Para cada nome resolvido, os motivos (``tag:prop``, ``collection:Props``...).
        criteria: Critérios normalizados.
        issues: Avisos sobre critérios sem efeito (ver :data:`SCOPE_ISSUE_LEVELS`).
    """

    objects: tuple[ObjectFact, ...]
    matched_names: tuple[str, ...]
    auto_included_names: tuple[str, ...]
    reasons: Mapping[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    criteria: ScopeCriteria = field(default_factory=ScopeCriteria)
    issues: tuple[Issue, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """Nomes dos objetos resolvidos, na ordem de entrada."""
        return tuple(item.name for item in self.objects)

    def __len__(self) -> int:
        return len(self.objects)

    def to_dict(self) -> dict[str, Any]:
        """Forma JSON determinística."""
        return {
            "names": list(self.names),
            "matched": list(self.matched_names),
            "auto_included": list(self.auto_included_names),
            "reasons": {name: list(self.reasons.get(name, ())) for name in self.names},
            "criteria": self.criteria.to_dict(),
            "issues": [issue.to_dict() for issue in self.issues],
        }


# ---------------------------------------------------------------------------
# Normalização da entrada
# ---------------------------------------------------------------------------


def _text_list(name: str, value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if isinstance(value, (bytes, Mapping)) or not isinstance(value, Iterable):
        raise ScopeError([f"{name} deve ser texto ou sequência de textos; recebido: {type(value).__name__}."])
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ScopeError([f"{name} contém item inválido: {item!r} (use textos não vazios)."])
        items.append(item.strip())
    return tuple(dict.fromkeys(items))


def _scene_parts(facts: Any) -> tuple[tuple[ObjectFact, ...], tuple[CollectionFact, ...]]:
    if isinstance(facts, SceneFacts):
        return facts.objects, facts.collections
    if facts is None or isinstance(facts, (str, bytes, Mapping)) or not isinstance(facts, Iterable):
        raise ScopeError([f"facts deve ser SceneFacts ou sequência de ObjectFact; recebido: {type(facts).__name__}."])
    objects = tuple(facts)
    for index, item in enumerate(objects):
        if not isinstance(item, ObjectFact):
            raise ScopeError([f"facts[{index}] deve ser ObjectFact; recebido: {type(item).__name__}."])
    return objects, ()


def _matches_text(candidate: str, pattern: str) -> bool:
    if any(token in pattern for token in _WILDCARDS):
        return fnmatch.fnmatchcase(candidate, pattern)
    return candidate == pattern


def _matching_tags(tags: Sequence[str], patterns: Sequence[str]) -> list[str]:
    return [pattern for pattern in patterns if any(_matches_text(tag, pattern) for tag in tags)]


def _descendants(objects: Sequence[ObjectFact]) -> dict[str, set[str]]:
    children: dict[str, set[str]] = {}
    for item in objects:
        if item.parent_name is not None:
            children.setdefault(item.parent_name, set()).add(item.name)
    return children


def _add_children(names: set[str], children: Mapping[str, set[str]]) -> set[str]:
    added: set[str] = set()
    stack = list(names)
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in names and child not in added:
                added.add(child)
                stack.append(child)
    return added


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------


def resolve_scope(
    facts: SceneFacts | Iterable[ObjectFact],
    *,
    tags: Iterable[str] | str | None = (),
    collections: Iterable[str] | str | None = (),
    custom_property: Any = None,
    selected_only: bool = False,
    predicates: Iterable[str | ScopePredicate] | str | None = (),
    tags_match: Literal["any", "all"] = "any",
    combine: Literal["all", "any"] = "all",
    object_types: Iterable[str] | str | None = (),
    include_hidden: bool = True,
    include_children: bool = False,
    include_related: bool = False,
) -> ScopeSelection:
    """Resolve o conjunto de objetos de um escopo avançado.

    Args:
        facts: :class:`SceneFacts` (habilita subcollections) ou sequência de ``ObjectFact``.
        tags: Tags (ou padrões ``*``/``?``) em ``ObjectFact.tags``.
        collections: Collections (ou padrões); inclui subcollections quando ``facts`` é
            ``SceneFacts``.
        custom_property: Condição de propriedade (ver :func:`parse_custom_property`).
        selected_only: Restringe a ``ObjectFact.is_selected``.
        predicates: Nomes registrados (:func:`register_scope_predicate`) ou chamáveis
            ``(ObjectFact, ScopeContext) -> bool``.
        tags_match: ``"any"`` (padrão) ou ``"all"`` para a lista de tags.
        combine: ``"all"`` (interseção) ou ``"any"`` (união) entre seletores.
        object_types: Tipos Blender permitidos (``"MESH"``, ``"EMPTY"``...); vazio = todos.
        include_hidden: ``False`` descarta objetos ocultos no viewport ou no render.
        include_children: Inclui descendentes por parentesco dos objetos resolvidos.
        include_related: Inclui colisões/LODs/sockets reconhecidos por convenção.

    Returns:
        :class:`ScopeSelection` imutável; ``issues`` descreve critérios sem efeito.

    Raises:
        ScopeError: Argumento inválido (tipo, modo, predicado desconhecido, especificação de
            propriedade) ou predicado que lançou exceção.
    """
    objects, collection_facts = _scene_parts(facts)
    resolved_predicates = [_resolve_predicate(item) for item in _predicate_items(predicates)]
    criteria = _build_criteria(
        tags=tags, collections=collections, custom_property=custom_property, selected_only=selected_only,
        predicates=tuple(name for name, _ in resolved_predicates), tags_match=tags_match, combine=combine, object_types=object_types,
        include_hidden=include_hidden, include_children=include_children, include_related=include_related,
    )
    by_name = {item.name: item for item in objects}
    context = ScopeContext(objects, collection_facts, MappingProxyType(by_name))

    collection_sets = _collection_sets(criteria.collections, context)
    reasons: dict[str, list[str]] = {}
    matched: list[ObjectFact] = []
    used_tags: set[str] = set()
    used_collections: set[str] = set()
    property_hits = 0
    for item in objects:
        if not _passes_restrictions(item, criteria):
            continue
        selectors = _evaluate_selectors(item, criteria, collection_sets, resolved_predicates, context)
        used_tags.update(selectors.tags_used)
        property_hits += int(selectors.property_hit)
        if criteria.has_selectors:
            verdicts = selectors.verdicts
            accepted = all(verdicts) if criteria.combine == "all" else any(verdicts)
        else:
            accepted = True
        if accepted:
            used_collections.update(selectors.collections_used)
            matched.append(item)
            reasons[item.name] = selectors.reasons or [REASON_ALL]

    matched_names = {item.name for item in matched}
    auto: list[str] = []
    if criteria.include_children:
        for name in sorted(_add_children(set(matched_names), _descendants(objects))):
            reasons.setdefault(name, []).append(REASON_CHILD)
            auto.append(name)
    if criteria.include_related and matched_names:
        related = resolve_export_scope(objects, [*matched_names, *auto], include_related=True)
        for name in related.auto_included_names:
            if name not in matched_names and name not in auto:
                reasons.setdefault(name, []).append(REASON_RELATED)
                auto.append(name)
    included = matched_names | set(auto)
    resolved = tuple(item for item in objects if item.name in included)
    issues = _scope_issues(criteria, objects, collection_facts, resolved, used_tags, used_collections, property_hits)
    logger.debug("Escopo resolvido: %d de %d objetos (%d automáticos)", len(resolved), len(objects), len(auto))
    return ScopeSelection(
        objects=resolved,
        matched_names=tuple(item.name for item in matched),
        auto_included_names=tuple(sorted(auto)),
        reasons=MappingProxyType({name: tuple(dict.fromkeys(values)) for name, values in sorted(reasons.items())}),
        criteria=criteria,
        issues=tuple(sorted(issues, key=Issue.sort_key)),
    )


def _predicate_items(predicates: Any) -> list[str | ScopePredicate]:
    if predicates is None:
        return []
    if isinstance(predicates, str) or callable(predicates):
        return [predicates]
    if isinstance(predicates, (bytes, Mapping)) or not isinstance(predicates, Iterable):
        raise ScopeError([f"predicates deve ser sequência de nomes/chamáveis; recebido: {type(predicates).__name__}."])
    return list(predicates)


def _build_criteria(
    *, tags: Any, collections: Any, custom_property: Any, selected_only: Any, predicates: Any, tags_match: Any,
    combine: Any, object_types: Any, include_hidden: Any, include_children: Any, include_related: Any,
) -> ScopeCriteria:
    if tags_match not in TAG_MATCH_MODES:
        raise ScopeError([f"tags_match inválido: {tags_match!r} (válidos: {', '.join(TAG_MATCH_MODES)})."])
    if combine not in COMBINE_MODES:
        raise ScopeError([f"combine inválido: {combine!r} (válidos: {', '.join(COMBINE_MODES)})."])
    flags = {
        "selected_only": selected_only, "include_hidden": include_hidden,
        "include_children": include_children, "include_related": include_related,
    }
    for flag, value in flags.items():
        if not isinstance(value, bool):
            raise ScopeError([f"{flag} deve ser booleano; recebido: {value!r}."])
    return ScopeCriteria(
        tags=_text_list("tags", tags),
        tags_match=tags_match,
        collections=_text_list("collections", collections),
        custom_property=None if custom_property is None else parse_custom_property(custom_property),
        predicates=tuple(predicates),
        combine=combine,
        selected_only=selected_only,
        object_types=tuple(dict.fromkeys(item.upper() for item in _text_list("object_types", object_types))),
        include_hidden=include_hidden,
        include_children=include_children,
        include_related=include_related,
    )


def _collection_sets(patterns: Sequence[str], context: ScopeContext) -> dict[str, frozenset[str]]:
    """Mapeia cada padrão de collection para o conjunto de collections (com descendentes) que ele cobre."""
    known = [item.name for item in context.collections]
    result: dict[str, frozenset[str]] = {}
    for pattern in patterns:
        roots = [name for name in known if _matches_text(name, pattern)] or [pattern]
        closure: set[str] = set()
        for root in roots:
            closure |= context.collection_closure(root)
        result[pattern] = frozenset(closure)
    return result


def _passes_restrictions(item: ObjectFact, criteria: ScopeCriteria) -> bool:
    if criteria.selected_only and not item.is_selected:
        return False
    if criteria.object_types and item.object_type.upper() not in criteria.object_types:
        return False
    return criteria.include_hidden or not (item.hidden_viewport or item.hidden_render)


@dataclass
class _Evaluation:
    verdicts: list[bool] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    tags_used: set[str] = field(default_factory=set)
    collections_used: set[str] = field(default_factory=set)
    property_hit: bool = False


def _evaluate_selectors(
    item: ObjectFact,
    criteria: ScopeCriteria,
    collection_sets: Mapping[str, frozenset[str]],
    predicates: Sequence[tuple[str, ScopePredicate]],
    context: ScopeContext,
) -> _Evaluation:
    result = _Evaluation()
    if criteria.tags:
        hits = _matching_tags(item.tags, criteria.tags)
        ok = len(hits) == len(criteria.tags) if criteria.tags_match == "all" else bool(hits)
        result.verdicts.append(ok)
        result.tags_used.update(hits)
        if ok:
            result.reasons.extend(f"{REASON_TAG}:{tag}" for tag in hits)
    if criteria.collections:
        hits = []
        for pattern in criteria.collections:
            closure = collection_sets[pattern]
            if closure & set(item.collection_names) or any(
                item.name in fact.object_names for fact in context.collections if fact.name in closure
            ):
                hits.append(pattern)
        result.verdicts.append(bool(hits))
        result.collections_used.update(hits)
        result.reasons.extend(f"{REASON_COLLECTION}:{pattern}" for pattern in hits)
    if criteria.custom_property is not None:
        condition = criteria.custom_property
        ok = condition.matches(item.custom_properties)
        result.verdicts.append(ok)
        if ok:
            result.property_hit = True
            result.reasons.append(f"{REASON_PROPERTY}:{condition.describe()}")
    for name, predicate in predicates:
        try:
            ok = bool(predicate(item, context))
        except Exception as exc:  # noqa: BLE001 - predicado de terceiros; a causa é encadeada abaixo
            raise ScopeError([f"O predicado '{name}' falhou no objeto '{item.name}': {exc}."]) from exc
        result.verdicts.append(ok)
        if ok:
            result.reasons.append(f"{REASON_PREDICATE}:{name}")
    return result


def _scope_issues(
    criteria: ScopeCriteria,
    objects: Sequence[ObjectFact],
    collection_facts: Sequence[CollectionFact],
    resolved: Sequence[ObjectFact],
    used_tags: set[str],
    used_collections: set[str],
    property_hits: int,
) -> list[Issue]:
    def issue(code: str, message: str) -> Issue:
        return Issue(SCOPE_ISSUE_LEVELS[code], code, message, _SCOPE_PATH)

    issues: list[Issue] = []
    if criteria.selected_only and objects and not any(item.is_selected for item in objects):
        issues.append(issue(SCOPE_NOTHING_SELECTED, "selected_only está ativo, mas nenhum objeto está selecionado na cena."))
    for tag in criteria.tags:
        if tag not in used_tags:
            issues.append(issue(SCOPE_TAG_UNMATCHED, f"A tag '{tag}' não casou com nenhum objeto."))
    known = {item.name for item in collection_facts}
    for pattern in criteria.collections:
        if collection_facts and not any(_matches_text(name, pattern) for name in known):
            issues.append(issue(SCOPE_COLLECTION_UNKNOWN, f"A collection '{pattern}' não existe na cena."))
        elif pattern not in used_collections:
            issues.append(issue(SCOPE_COLLECTION_EMPTY, f"A collection '{pattern}' não contém objetos que satisfaçam os demais critérios."))
    if criteria.custom_property is not None and property_hits == 0:
        key_exists = any(criteria.custom_property.present_in(item.custom_properties) for item in objects)
        hint = "" if key_exists else f" Nenhum objeto possui a propriedade '{criteria.custom_property.key}'."
        issues.append(issue(SCOPE_PROPERTY_UNMATCHED, f"A condição '{criteria.custom_property.describe()}' não casou com nenhum objeto.{hint}"))
    if not resolved and objects:
        issues.append(issue(SCOPE_EMPTY, "Nenhum objeto atende aos critérios de escopo; revise tags, collections e propriedades."))
    return issues


__all__ = [
    "COMBINE_MODES", "OP_EQUALS", "OP_NOT_EQUALS", "OP_TRUTHY", "PROPERTY_OPERATORS", "REASON_ALL",
    "REASON_CHILD", "REASON_COLLECTION", "REASON_PREDICATE", "REASON_PROPERTY", "REASON_RELATED",
    "REASON_TAG", "SCOPE_COLLECTION_EMPTY", "SCOPE_COLLECTION_UNKNOWN", "SCOPE_EMPTY", "SCOPE_ISSUE_LEVELS", "SCOPE_NOTHING_SELECTED",
    "SCOPE_PROPERTY_UNMATCHED", "SCOPE_TAG_UNMATCHED", "TAG_MATCH_MODES",
    "CustomPropertyMatch", "ScopeContext", "ScopeCriteria", "ScopeError", "ScopePredicate", "ScopeSelection",
    "parse_custom_property", "register_scope_predicate", "registered_scope_predicates", "resolve_scope",
    "unregister_scope_predicate",
]
