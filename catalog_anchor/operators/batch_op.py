"""Lote com progresso (P4-1): subprocesso Blender sobre cópia da cena, modal, cancelamento e nova tentativa.

Fluxo
    1. ``catalog_anchor.batch_export_start`` (diálogo) salva uma **cópia** da cena com
       ``save_as_mainfile(copy=True)``, grava a especificação e inicia o subprocesso
       (:mod:`batch_worker`). A cena aberta não é exportada nem alterada pelo subprocesso.
    2. ``catalog_anchor.batch_export_monitor`` é um operador modal: a cada batida de timer lê os
       eventos do subprocesso, atualiza a barra de progresso e a barra de status, e ao fim grava
       ``CatalogAnchor_LastBatchExport``, avisa o resultado (opt-in) e lembra as Collections a repetir.
    3. ESC, ``catalog_anchor.batch_export_cancel`` ou fechar o Blender encerram o subprocesso;
       as Collections já exportadas permanecem e as demais ficam ``cancelled``.
    4. ``catalog_anchor.batch_export_retry`` repete só as Collections que falharam ou foram canceladas.

Somente um lote roda por vez. O estado do lote é mantido em memória do processo (não em arquivo),
e o diretório temporário do lote é removido ao final, exceto quando o subprocesso falhou (o log fica
disponível em ``worker_log`` do payload).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import bpy

from ..adapters.blender.selection import object_mode_guard
from ..application.batch_service import BatchJobSpec, BatchSettings, BatchSpecError, BatchTracker, BatchUnit, UnitState, parse_status_line, worker_command, write_spec
from ..application.integration import IntegrationError, ui_choices
from ..application.notify import NOTIFY_MODES, MODE_NONE, finish_notice, wants_sound, wants_toast
from ..core.paths import unique_sanitized_basenames
from ..i18n import tr
from .export_settings import batch_settings_from_operator, draw_integration, output_directory, write_text_block
from .feedback import play_chime, show_toast

LOGGER = logging.getLogger(__name__)

#: Script que o subprocesso executa (ao lado deste módulo).
WORKER_SCRIPT = Path(__file__).with_name("batch_worker.py")
#: Intervalo do timer do monitor, em segundos.
POLL_SECONDS = 0.2
#: Tempo dado ao subprocesso para encerrar após ``terminate`` antes de ``kill``.
TERMINATE_GRACE_SECONDS = 5.0
#: Escala do ``progress_begin``/``progress_update`` da barra do Blender.
PROGRESS_SCALE = 1000
WORKER_LOG_NAME = "worker.log"
STATUS_NAME = "status.jsonl"
COPY_NAME = "scene_copy.blend"
SPEC_NAME = "spec.json"

_NOTIFY_ITEMS = (
    ("NONE", "None", "Nenhum aviso ao fim (padrão)"),
    ("TOAST", "Toast", "Popup breve ao fim do lote"),
    ("SOUND", "Sound", "Som curto ao fim do lote"),
    ("BOTH", "Toast and Sound", "Popup e som ao fim do lote"),
)
_REPORT_LEVELS = frozenset({"INFO", "WARNING", "ERROR"})
_CHOICES = ui_choices()
_PRESET_ITEMS = (("NONE", "Default", "Sem preset de configuração"), *((name.upper(), name, name) for name in _CHOICES["presets"]))
_EXPORTER_ITEMS = (("AUTO", "Automatic", "Escolhe pelo formato"), *((name.upper(), name, name) for name in _CHOICES["exporters"]))


class BatchStartError(RuntimeError):
    """Falha ao iniciar o lote; a mensagem diz o que fazer."""


@dataclass
class BatchJob:
    """Um lote em andamento: subprocesso, estado observado e diretório temporário.

    Attributes:
        tracker: Estado de cada Collection.
        settings: Opções usadas (reaproveitadas na nova tentativa).
        output_dir: Pasta absoluta de saída.
        source_blend: Caminho do .blend original (proveniência).
        work_dir: Diretório temporário do lote (cópia, especificação, status e log).
        process: Subprocesso Blender.
        notify_mode: Aviso ao fim (``NONE``, ``TOAST``, ``SOUND`` ou ``BOTH``).
    """

    tracker: BatchTracker
    settings: BatchSettings
    output_dir: str
    source_blend: str
    work_dir: Path
    process: subprocess.Popen
    log_handle: Any
    notify_mode: str = MODE_NONE
    exit_code: int | None = None
    ended: bool = False
    cancel_requested: bool = False
    _offset: int = 0
    _terminate_started: float = field(default=0.0)

    @property
    def status_path(self) -> Path:
        return self.work_dir / STATUS_NAME

    @property
    def worker_log(self) -> Path:
        return self.work_dir / WORKER_LOG_NAME

    def poll(self) -> bool:
        """Lê os eventos novos. Devolve ``True`` quando o subprocesso terminou e o estado é final."""
        if self.ended:
            return True
        self._read_events()
        code = self.process.poll()
        if code is None:
            if self.cancel_requested and time.monotonic() - self._terminate_started > TERMINATE_GRACE_SECONDS:
                self.process.kill()
            return False
        self.exit_code = code
        self._read_events()
        self.ended = True
        if not self.tracker.finished:
            if self.cancel_requested:
                self.tracker.mark_unfinished(UnitState.CANCELLED, tr("Cancelado pelo usuário."))
            else:
                self.tracker.fatal = self.tracker.fatal or tr(
                    "O subprocesso do lote encerrou com código {code} antes de concluir.", code=code,
                )
                self.tracker.mark_unfinished(UnitState.FAILED, tr("Subprocesso encerrou antes desta Collection."))
        self._close_log()
        return True

    def request_cancel(self) -> None:
        """Pede o cancelamento: encerra o subprocesso; o próximo ``poll`` fecha o estado."""
        if self.ended or self.cancel_requested:
            return
        self.cancel_requested = True
        self._terminate_started = time.monotonic()
        if self.process.poll() is None:
            self.process.terminate()

    def finish(self) -> dict[str, Any]:
        """Payload final do lote e limpeza do diretório temporário.

        Mantém o log (e remove só a cópia da cena) quando o subprocesso falhou, para diagnóstico.
        """
        payload = self.tracker.payload(self.settings.target)
        payload["output_dir"] = self.output_dir
        payload["exit_code"] = self.exit_code
        self._close_log()
        failed_worker = bool(self.tracker.fatal) or (self.exit_code not in (0, None) and not self.cancel_requested)
        if failed_worker:
            (self.work_dir / COPY_NAME).unlink(missing_ok=True)
            payload["worker_log"] = str(self.worker_log)
        else:
            shutil.rmtree(self.work_dir, ignore_errors=True)
            payload["worker_log"] = ""
        return payload

    def _read_events(self) -> None:
        if not self.status_path.exists():
            return
        with self.status_path.open("rb") as handle:
            handle.seek(self._offset)
            chunk = handle.read()
        last_newline = chunk.rfind(b"\n")
        if last_newline < 0:
            return  # linha ainda incompleta: espera a próxima leitura
        complete = chunk[: last_newline + 1]
        self._offset += len(complete)
        for raw in complete.splitlines():
            event = parse_status_line(raw.decode("utf-8", errors="replace"))
            if event is not None:
                self.tracker.apply(event)

    def _close_log(self) -> None:
        if self.log_handle is not None and not self.log_handle.closed:
            self.log_handle.close()


def _popen_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _worker_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # o worker não deve gravar __pycache__ no add-on
    return env


def start_batch(
    context: Any,
    *,
    settings: BatchSettings,
    output_dir: str,
    names: tuple[str, ...] | None = None,
    notify_mode: str = MODE_NONE,
) -> BatchJob:
    """Copia a cena, grava a especificação e inicia o subprocesso do lote.

    Args:
        context: Contexto Blender (usado para copiar a cena e ler as Collections).
        settings: Opções do lote.
        output_dir: Pasta absoluta de saída.
        names: Collections a exportar (``None``: todas as de primeiro nível, na ordem da cena).
        notify_mode: Aviso ao fim (``NONE`` por padrão).

    Raises:
        BatchStartError: Lote já em andamento, cena sem Collections, Collection inexistente, falha
            ao copiar a cena ou ao iniciar o Blender em subprocesso.
    """
    if active_job() is not None:
        raise BatchStartError(tr("Já existe um lote em andamento; cancele-o ou aguarde o fim."))
    root_names = [collection.name for collection in context.scene.collection.children]
    if not root_names:
        raise BatchStartError(tr("A cena não possui Collections de primeiro nível para exportar."))
    if notify_mode not in NOTIFY_MODES:
        raise BatchStartError(tr("Modo de aviso inválido: {mode}.", mode=notify_mode))
    basenames = dict(zip(root_names, unique_sanitized_basenames(root_names)))
    selected = tuple(names) if names else tuple(root_names)
    missing = [name for name in selected if name not in basenames]
    if missing:
        raise BatchStartError(tr("Collection não encontrada na cena: {names}.", names=", ".join(missing)))

    work_dir = Path(tempfile.mkdtemp(prefix="catanch_batch_"))
    log_handle = None
    try:
        copy_path = work_dir / COPY_NAME
        with object_mode_guard(context):
            bpy.ops.wm.save_as_mainfile(filepath=str(copy_path), copy=True, check_existing=False)
        spec = BatchJobSpec(
            copy_path=str(copy_path),
            source_blend=bpy.data.filepath,
            output_dir=output_dir,
            status_path=str(work_dir / STATUS_NAME),
            units=tuple(BatchUnit(collection=name, basename=basenames[name]) for name in selected),
            settings=settings,
        )
        spec_path = write_spec(work_dir / SPEC_NAME, spec)
        command = worker_command(bpy.app.binary_path, str(WORKER_SCRIPT), str(copy_path), str(spec_path))
        log_handle = (work_dir / WORKER_LOG_NAME).open("w", encoding="utf-8")
        process = subprocess.Popen(
            command, stdout=log_handle, stderr=subprocess.STDOUT, cwd=str(work_dir), env=_worker_env(), **_popen_kwargs(),
        )
    except Exception as exc:  # qualquer falha (cópia, especificação, subprocesso) não pode deixar temporários para trás
        if log_handle is not None:
            log_handle.close()
        shutil.rmtree(work_dir, ignore_errors=True)
        raise BatchStartError(tr("Não foi possível iniciar o lote: {reason}", reason=str(exc))) from exc
    return BatchJob(
        tracker=BatchTracker(units=selected),
        settings=settings,
        output_dir=output_dir,
        source_blend=spec.source_blend,
        work_dir=work_dir,
        process=process,
        log_handle=log_handle,
        notify_mode=notify_mode,
    )


# --------------------------------------------------------------------------- estado do módulo

@dataclass(frozen=True)
class LastBatch:
    """O que a nova tentativa precisa: Collections a repetir e as opções do lote anterior."""

    retry_names: tuple[str, ...]
    settings: BatchSettings
    output_dir: str
    notify_mode: str


_ACTIVE: BatchJob | None = None
_LAST: LastBatch | None = None


def active_job() -> BatchJob | None:
    """Lote em andamento, se houver."""
    return _ACTIVE


def last_batch() -> LastBatch | None:
    """Último lote concluído que deixou Collections para repetir (``None`` se não houver)."""
    return _LAST


def _set_active(job: BatchJob | None) -> None:
    global _ACTIVE
    _ACTIVE = job


def _remember(job: BatchJob, payload: dict[str, Any]) -> None:
    global _LAST
    retry = tuple(payload.get("retry_candidates", ()))
    _LAST = LastBatch(retry_names=retry, settings=job.settings, output_dir=job.output_dir, notify_mode=job.notify_mode) if retry else None


def _redraw(context: Any) -> None:
    screen = getattr(context, "screen", None)
    for area in getattr(screen, "areas", ()):
        area.tag_redraw()


def _report_progress(context: Any, job: BatchJob) -> None:
    tracker = job.tracker
    window_manager = context.window_manager
    window_manager.progress_update(int(tracker.fraction * PROGRESS_SCALE))
    current = tracker.current or "…"
    workspace = getattr(context, "workspace", None)
    if workspace is not None:
        workspace.status_text_set(tr("Batch running: {done}/{total} — {current}", done=tracker.completed, total=tracker.total, current=current))
    _redraw(context)


def _announce(operator: Any, context: Any, job: BatchJob, payload: dict[str, Any]) -> None:
    notice = finish_notice(
        payload["outcome"],
        total=payload["collections_total"],
        succeeded=payload["succeeded"],
        skipped=len(payload["skipped"]),
        cancelled=payload["cancelled"],
        locale=job.settings.locale,
    )
    level = notice.level if notice.level in _REPORT_LEVELS else "INFO"
    operator.report({level}, notice.text)
    if job.tracker.fatal:
        operator.report({"ERROR"}, tr("Subprocesso do lote falhou: {detail}", detail=job.tracker.fatal))
    if wants_toast(job.notify_mode):
        show_toast(context, notice.text, level)
    if wants_sound(job.notify_mode):
        play_chime(notice.success)


# --------------------------------------------------------------------------- operadores

class CATALOG_OT_batch_export_start(bpy.types.Operator):
    bl_idname = "catalog_anchor.batch_export_start"
    bl_label = "Batch Export with Progress"
    bl_description = "Exporta as Collections em subprocesso sobre uma cópia da cena, com progresso, cancelamento e nova tentativa"
    bl_options = {"REGISTER"}

    target: bpy.props.EnumProperty(name="Target", items=(("GODOT", "Godot", "GLB + manifesto"), ("UNITY", "Unity", "FBX"), ("UNREAL", "Unreal Engine", "FBX"), ("WEB", "Web", "GLB + manifesto")), default="GODOT")  # type: ignore[valid-type]
    export_format: bpy.props.EnumProperty(name="Format", items=(("AUTO", "Automatic", "Formato padrão do perfil"), ("FBX", "FBX", "Formato FBX"), ("GLB", "GLB", "glTF binário autocontido"), ("GLTF", "glTF Separate", "glTF JSON com recursos externos")), default="AUTO")  # type: ignore[valid-type]
    directory: bpy.props.StringProperty(name="Output Directory", subtype="DIR_PATH", default="//catalog_anchor_exports/")  # type: ignore[valid-type]
    include_related: bpy.props.BoolProperty(name="Include Related Helpers", default=True)  # type: ignore[valid-type]
    export_animations: bpy.props.BoolProperty(name="Export Animations", default=False)  # type: ignore[valid-type]
    require_valid: bpy.props.BoolProperty(name="Block invalid Collections", default=True)  # type: ignore[valid-type]
    overwrite: bpy.props.BoolProperty(name="Overwrite Existing Files", default=False)  # type: ignore[valid-type]
    preset: bpy.props.EnumProperty(name="Config Preset", items=_PRESET_ITEMS, default="NONE")  # type: ignore[valid-type]
    exporter: bpy.props.EnumProperty(name="Exporter", items=_EXPORTER_ITEMS, default="AUTO")  # type: ignore[valid-type]
    budget_max_triangles: bpy.props.IntProperty(name="Max Triangles", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_materials: bpy.props.IntProperty(name="Max Materials", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    budget_max_texture_px: bpy.props.IntProperty(name="Max Texture Size", description="0 herda do perfil/preset", default=0, min=0)  # type: ignore[valid-type]
    material_sidecar: bpy.props.BoolProperty(name="Material Sidecar JSON", default=False)  # type: ignore[valid-type]
    verify_gltf: bpy.props.BoolProperty(name="Verify glTF", default=True)  # type: ignore[valid-type]
    khronos: bpy.props.BoolProperty(name="Khronos Validator", description="Usa o gltf_validator se instalado", default=False)  # type: ignore[valid-type]
    report_html: bpy.props.BoolProperty(name="HTML Report", default=True)  # type: ignore[valid-type]
    notify: bpy.props.EnumProperty(name="Notify When Done", description="Opt-in: sem aviso por padrão", items=_NOTIFY_ITEMS, default=MODE_NONE)  # type: ignore[valid-type]

    def invoke(self, context, event):
        if active_job() is not None:
            self.report({"WARNING"}, tr("Já existe um lote em andamento; cancele-o ou aguarde o fim."))
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "target")
        layout.prop(self, "export_format")
        layout.prop(self, "directory")
        layout.separator()
        layout.prop(self, "include_related")
        layout.prop(self, "export_animations")
        layout.prop(self, "require_valid")
        layout.prop(self, "overwrite")
        layout.prop(self, "notify")
        draw_integration(layout, self)

    def execute(self, context):
        try:
            job = start_batch(
                context,
                settings=batch_settings_from_operator(self),
                output_dir=output_directory(self),
                notify_mode=self.notify,
            )
        except (IntegrationError, BatchSpecError, BatchStartError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        _set_active(job)
        bpy.ops.catalog_anchor.batch_export_monitor("INVOKE_DEFAULT")
        return {"FINISHED"}


class CATALOG_OT_batch_export_monitor(bpy.types.Operator):
    bl_idname = "catalog_anchor.batch_export_monitor"
    bl_label = "Monitor Batch Export"
    bl_description = "Acompanha o lote em andamento (ESC cancela)"
    bl_options = {"INTERNAL"}

    _timer: Any = None

    def invoke(self, context, event):
        if active_job() is None:
            return {"CANCELLED"}
        window_manager = context.window_manager
        self._timer = window_manager.event_timer_add(POLL_SECONDS, window=context.window)
        window_manager.progress_begin(0, PROGRESS_SCALE)
        window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        job = active_job()
        if job is None:
            self._end(context)
            return {"CANCELLED"}
        if event.type == "ESC" and event.value == "PRESS":
            job.request_cancel()
            return {"RUNNING_MODAL"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        finished = job.poll()
        if not finished:
            _report_progress(context, job)
            return {"RUNNING_MODAL"}
        payload = job.finish()
        _set_active(None)
        _remember(job, payload)
        write_text_block("CatalogAnchor_LastBatchExport", payload)
        self._end(context)
        _announce(self, context, job, payload)
        _redraw(context)
        return {"FINISHED"}

    def cancel(self, context):
        """Blender chama ao encerrar o modal à força (ex.: fechar o arquivo): cancela e limpa."""
        job = active_job()
        if job is not None:
            job.request_cancel()
            job.poll()
            _set_active(None)
            job.finish()
        self._end(context)

    def _end(self, context):
        window_manager = context.window_manager
        if self._timer is not None:
            window_manager.event_timer_remove(self._timer)
            self._timer = None
        window_manager.progress_end()
        workspace = getattr(context, "workspace", None)
        if workspace is not None:
            workspace.status_text_set(None)
        _redraw(context)


class CATALOG_OT_batch_export_cancel(bpy.types.Operator):
    bl_idname = "catalog_anchor.batch_export_cancel"
    bl_label = "Cancel Batch"
    bl_description = "Cancela o lote em andamento; as Collections já exportadas permanecem"
    bl_options = {"REGISTER"}

    def execute(self, context):
        job = active_job()
        if job is None:
            self.report({"INFO"}, tr("Nenhum lote em andamento."))
            return {"CANCELLED"}
        job.request_cancel()
        return {"FINISHED"}


class CATALOG_OT_batch_export_retry(bpy.types.Operator):
    bl_idname = "catalog_anchor.batch_export_retry"
    bl_label = "Retry Failed Collections"
    bl_description = "Repete só as Collections que falharam ou foram canceladas no último lote"
    bl_options = {"REGISTER"}

    def execute(self, context):
        previous = last_batch()
        if previous is None:
            self.report({"INFO"}, tr("Nenhuma Collection falhou no último lote."))
            return {"CANCELLED"}
        try:
            job = start_batch(
                context,
                settings=previous.settings,
                output_dir=previous.output_dir,
                names=previous.retry_names,
                notify_mode=previous.notify_mode,
            )
        except (IntegrationError, BatchSpecError, BatchStartError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        _set_active(job)
        bpy.ops.catalog_anchor.batch_export_monitor("INVOKE_DEFAULT")
        return {"FINISHED"}


__all__ = [
    "BatchJob", "BatchStartError", "CATALOG_OT_batch_export_cancel", "CATALOG_OT_batch_export_monitor",
    "CATALOG_OT_batch_export_retry", "CATALOG_OT_batch_export_start", "LastBatch", "active_job", "last_batch",
    "start_batch",
]
