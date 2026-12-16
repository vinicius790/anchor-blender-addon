"""Regras de dados: nomes objeto-dados, Collections aninhadas, node groups e propriedades customizadas.

Propósito
    Módulo de regras carregado por :data:`catalog_anchor.core.rules.RULE_MODULES`. Expõe
    :func:`check_scene` e analisa somente DTOs (``ObjectFact``, ``MaterialFact``,
    ``CollectionFact``); a cena nunca é alterada e não há dependência de ``bpy``.

Grupos de regras (``RuleOptions.enabled_groups``) e códigos de issue
    ``naming`` (P2-5)
        ``NAME_DATA_MISMATCH``: o nome do datablock (mesh/armature) diverge do nome do objeto.
        A issue apenas sugere o nome esperado (dry-run); a correção é decisão do usuário.
        Com ``options.naming_preset`` (``unreal``/``unity``/``godot``, P3-10) o mesmo grupo também
        aplica :func:`catalog_anchor.core.naming_presets.check_names` (códigos ``NAME_PRESET_*``).
    ``collections`` (P2-9)
        ``COLLECTION_PARENT_MISSING``, ``COLLECTION_HIERARCHY_INCONSISTENT``, ``COLLECTION_CYCLE``
        (erros), ``COLLECTION_TOO_DEEP``, ``COLLECTION_NAME_CASE_COLLISION``,
        ``COLLECTION_UNKNOWN``, ``COLLECTION_MULTIPLE_MEMBERSHIP`` (avisos).
    ``materials`` (P2-10, formatos glTF)
        ``NODE_GROUP_NOT_EXPORTABLE`` e ``MATERIAL_NODE_NOT_EXPORTABLE``: o exportador glTF não
        grava node groups nem nós procedurais; é preciso expandir ou bakear.
    ``custom_props`` (P2-6)
        ``CUSTOM_PROP_NOT_SERIALIZABLE``, ``CUSTOM_PROP_TOO_LARGE``,
        ``CUSTOM_PROP_TOO_MANY``, ``CUSTOM_PROP_KEY_CASE_COLLISION`` e
        ``CUSTOM_PROP_RESERVED_KEY`` (info).

Contratos
    * Dados de coleções ausentes (``scene.collections`` vazio) não geram issues de hierarquia.
    * Materiais só são avaliados quando algum objeto no escopo os usa.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from typing import Final

from .models import (
    RULE_GROUP_COLLECTIONS,
    RULE_GROUP_CUSTOM_PROPS,
    RULE_GROUP_MATERIALS,
    RULE_GROUP_NAMING,
    CollectionFact,
    MaterialFact,
    ObjectFact,
    RuleOptions,
    SceneFacts,
)
from .profiles import TargetProfile
from .report import Issue, IssueLevel, ValidationIssue

__all__ = [
    "GLTF_INCOMPATIBLE_NODE_TYPES", "MAX_COLLECTION_DEPTH", "MAX_CUSTOM_PROPERTY_BYTES",
    "MAX_CUSTOM_PROPERTY_COUNT", "check_scene",
]

#: Profundidade recomendada para Collections aninhadas (a raiz tem profundidade 1).
MAX_COLLECTION_DEPTH: Final[int] = 6
#: Tamanho máximo (bytes UTF-8 em JSON) das propriedades customizadas de um objeto.
MAX_CUSTOM_PROPERTY_BYTES: Final[int] = 65_536
#: Quantidade máxima de propriedades customizadas de um objeto.
MAX_CUSTOM_PROPERTY_COUNT: Final[int] = 256

#: Tipos RNA de nós que o exportador glTF do Blender não representa (precisam de bake ou substituição).
GLTF_INCOMPATIBLE_NODE_TYPES: Final[frozenset[str]] = frozenset({
    "BSDF_HAIR", "BSDF_HAIR_PRINCIPLED", "BSDF_TOON", "BUMP", "DISPLACEMENT", "SCRIPT", "SUBSURFACE_SCATTERING",
    "TEX_BRICK", "TEX_CHECKER", "TEX_GABOR", "TEX_GRADIENT", "TEX_MAGIC", "TEX_MUSGRAVE", "TEX_NOISE",
    "TEX_VORONOI", "TEX_WAVE", "TEX_WHITE_NOISE", "VECTOR_DISPLACEMENT",
})

_GLTF_FORMATS: Final = frozenset({"GLB", "GLTF", "GLTF_SEPARATE"})
_NAMED_DATA_TYPES: Final = frozenset({"MESH", "ARMATURE"})


def _issue(level: IssueLevel, code: str, message: str, path: str) -> ValidationIssue:
    return Issue(level, code, message, path)


# ---------------------------------------------------------------------------
# Nomes objeto <-> dados (P2-5)
# ---------------------------------------------------------------------------


def _check_name_data(scene: SceneFacts) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    groups: dict[tuple[str, str], list[ObjectFact]] = defaultdict(list)
    for fact in scene.objects:
        kind = fact.object_type.upper()
        if kind in _NAMED_DATA_TYPES and fact.name and fact.data_name:
            groups[(kind, fact.data_name)].append(fact)
    for (kind, data_name), members in sorted(groups.items()):
        label = "mesh" if kind == "MESH" else "armature"
        names = sorted(item.name for item in members)
        if data_name in names:
            continue
        if len(members) == 1:
            issues.append(_issue(
                IssueLevel.WARNING, "NAME_DATA_MISMATCH",
                f"O objeto '{names[0]}' usa o datablock de {label} '{data_name}'; renomeie o datablock para "
                f"'{names[0]}' (ou o objeto) para manter a consistência objeto-dados.", names[0],
            ))
        else:
            issues.append(_issue(
                IssueLevel.WARNING, "NAME_DATA_MISMATCH",
                f"O datablock de {label} '{data_name}' é compartilhado por {', '.join(repr(n) for n in names)} e não "
                "coincide com nenhum deles; renomeie o datablock para o nome do objeto principal.", names[0],
            ))
    return issues


# ---------------------------------------------------------------------------
# Collections aninhadas (P2-9)
# ---------------------------------------------------------------------------


def _collection_depth(name: str, by_name: dict[str, CollectionFact]) -> int | None:
    """Profundidade da collection (raiz = 1) ou ``None`` se houver ciclo/pai ausente."""
    seen: set[str] = set()
    depth, current = 0, name
    while current in by_name:
        if current in seen:
            return None
        seen.add(current)
        depth += 1
        parent = by_name[current].parent_name
        if parent is None:
            return depth
        current = parent
    return None


def _check_collections(scene: SceneFacts) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    by_name = {item.name: item for item in scene.collections}

    folded: dict[str, str] = {}
    for item in scene.collections:
        key = item.name.casefold()
        if key in folded and folded[key] != item.name:
            issues.append(_issue(
                IssueLevel.WARNING, "COLLECTION_NAME_CASE_COLLISION",
                f"A collection colide sem distinção de maiúsculas com '{folded[key]}'; exportações em lote por "
                "collection podem sobrescrever arquivos em sistemas insensíveis a caixa.", item.name,
            ))
        else:
            folded[key] = item.name

    reported_cycles: set[frozenset[str]] = set()
    for item in scene.collections:
        if item.parent_name is not None:
            parent = by_name.get(item.parent_name)
            if parent is None:
                issues.append(_issue(
                    IssueLevel.ERROR, "COLLECTION_PARENT_MISSING",
                    f"A collection-pai '{item.parent_name}' não existe nos dados coletados.", item.name,
                ))
            elif item.name not in parent.child_names:
                issues.append(_issue(
                    IssueLevel.ERROR, "COLLECTION_HIERARCHY_INCONSISTENT",
                    f"'{item.parent_name}' é o pai declarado, mas não lista '{item.name}' entre os filhos.", item.name,
                ))
        for child in item.child_names:
            target = by_name.get(child)
            if target is None:
                issues.append(_issue(
                    IssueLevel.ERROR, "COLLECTION_HIERARCHY_INCONSISTENT",
                    f"O filho '{child}' listado em '{item.name}' não existe nos dados coletados.", item.name,
                ))
            elif target.parent_name != item.name:
                issues.append(_issue(
                    IssueLevel.ERROR, "COLLECTION_HIERARCHY_INCONSISTENT",
                    f"'{child}' é listado como filho de '{item.name}', mas seu pai declarado é "
                    f"{target.parent_name!r}.", item.name,
                ))

        chain: list[str] = []
        current: str | None = item.name
        while current is not None and current in by_name and current not in chain:
            chain.append(current)
            current = by_name[current].parent_name
        if current is not None and current in chain:
            members = frozenset(chain[chain.index(current):])
            if members not in reported_cycles:
                reported_cycles.add(members)
                issues.append(_issue(
                    IssueLevel.ERROR, "COLLECTION_CYCLE",
                    f"Ciclo na hierarquia de collections: {' -> '.join(sorted(members))}.", min(members),
                ))
            continue
        depth = _collection_depth(item.name, by_name)
        if depth is not None and depth > MAX_COLLECTION_DEPTH:
            issues.append(_issue(
                IssueLevel.WARNING, "COLLECTION_TOO_DEEP",
                f"A collection está no nível {depth} (recomendado: até {MAX_COLLECTION_DEPTH}); hierarquias "
                "profundas dificultam a exportação em lote e o layout de pastas.", item.name,
            ))

    for fact in scene.objects:
        memberships = tuple(dict.fromkeys(fact.collection_names))
        if by_name:
            unknown = [name for name in memberships if name not in by_name]
            if unknown:
                issues.append(_issue(
                    IssueLevel.WARNING, "COLLECTION_UNKNOWN",
                    f"O objeto referencia collection(s) ausentes dos dados coletados: {', '.join(unknown)}.", fact.name,
                ))
        if len(memberships) > 1:
            issues.append(_issue(
                IssueLevel.WARNING, "COLLECTION_MULTIPLE_MEMBERSHIP",
                f"O objeto está em {len(memberships)} collections ({', '.join(memberships)}); a exportação por "
                "collection o incluirá mais de uma vez.", fact.name,
            ))
    return issues


# ---------------------------------------------------------------------------
# Node groups e nós incompatíveis com glTF (P2-10)
# ---------------------------------------------------------------------------


def _materials_in_scope(scene: SceneFacts) -> list[MaterialFact]:
    used = {name for fact in scene.objects for name in fact.material_names}
    owners = {fact.name for fact in scene.objects}
    return sorted(
        (item for item in scene.materials if item.name in used or owners.intersection(item.users)),
        key=lambda item: item.name,
    )


def _check_materials(scene: SceneFacts, profile: TargetProfile, options: RuleOptions) -> list[ValidationIssue]:
    target = (options.export_format or profile.default_format or "").upper()
    if target not in _GLTF_FORMATS:
        return []
    issues: list[ValidationIssue] = []
    for material in _materials_in_scope(scene):
        if material.node_group_names:
            groups = sorted(set(material.node_group_names))
            issues.append(_issue(
                IssueLevel.WARNING, "NODE_GROUP_NOT_EXPORTABLE",
                f"O material usa node group(s) ({', '.join(groups)}) que o exportador {target} não grava; "
                "expanda os grupos (Ungroup, Ctrl+Alt+G), use a expansão assistida com dry-run e undo "
                "(catalog_anchor.application.material_expand) ou bakeie o resultado em texturas.", material.name,
            ))
        incompatible = sorted({kind for kind in material.node_types if kind.upper() in GLTF_INCOMPATIBLE_NODE_TYPES})
        if incompatible:
            issues.append(_issue(
                IssueLevel.WARNING, "MATERIAL_NODE_NOT_EXPORTABLE",
                f"Nó(s) sem equivalente em {target}: {', '.join(incompatible)}; o resultado será ignorado. "
                "Bakeie o efeito em uma textura ligada ao Principled BSDF.", material.name,
            ))
    return issues


# ---------------------------------------------------------------------------
# Propriedades customizadas (P2-6)
# ---------------------------------------------------------------------------


def _check_custom_props(scene: SceneFacts) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for fact in scene.objects:
        if fact.rejected_custom_properties:
            issues.append(_issue(
                IssueLevel.WARNING, "CUSTOM_PROP_NOT_SERIALIZABLE",
                f"Propriedade(s) customizada(s) não serializável(is) em JSON: "
                f"{', '.join(fact.rejected_custom_properties)}; o manifesto registrará apenas um marcador.", fact.name,
            ))
        props = fact.custom_properties
        if not props:
            continue
        if len(props) > MAX_CUSTOM_PROPERTY_COUNT:
            issues.append(_issue(
                IssueLevel.WARNING, "CUSTOM_PROP_TOO_MANY",
                f"O objeto tem {len(props)} propriedades customizadas (máximo recomendado "
                f"{MAX_CUSTOM_PROPERTY_COUNT}); remova as não usadas para manter o manifesto enxuto.", fact.name,
            ))
        size = len(json.dumps(props, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))
        if size > MAX_CUSTOM_PROPERTY_BYTES:
            issues.append(_issue(
                IssueLevel.WARNING, "CUSTOM_PROP_TOO_LARGE",
                f"As propriedades customizadas somam {size} bytes (máximo recomendado "
                f"{MAX_CUSTOM_PROPERTY_BYTES}); evite blobs e dados binários no manifesto.", fact.name,
            ))
        reserved = sorted(key for key in props if key.startswith("_"))
        if reserved:
            issues.append(_issue(
                IssueLevel.INFO, "CUSTOM_PROP_RESERVED_KEY",
                f"Chave(s) iniciadas por '_' ({', '.join(reserved)}) são internas do Blender/add-ons e "
                "podem ser ignoradas por consumidores do manifesto.", fact.name,
            ))
        by_fold: dict[str, list[str]] = defaultdict(list)
        for key in props:
            by_fold[key.casefold()].append(key)
        for keys in sorted(by_fold.values()):
            if len(keys) > 1:
                issues.append(_issue(
                    IssueLevel.INFO, "CUSTOM_PROP_KEY_CASE_COLLISION",
                    f"Chaves diferem só por maiúsculas/minúsculas: {', '.join(sorted(keys))}; "
                    "consumidores insensíveis a caixa perderão uma delas.", fact.name,
                ))
    return issues


# ---------------------------------------------------------------------------
# Ponto de entrada
# ---------------------------------------------------------------------------


def _check_naming_preset(facts: SceneFacts, options: RuleOptions) -> list[ValidationIssue]:
    """Convenção de nomes da engine escolhida em ``options.naming_preset`` (nada a verificar sem preset)."""
    if not options.naming_preset:
        return []
    from .naming_presets import check_names

    return check_names(facts, options.naming_preset)


def check_scene(facts: SceneFacts, profile: TargetProfile, options: RuleOptions) -> list[ValidationIssue]:
    """Aplica as regras de dados respeitando ``options.enabled_groups``.

    Args:
        facts: Fatos da cena já restritos ao escopo validado (somente leitura).
        profile: Perfil de destino (formato padrão para as regras de glTF).
        options: Opções resolvidas (grupos e formato de exportação).

    Returns:
        Issues em ordem de grupo; a ordenação final é responsabilidade de ``run_rule_modules``.
    """
    checks: tuple[tuple[str, Callable[[], list[ValidationIssue]]], ...] = (
        (RULE_GROUP_NAMING, lambda: _check_name_data(facts)),
        (RULE_GROUP_NAMING, lambda: _check_naming_preset(facts, options)),
        (RULE_GROUP_COLLECTIONS, lambda: _check_collections(facts)),
        (RULE_GROUP_MATERIALS, lambda: _check_materials(facts, profile, options)),
        (RULE_GROUP_CUSTOM_PROPS, lambda: _check_custom_props(facts)),
    )
    issues: list[ValidationIssue] = []
    for group, run in checks:
        if options.is_group_enabled(group):
            issues.extend(run())
    return issues
