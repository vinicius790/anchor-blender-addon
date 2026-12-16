"""Validação determinística de cenas usando apenas DTOs Python (sem ``bpy``).

Propósito
    ``validate_scene_facts`` aplica as regras básicas (nomes, transforms, UV, materiais,
    colisões, sockets, LODs, texturas) e, em seguida, os *módulos de regras* listados em
    :data:`RULE_MODULES`, importados preguiçosamente. Cada módulo expõe::

        check_scene(facts: SceneFacts, profile: TargetProfile, options: RuleOptions)
            -> list[ValidationIssue]

Códigos de issue das regras básicas (estáveis; ``E`` erro, ``W`` aviso, ``I`` informação)
    Nomes (de :func:`catalog_anchor.core.naming.validate_name`, todos ``E``): ``NAME_INVALID``,
    ``NAME_MISSING_PREFIX``, ``NAME_EMPTY_BODY``, ``NAME_WRONG_KIND`` e ``LOD_INDEX_INVALID``.

    Objeto e transform: ``OBJ_SKIPPED_TYPE`` (I, tipo fora do escopo), ``EMPTY_HELPER`` (I),
    ``EMPTY_NAME_INVALID`` (E), ``TRANSFORM_NON_FINITE`` (E, NaN/infinito), ``SCALE_ZERO`` (E),
    ``SCALE_NEGATIVE`` (W), ``SCALE_NOT_APPLIED`` (W), ``ROTATION_NOT_APPLIED`` (W; múltiplos de 360° contam como
    aplicados), ``WORLD_SCALE_ZERO`` (E), ``WORLD_SCALE_NEGATIVE`` (W), ``WORLD_SCALE_NOT_UNIT`` (W),
    ``OBJECT_HIDDEN`` (W), ``OBJECT_WITHOUT_COLLECTION`` (W), ``OBJECT_NAME_CASE_COLLISION`` (W).

    Malha: ``MESH_METRIC_INVALID`` (E, contagem negativa/não inteira), ``MESH_EMPTY_VERTICES`` (E),
    ``MESH_EMPTY_FACES`` (E), ``MESH_DIMENSIONS_INVALID`` (E), ``MESH_ZERO_DIMENSION`` (W),
    ``MESH_DEGENERATE_FACES`` (W), ``MESH_NON_MANIFOLD`` (W em colisões, I nas demais),
    ``TRIANGLE_COUNT_INCONSISTENT`` (E), ``TOPOLOGY_COUNT_INCONSISTENT`` (E),
    ``UV_MISSING`` (E, abaixo do mínimo do perfil; com mínimo 0 nunca é emitido), ``UV_EXTRA_UNNAMED`` (I),
    ``UV_LAYER_COUNT_INCONSISTENT`` (E), ``MATERIAL_MISSING`` (W), ``MATERIAL_SLOT_EMPTY`` (W),
    ``MATERIAL_SLOT_COUNT_INCONSISTENT`` (E).

    Capacidades do perfil (todos ``W``): ``PROFILE_SOCKET_UNSUPPORTED``, ``PROFILE_COLLISION_UNSUPPORTED``,
    ``PROFILE_LOD_UNSUPPORTED`` e ``PROFILE_ANIMATION_UNSUPPORTED``; ``PROFILE_OUTPUT_COORDINATES`` (I) informa os
    eixos do arquivo do formato padrão.

    Cena e relações: ``SCENE_AXIS_INVALID`` (E), ``SCENE_AXIS_CONFLICT`` (E), ``UNIT_SCALE_INVALID`` (E),
    ``UNIT_SCALE_NON_METER`` (W), ``FRAME_RANGE_INVALID`` (E), ``FPS_INVALID`` (E),
    ``COLLISION_TARGET_MISSING`` (E; a colisão ``UCX_<Malha>_<NN>`` aceita a mesh com ou sem o índice final),
    ``SOCKET_UNBOUND`` (W), ``SOCKET_PARENT_MISSING`` (E), ``SOCKET_PARENT_TYPE`` (W), ``LOD_BASE_MISSING`` (E),
    ``LOD_INDEX_DUPLICATE`` (E), ``LOD_SEQUENCE_START`` (W), ``LOD_SEQUENCE_GAP`` (W), ``LOD_NOT_REDUCED`` (W),
    ``TEXTURE_FILE_MISSING`` (W) e ``NOTHING_TO_CHECK`` (W).

Contratos
    * A validação nunca altera a cena: só lê DTOs imutáveis.
    * Um módulo ausente (``ModuleNotFoundError`` do *próprio* módulo) é ignorado; qualquer
      outra falha de importação propaga, pois indica instalação quebrada.
    * Exceções dentro de ``check_scene`` não derrubam a validação: viram a issue de erro
      ``RULE_MODULE_FAILED`` (que bloqueia a exportação) e são registradas no log com
      traceback. Resultado fora do contrato vira ``RULE_MODULE_INVALID``. Com
      ``strict=True`` em :func:`run_rule_modules` ambas lançam :class:`RuleModuleError`.
    * As issues de cada módulo são ordenadas por ``Issue.sort_key`` e anexadas sem
      duplicatas, em ordem estável de módulos, garantindo relatórios reproduzíveis.
"""

