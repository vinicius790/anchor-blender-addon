"""P2-10: expansão assistida de node groups para exportação glTF, com dry-run e undo.

Propósito
    O exportador glTF do Blender não grava node groups: o material exportado perde o que está
    dentro do grupo. Esta expansão copia os nós de cada grupo para a árvore do material,
    religa entradas e saídas e preserva os valores padrão dos sockets, de modo que o material
    fica autocontido. Grupos aninhados são expandidos em passes sucessivos.

Contratos
    * :func:`plan_node_group_expansion` (e ``apply(dry_run=True)``) não altera nada: lista os
      grupos de cada material, uma estimativa dos nós a copiar e os tipos de nó sem equivalente
      em glTF (``GLTF_INCOMPATIBLE_NODE_TYPES``), que são copiados mas reportados.
    * A execução real exige ``enabled=True``. Antes de mexer num material, ele é copiado para
      ``<nome>.expand_backup`` (cópia de segurança); :func:`undo_node_group_expansion` troca os
      slots de volta para a cópia e devolve o nome original.
    * Os node groups nunca são alterados; só a árvore do material.
    * Ciclos de grupos são barrados pelo limite :data:`MAX_GROUP_DEPTH`.
    * Limitações conhecidas: animações (fcurves/drivers) em sockets de grupo não são recriadas;
      nós procedurais continuam sem equivalente glTF e precisam de bake.
    * ``bpy`` é injetável; a parte de cálculo de plano usa só a árvore de nós.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..adapters.blender.scene_collector import resolve_bpy
from ..core.rules_data import GLTF_INCOMPATIBLE_NODE_TYPES

logger = logging.getLogger(__name__)

#: Sufixo da cópia de segurança do material antes da expansão (órfã quando não há undo).
MATERIAL_BACKUP_SUFFIX = ".expand_backup"
#: Sufixo do material expandido descartado pelo undo.
MATERIAL_DISCARDED_SUFFIX = ".expand_discarded"
#: Profundidade máxima de grupos aninhados (também barra ciclos).
MAX_GROUP_DEPTH = 8

_GROUP_NODE_TYPE = "GROUP"
_GROUP_INPUT = "NodeGroupInput"
_GROUP_OUTPUT = "NodeGroupOutput"
#: Propriedades que não são copiadas: posição (recalculada), vínculos de quadro, identidade e leitura.
_SKIP_PROPERTIES = frozenset({
    "location", "location_absolute", "parent", "name", "select", "dimensions", "internal_links",
    "inputs", "outputs", "type", "rna_type", "bl_idname", "bl_label", "bl_description", "bl_icon",
    "bl_width_default", "bl_width_min", "bl_width_max", "bl_height_default", "bl_height_min", "bl_height_max",
})


class MaterialExpandError(RuntimeError):
    """Falha acionável na expansão de node groups (opt-in ausente, material inexistente, ciclo ou revertida)."""


@dataclass(frozen=True)
class ExpansionAction:
    """Plano de um material.

    Attributes:
        material_name: Nome do material.
        applicable: ``False`` quando não há grupo a expandir ou o material não existe.
        reason: Motivo do bloqueio (vazio quando aplicável).
        groups: Node groups alcançáveis pelo material (inclui aninhados), em ordem alfabética.
        estimated_nodes: Nós a copiar, estimativa (soma dos nós de cada grupo alcançável).
        blocked_types: Tipos de nó sem equivalente em glTF presentes no material ou nos grupos.
    """

    material_name: str
    applicable: bool
    reason: str = ""
    groups: tuple[str, ...] = ()
    estimated_nodes: int = 0
    blocked_types: tuple[str, ...] = ()


@dataclass
class ExpansionSession:
    """Estado de uma execução de :func:`apply_node_group_expansion`.

    Attributes:
        actions: Plano completo.
        dry_run: ``True`` quando nada foi alterado.
        expanded: Materiais efetivamente expandidos.
        backups: Material original -> nome real da cópia de segurança.
        undone: ``True`` depois de :func:`undo_node_group_expansion`.
    """

    actions: tuple[ExpansionAction, ...]
    dry_run: bool = True
    expanded: list[str] = field(default_factory=list)
    backups: dict[str, str] = field(default_factory=dict)
    undone: bool = False


def _node_tree_of_group(node: Any) -> Any | None:
    if getattr(node, "type", "") != _GROUP_NODE_TYPE:
        return None
    return getattr(node, "node_tree", None)


def _reachable_groups(tree: Any) -> dict[str, Any]:
    """Node groups alcançáveis a partir de ``tree`` (inclusive aninhados), indexados pelo nome."""
    found: dict[str, Any] = {}
    pending = [tree]
    while pending:
        current = pending.pop()
        for node in current.nodes:
            group = _node_tree_of_group(node)
            if group is not None and group.name not in found:
                found[group.name] = group
                pending.append(group)
    return found


def _content_nodes(tree: Any) -> list[Any]:
    """Nós que seriam copiados de um grupo (sem as entradas e saídas do próprio grupo)."""
    return [node for node in tree.nodes if node.bl_idname not in (_GROUP_INPUT, _GROUP_OUTPUT)]


def plan_node_group_expansion(
    material_names: Sequence[str] | None = None,
    *,
    bpy_module: Any | None = None,
) -> tuple[ExpansionAction, ...]:
    """Plano da expansão para os materiais indicados (ou todos os materiais), sem alterar a cena.

    Args:
        material_names: Materiais a considerar; ``None`` considera todos os materiais da cena.
        bpy_module: ``bpy`` injetável.

    Returns:
        Uma :class:`ExpansionAction` por material, na ordem dos nomes.
    """
    bpy_api = resolve_bpy(bpy_module)
    materials = bpy_api.data.materials
    names: Iterable[str] = material_names if material_names is not None else sorted(m.name for m in materials)
    actions: list[ExpansionAction] = []
    for name in dict.fromkeys(names):
        material = materials.get(name)
        if material is None:
            actions.append(ExpansionAction(name, False, "material inexistente"))
            continue
        tree = getattr(material, "node_tree", None)
        if tree is None:
            actions.append(ExpansionAction(name, False, "material sem árvore de nós"))
            continue
        groups = _reachable_groups(tree)
        if not groups:
            actions.append(ExpansionAction(name, False, "sem node groups"))
            continue
        blocked: set[str] = set()
        for source in (tree, *groups.values()):
            blocked.update(str(node.type) for node in source.nodes if str(node.type) in GLTF_INCOMPATIBLE_NODE_TYPES)
        estimate = sum(len(_content_nodes(group)) for group in groups.values())
        actions.append(ExpansionAction(
            material_name=name,
            applicable=True,
            groups=tuple(sorted(groups)),
            estimated_nodes=estimate,
            blocked_types=tuple(sorted(blocked)),
        ))
    return tuple(actions)


def _copy_value(value: Any) -> Any:
    copier = getattr(value, "copy", None)
    return copier() if callable(copier) else value


def _copy_node_settings(source: Any, target: Any) -> None:
    """Copia as propriedades graváveis do nó (modo, operação, imagem, sub-árvore de grupo...)."""
    for prop in source.bl_rna.properties:
        identifier = prop.identifier
        if identifier in _SKIP_PROPERTIES or prop.is_readonly:
            continue
        try:
            setattr(target, identifier, getattr(source, identifier))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            continue  # propriedade específica do tipo que o nó novo não aceita; o padrão prevalece


def _copy_defaults(source: Any, target: Any) -> None:
    """Copia os valores padrão dos sockets não ligados (mesma ordem: mesmo tipo de nó)."""
    for source_socket, target_socket in zip(source.inputs, target.inputs):
        if source_socket.is_linked or not hasattr(source_socket, "default_value"):
            continue
        try:
            target_socket.default_value = _copy_value(source_socket.default_value)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            continue


def _socket_index(collection: Any, socket: Any) -> int:
    pointer = socket.as_pointer()
    for index, candidate in enumerate(collection):
        if candidate.as_pointer() == pointer:
            return index
    raise MaterialExpandError(f"Socket '{socket.name}' não encontrado no nó; a árvore mudou durante a expansão.")


def _expand_group_node(tree: Any, group_node: Any) -> int:
    """Substitui ``group_node`` pelo conteúdo do seu grupo dentro de ``tree``; devolve os nós copiados."""
    inner = group_node.node_tree
    if inner is None:
        raise MaterialExpandError(f"O nó de grupo '{group_node.name}' não tem node group associado.")
    outer_inputs = {socket.identifier: socket for socket in group_node.inputs}
    sources: dict[str, Any] = {}
    for identifier, socket in outer_inputs.items():
        if socket.is_linked and socket.links:
            sources[identifier] = socket.links[0].from_socket
    # Saídas do grupo que alimentam nós de fora, antes de qualquer alteração de links.
    downstream = [
        (link.from_socket.identifier, link.to_socket)
        for link in tree.links if link.from_node.as_pointer() == group_node.as_pointer()
    ]

    copied: dict[str, Any] = {}
    for node in _content_nodes(inner):
        new_node = tree.nodes.new(node.bl_idname)
        _copy_node_settings(node, new_node)
        new_node.location = (group_node.location[0] + node.location[0], group_node.location[1] + node.location[1])
        _copy_defaults(node, new_node)
        copied[node.name] = new_node

    for link in inner.links:
        source_node, target_node = link.from_node, link.to_node
        if target_node.bl_idname == _GROUP_OUTPUT:
            continue  # tratado a partir das ligações externas do grupo, abaixo
        target = copied[target_node.name].inputs[_socket_index(target_node.inputs, link.to_socket)]
        if source_node.bl_idname == _GROUP_INPUT:
            identifier = link.from_socket.identifier
            if identifier in sources:
                tree.links.new(sources[identifier], target)
            else:  # sem ligação externa: vale o valor que o grupo tinha no nó de grupo
                outer = outer_inputs.get(identifier)
                if outer is not None and hasattr(outer, "default_value"):
                    target.default_value = _copy_value(outer.default_value)
            continue
        source = copied[source_node.name].outputs[_socket_index(source_node.outputs, link.from_socket)]
        tree.links.new(source, target)

    for identifier, to_socket in downstream:
        inner_link = next(
            (
                link for link in inner.links
                if link.to_node.bl_idname == _GROUP_OUTPUT and link.to_socket.identifier == identifier
            ),
            None,
        )
        if inner_link is None:
            continue  # saída do grupo sem ligação interna: nada a religar
        origin = inner_link.from_node
        if origin.bl_idname == _GROUP_INPUT:
            source = sources.get(inner_link.from_socket.identifier)
            if source is None:
                continue  # entrada passada direto para a saída sem ligação externa: o valor padrão não é religado
        else:
            source = copied[origin.name].outputs[_socket_index(origin.outputs, inner_link.from_socket)]
        tree.links.new(source, to_socket)

    tree.nodes.remove(group_node)
    return len(copied)


def _expand_material(material: Any, max_depth: int) -> int:
    """Expande todos os grupos da árvore do material, em passes, até não restar nenhum; devolve nós copiados."""
    tree = material.node_tree
    total = 0
    for _ in range(max_depth):
        groups = [node for node in tree.nodes if _node_tree_of_group(node) is not None]
        if not groups:
            return total
        for group_node in groups:
            total += _expand_group_node(tree, group_node)
    raise MaterialExpandError(
        f"Grupos aninhados ainda presentes em '{material.name}' após {max_depth} passes; verifique ciclos de node groups."
    )


def apply_node_group_expansion(
    material_names: Sequence[str] | None = None,
    *,
    enabled: bool = False,
    dry_run: bool = True,
    max_depth: int = MAX_GROUP_DEPTH,
    bpy_module: Any | None = None,
) -> ExpansionSession:
    """Planeja ou expande os node groups dos materiais indicados.

    Args:
        material_names: Materiais a expandir; ``None`` considera todos.
        enabled: Opt-in explícito; sem ele a execução real é recusada.
        dry_run: ``True`` (padrão) só devolve o plano.
        max_depth: Profundidade máxima de grupos aninhados.
        bpy_module: ``bpy`` injetável.

    Returns:
        :class:`ExpansionSession`; use :func:`undo_node_group_expansion` para reverter.

    Raises:
        MaterialExpandError: Sem opt-in, profundidade inválida, ou expansão revertida após falha.
    """
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
        raise MaterialExpandError(f"max_depth deve ser um inteiro positivo; recebido: {max_depth!r}.")
    actions = plan_node_group_expansion(material_names, bpy_module=bpy_module)
    session = ExpansionSession(actions=actions, dry_run=dry_run)
    if dry_run:
        return session
    if not enabled:
        raise MaterialExpandError("A expansão de node groups é opt-in: passe enabled=True (ou dry_run=True para ver o plano).")
    bpy_api = resolve_bpy(bpy_module)
    undo_push = getattr(getattr(bpy_api.ops, "ed", None), "undo_push", None)
    if callable(undo_push):
        undo_push(message="Catalog Anchor: expansão de node groups")
    try:
        for action in session.actions:
            if not action.applicable:
                continue
            material = bpy_api.data.materials[action.material_name]
            backup = material.copy()
            backup.name = f"{action.material_name}{MATERIAL_BACKUP_SUFFIX}"
            session.backups[action.material_name] = str(backup.name)
            _expand_material(material, max_depth)
            session.expanded.append(action.material_name)
    except Exception as exc:
        undo_node_group_expansion(session, bpy_module=bpy_api)
        raise MaterialExpandError(f"Expansão de node groups falhou e foi revertida: {exc}") from exc
    return session


def undo_node_group_expansion(session: ExpansionSession, *, bpy_module: Any | None = None) -> int:
    """Devolve cada material expandido à sua cópia de segurança; retorna quantos foram restaurados."""
    if session.undone:
        return 0
    bpy_api = resolve_bpy(bpy_module)
    materials = bpy_api.data.materials
    restored = 0
    for name, backup_name in reversed(list(session.backups.items())):
        backup = materials.get(backup_name)
        original = materials.get(name)
        if backup is None:
            logger.warning("Cópia de segurança de '%s' não existe mais; undo ignorado.", name)
            continue
        for obj in bpy_api.data.objects:
            for slot in obj.material_slots:
                if original is not None and slot.material == original:
                    slot.material = backup
        for mesh in bpy_api.data.meshes:
            for index, material in enumerate(mesh.materials):
                if original is not None and material == original:
                    mesh.materials[index] = backup
        if original is not None:
            original.name = f"{name}{MATERIAL_DISCARDED_SUFFIX}"  # libera o nome para a cópia assumi-lo
            if original.users == 0:
                materials.remove(original)
        backup.name = name
        restored += 1
    session.undone = True
    return restored


__all__ = [
    "MATERIAL_BACKUP_SUFFIX", "MAX_GROUP_DEPTH", "ExpansionAction", "ExpansionSession", "MaterialExpandError",
    "apply_node_group_expansion", "plan_node_group_expansion", "undo_node_group_expansion",
]
