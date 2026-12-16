"""Regras de geometria: UV, colisão, LOD, modifiers, shape keys, topologia, orçamentos e CAD.

Propósito
    Módulo de regras carregado por :data:`catalog_anchor.core.rules.RULE_MODULES`. Expõe
    :func:`check_scene` e analisa somente os fatos já coletados (``ObjectFact``/``UVFacts``):
    nenhuma malha é recalculada aqui e a cena nunca é alterada.

Grupos de regras (``RuleOptions.enabled_groups``) e códigos de issue
    ``uv`` (P2-1/P2-2)
        ``UV_METRIC_INVALID`` (erro), ``UV_TEXEL_DENSITY_LOW``, ``UV_TEXEL_DENSITY_HIGH``,
        ``UV_OVERLAP``, ``UV_LIGHTMAP_OVERLAP``, ``UV_OUT_OF_BOUNDS`` (aviso/info),
        ``UV_DISTORTION`` (somente com ``options.uv_distortion_check``),
        ``UV_TEXEL_DENSITY_INCONSISTENT`` (info).
    ``collision`` (P2-3)
        ``COLLISION_NOT_CONVEX`` (erro), ``COLLISION_CONVEXITY_UNKNOWN`` (info).
    ``lod`` (P2-4)
        ``LOD_RATIO_EXCEEDED``, ``LOD_MATERIALS_INCREASE``, ``LOD_PIVOT_MISALIGNED``,
        ``LOD_DIMENSIONS_MISMATCH``. A monotonicidade de triângulos (``LOD_NOT_REDUCED``)
        continua em :mod:`catalog_anchor.core.rules`; aqui a razão só é avaliada quando o
        nível realmente reduz a contagem, evitando issues duplicadas.
    ``modifiers`` (P2-7)
        ``MODIFIER_VISIBILITY_MISMATCH``, ``MODIFIER_LINKED_DUPLICATE``,
        ``MODIFIERS_EVALUATED_ON_EXPORT`` (info).
    ``shape_keys`` (P2-8)
        ``SHAPE_KEY_COUNT_INCONSISTENT`` (erro), ``SHAPE_KEYS_UNSUPPORTED``,
        ``SHAPE_KEY_INBETWEEN_UNSUPPORTED``, ``SHAPE_KEY_INBETWEEN_ORPHAN``,
        ``SHAPE_KEYS_WITH_MODIFIERS``.
    ``topology`` (P2-12)
        ``TOPOLOGY_NON_MANIFOLD_HIGH``, ``TOPOLOGY_DEGENERATE_HIGH``,
        ``TOPOLOGY_NGONS_LIKELY`` (info) e ``TOPOLOGY_ANALYSIS_SKIPPED`` (info) quando a malha
        excede ``options.deep_topology_limit`` (``0`` desativa a análise profunda).
    ``budget`` (P2-11)
        ``BUDGET_TRIANGLES``, ``BUDGET_MATERIALS``, ``BUDGET_TEXTURE_SIZE``,
        ``BUDGET_FILE_SIZE``.
    ``cad`` (P3-7, somente com ``options.cad_source``)
        ``CAD_SCALE``, ``CAD_MESH_DENSITY``.

Contratos
    * O orçamento efetivo é ``options.budget`` combinado com o do perfil quando
      ``options.inherit_profile_budget`` é verdadeiro (a mesma regra de
      :func:`catalog_anchor.core.rules.effective_rule_options`, idempotente).
    * Métrica ``None`` significa "não calculada" e nunca gera issue.
    * A estimativa de tamanho de arquivo considera apenas geometria (um limite inferior); a
      resolução de textura vem de ``UVFacts.texture_size_px`` porque ``TextureFact`` não
      registra dimensões.
    * Nenhuma regra importa ``bpy``.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from typing import Final

from .models import (
    RULE_GROUP_BUDGET,
    RULE_GROUP_CAD,
    RULE_GROUP_COLLISION,
    RULE_GROUP_LOD,
    RULE_GROUP_MODIFIERS,
    RULE_GROUP_SHAPE_KEYS,
    RULE_GROUP_TOPOLOGY,
    RULE_GROUP_UV,
    Budget,
    ModifierFact,
    ObjectFact,
    RuleOptions,
    SceneFacts,
    UVFacts,
)
from .naming import AssetKind, classify_name
from .profiles import TargetProfile
from .report import Issue, IssueLevel, ValidationIssue

__all__ = [
    "CAD_DENSE_TRIANGLES", "CAD_MAX_PLAUSIBLE_SIZE_M", "CAD_MIN_PLAUSIBLE_SIZE_M", "DEFAULT_DEEP_TOPOLOGY_LIMIT",
    "UV_DISTORTION_THRESHOLD", "check_scene",
]

#: Limite padrão de faces por objeto nas análises topológicas profundas.
DEFAULT_DEEP_TOPOLOGY_LIMIT: Final[int] = 200_000
#: Pontuação média de distorção (0–1) acima da qual ``UV_DISTORTION`` é emitido.
UV_DISTORTION_THRESHOLD: Final[float] = 0.35
#: Maior dimensão plausível (m) de um asset de catálogo; acima disso suspeita-se de mm tratado como m.
CAD_MAX_PLAUSIBLE_SIZE_M: Final[float] = 100.0
#: Menor dimensão máxima plausível (m); abaixo disso suspeita-se de m tratado como mm.
CAD_MIN_PLAUSIBLE_SIZE_M: Final[float] = 0.001
#: Triângulos por objeto a partir dos quais malhas de CAD (tesselação) são consideradas densas.
CAD_DENSE_TRIANGLES: Final[int] = 250_000

_EPS: Final[float] = 1e-9
_RATIO_EPS: Final[float] = 1e-6
_OVERLAP_TOLERANCE: Final[float] = 1e-4
_BOUNDS_TOLERANCE: Final[float] = 1e-4
_TEXEL_SPREAD_RATIO: Final[float] = 2.0
_NON_MANIFOLD_RATIO: Final[float] = 0.05
_DEGENERATE_RATIO: Final[float] = 0.01
_NGON_AVG_TRIANGLES: Final[float] = 2.5
_LOD_DIMENSION_TOLERANCE: Final[float] = 0.15
_LOD_PIVOT_TOLERANCE_ABS: Final[float] = 1e-3
_LOD_PIVOT_TOLERANCE_REL: Final[float] = 0.01
_BYTES_PER_VERTEX: Final[int] = 32  # posição + normal (12 + 12) + UV (8)
_BYTES_PER_TRIANGLE: Final[int] = 12  # três índices de 32 bits
_BYTES_PER_MB: Final[int] = 1_048_576

_COLLISION_KINDS: Final = frozenset({
    AssetKind.COLLISION_CONVEX, AssetKind.COLLISION_BOX, AssetKind.COLLISION_SPHERE, AssetKind.COLLISION_CAPSULE,
})
_BASE_KINDS: Final = frozenset({AssetKind.STATIC_MESH, AssetKind.SKELETAL_MESH})
_GLTF_FORMATS: Final = frozenset({"GLB", "GLTF", "GLTF_SEPARATE"})
_LIGHTMAP_LAYER_NAMES: Final = frozenset({"uv2", "uv_2", "lightmapuv"})
_LOD_SUFFIX = re.compile(r"_LOD\d+$", re.IGNORECASE)
_IN_BETWEEN = re.compile(r"^(?P<base>.+?)@(?P<value>-?\d+(?:\.\d+)?)$")
#: Modifiers que alteram a topologia (e, portanto, conflitam com shape keys no export avaliado).
_TOPOLOGY_MODIFIERS: Final = frozenset({
    "ARRAY", "BEVEL", "BOOLEAN", "BUILD", "DECIMATE", "EDGE_SPLIT", "MASK", "MIRROR", "MULTIRES", "NODES",
    "REMESH", "SCREW", "SKIN", "SOLIDIFY", "SUBSURF", "TRIANGULATE", "WELD", "WIREFRAME",
})
#: Modifiers que só deformam e não participam do aviso "avaliado na exportação".
_DEFORM_ONLY_MODIFIERS: Final = frozenset({"ARMATURE"})


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def _issue(level: IssueLevel, code: str, message: str, path: str) -> ValidationIssue:
    return Issue(level, code, message, path)


def _number(value: object) -> float | None:
    """Número real finito ou ``None`` (booleanos e ``NaN``/infinito não contam)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _count(value: object) -> int | None:
    """Inteiro não negativo ou ``None``."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _fmt(value: float) -> str:
    return f"{value:g}"


def _is_mesh(fact: ObjectFact) -> bool:
    return fact.object_type.upper() == "MESH"


def _kind(fact: ObjectFact) -> AssetKind:
    return classify_name(fact.name).kind


def _is_collision(fact: ObjectFact) -> bool:
    return _is_mesh(fact) and _kind(fact) in _COLLISION_KINDS


def _is_renderable(fact: ObjectFact) -> bool:
    """Mesh que não é colisão (inclui LODs e meshes sem prefixo reconhecido)."""
    return _is_mesh(fact) and _kind(fact) not in _COLLISION_KINDS


def _is_base_mesh(fact: ObjectFact) -> bool:
    """Mesh renderizável do nível principal (LOD0); exclui colisões e ``*_LODn``."""
    return _is_renderable(fact) and _kind(fact) is not AssetKind.LOD_PART


def _is_lightmap_layer(name: str) -> bool:
    lowered = name.lower()
    return "lightmap" in lowered or lowered in _LIGHTMAP_LAYER_NAMES


def _material_count(fact: ObjectFact) -> int | None:
    """Materiais distintos atribuídos; recorre aos slots quando os nomes não foram coletados."""
    if fact.material_names:
        return len(set(fact.material_names))
    slots, empty = _count(fact.material_slot_count), _count(fact.empty_material_slots) or 0
    return max(slots - empty, 0) if slots is not None else None


def _effective_budget(profile: TargetProfile, options: RuleOptions) -> Budget:
    """Orçamento efetivo; idempotente em relação a ``rules.effective_rule_options``."""
    explicit = options.budget if options.budget is not None else Budget()
    if options.inherit_profile_budget and profile.budget is not None:
        return profile.budget.merged(explicit)
    return explicit


def _target_format(profile: TargetProfile, options: RuleOptions) -> str:
    return (options.export_format or profile.default_format or "").upper()


def _modifiers_of(fact: ObjectFact) -> tuple[ModifierFact, ...]:
    """Pilha de modifiers; cai para ``modifier_names`` (tipo desconhecido) em fatos legados."""
    if fact.modifiers:
        return fact.modifiers
    return tuple(ModifierFact(name, "UNKNOWN") for name in fact.modifier_names)


def _shared_data_names(objects: Iterable[ObjectFact]) -> frozenset[str]:
    counts = Counter(fact.data_name for fact in objects if _is_mesh(fact) and fact.data_name)
    return frozenset(name for name, total in counts.items() if total > 1)


# ---------------------------------------------------------------------------
# UV (P2-1, P2-2)
# ---------------------------------------------------------------------------


def _uv_metric_problems(uv: UVFacts) -> list[str]:
    problems: list[str] = []
    for label, value in (
        ("texel_density_px_per_m", uv.texel_density_px_per_m),
        ("distortion_ratio", uv.distortion_ratio),
    ):
        if value is not None and (_number(value) is None or value < 0):
            problems.append(f"{label}={value!r}")
    for label, value in (("overlap_ratio", uv.overlap_ratio), ("out_of_bounds_ratio", uv.out_of_bounds_ratio)):
        if value is not None and (_number(value) is None or not 0.0 <= value <= 1.0 + _RATIO_EPS):
            problems.append(f"{label}={value!r}")
    if uv.island_count is not None and _count(uv.island_count) is None:
        problems.append(f"island_count={uv.island_count!r}")
    if uv.texture_size_px is not None and (_count(uv.texture_size_px) is None or uv.texture_size_px == 0):
        problems.append(f"texture_size_px={uv.texture_size_px!r}")
    return problems


def _check_uv(scene: SceneFacts, budget: Budget, options: RuleOptions) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    primary_density: dict[str, float] = {}
    for fact in scene.objects:
        if not _is_renderable(fact):
            continue
        path = fact.name
        for uv in fact.uv_metrics:
            where = f"UV layer '{uv.layer_name}'"
            problems = _uv_metric_problems(uv)
            if problems:
                issues.append(_issue(
                    IssueLevel.ERROR, "UV_METRIC_INVALID",
                    f"{where} possui métricas inválidas ({', '.join(problems)}); recalcule a análise de UV.", path,
                ))
                continue
            lightmap = _is_lightmap_layer(uv.layer_name)
            density = _number(uv.texel_density_px_per_m)
            if density is not None and not lightmap:
                primary_density.setdefault(path, density)
                low, high = budget.min_texel_density_px_per_m, budget.max_texel_density_px_per_m
                if low is not None and density < low:
                    issues.append(_issue(
                        IssueLevel.WARNING, "UV_TEXEL_DENSITY_LOW",
                        f"{where}: densidade de texel {_fmt(density)} px/m abaixo do mínimo {_fmt(low)} px/m; "
                        "aumente a área da ilha UV ou a resolução da textura.", path,
                    ))
                if high is not None and density > high:
                    issues.append(_issue(
                        IssueLevel.WARNING, "UV_TEXEL_DENSITY_HIGH",
                        f"{where}: densidade de texel {_fmt(density)} px/m acima do máximo {_fmt(high)} px/m; "
                        "reduza a textura ou a ilha UV para economizar memória.", path,
                    ))
            overlap = _number(uv.overlap_ratio)
            if overlap is not None:
                if lightmap and overlap > _OVERLAP_TOLERANCE:
                    issues.append(_issue(
                        IssueLevel.WARNING, "UV_LIGHTMAP_OVERLAP",
                        f"{where} (lightmap): {overlap:.1%} da área UV está sobreposta; lightmaps exigem ilhas "
                        "sem sobreposição.", path,
                    ))
                limit = budget.max_uv_overlap_ratio
                if not lightmap and limit is not None and overlap > limit + _RATIO_EPS:
                    issues.append(_issue(
                        IssueLevel.WARNING, "UV_OVERLAP",
                        f"{where}: {overlap:.1%} da área UV está sobreposta (limite {limit:.1%}); "
                        "separe as ilhas, a menos que o espelhamento seja intencional.", path,
                    ))
            bounds = _number(uv.out_of_bounds_ratio)
            if bounds is not None and bounds > _BOUNDS_TOLERANCE:
                issues.append(_issue(
                    IssueLevel.WARNING if lightmap else IssueLevel.INFO, "UV_OUT_OF_BOUNDS",
                    f"{where}: {bounds:.1%} da área UV está fora de [0, 1]; "
                    + ("lightmaps devem caber no espaço UV." if lightmap else "confirme se o tiling é intencional."),
                    path,
                ))
            distortion = _number(uv.distortion_ratio)
            if options.uv_distortion_check and distortion is not None and distortion > UV_DISTORTION_THRESHOLD:
                issues.append(_issue(
                    IssueLevel.WARNING, "UV_DISTORTION",
                    f"{where}: distorção média {distortion:.2f} acima de {UV_DISTORTION_THRESHOLD:.2f}; "
                    "a textura será esticada ou trapezoidal. Reabra a UV ou use Unwrap com pinos.", path,
                ))
    if len(primary_density) >= 2:
        low_name = min(primary_density, key=lambda key: (primary_density[key], key))
        high_name = max(primary_density, key=lambda key: (primary_density[key], key))
        low_value, high_value = primary_density[low_name], primary_density[high_name]
        if low_value > _EPS and high_value / low_value > _TEXEL_SPREAD_RATIO:
            issues.append(_issue(
                IssueLevel.INFO, "UV_TEXEL_DENSITY_INCONSISTENT",
                f"Densidade de texel varia {high_value / low_value:.1f}x na cena ('{low_name}' {_fmt(low_value)} px/m "
                f"a '{high_name}' {_fmt(high_value)} px/m); padronize para um aspecto visual consistente.",
                "<scene>",
            ))
    return issues


# ---------------------------------------------------------------------------
# Colisão (P2-3)
# ---------------------------------------------------------------------------


def _check_collision(scene: SceneFacts) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for fact in scene.objects:
        if not _is_collision(fact):
            continue
        if fact.is_convex is False:
            issues.append(_issue(
                IssueLevel.ERROR, "COLLISION_NOT_CONVEX",
                "A malha de colisão não é convexa; motores físicos recusam ou aproximam o casco. "
                "Divida em partes convexas (UCX_<nome>_01, _02...) ou use Convex Hull.", fact.name,
            ))
        elif fact.is_convex is None and _kind(fact) is AssetKind.COLLISION_CONVEX:
            issues.append(_issue(
                IssueLevel.INFO, "COLLISION_CONVEXITY_UNKNOWN",
                "A convexidade da colisão UCX não foi analisada; confirme manualmente antes de exportar.", fact.name,
            ))
    return issues


# ---------------------------------------------------------------------------
# LOD (P2-4)
# ---------------------------------------------------------------------------


def _lod_chains(objects: Sequence[ObjectFact]) -> list[tuple[ObjectFact, list[tuple[int, ObjectFact]]]]:
    """Cadeias ``(base, [(índice, lod), ...])`` ordenadas; índices repetidos usam o primeiro nome."""
    bases = {fact.name: fact for fact in objects if _is_mesh(fact) and _kind(fact) in _BASE_KINDS}
    grouped: dict[str, dict[int, ObjectFact]] = {}
    for fact in sorted(objects, key=lambda item: item.name):
        info = classify_name(fact.name)
        if not _is_mesh(fact) or info.kind is not AssetKind.LOD_PART or info.lod_index is None:
            continue
        base_name = _LOD_SUFFIX.sub("", fact.name)
        if base_name in bases:
            grouped.setdefault(base_name, {}).setdefault(info.lod_index, fact)
    return [(bases[name], sorted(levels.items())) for name, levels in sorted(grouped.items())]


def _max_dimension(fact: ObjectFact) -> float | None:
    values = [_number(item) for item in fact.dimensions] if fact.dimensions else []
    return max(values) if values and all(v is not None for v in values) else None  # type: ignore[type-var]


def _check_lod(scene: SceneFacts, budget: Budget) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for base, levels in _lod_chains(scene.objects):
        previous = base
        for index, lod in levels:
            before, now = _count(previous.triangle_count), _count(lod.triangle_count)
            limit = budget.max_lod_ratio
            if limit is not None and before and now is not None and now < before and now / before > limit + _RATIO_EPS:
                issues.append(_issue(
                    IssueLevel.WARNING, "LOD_RATIO_EXCEEDED",
                    f"LOD{index} mantém {now / before:.0%} dos triângulos do nível anterior ({now}/{before}); "
                    f"o orçamento pede no máximo {limit:.0%} por nível.", lod.name,
                ))
            materials_before, materials_now = _material_count(previous), _material_count(lod)
            if materials_before is not None and materials_now is not None and materials_now > materials_before:
                issues.append(_issue(
                    IssueLevel.WARNING, "LOD_MATERIALS_INCREASE",
                    f"LOD{index} usa {materials_now} materiais, mais que o nível anterior ({materials_before}); "
                    "níveis distantes não devem somar draw calls.", lod.name,
                ))
            previous = lod

            size = _max_dimension(base)
            # Os dois pivôs devem estar no MESMO referencial: mundo só quando ambos o têm, senão local.
            if base.world_location and lod.world_location and len(base.world_location) == len(lod.world_location):
                origin_base, origin_lod = base.world_location, lod.world_location
            else:
                origin_base, origin_lod = base.location, lod.location
            if (
                len(origin_base) == len(origin_lod)
                and all(_number(v) is not None for v in (*origin_base, *origin_lod))
            ):
                shift = math.dist(origin_base, origin_lod)
                allowed = _LOD_PIVOT_TOLERANCE_ABS + _LOD_PIVOT_TOLERANCE_REL * (size or 0.0)
                if shift > allowed:
                    issues.append(_issue(
                        IssueLevel.WARNING, "LOD_PIVOT_MISALIGNED",
                        f"O pivô de LOD{index} está a {_fmt(round(shift, 4))} do pivô da mesh-base; "
                        "alinhe origens para evitar saltos na troca de nível.", lod.name,
                    ))
            if base.dimensions and lod.dimensions and len(base.dimensions) == len(lod.dimensions):
                for axis, (a, b) in zip("XYZ", zip(base.dimensions, lod.dimensions)):
                    first, second = _number(a), _number(b)
                    if first is None or second is None or first <= _EPS:
                        continue
                    if abs(first - second) / first > _LOD_DIMENSION_TOLERANCE:
                        issues.append(_issue(
                            IssueLevel.WARNING, "LOD_DIMENSIONS_MISMATCH",
                            f"LOD{index} difere {abs(first - second) / first:.0%} da mesh-base no eixo {axis} "
                            f"({_fmt(second)} contra {_fmt(first)}); mantenha a silhueta ao gerar LODs.", lod.name,
                        ))
                        break
    return issues


# ---------------------------------------------------------------------------
# Modifiers (P2-7) e shape keys (P2-8)
# ---------------------------------------------------------------------------


def _check_modifiers(scene: SceneFacts) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    shared = _shared_data_names(scene.objects)
    for fact in scene.objects:
        if not _is_mesh(fact):
            continue
        modifiers = _modifiers_of(fact)
        if not modifiers:
            continue
        mismatched = [item.name for item in modifiers if item.visibility_mismatch]
        if mismatched:
            issues.append(_issue(
                IssueLevel.WARNING, "MODIFIER_VISIBILITY_MISMATCH",
                f"Modifier(s) {', '.join(repr(name) for name in mismatched)} diferem entre viewport e render; "
                "o resultado exportado depende do modo de avaliação do exportador.", fact.name,
            ))
        active = [
            item for item in modifiers
            if item.type.upper() not in _DEFORM_ONLY_MODIFIERS and (item.show_viewport or item.show_render)
        ]
        if not active:
            continue
        issues.append(_issue(
            IssueLevel.INFO, "MODIFIERS_EVALUATED_ON_EXPORT",
            f"{len(active)} modifier(s) ({', '.join(item.name for item in active)}) alteram a malha exportada; "
            "o arquivo conterá o resultado avaliado, não a malha original.", fact.name,
        ))
        if fact.is_linked_duplicate or (fact.data_name and fact.data_name in shared):
            issues.append(_issue(
                IssueLevel.WARNING, "MODIFIER_LINKED_DUPLICATE",
                "A malha é compartilhada (duplicata vinculada) e o objeto tem modifiers; aplicá-los exige "
                "Make Single User e cada instância pode exportar um resultado diferente.", fact.name,
            ))
    return issues


def _check_shape_keys(scene: SceneFacts, profile: TargetProfile, options: RuleOptions) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    target = _target_format(profile, options)
    for fact in scene.objects:
        if not _is_mesh(fact):
            continue
        names = fact.shape_key_names
        declared = _count(fact.shape_key_count) or 0
        # ``shape_key_count`` pode incluir a Basis (``len(names)``) ou excluí-la (``len(names) - 1``, como o
        # coletor do Blender grava); só uma divergência além dessas duas convenções é inconsistência real.
        if names and declared and declared not in (len(names), len(names) - 1):
            issues.append(_issue(
                IssueLevel.ERROR, "SHAPE_KEY_COUNT_INCONSISTENT",
                f"shape_key_count={declared}, mas {len(names)} nome(s) de shape key foram coletados "
                f"(a Basis conta na lista de nomes, não em shape_key_count).", fact.name,
            ))
        # ``shape_key_names`` inclui a Basis (chave de referência), que não é uma shape key utilizável: um objeto
        # só com a Basis não perde nada em OBJ nem conflita com modifiers. Sem nomes, vale a contagem declarada.
        total = max(len(names) - 1, 0) if names else declared
        if total == 0:
            continue
        if target == "OBJ":
            issues.append(_issue(
                IssueLevel.WARNING, "SHAPE_KEYS_UNSUPPORTED",
                f"O formato OBJ não armazena shape keys; as {total} chave(s) serão perdidas na exportação.", fact.name,
            ))
        in_betweens = [(name, _IN_BETWEEN.match(name)) for name in names]
        in_betweens = [(name, match) for name, match in in_betweens if match]
        if in_betweens and target != "OBJ":
            issues.append(_issue(
                IssueLevel.WARNING, "SHAPE_KEY_INBETWEEN_UNSUPPORTED",
                f"Shape key(s) in-between ({', '.join(name for name, _ in in_betweens)}) seguem a convenção "
                "'nome@valor', mas os exportadores padrão (FBX, glTF) não gravam in-betweens; elas serão tratadas "
                "como chaves comuns ou ignoradas.", fact.name,
            ))
        known = set(names)
        for name, match in in_betweens:
            if match.group("base") not in known:  # type: ignore[union-attr]
                issues.append(_issue(
                    IssueLevel.WARNING, "SHAPE_KEY_INBETWEEN_ORPHAN",
                    f"A in-between '{name}' não tem a shape key base '{match.group('base')}'.",  # type: ignore[union-attr]
                    fact.name,
                ))
        topology = [
            item.name for item in _modifiers_of(fact)
            if item.type.upper() in _TOPOLOGY_MODIFIERS or item.type.upper() == "UNKNOWN"
            if item.show_viewport or item.show_render
        ]
        if topology:
            suffix = " (glTF desativa as shape keys ao aplicar modifiers)" if target in _GLTF_FORMATS else ""
            issues.append(_issue(
                IssueLevel.WARNING, "SHAPE_KEYS_WITH_MODIFIERS",
                f"O objeto tem {total} shape key(s) e modifier(s) que podem mudar a topologia "
                f"({', '.join(topology)}); as chaves podem ser descartadas ou falhar na exportação{suffix}.",
                fact.name,
            ))
    return issues


# ---------------------------------------------------------------------------
# Topologia (P2-12)
# ---------------------------------------------------------------------------


def _check_topology(scene: SceneFacts, options: RuleOptions) -> list[ValidationIssue]:
    limit = DEFAULT_DEEP_TOPOLOGY_LIMIT if options.deep_topology_limit is None else options.deep_topology_limit
    if limit == 0:
        return []
    issues: list[ValidationIssue] = []
    for fact in scene.objects:
        if not _is_renderable(fact):
            continue
        polygons = _count(fact.polygon_count)
        if polygons is None:
            continue
        if polygons > limit:
            issues.append(_issue(
                IssueLevel.INFO, "TOPOLOGY_ANALYSIS_SKIPPED",
                f"Malha com {polygons} faces excede o limite de análise profunda ({limit}); "
                "razões de topologia não foram avaliadas. Ajuste deep_topology_limit se necessário.", fact.name,
            ))
            continue
        edges, non_manifold = _count(fact.edge_count), _count(fact.non_manifold_edge_count)
        if edges and non_manifold and non_manifold / edges > _NON_MANIFOLD_RATIO:
            issues.append(_issue(
                IssueLevel.WARNING, "TOPOLOGY_NON_MANIFOLD_HIGH",
                f"{non_manifold / edges:.1%} das arestas são non-manifold ({non_manifold}/{edges}); "
                "preencha buracos e remova geometria interna antes de exportar.", fact.name,
            ))
        degenerate = _count(fact.degenerate_face_count)
        if polygons and degenerate and degenerate / polygons > _DEGENERATE_RATIO:
            issues.append(_issue(
                IssueLevel.WARNING, "TOPOLOGY_DEGENERATE_HIGH",
                f"{degenerate / polygons:.1%} das faces são degeneradas ({degenerate}/{polygons}); "
                "use Merge by Distance e Dissolve Degenerate.", fact.name,
            ))
        triangles = _count(fact.triangle_count)
        if polygons and triangles and triangles / polygons > _NGON_AVG_TRIANGLES:
            issues.append(_issue(
                IssueLevel.INFO, "TOPOLOGY_NGONS_LIKELY",
                f"Média de {triangles / polygons:.1f} triângulos por face indica n-gons; "
                "a triangulação do exportador pode produzir sombreamento irregular.", fact.name,
            ))
    return issues


# ---------------------------------------------------------------------------
# Orçamentos (P2-11)
# ---------------------------------------------------------------------------


def _check_budget(scene: SceneFacts, budget: Budget) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for fact in scene.objects:
        if not _is_base_mesh(fact):
            continue
        triangles = _count(fact.triangle_count)
        if budget.max_triangles is not None and triangles is not None and triangles > budget.max_triangles:
            issues.append(_issue(
                IssueLevel.WARNING, "BUDGET_TRIANGLES",
                f"{triangles} triângulos excedem o orçamento de {budget.max_triangles}; decime a malha ou crie LODs.",
                fact.name,
            ))
        materials = _material_count(fact)
        if budget.max_materials is not None and materials is not None and materials > budget.max_materials:
            issues.append(_issue(
                IssueLevel.WARNING, "BUDGET_MATERIALS",
                f"{materials} materiais excedem o orçamento de {budget.max_materials}; cada material soma draw calls. "
                "Combine materiais em atlas.", fact.name,
            ))
        sizes = [uv.texture_size_px for uv in fact.uv_metrics if _count(uv.texture_size_px)]
        if budget.max_texture_size_px is not None and sizes and max(sizes) > budget.max_texture_size_px:
            issues.append(_issue(
                IssueLevel.WARNING, "BUDGET_TEXTURE_SIZE",
                f"Textura de {max(sizes)} px excede o orçamento de {budget.max_texture_size_px} px; reduza a resolução.",
                fact.name,
            ))
    if budget.max_file_size_mb is not None:
        total = sum(
            vertices * _BYTES_PER_VERTEX + triangles * _BYTES_PER_TRIANGLE
            for fact in scene.objects if _is_mesh(fact)
            for vertices, triangles in [(_count(fact.vertex_count), _count(fact.triangle_count))]
            if vertices is not None and triangles is not None
        ) / _BYTES_PER_MB
        if total > budget.max_file_size_mb:
            issues.append(_issue(
                IssueLevel.WARNING, "BUDGET_FILE_SIZE",
                f"A geometria sozinha estima {total:.1f} MB (limite inferior, sem texturas), acima do orçamento de "
                f"{_fmt(budget.max_file_size_mb)} MB.", "<scene>",
            ))
    return issues


# ---------------------------------------------------------------------------
# CAD (P3-7)
# ---------------------------------------------------------------------------


def _check_cad(scene: SceneFacts) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    unit_scale = _number(scene.unit_scale)
    if scene.system.upper() != "METRIC":
        issues.append(_issue(
            IssueLevel.WARNING, "CAD_SCALE",
            f"Sistema de unidades {scene.system!r} em um asset de CAD; converta para METRIC (metros) para "
            "evitar erros de escala na engine.", "<scene>",
        ))
    elif unit_scale is not None and unit_scale > 0 and abs(unit_scale - 1.0) > 1e-6:
        issues.append(_issue(
            IssueLevel.WARNING, "CAD_SCALE",
            f"unit_scale={_fmt(unit_scale)} em um asset de CAD (por exemplo 0.001 para milímetros); "
            "ajuste a escala de importação para que 1 unidade seja 1 metro.", "<scene>",
        ))
    factor = unit_scale if unit_scale is not None and unit_scale > 0 else 1.0
    for fact in scene.objects:
        if not _is_mesh(fact):
            continue
        size = _max_dimension(fact)
        if size is not None and size > 0:
            meters = size * factor
            if meters > CAD_MAX_PLAUSIBLE_SIZE_M:
                issues.append(_issue(
                    IssueLevel.WARNING, "CAD_SCALE",
                    f"A maior dimensão tem {_fmt(round(meters, 3))} m; provável importação em milímetros tratada "
                    "como metros. Confirme a unidade de origem.", fact.name,
                ))
            elif meters < CAD_MIN_PLAUSIBLE_SIZE_M:
                issues.append(_issue(
                    IssueLevel.WARNING, "CAD_SCALE",
                    f"A maior dimensão tem {_fmt(meters)} m; provável importação em metros tratada como "
                    "milímetros. Confirme a unidade de origem.", fact.name,
                ))
        triangles = _count(fact.triangle_count)
        if triangles is not None and triangles > CAD_DENSE_TRIANGLES:
            issues.append(_issue(
                IssueLevel.WARNING, "CAD_MESH_DENSITY",
                f"{triangles} triângulos: malhas tesseladas de CAD costumam ser densas demais; "
                "decime ou refaça a tesselação com tolerância maior.", fact.name,
            ))
    return issues


# ---------------------------------------------------------------------------
# Ponto de entrada
# ---------------------------------------------------------------------------


def check_scene(facts: SceneFacts, profile: TargetProfile, options: RuleOptions) -> list[ValidationIssue]:
    """Aplica as regras de geometria respeitando ``options.enabled_groups``.

    Args:
        facts: Fatos da cena já restritos ao escopo validado (somente leitura).
        profile: Perfil de destino (formato padrão e orçamento herdado).
        options: Opções resolvidas (grupos, orçamento, formato, limites de topologia, CAD).

    Returns:
        Issues em ordem de grupo; a ordenação final é responsabilidade de ``run_rule_modules``.

    Raises:
        BudgetError: A mescla entre o orçamento do perfil e o explícito é inconsistente.
    """
    budget = _effective_budget(profile, options)
    checks: tuple[tuple[str, Callable[[], list[ValidationIssue]]], ...] = (
        (RULE_GROUP_UV, lambda: _check_uv(facts, budget, options)),
        (RULE_GROUP_COLLISION, lambda: _check_collision(facts)),
        (RULE_GROUP_LOD, lambda: _check_lod(facts, budget)),
        (RULE_GROUP_MODIFIERS, lambda: _check_modifiers(facts)),
        (RULE_GROUP_SHAPE_KEYS, lambda: _check_shape_keys(facts, profile, options)),
        (RULE_GROUP_TOPOLOGY, lambda: _check_topology(facts, options)),
        (RULE_GROUP_BUDGET, lambda: _check_budget(facts, budget)),
    )
    issues: list[ValidationIssue] = []
    for group, run in checks:
        if options.is_group_enabled(group):
            issues.extend(run())
    if options.cad_source and options.is_group_enabled(RULE_GROUP_CAD):
        issues.extend(_check_cad(facts))
    return issues