from __future__ import annotations

import importlib
import logging
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from types import ModuleType
from typing import Sequence

from .models import RULE_GROUPS, Budget, ObjectFact, RuleOptions, SceneFacts
from .naming import AssetKind, classify_name, collision_target_candidates, validate_name
from .profiles import GENERIC_PROFILE, TargetProfile
from .report import Issue, IssueLevel, ValidationIssue, ValidationReport

LOGGER = logging.getLogger(__name__)

#: Módulos de regras adicionais, importados sob demanda. Cada um expõe
#: ``check_scene(facts: SceneFacts, profile: TargetProfile, options: RuleOptions) -> list[ValidationIssue]``.
RULE_MODULES: tuple[str, ...] = (
    "catalog_anchor.core.rules_geometry",
    "catalog_anchor.core.rules_data",
)

#: Nome da função obrigatória em cada módulo de regras.
RULE_ENTRY_POINT = "check_scene"
#: Caminho usado nas issues sobre a própria infraestrutura de regras.
RULES_PATH = "<rules>"
#: Um módulo de regras lançou exceção durante ``check_scene``.
CODE_RULE_MODULE_FAILED = "RULE_MODULE_FAILED"
#: Um módulo de regras não expõe ``check_scene`` ou devolveu algo fora do contrato.
CODE_RULE_MODULE_INVALID = "RULE_MODULE_INVALID"


class RuleModuleError(RuntimeError):
    """Módulo de regras fora do contrato ou que falhou em modo estrito.

    Attributes:
        module: Nome importável do módulo.
    """

    def __init__(self, module: str, message: str) -> None:
        self.module = module
        super().__init__(f"Módulo de regras {module!r}: {message}")


__all__ = [
    "CODE_RULE_MODULE_FAILED", "CODE_RULE_MODULE_INVALID", "RULES_PATH", "RULE_ENTRY_POINT", "RULE_GROUPS",
    "RULE_MODULES", "Budget", "ObjectFact", "RuleModuleError", "RuleOptions", "SceneFacts", "TargetProfile",
    "ValidationIssue", "effective_rule_options", "run_rule_modules", "validate_object", "validate_scene_facts",
]

_EPS_SCALE = 1e-4
_EPS_ROT_DEG = 0.05
_EPS_DIMENSION = 1e-8
_VALID_AXES = {"X", "-X", "Y", "-Y", "Z", "-Z"}
_COLLISION_KINDS = {
    AssetKind.COLLISION_CONVEX,
    AssetKind.COLLISION_BOX,
    AssetKind.COLLISION_SPHERE,
    AssetKind.COLLISION_CAPSULE,
}
_RENDER_KINDS = {AssetKind.STATIC_MESH, AssetKind.SKELETAL_MESH, AssetKind.LOD_PART}


def _near(a: float, b: float, eps: float) -> bool:
    return abs(a - b) <= eps


def _scale_applied(scale: tuple[float, float, float]) -> bool:
    return all(_near(component, 1.0, _EPS_SCALE) for component in scale)


def _rotation_applied(rotation: tuple[float, float, float]) -> bool:
    # Múltiplos de 360° (ex.: 360, -720) são a identidade: o resto simétrico em (-180, 180] decide.
    return all(_near(((component + 180.0) % 360.0) - 180.0, 0.0, _EPS_ROT_DEG) for component in rotation)


def _finite_vector(value: tuple[float, ...] | None) -> bool:
    return value is None or all(math.isfinite(component) for component in value)


def _valid_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _issue(level: IssueLevel, code: str, message: str, path: str) -> Issue:
    return Issue(level, code, message, path)


def _collision_base(name: str) -> str:
    info = classify_name(name)
    return re.sub(r"_\d+$", "", info.body)


