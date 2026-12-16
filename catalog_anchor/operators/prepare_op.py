"""Operador de preparação assistida: dry-run por padrão, execução opt-in com undo."""

import json

import bpy

from ..adapters.blender.selection import ModeSwitchError, object_mode_guard
from ..application.assisted_prep import PREP_STEPS, PrepError, apply_preparation, undo_preparation

_STEP_ITEMS = tuple((step, step.replace("_", " ").title(), step) for step in PREP_STEPS)
_LAST_SESSION = None


def reset_session() -> None:
    """Esquece a última sessão (guarda referências a datablocks): chamado ao desregistrar a extensão."""
    global _LAST_SESSION
    _LAST_SESSION = None


def ordered_steps(selected) -> list[str]:
    """Passos escolhidos na ordem canônica de ``PREP_STEPS`` (limpeza de malha antes de origem/chão)."""
    chosen = set(selected)
    return [step for step in PREP_STEPS if step in chosen]


class CATALOG_OT_prepare_assets(bpy.types.Operator):
    bl_idname = "catalog_anchor.prepare_assets"
    bl_label = "Prepare Assets"
    bl_description = "Mostra (dry-run) ou aplica correções assistidas na seleção; a aplicação é opt-in e reversível"
    bl_options = {"REGISTER", "UNDO"}

    steps: bpy.props.EnumProperty(name="Steps", items=_STEP_ITEMS, options={"ENUM_FLAG"}, default={"recalc_normals"})  # type: ignore[valid-type]
    dry_run: bpy.props.BoolProperty(name="Dry Run (preview only)", default=True)  # type: ignore[valid-type]
    # A confirmação é por execução: lembrada entre usos, ela já viria marcada e anularia o opt-in da preparação.
    confirm_apply: bpy.props.BoolProperty(name="I understand this modifies the scene", default=False, options={"SKIP_SAVE"})  # type: ignore[valid-type]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=430)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "steps")
        layout.prop(self, "dry_run")
        row = layout.row()
        row.enabled = not self.dry_run
        row.prop(self, "confirm_apply")

    def execute(self, context):
        global _LAST_SESSION
        names = [obj.name for obj in context.selected_objects]
        if not names:
            self.report({"ERROR"}, "Nenhum objeto selecionado.")
            return {"CANCELLED"}
        if not self.steps:
            self.report({"ERROR"}, "Escolha ao menos um passo de preparação.")
            return {"CANCELLED"}
        if not self.dry_run and not self.confirm_apply:
            self.report({"ERROR"}, "Confirme a modificação da cena ou use o dry-run.")
            return {"CANCELLED"}
        try:
            if self.dry_run:
                session = apply_preparation(names, ordered_steps(self.steps), enabled=bool(self.confirm_apply), dry_run=True, bmesh_module=None)
            else:
                # Em modo de edição os dados de malha ficam no BMesh de edição e seriam sobrescritos
                # ao sair do modo; a preparação roda em modo Objeto e o modo anterior é restaurado.
                with object_mode_guard(context):
                    session = apply_preparation(names, ordered_steps(self.steps), enabled=bool(self.confirm_apply), dry_run=False, bmesh_module=None)
        except (PrepError, ModeSwitchError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        payload = {
            "dry_run": session.dry_run,
            "actions": [
                {"object": a.object_name, "step": a.step, "description": a.description, "applicable": a.applicable, "reason": a.reason}
                for a in session.actions
            ],
            "applied": len(session.applied),
        }
        text = bpy.data.texts.get("CatalogAnchor_LastPrep") or bpy.data.texts.new("CatalogAnchor_LastPrep")
        text.clear()
        text.write(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
        if session.dry_run:
            self.report({"INFO"}, f"Preview: {len(session.actions)} ação(ões). Veja CatalogAnchor_LastPrep.")
        else:
            _LAST_SESSION = session
            self.report({"INFO"}, f"Preparação aplicada: {len(session.applied)} ação(ões). Use Undo Preparation para reverter.")
        return {"FINISHED"}


class CATALOG_OT_undo_preparation(bpy.types.Operator):
    bl_idname = "catalog_anchor.undo_preparation"
    bl_label = "Undo Preparation"
    bl_description = "Reverte a última preparação assistida aplicada"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        global _LAST_SESSION
        if _LAST_SESSION is None or _LAST_SESSION.undone:
            self.report({"ERROR"}, "Não há preparação para reverter.")
            return {"CANCELLED"}
        try:
            with object_mode_guard(context):
                restored = undo_preparation(_LAST_SESSION)
        except ModeSwitchError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        _LAST_SESSION = None
        self.report({"INFO"}, f"Preparação revertida: {restored} objeto(s).")
        return {"FINISHED"}
