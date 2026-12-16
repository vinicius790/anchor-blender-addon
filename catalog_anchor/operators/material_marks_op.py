"""Marcação visual de materiais problemáticos (P4-7): frames nos node trees, opcional e reversível.

Propósito
    Destacar no Shader Editor os materiais que a validação reportou (``MATERIAL_*`` e
    ``NODE_GROUP_NOT_EXPORTABLE`` com erro ou aviso, para o alvo glTF), desenhando um frame vermelho em
    volta dos nós do material. A marcação é só visual: não troca valores, texturas nem ligações, e não é
    feita pela validação, apenas pelo operador ``catalog_anchor.mark_problem_materials``.

Reversibilidade
    Cada frame criado recebe a propriedade customizada :data:`MARK_PROPERTY`. Remover as marcas
    (``catalog_anchor.clear_material_marks``) apaga somente esses frames, nunca um frame do usuário.
    Ambos os operadores são ``UNDO``, e a marcação é idempotente: remarcar um material troca as
    marcas antigas por novas em vez de empilhá-las.

Sem ``node_tree`` (material sem nós) não há onde desenhar; é contado e informado, sem falha.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import bpy

from ..core.report import IssueLevel
from ..i18n import tr

#: Propriedade customizada que identifica os frames criados por este módulo.
MARK_PROPERTY = "catalog_anchor_mark"
#: Versão do formato da marca (permite migrar a marcação no futuro).
MARK_VERSION = "1"
#: Cor do frame (RGB, 0 a 1).
FRAME_COLOR = (0.85, 0.2, 0.2)
#: Prefixo do rótulo do frame; o texto completo lista os códigos do problema.
FRAME_LABEL_PREFIX = "Catalog Anchor"
#: Códigos de validação que apontam um material (``path`` = nome do material).
_MATERIAL_PREFIXES = ("MATERIAL_", "NODE_GROUP_NOT_EXPORTABLE")
_PROBLEM_LEVELS = frozenset({IssueLevel.ERROR.value, IssueLevel.WARNING.value})
#: Perfil usado para validar os materiais: as regras de material só rodam para formatos glTF.
_VALIDATION_PROFILE = "godot"
_VALIDATION_FORMAT = "GLB"


def problem_materials(issues: Iterable[Any]) -> dict[str, tuple[str, ...]]:
    """Materiais com problema (``MATERIAL_*`` ou ``NODE_GROUP_NOT_EXPORTABLE``, erro ou aviso) e os códigos.

    A validação grava o nome do material no ``path`` dessas issues; issues de outros tipos e de
    severidade ``info`` são ignoradas.

    Returns:
        ``{nome do material: códigos ordenados}``; vazio se não há problemas.
    """
    found: dict[str, set[str]] = {}
    for issue in issues:
        code = str(getattr(issue, "code", ""))
        path = str(getattr(issue, "path", "") or "")
        level = str(getattr(getattr(issue, "level", None), "value", getattr(issue, "level", "")))
        if not code.startswith(_MATERIAL_PREFIXES) or not path or level not in _PROBLEM_LEVELS:
            continue
        found.setdefault(path, set()).add(code)
    return {name: tuple(sorted(codes)) for name, codes in sorted(found.items())}


def frame_label(codes: Iterable[str]) -> str:
    """Rótulo do frame: prefixo e códigos do problema, em ordem."""
    return tr("Catalog Anchor: {codes}", codes=", ".join(sorted(codes))) if codes else FRAME_LABEL_PREFIX


def _node_tree(material: Any) -> Any | None:
    # ``use_nodes`` é obsoleto no Blender 5; o node tree existe ou não.
    return getattr(material, "node_tree", None)


def _marks(tree: Any) -> list[Any]:
    return [node for node in tree.nodes if node.get(MARK_PROPERTY) is not None]


def remove_marks(tree: Any) -> int:
    """Remove as marcas deste módulo do node tree; devolve quantas foram removidas."""
    marks = _marks(tree)
    for node in marks:
        tree.nodes.remove(node)
    return len(marks)


def add_mark(tree: Any, codes: Iterable[str]) -> Any:
    """Cria um frame vermelho em volta dos nós do node tree (que não estejam em outro frame).

    Os nós não são movidos: o frame só passa a agrupá-los (``parent``), e ``shrink`` ajusta o tamanho.
    """
    frame = tree.nodes.new("NodeFrame")
    frame.label = frame_label(codes)
    frame.label_size = 18
    frame.shrink = True
    frame.use_custom_color = True
    frame.color = FRAME_COLOR
    frame[MARK_PROPERTY] = MARK_VERSION
    for node in tree.nodes:
        if node is not frame and node.parent is None and node.get(MARK_PROPERTY) is None:
            node.parent = frame
    return frame


class CATALOG_OT_mark_problem_materials(bpy.types.Operator):
    bl_idname = "catalog_anchor.mark_problem_materials"
    bl_label = "Mark Problem Materials"
    bl_description = "Desenha frames vermelhos em volta dos nós dos materiais com problemas; reversível e sem alterar valores"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from ..adapters.blender.scene_collector import collect_scene_facts
        from ..application.validation_service import validate
        from ..core.models import RuleOptions
        from ..core.profiles import get_profile

        facts = collect_scene_facts(context)
        report = validate(facts, profile=get_profile(_VALIDATION_PROFILE), options=RuleOptions(export_format=_VALIDATION_FORMAT))
        problems = problem_materials(report.issues)
        if not problems:
            self.report({"INFO"}, tr("Nenhum material com problema para marcar."))
            return {"FINISHED"}
        marked = 0
        without_nodes: list[str] = []
        for name, codes in problems.items():
            material = bpy.data.materials.get(name)
            if material is None:
                continue  # issue apontando um objeto (ex.: MATERIAL_MISSING): não há shader onde marcar
            tree = _node_tree(material)
            if tree is None:
                without_nodes.append(name)
                continue
            remove_marks(tree)
            add_mark(tree, codes)
            marked += 1
        if without_nodes:
            self.report({"WARNING"}, tr("Sem nós para marcar: {names}", names=", ".join(without_nodes)))
        self.report({"INFO"}, tr("Materiais marcados: {count}.", count=marked))
        return {"FINISHED"}


class CATALOG_OT_clear_material_marks(bpy.types.Operator):
    bl_idname = "catalog_anchor.clear_material_marks"
    bl_label = "Clear Material Marks"
    bl_description = "Remove só os frames criados pela marcação de materiais; o restante da cena não muda"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        removed = 0
        for material in bpy.data.materials:
            tree = _node_tree(material)
            if tree is not None:
                removed += remove_marks(tree)
        self.report({"INFO"}, tr("Marcas removidas: {count}.", count=removed))
        return {"FINISHED"}


__all__ = [
    "CATALOG_OT_clear_material_marks", "CATALOG_OT_mark_problem_materials", "FRAME_COLOR", "MARK_PROPERTY",
    "add_mark", "frame_label", "problem_materials", "remove_marks",
]