def _lod_base(name: str) -> str | None:
    info = classify_name(name)
    return re.sub(r"_LOD\d+$", "", name, flags=re.IGNORECASE) if info.lod_index is not None else None


def validate_object(fact: ObjectFact, *, profile: TargetProfile | None = None) -> list[Issue]:
    """Valida um objeto isolado sem tentar corrigir ou alterar a cena original.

    Args:
        fact: Snapshot do objeto.
        profile: Perfil de destino (capacidades e mínimo de UV layers); ``None`` usa
            padrões neutros.

    Returns:
        Issues do objeto na ordem em que as regras foram avaliadas.
    """
    issues: list[Issue] = []
    path = fact.name
    classified = classify_name(fact.name)
    object_type = fact.object_type.upper()

    if object_type == "EMPTY":
        if classified.kind is AssetKind.SOCKET:
            issues.extend(validate_name(fact.name, allowed_kinds={AssetKind.SOCKET}, object_path=path))
            if profile is not None and not profile.supports_sockets:
                issues.append(_issue(IssueLevel.WARNING, "PROFILE_SOCKET_UNSUPPORTED", "O perfil selecionado não declara suporte a sockets.", path))
        else:
            # Empties sem prefixo SOCKET_ podem representar pivôs/helpers legítimos.
            if not fact.name or not fact.name.strip():
                issues.append(_issue(IssueLevel.ERROR, "EMPTY_NAME_INVALID", "Empty sem nome válido.", path))
            else:
                issues.append(_issue(IssueLevel.INFO, "EMPTY_HELPER", "Empty tratado como helper/pivô, não como socket nomeado.", path))
        return issues

    if object_type == "ARMATURE":
        issues.extend(validate_name(fact.name, allowed_kinds={AssetKind.SKELETON}, object_path=path))
    elif object_type == "MESH":
        issues.extend(validate_name(fact.name, allowed_kinds=_RENDER_KINDS | _COLLISION_KINDS, object_path=path))
    else:
        issues.append(_issue(IssueLevel.INFO, "OBJ_SKIPPED_TYPE", f"Tipo {object_type} fora do escopo de validação de assets.", path))
        return issues

    metric_counts = {
        "vertex_count": fact.vertex_count,
        "edge_count": fact.edge_count,
        "polygon_count": fact.polygon_count,
        "triangle_count": fact.triangle_count,
        "non_manifold_edge_count": fact.non_manifold_edge_count,
        "degenerate_face_count": fact.degenerate_face_count,
        "uv_count": fact.uv_count,
        "material_slot_count": fact.material_slot_count,
        "empty_material_slots": fact.empty_material_slots,
        "shape_key_count": fact.shape_key_count,
    }
    for label, count in metric_counts.items():
        if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
            issues.append(_issue(IssueLevel.ERROR, "MESH_METRIC_INVALID", f"A métrica {label} deve ser um inteiro não negativo; recebido: {count!r}.", path))

    if _valid_count(fact.material_slot_count):
        if _valid_count(fact.empty_material_slots) and fact.empty_material_slots > fact.material_slot_count:
            issues.append(_issue(IssueLevel.ERROR, "MATERIAL_SLOT_COUNT_INCONSISTENT", "A quantidade de slots vazios excede o total de slots de material.", path))
        if len(fact.material_names) > fact.material_slot_count:
            issues.append(_issue(IssueLevel.ERROR, "MATERIAL_SLOT_COUNT_INCONSISTENT", "Há mais nomes de materiais que slots de material registrados.", path))
    if fact.uv_layer_names and _valid_count(fact.uv_count) and len(fact.uv_layer_names) != fact.uv_count:
        issues.append(_issue(IssueLevel.ERROR, "UV_LAYER_COUNT_INCONSISTENT", "A contagem de UV layers diverge dos nomes coletados.", path))
    if _valid_count(fact.triangle_count) and _valid_count(fact.polygon_count) and fact.triangle_count < fact.polygon_count:
        issues.append(_issue(IssueLevel.ERROR, "TRIANGLE_COUNT_INCONSISTENT", "A contagem de triângulos não pode ser menor que a contagem de polígonos.", path))
    if _valid_count(fact.non_manifold_edge_count) and _valid_count(fact.edge_count) and fact.non_manifold_edge_count > fact.edge_count:
        issues.append(_issue(IssueLevel.ERROR, "TOPOLOGY_COUNT_INCONSISTENT", "A contagem de arestas non-manifold excede o total de arestas.", path))
    if _valid_count(fact.degenerate_face_count) and _valid_count(fact.polygon_count) and fact.degenerate_face_count > fact.polygon_count:
        issues.append(_issue(IssueLevel.ERROR, "TOPOLOGY_COUNT_INCONSISTENT", "A contagem de faces degeneradas excede o total de polígonos.", path))

    vectors = {
        "location": fact.location,
        "rotation": fact.rotation_euler_deg,
        "scale": fact.scale,
        "world_location": fact.world_location,
        "world_rotation": fact.world_rotation_euler_deg,
        "world_scale": fact.world_scale,
        "dimensions": fact.dimensions,
    }
    for label, value in vectors.items():
        if not _finite_vector(value):
            issues.append(_issue(IssueLevel.ERROR, "TRANSFORM_NON_FINITE", f"O vetor {label} contém NaN ou infinito.", path))

    if not _finite_vector(fact.scale):
        pass
    elif any(abs(component) <= _EPS_SCALE for component in fact.scale):
        issues.append(_issue(IssueLevel.ERROR, "SCALE_ZERO", f"A escala local contém eixo zero: {fact.scale}.", path))
    elif any(component < 0 for component in fact.scale):
        issues.append(_issue(IssueLevel.WARNING, "SCALE_NEGATIVE", f"Escala negativa {fact.scale}; confira normais, winding e conversão do destino.", path))
    elif not _scale_applied(fact.scale):
        issues.append(_issue(IssueLevel.WARNING, "SCALE_NOT_APPLIED", f"Scale {fact.scale} difere de (1,1,1); confirme se a escala deve ser aplicada.", path))

    if _finite_vector(fact.rotation_euler_deg) and not _rotation_applied(fact.rotation_euler_deg):
        issues.append(_issue(IssueLevel.WARNING, "ROTATION_NOT_APPLIED", f"Rotation {fact.rotation_euler_deg}° não está aplicada; confirme pivô e orientação no destino.", path))

    if fact.world_scale is not None and _finite_vector(fact.world_scale):
        if any(abs(component) <= _EPS_SCALE for component in fact.world_scale):
            issues.append(_issue(IssueLevel.ERROR, "WORLD_SCALE_ZERO", "A escala mundial contém eixo zero.", path))
        elif any(component < 0 for component in fact.world_scale):
            issues.append(_issue(IssueLevel.WARNING, "WORLD_SCALE_NEGATIVE", "A escala mundial é negativa; confira transforms herdados.", path))
        elif not _scale_applied(fact.world_scale):
            issues.append(_issue(IssueLevel.WARNING, "WORLD_SCALE_NOT_UNIT", f"A escala mundial é {fact.world_scale}; confira transforms herdados.", path))

    if fact.hidden_viewport or fact.hidden_render:
        issues.append(_issue(IssueLevel.WARNING, "OBJECT_HIDDEN", "Objeto oculto no viewport ou render; confirme se o exportador o incluirá.", path))

    if not fact.collection_names:
        issues.append(_issue(IssueLevel.WARNING, "OBJECT_WITHOUT_COLLECTION", "Objeto sem Collection de usuário identificada.", path))

    if object_type == "MESH":
        is_collision = classified.kind in _COLLISION_KINDS
        if _valid_count(fact.vertex_count) and fact.vertex_count <= 0:
            issues.append(_issue(IssueLevel.ERROR, "MESH_EMPTY_VERTICES", "Mesh sem vértices.", path))
        if _valid_count(fact.polygon_count) and fact.polygon_count <= 0:
            issues.append(_issue(IssueLevel.ERROR, "MESH_EMPTY_FACES", "Mesh sem faces; não é um asset de superfície exportável.", path))
        if fact.dimensions is not None and any((not math.isfinite(v) or v < 0) for v in fact.dimensions):
            issues.append(_issue(IssueLevel.ERROR, "MESH_DIMENSIONS_INVALID", "Dimensões do mesh contêm valores inválidos.", path))
        if fact.dimensions is not None and any(v <= _EPS_DIMENSION for v in fact.dimensions):
            issues.append(_issue(IssueLevel.WARNING, "MESH_ZERO_DIMENSION", "Mesh possui dimensão quase zero em pelo menos um eixo.", path))

        if not is_collision:
            min_uv = profile.minimum_uv_layers if profile is not None else 1
            if not _valid_count(fact.uv_count):
                pass  # O erro específico de métrica já foi registrado acima.
            elif fact.uv_count < min_uv or (min_uv > 0 and not fact.has_uv_map):
                issues.append(_issue(IssueLevel.ERROR, "UV_MISSING", f"Mesh renderizável possui {fact.uv_count} UV layer(s); mínimo exigido: {min_uv}.", path))
            elif fact.uv_count > 1 and not any("lightmap" in name.lower() or name.lower() in {"uv2", "uv_2", "lightmapuv"} for name in fact.uv_layer_names):
                issues.append(_issue(IssueLevel.INFO, "UV_EXTRA_UNNAMED", "Há múltiplas UV layers; confirme qual canal será usado como lightmap/UV2 no destino.", path))
            if fact.material_slot_count == 0 or not fact.material_names:
                issues.append(_issue(IssueLevel.WARNING, "MATERIAL_MISSING", "Mesh renderizável sem material atribuído.", path))
            if _valid_count(fact.empty_material_slots) and fact.empty_material_slots > 0:
                issues.append(_issue(IssueLevel.WARNING, "MATERIAL_SLOT_EMPTY", f"Existem {fact.empty_material_slots} slot(s) de material sem datablock.", path))

        if _valid_count(fact.degenerate_face_count) and fact.degenerate_face_count > 0:
            issues.append(_issue(IssueLevel.WARNING, "MESH_DEGENERATE_FACES", f"Foram encontradas {fact.degenerate_face_count} face(s) degenerada(s).", path))
        if _valid_count(fact.non_manifold_edge_count) and fact.non_manifold_edge_count > 0:
            level = IssueLevel.WARNING if is_collision else IssueLevel.INFO
            issues.append(_issue(level, "MESH_NON_MANIFOLD", f"Foram encontradas {fact.non_manifold_edge_count} aresta(s) non-manifold.", path))
        if is_collision and profile is not None and not profile.supports_collisions:
            issues.append(_issue(IssueLevel.WARNING, "PROFILE_COLLISION_UNSUPPORTED", "O perfil selecionado não declara suporte a colisões nomeadas.", path))
        if classified.kind is AssetKind.LOD_PART and profile is not None and not profile.supports_lods:
            issues.append(_issue(IssueLevel.WARNING, "PROFILE_LOD_UNSUPPORTED", "O perfil selecionado não declara suporte a LODs nomeados.", path))

    if object_type == "ARMATURE" and profile is not None and not profile.supports_animations:
        issues.append(_issue(IssueLevel.WARNING, "PROFILE_ANIMATION_UNSUPPORTED", "O perfil selecionado não declara suporte a animações.", path))

    for material in fact.material_names:
        issues.extend(validate_name(material, allowed_kinds={AssetKind.MATERIAL}, object_path=f"{path}/{material}"))
    return issues


