"""P2-16/P4-4: preparação assistida opt-in, com dry-run, preview e undo.

Nunca é chamada pela validação. Cada execução exige ``enabled=True`` (opt-in explícito),
cria um ponto de undo do Blender e guarda um :class:`PrepSession` com backups (cópia dos
dados da malha e transformações) para reverter via :func:`undo_preparation`, mesmo sem o
undo global. ``bpy``/``bmesh`` são injetáveis.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..adapters.blender.scene_collector import resolve_bpy

logger = logging.getLogger(__name__)

STEP_MERGE_BY_DISTANCE = "merge_by_distance"
STEP_REMOVE_LOOSE = "remove_loose"
STEP_RECALC_NORMALS = "recalc_normals"
STEP_REMOVE_EMPTY_SLOTS = "remove_empty_slots"
STEP_SMOOTH_BY_ANGLE = "smooth_by_angle"
STEP_ORIGIN_TO_GEOMETRY = "origin_to_geometry"
STEP_GROUND_Z0 = "ground_z0"
STEP_APPLY_TRANSFORMS = "apply_transforms"
PREP_STEPS: tuple[str, ...] = (
    STEP_MERGE_BY_DISTANCE, STEP_REMOVE_LOOSE, STEP_RECALC_NORMALS, STEP_REMOVE_EMPTY_SLOTS,
    STEP_SMOOTH_BY_ANGLE, STEP_ORIGIN_TO_GEOMETRY, STEP_GROUND_Z0, STEP_APPLY_TRANSFORMS,
)
_BMESH_STEPS = frozenset({STEP_MERGE_BY_DISTANCE, STEP_REMOVE_LOOSE, STEP_RECALC_NORMALS})
#: Sufixos de nome: backup da malha (órfão enquanto não há undo) e malha editada descartada pelo undo.
BACKUP_SUFFIX = ".prep_backup"
DISCARDED_SUFFIX = ".prep_discarded"
#: Passos que alteram o datablock da malha (e, portanto, todos os objetos que o compartilham).
_DATA_STEPS = frozenset(PREP_STEPS) - {STEP_GROUND_Z0}
_DESCRIPTIONS = {
    STEP_MERGE_BY_DISTANCE: "Mesclar vértices por distância",
    STEP_REMOVE_LOOSE: "Remover geometria solta",
    STEP_RECALC_NORMALS: "Recalcular normais para fora",
    STEP_REMOVE_EMPTY_SLOTS: "Remover slots de material vazios",
    STEP_SMOOTH_BY_ANGLE: "Suavizar por ângulo",
    STEP_ORIGIN_TO_GEOMETRY: "Origem para a geometria",
    STEP_GROUND_Z0: "Apoiar o objeto no chão (Z=0)",
    STEP_APPLY_TRANSFORMS: "Aplicar transformações",
}


class PrepError(RuntimeError):
    """Falha acionável da preparação assistida."""


@dataclass(frozen=True)
class PrepOptions:
    """Parâmetros da preparação.

    Attributes:
        merge_distance: Distância de ``merge_by_distance`` (unidades da cena).
        smooth_angle_deg: Ângulo de ``smooth_by_angle``.
    """

    merge_distance: float = 1e-4
    smooth_angle_deg: float = 30.0


@dataclass(frozen=True)
class PrepAction:
    """Ação planejada (preview) para um objeto."""

    object_name: str
    step: str
    description: str
    applicable: bool = True
    reason: str = ""


@dataclass
class PrepSession:
    """Estado reversível de uma execução (``applied`` vazio em dry-run)."""

    actions: tuple[PrepAction, ...] = ()
    dry_run: bool = True
    applied: list[PrepAction] = field(default_factory=list)
    _backups: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    undone: bool = False


def _validate_steps(steps: Sequence[str]) -> tuple[str, ...]:
    unknown = [s for s in steps if s not in PREP_STEPS]
    if unknown:
        raise PrepError(f"Passos desconhecidos: {', '.join(unknown)}. Válidos: {', '.join(PREP_STEPS)}.")
    return tuple(dict.fromkeys(steps))


def _is_shared_data(obj: Any) -> bool:
    """``True`` quando os dados do objeto são usados por mais de um objeto (ignorando o fake user)."""
    data = getattr(obj, "data", None)
    if data is None:
        return False
    users = int(getattr(data, "users", 1)) - (1 if getattr(data, "use_fake_user", False) else 0)
    return users > 1


def _selection_blocker(bpy_api: Any, obj: Any) -> str:
    """Motivo pelo qual ``select_set(True)`` seria ignorado em ``obj`` ('' quando o objeto pode ser selecionado).

    Os operadores de transformação/origem/sombreamento agem sobre a *seleção*; o Blender ignora em
    silêncio a seleção de objetos ocultos, bloqueados ou fora do View Layer, e a preparação seria
    registrada como aplicada sem ter feito nada.
    """
    view_layer = getattr(getattr(bpy_api, "context", None), "view_layer", None)
    lookup = getattr(getattr(view_layer, "objects", None), "get", None)
    if callable(lookup) and lookup(obj.name) is None:
        return "fora do View Layer ativo (Collection excluída)"
    if getattr(obj, "hide_select", False):
        return "seleção desativada (seta de seleção): libere o objeto antes"
    hidden_reason = "oculto no viewport (olho ou monitor): mostre o objeto antes"
    if getattr(obj, "hide_viewport", False):
        return hidden_reason
    hide_get, visible_get = getattr(obj, "hide_get", None), getattr(obj, "visible_get", None)
    try:
        if (callable(hide_get) and hide_get()) or (callable(visible_get) and not visible_get()):
            return hidden_reason
    except RuntimeError:  # objeto fora do View Layer
        return hidden_reason
    return ""


def plan_preparation(bpy_module: Any | None, object_names: Sequence[str], steps: Sequence[str]) -> tuple[PrepAction, ...]:
    """Preview puro: lista o que seria feito, sem alterar nada."""
    bpy_api = resolve_bpy(bpy_module)
    chosen = _validate_steps(steps)
    actions: list[PrepAction] = []
    for name in object_names:
        obj = bpy_api.data.objects.get(name)
        blocker = _selection_blocker(bpy_api, obj) if obj is not None else ""
        for step in chosen:
            if obj is None:
                actions.append(PrepAction(name, step, _DESCRIPTIONS[step], False, "objeto inexistente"))
            elif blocker:
                actions.append(PrepAction(name, step, _DESCRIPTIONS[step], False, blocker))
            elif step != STEP_APPLY_TRANSFORMS and obj.type != "MESH":
                actions.append(PrepAction(name, step, _DESCRIPTIONS[step], False, "apenas malhas"))
            elif step == STEP_REMOVE_EMPTY_SLOTS and not any(s.material is None for s in obj.material_slots):
                actions.append(PrepAction(name, step, _DESCRIPTIONS[step], False, "sem slots vazios"))
            elif step in _DATA_STEPS and _is_shared_data(obj):
                # Editar a malha compartilhada alteraria outros objetos, e o undo (por objeto) não os
                # restauraria; transform_apply/origin_set também recusam dados com vários usuários.
                actions.append(PrepAction(name, step, _DESCRIPTIONS[step], False, "malha compartilhada (linked duplicate): torne-a única antes"))
            else:
                actions.append(PrepAction(name, step, _DESCRIPTIONS[step]))
    return tuple(actions)


def _run_bmesh(bmesh_api: Any, mesh: Any, step: str, options: PrepOptions) -> None:
    bm = bmesh_api.new()
    try:
        bm.from_mesh(mesh)
        if step == STEP_MERGE_BY_DISTANCE:
            bmesh_api.ops.remove_doubles(bm, verts=list(bm.verts), dist=options.merge_distance)
        elif step == STEP_REMOVE_LOOSE:
            if bm.faces:  # malhas só de arestas (cabos, wireframes) são conteúdo, não resíduo
                loose_edges = [e for e in bm.edges if not e.link_faces]
                if loose_edges:
                    bmesh_api.ops.delete(bm, geom=loose_edges, context="EDGES")
            loose = [v for v in bm.verts if not v.link_edges]
            bmesh_api.ops.delete(bm, geom=loose, context="VERTS")
        else:
            bmesh_api.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.to_mesh(mesh)
        mesh.update()
    finally:
        bm.free()


def _refresh_depsgraph(bpy_api: Any) -> None:
    update = getattr(getattr(getattr(bpy_api, "context", None), "view_layer", None), "update", None)
    if callable(update):
        update()


def _apply_step(bpy_api: Any, bmesh_api: Any | None, obj: Any, step: str, options: PrepOptions) -> None:
    if step in _BMESH_STEPS:
        _run_bmesh(bmesh_api, obj.data, step, options)
    elif step == STEP_REMOVE_EMPTY_SLOTS:
        for index in range(len(obj.material_slots) - 1, -1, -1):
            if obj.material_slots[index].material is None:
                obj.data.materials.pop(index=index)
    elif step == STEP_GROUND_Z0:
        _refresh_depsgraph(bpy_api)  # passos anteriores (origem, transformações) deixam matrix_world defasada
        row = obj.matrix_world[2]
        low = min(sum(float(row[j]) * float(c[j]) for j in range(3)) + float(row[3]) for c in obj.bound_box)
        obj.location = (obj.location[0], obj.location[1], float(obj.location[2]) - low)
    else:
        ops = bpy_api.ops.object
        if step == STEP_SMOOTH_BY_ANGLE:
            ops.shade_smooth_by_angle(angle=math.radians(options.smooth_angle_deg))
        elif step == STEP_ORIGIN_TO_GEOMETRY:
            ops.origin_set(type="ORIGIN_GEOMETRY", center="MEDIAN")
        else:
            ops.transform_apply(location=True, rotation=True, scale=True)


def _backup(obj: Any) -> dict[str, Any]:
    mesh = obj.data if obj.type == "MESH" else None
    data = None
    if mesh is not None:
        data = mesh.copy()
        data.name = f"{mesh.name}{BACKUP_SUFFIX}"  # órfãos de backup ficam identificáveis na lista de malhas
    return {
        "data": data,
        "original_data": mesh,
        "original_name": mesh.name if mesh is not None else "",
        "location": tuple(obj.location),
        "rotation": tuple(obj.rotation_euler),
        # transform_apply zera também quaternion/axis-angle; sem estes backups o undo de um objeto em
        # rotation_mode QUATERNION/AXIS_ANGLE devolveria a escala e perderia a rotação.
        "rotation_extra": {
            name: tuple(getattr(obj, name)) for name in ("rotation_quaternion", "rotation_axis_angle") if hasattr(obj, name)
        },
        "scale": tuple(obj.scale),
        # origin_set/transform_apply compensam os filhos diretos (parent inverse e transform local); sem
        # restaurá-los, o undo do pai deslocaria sockets e helpers no mundo.
        "children": tuple(
            (child.name, child.matrix_parent_inverse.copy(), tuple(child.location),
             tuple(child.rotation_euler), tuple(child.scale))
            for child in getattr(obj, "children", ())
        ),
    }


def _restore_mesh(bpy_api: Any, obj: Any, backup: dict[str, Any]) -> None:
    """Troca a malha do objeto pelo backup devolvendo o nome original e descartando a malha editada."""
    restored = backup["data"]
    current = obj.data
    if current == restored:
        return
    original_name = backup.get("original_name") or ""
    if original_name:
        current.name = f"{original_name}{DISCARDED_SUFFIX}"  # libera o nome para o backup assumi-lo
        restored.name = original_name
    obj.data = restored
    if getattr(current, "users", 1) == 0:
        bpy_api.data.meshes.remove(current)


def apply_preparation(
    object_names: Sequence[str],
    steps: Sequence[str],
    *,
    enabled: bool = False,
    dry_run: bool = True,
    options: PrepOptions | None = None,
    bpy_module: Any | None = None,
    bmesh_module: Any | None = None,
) -> PrepSession:
    """Planeja ou executa a preparação assistida.

    Args:
        object_names: Objetos a preparar.
        steps: Passos de :data:`PREP_STEPS` (ordem preservada, sem repetição).
        enabled: Opt-in explícito; sem ele a execução real é recusada.
        dry_run: ``True`` (padrão) apenas devolve o preview, sem tocar na cena.
        options: Parâmetros dos passos.
        bpy_module: ``bpy`` injetável.
        bmesh_module: ``bmesh`` injetável (passos de malha).

    Returns:
        :class:`PrepSession`; use :func:`undo_preparation` para reverter.

    Raises:
        PrepError: Sem opt-in em execução real, passos inválidos, ou ``bmesh`` ausente.
    """
    bpy_api = resolve_bpy(bpy_module)
    actions = plan_preparation(bpy_api, object_names, steps)
    session = PrepSession(actions=actions, dry_run=dry_run)
    if dry_run:
        return session
    if not enabled:
        raise PrepError("A preparação assistida é opt-in: passe enabled=True (ou use dry_run=True para ver o preview).")
    opts = options or PrepOptions()
    bmesh_api = bmesh_module
    if bmesh_api is None and any(a.step in _BMESH_STEPS for a in actions):
        try:
            import bmesh as bmesh_api  # type: ignore[import-not-found,no-redef]
        except ImportError as exc:
            raise PrepError("Os passos de malha exigem bmesh (execute no Blender) ou 'bmesh_module'.") from exc
    bpy_api.ops.ed.undo_push(message="Catalog Anchor: preparação assistida")
    view_layer = bpy_api.context.view_layer
    selection = tuple(o.name for o in view_layer.objects if o.select_get())
    active = view_layer.objects.active
    try:
        for name in dict.fromkeys(a.object_name for a in actions if a.applicable):
            obj = bpy_api.data.objects[name]
            session._backups[name] = _backup(obj)
            for o in view_layer.objects:
                o.select_set(o.name == name)
            view_layer.objects.active = obj
            if not obj.select_get():  # select_set(True) é ignorado em silêncio e os operadores não agiriam em nada
                raise PrepError(f"O objeto '{name}' não pôde ser selecionado (oculto, bloqueado ou fora do View Layer).")
            for action in (a for a in actions if a.object_name == name and a.applicable):
                _apply_step(bpy_api, bmesh_api, obj, action.step, opts)
                session.applied.append(action)
    except Exception as exc:
        undo_preparation(session, bpy_module=bpy_api)
        raise PrepError(f"Preparação falhou e foi revertida: {exc}") from exc
    finally:
        for o in view_layer.objects:
            o.select_set(o.name in selection)
        view_layer.objects.active = active
    return session


def undo_preparation(session: PrepSession, *, bpy_module: Any | None = None) -> int:
    """Reverte dados de malha e transformações; retorna quantos objetos foram restaurados."""
    if session.undone:
        return 0
    bpy_api = resolve_bpy(bpy_module)
    restored = 0
    for name, backup in session._backups.items():
        obj = bpy_api.data.objects.get(name)
        if obj is None:
            logger.warning("Objeto '%s' não existe mais; undo ignorado.", name)
            continue
        try:
            if backup["data"] is not None:
                _restore_mesh(bpy_api, obj, backup)
        except (ReferenceError, RuntimeError, TypeError) as exc:
            # O undo global do Blender invalida o backup da malha (ReferenceError); as transformações
            # ainda podem ser restauradas, a malha não.
            logger.warning("Malha de '%s' não restaurada (backup invalidado): %s", name, exc)
        obj.location, obj.rotation_euler, obj.scale = backup["location"], backup["rotation"], backup["scale"]
        for attribute, value in backup.get("rotation_extra", {}).items():
            setattr(obj, attribute, value)
        for child_name, inverse, location, rotation, scale in backup.get("children", ()):
            child = bpy_api.data.objects.get(child_name)
            if child is not None:
                child.matrix_parent_inverse = inverse
                child.location, child.rotation_euler, child.scale = location, rotation, scale
        restored += 1
    session.undone = True
    return restored


__all__ = [
    "PREP_STEPS", "PrepAction", "PrepError", "PrepOptions", "PrepSession",
    "apply_preparation", "plan_preparation", "undo_preparation",
]