def _validate_lod_chains(objects: Sequence[ObjectFact], report: ValidationReport) -> None:
    base_names = {
        fact.name for fact in objects
        if fact.object_type.upper() == "MESH" and classify_name(fact.name).kind in {AssetKind.STATIC_MESH, AssetKind.SKELETAL_MESH}
    }
    lod_groups: dict[str, list[tuple[int, ObjectFact]]] = defaultdict(list)
    for fact in objects:
        info = classify_name(fact.name)
        if fact.object_type.upper() == "MESH" and info.kind is AssetKind.LOD_PART and info.lod_index is not None:
            base = _lod_base(fact.name)
            if base not in base_names:
                report.add(_issue(IssueLevel.ERROR, "LOD_BASE_MISSING", f"LOD sem mesh-base correspondente: '{base}'.", fact.name))
            else:
                lod_groups[base].append((info.lod_index, fact))

    for base, entries in lod_groups.items():
        indexes = [index for index, _ in entries]
        duplicates = sorted({index for index in indexes if indexes.count(index) > 1})
        for index in duplicates:
            report.add(_issue(IssueLevel.ERROR, "LOD_INDEX_DUPLICATE", f"Mais de um objeto usa LOD{index} para '{base}'.", base))
        unique = sorted(set(indexes))
        if unique and unique[0] != 1:
            report.add(_issue(IssueLevel.WARNING, "LOD_SEQUENCE_START", f"A cadeia de '{base}' começa em LOD{unique[0]}, mas a convenção atual espera LOD1 após a mesh-base.", base))
        # Contiguidade por contagem (sem materializar ``range``: ``LOD99999999999`` não pode estourar memória/ssize_t).
        # Uma cadeia que começa em LOD0 é contígua a partir de 0 (LOD_SEQUENCE_START já cobre a convenção de partida).
        first = 0 if unique and unique[0] == 0 else 1
        if unique and len(unique) != unique[-1] - first + 1:
            report.add(_issue(IssueLevel.WARNING, "LOD_SEQUENCE_GAP", f"A cadeia de '{base}' possui lacunas: {unique}.", base))

        base_mesh = next((item for item in objects if item.name == base), None)
        ordered: list[tuple[int, ObjectFact]] = sorted(entries, key=lambda item: item[0])
        previous_triangles = base_mesh.triangle_count if base_mesh else None
        for index, lod in ordered:
            if previous_triangles is not None and lod.triangle_count is not None:
                if lod.triangle_count >= previous_triangles:
                    report.add(_issue(IssueLevel.WARNING, "LOD_NOT_REDUCED", f"LOD{index} possui {lod.triangle_count} triângulos, não menos que o nível anterior ({previous_triangles}).", lod.name))
            if lod.triangle_count is not None:
                previous_triangles = lod.triangle_count


#: Nome canônico do pacote nas constantes públicas (``RULE_MODULES``) e a raiz sob a qual ele está carregado agora:
#: ``catalog_anchor`` num checkout/wheel, mas ``bl_ext.<repositório>.catalog_anchor`` quando o Blender instala o
#: pacote como extensão — lá ``import_module("catalog_anchor....")`` falha e derrubaria toda validação.
_CANONICAL_ROOT = "catalog_anchor"
_PACKAGE_ROOT = __name__.rsplit(".", 2)[0] if __name__.count(".") >= 2 else _CANONICAL_ROOT


def _qualified_module_name(name: str) -> str:
    """Reescreve ``catalog_anchor.<sub>`` para a raiz real do pacote em execução; outros nomes passam intactos."""
    if name == _CANONICAL_ROOT or name.startswith(f"{_CANONICAL_ROOT}."):
        return _PACKAGE_ROOT + name[len(_CANONICAL_ROOT):]
    return name


def _load_rule_module(name: str) -> ModuleType | None:
    """Importa um módulo de regras.

    Returns:
        O módulo, ou ``None`` quando o *próprio* módulo não existe.

    Raises:
        ModuleNotFoundError: Uma dependência do módulo (ou seu pacote-pai) não existe.
        ImportError: Qualquer outra falha de importação.
    """
    qualified = _qualified_module_name(name)
    try:
        return importlib.import_module(qualified)
    except ModuleNotFoundError as exc:
        if exc.name == qualified:
            LOGGER.debug("Módulo de regras %s ausente; ignorado.", name)
            return None
        raise


def effective_rule_options(profile: TargetProfile | None, options: RuleOptions | None) -> RuleOptions:
    """Combina o orçamento padrão do perfil com as opções explícitas.

    Os limites definidos em ``options.budget`` prevalecem sobre os do perfil. Quando
    ``options.inherit_profile_budget`` é ``False`` (opções já resolvidas por
    ``core.config``), o orçamento do perfil não é reaplicado, preservando limites que a
    configuração removeu de propósito.

    Args:
        profile: Perfil de destino ou ``None``.
        options: Opções explícitas ou ``None`` (padrões de :class:`RuleOptions`).

    Returns:
        Opções efetivas; após a herança, ``inherit_profile_budget`` passa a ``False``.

    Raises:
        BudgetError: A combinação do orçamento do perfil com o explícito é inconsistente.
    """
    resolved = options if options is not None else RuleOptions()
    if resolved.inherit_profile_budget and profile is not None and profile.budget is not None:
        resolved = replace(resolved, budget=profile.budget.merged(resolved.budget), inherit_profile_budget=False)
    return resolved


def _module_issues(
    name: str,
    check: object,
    scene: SceneFacts,
    profile: TargetProfile,
    options: RuleOptions,
    *,
    strict: bool,
) -> list[Issue]:
    """Executa ``check`` de um módulo e normaliza o resultado (ordenado, sem duplicatas)."""
    if not callable(check):
        message = f"não expõe a função {RULE_ENTRY_POINT}(facts, profile, options)."
        if strict:
            raise RuleModuleError(name, message)
        LOGGER.error("Módulo de regras %s %s", name, message)
        return [Issue(IssueLevel.ERROR, CODE_RULE_MODULE_INVALID, f"O módulo de regras {name} {message}", RULES_PATH)]
    try:
        result = check(scene, profile, options)
    except Exception as exc:  # noqa: BLE001 - convertida em issue bloqueante e registrada com traceback
        if strict:
            raise RuleModuleError(name, f"falhou com {type(exc).__name__}: {exc}") from exc
        LOGGER.exception("Módulo de regras %s falhou; a validação foi marcada como incompleta.", name)
        return [Issue(
            IssueLevel.ERROR,
            CODE_RULE_MODULE_FAILED,
            f"O módulo de regras {name} falhou ({type(exc).__name__}: {exc}); a validação está incompleta e a "
            "exportação fica bloqueada. Consulte o log do Blender e reporte o problema.",
            RULES_PATH,
        )]
    if result is None:
        return []
    if isinstance(result, (str, bytes, Issue)) or not isinstance(result, Iterable):
        bad: list[str] = [type(result).__name__]
        found: list[Issue] = []
    else:
        items = list(result)
        found = [item for item in items if isinstance(item, Issue)]
        bad = sorted({type(item).__name__ for item in items if not isinstance(item, Issue)})
    if bad:
        message = f"devolveu itens que não são ValidationIssue: {', '.join(bad)}."
        if strict:
            raise RuleModuleError(name, message)
        LOGGER.error("Módulo de regras %s %s", name, message)
        found.append(Issue(IssueLevel.ERROR, CODE_RULE_MODULE_INVALID, f"O módulo de regras {name} {message}", RULES_PATH))
    return sorted(dict.fromkeys(found), key=Issue.sort_key)


def run_rule_modules(
    scene: SceneFacts,
    profile: TargetProfile | None = None,
    options: RuleOptions | None = None,
    *,
    modules: Sequence[str] | None = None,
    strict: bool = False,
) -> list[Issue]:
    """Executa os módulos de regras em ordem estável.

    Args:
        scene: Fatos da cena já restritos ao escopo validado.
        profile: Perfil de destino; ``None`` usa :data:`GENERIC_PROFILE`.
        options: Opções de regras; ``None`` usa os padrões (todos os grupos ativos).
        modules: Nomes importáveis; ``None`` usa :data:`RULE_MODULES`.
        strict: Lança :class:`RuleModuleError` em vez de converter falhas em issues.

    Returns:
        Issues de todos os módulos: cada módulo ordenado por ``Issue.sort_key``,
        módulos na ordem declarada, sem duplicatas.

    Raises:
        RuleModuleError: Somente com ``strict=True``.
        ModuleNotFoundError: Dependência ausente de um módulo existente.
        BudgetError: Orçamento do perfil incompatível com o explícito.
    """
    effective_profile = profile if profile is not None else GENERIC_PROFILE
    effective_options = effective_rule_options(profile, options)
    issues: list[Issue] = []
    seen: set[Issue] = set()
    for name in (RULE_MODULES if modules is None else modules):
        module = _load_rule_module(name)
        if module is None:
            continue
        check = getattr(module, RULE_ENTRY_POINT, None)
        for issue in _module_issues(name, check, scene, effective_profile, effective_options, strict=strict):
            if issue not in seen:
                seen.add(issue)
                issues.append(issue)
    return issues


def validate_scene_facts(
    scene: SceneFacts,
    *,
    selection_only: bool = False,
    profile: TargetProfile | None = None,
    options: RuleOptions | None = None,
) -> ValidationReport:
    """Valida conteúdo e relações da cena no escopo selecionado, sem alterá-la.

    Args:
        scene: Fatos coletados da cena.
        selection_only: Restringe o escopo aos objetos selecionados.
        profile: Perfil de destino; ``None`` aplica apenas regras neutras.
        options: Opções de regras (grupos, orçamento, formato); ``None`` usa os padrões.

    Returns:
        Relatório com as issues básicas seguidas das issues dos módulos de regras.

    Raises:
        ModuleNotFoundError: Dependência ausente de um módulo de regras existente.
        BudgetError: Orçamento do perfil incompatível com ``options.budget``.
    """
    report = ValidationReport()
    objects: Sequence[ObjectFact] = scene.objects
    if selection_only:
        objects = tuple(obj for obj in objects if obj.is_selected)
    by_name = {obj.name: obj for obj in objects}

    forward_axis = str(scene.forward_axis).upper()
    up_axis = str(scene.up_axis).upper()
    if forward_axis not in _VALID_AXES or up_axis not in _VALID_AXES:
        report.add(_issue(IssueLevel.ERROR, "SCENE_AXIS_INVALID", f"Eixos de cena inválidos: forward={scene.forward_axis!r}, up={scene.up_axis!r}.", "<scene>"))
    elif forward_axis.lstrip("-") == up_axis.lstrip("-"):
        report.add(_issue(IssueLevel.ERROR, "SCENE_AXIS_CONFLICT", f"Forward e Up não podem usar o mesmo eixo: forward={scene.forward_axis}, up={scene.up_axis}.", "<scene>"))

    if not math.isfinite(scene.unit_scale) or scene.unit_scale <= 0:
        report.add(_issue(IssueLevel.ERROR, "UNIT_SCALE_INVALID", f"unit_scale inválido: {scene.unit_scale}", "<scene>"))
    elif not _near(scene.unit_scale, 1.0, 1e-6) and scene.system.upper() == "METRIC":
        report.add(_issue(IssueLevel.WARNING, "UNIT_SCALE_NON_METER", f"unit_scale={scene.unit_scale}; confirme conversão para metros no arquivo exportado.", "<scene>"))

    if scene.frame_start is not None and scene.frame_end is not None and scene.frame_end < scene.frame_start:
        report.add(_issue(IssueLevel.ERROR, "FRAME_RANGE_INVALID", "O frame final é menor que o frame inicial.", "<scene>"))
    if scene.fps is not None and (not math.isfinite(scene.fps) or scene.fps <= 0):
        report.add(_issue(IssueLevel.ERROR, "FPS_INVALID", f"FPS inválido: {scene.fps}.", "<scene>"))
    if profile is not None:
        output_forward, output_up = profile.axes_for_format(profile.default_format)
        report.add(_issue(
            IssueLevel.INFO,
            "PROFILE_OUTPUT_COORDINATES",
            f"Formato padrão {profile.default_format}: forward={output_forward}, up={output_up}; os eixos do arquivo não devem ser confundidos com a orientação da cena Blender.",
            "<profile>",
        ))

    lower_names: dict[str, str] = {}
    for fact in objects:
        folded = fact.name.casefold()
        if folded in lower_names and lower_names[folded] != fact.name:
            report.add(_issue(IssueLevel.WARNING, "OBJECT_NAME_CASE_COLLISION", f"Nome colide sem distinção de maiúsculas/minúsculas com '{lower_names[folded]}'.", fact.name))
        else:
            lower_names[folded] = fact.name
        report.extend(validate_object(fact, profile=profile))
        report.checked += 1

    render_mesh_names = {
        fact.name for fact in objects
        if fact.object_type.upper() == "MESH" and classify_name(fact.name).kind in _RENDER_KINDS
    }
    armature_names = {fact.name for fact in objects if fact.object_type.upper() == "ARMATURE"}

    for fact in objects:
        kind = classify_name(fact.name).kind
        if fact.object_type.upper() == "MESH" and kind in _COLLISION_KINDS:
            base = _collision_base(fact.name)
            if not any(candidate in render_mesh_names for candidate in collision_target_candidates(fact.name)):
                report.add(_issue(IssueLevel.ERROR, "COLLISION_TARGET_MISSING", f"Colisão não corresponde a um mesh renderizável: esperado '{base}'.", fact.name))
        if fact.object_type.upper() == "EMPTY" and kind is AssetKind.SOCKET:
            if not fact.parent_name:
                report.add(_issue(IssueLevel.WARNING, "SOCKET_UNBOUND", "Socket sem objeto-pai; a relação com o asset de destino não está definida.", fact.name))
            elif fact.parent_name not in by_name:
                report.add(_issue(IssueLevel.ERROR, "SOCKET_PARENT_MISSING", f"Objeto-pai '{fact.parent_name}' não está no escopo da exportação.", fact.name))
            elif fact.parent_name not in render_mesh_names and fact.parent_name not in armature_names:
                report.add(_issue(IssueLevel.WARNING, "SOCKET_PARENT_TYPE", "Socket deve estar ligado a um mesh ou armature exportável.", fact.name))

    _validate_lod_chains(objects, report)

    materials_in_scope = {name for fact in objects for name in fact.material_names}
    for texture in scene.textures:
        used_here = not texture.users_materials or any(
            material in materials_in_scope for material in texture.users_materials
        )
        if used_here and texture.file_exists is False and not texture.packed and not texture.generated:
            report.add(_issue(IssueLevel.WARNING, "TEXTURE_FILE_MISSING", f"A imagem '{texture.image_name}' possui caminho externo ausente e não está empacotada.", texture.name))

    scoped = scene if not selection_only else replace(scene, objects=tuple(objects))
    report.extend_unique(run_rule_modules(scoped, profile, options))

    if report.checked == 0:
        report.add(_issue(IssueLevel.WARNING, "NOTHING_TO_CHECK", "Nenhum objeto no escopo da validação.", "<scene>"))
    return report
