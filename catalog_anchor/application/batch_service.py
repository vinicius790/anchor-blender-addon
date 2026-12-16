"""Serviço puro de exportação em lote por unidade (Collection).

Contém dois níveis:

* :func:`execute_batch_export` — execução síncrona e agregação de estado (API existente).
* Contrato do lote com progresso (P4-1): especificação JSON enviada ao subprocesso Blender
  (:class:`BatchJobSpec`), eventos JSON-lines que o subprocesso grava (:func:`status_event`,
  :func:`parse_status_line`) e o acumulador do estado observado pelo processo pai
  (:class:`BatchTracker`). Nada aqui importa ``bpy``; por isso tudo é testável no host.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from enum import Enum
from pathlib import Path
from typing import Any

from ..core.results import ExportResult, ExportStatus
from ..core.models import SceneFacts
from ..core.paths import unique_sanitized_basenames
from .export_service import Exporter, execute_export


@dataclass(frozen=True)
class BatchItem:
    name: str
    scene: SceneFacts


@dataclass
class BatchExportResult:
    success: bool
    status: ExportStatus
    results: list[ExportResult] = field(default_factory=list)
    message: str = ""

    @property
    def succeeded(self) -> list[ExportResult]:
        return [item for item in self.results if item.success]

    @property
    def failed(self) -> list[ExportResult]:
        return [item for item in self.results if not item.success]


def execute_batch_export(
    items: Iterable[BatchItem],
    *,
    target: str,
    output_dir: str | Path,
    require_valid: bool = True,
    overwrite: bool = False,
    export_animations: bool = False,
    export_format: str | None = None,
    exporter: Exporter | None = None,
    source_blend: str = "",
) -> BatchExportResult:
    """Executa cada Collection isoladamente e agrega o estado sem falso sucesso.

    O adaptador Blender chamador deve selecionar os objetos da Collection atual
    antes de invocar o serviço, pois os exportadores oficiais usam `use_selection`.
    Os DTOs são marcados como pertencentes ao escopo selecionado para validar e
    descrever exatamente essa unidade.
    """
    item_list = list(items)
    safe_names = unique_sanitized_basenames([item.name for item in item_list])
    results: list[ExportResult] = []
    for item, safe_name in zip(item_list, safe_names):
        scoped_scene = replace(
            item.scene,
            objects=tuple(replace(obj, is_selected=True) for obj in item.scene.objects),
        )
        results.append(execute_export(
            scoped_scene,
            target=target,
            output_dir=output_dir,
            basename=safe_name,
            selected_only=True,
            require_valid=require_valid,
            overwrite=overwrite,
            export_animations=export_animations,
            export_format=export_format,
            exporter=exporter,
            source_blend=source_blend,
        ))
    succeeded = sum(result.success for result in results)
    if not results or succeeded == 0:
        status = ExportStatus.FAILED
        success = False
    elif succeeded < len(results):
        status = ExportStatus.PARTIAL
        success = False
    elif any(result.status is ExportStatus.SUCCESS_WITH_WARNINGS for result in results):
        status = ExportStatus.SUCCESS_WITH_WARNINGS
        success = True
    else:
        status = ExportStatus.SUCCESS
        success = True
    return BatchExportResult(
        success=success,
        status=status,
        results=results,
        message=f"Lote: {succeeded}/{len(results)} Collections exportadas.",
    )


# --------------------------------------------------------------------------- lote com progresso (P4-1)

#: Versão do contrato entre o processo pai e o subprocesso Blender.
BATCH_PROTOCOL_VERSION = 1
#: Alvos aceitos pelo lote (mesmos rótulos do operador).
BATCH_TARGETS: tuple[str, ...] = ("GODOT", "UNITY", "UNREAL", "WEB")
#: Formatos aceitos pelo lote (``AUTO`` = padrão do perfil).
BATCH_FORMATS: tuple[str, ...] = ("AUTO", "FBX", "GLB", "GLTF")

EVENT_STARTED = "started"
EVENT_UNIT_STARTED = "unit_started"
EVENT_UNIT_FINISHED = "unit_finished"
EVENT_FINISHED = "finished"
EVENT_FATAL = "fatal"
_KNOWN_EVENTS: frozenset[str] = frozenset({EVENT_STARTED, EVENT_UNIT_STARTED, EVENT_UNIT_FINISHED, EVENT_FINISHED, EVENT_FATAL})


class BatchSpecError(ValueError):
    """Especificação de lote inválida; a mensagem indica o campo a corrigir."""


class UnitState(str, Enum):
    """Estado de uma Collection dentro do lote."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


_TERMINAL_STATES: frozenset[UnitState] = frozenset({UnitState.SUCCEEDED, UnitState.FAILED, UnitState.SKIPPED, UnitState.CANCELLED})


@dataclass(frozen=True)
class BatchSettings:
    """Opções do lote, espelhando as propriedades do operador (nomes iguais para reuso).

    Attributes:
        target: Alvo (``GODOT``, ``UNITY``, ``UNREAL``, ``WEB``).
        export_format: ``AUTO``, ``FBX``, ``GLB`` ou ``GLTF``.
        include_related: Inclui colisões, LODs e sockets reconhecidos.
        export_animations: Exporta animações.
        require_valid: Bloqueia a Collection que falhar na validação.
        overwrite: Sobrescreve arquivos existentes.
        preset: Preset de configuração, ``NONE`` para o padrão.
        exporter: Exportador do registro, ``AUTO`` para escolher pelo formato.
        budget_*: Orçamentos; ``0`` herda do perfil/preset.
        material_sidecar: Grava o JSON de materiais.
        verify_gltf: Revalida o glTF produzido.
        khronos: Usa o Khronos Validator se instalado.
        report_html: Grava o relatório HTML de cada unidade.
        locale: Idioma do relatório HTML (``pt_BR`` ou ``en_US``).
        project_dir: Pasta do .blend original (busca de ``catalog_anchor.toml``); vazio se não salvo.
    """

    target: str = "GODOT"
    export_format: str = "AUTO"
    include_related: bool = True
    export_animations: bool = False
    require_valid: bool = True
    overwrite: bool = False
    preset: str = "NONE"
    exporter: str = "AUTO"
    budget_max_triangles: int = 0
    budget_max_materials: int = 0
    budget_max_texture_px: int = 0
    material_sidecar: bool = False
    verify_gltf: bool = True
    khronos: bool = False
    report_html: bool = True
    locale: str = "pt_BR"
    project_dir: str = ""
    pre_export_snapshot: str = "NONE"
    report_pdf: bool = False

    def __post_init__(self) -> None:
        if self.target not in BATCH_TARGETS:
            raise BatchSpecError(f"Alvo de lote desconhecido: {self.target!r}; use um de {', '.join(BATCH_TARGETS)}.")
        if self.export_format not in BATCH_FORMATS:
            raise BatchSpecError(f"Formato de lote desconhecido: {self.export_format!r}; use um de {', '.join(BATCH_FORMATS)}.")
        for name in ("budget_max_triangles", "budget_max_materials", "budget_max_texture_px"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise BatchSpecError(f"{name} deve ser inteiro >= 0; recebido {value!r}.")
        for name in ("preset", "exporter", "locale", "project_dir", "pre_export_snapshot"):
            if not isinstance(getattr(self, name), str):
                raise BatchSpecError(f"{name} deve ser texto.")
        if not isinstance(self.report_pdf, bool):
            raise BatchSpecError("report_pdf deve ser booleano.")

    def to_dict(self) -> dict[str, Any]:
        """Dicionário JSON-serializável."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BatchSettings:
        """Reconstrói as opções validando chaves desconhecidas e tipos."""
        known = {item.name for item in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise BatchSpecError(f"Opções de lote desconhecidas: {', '.join(unknown)}.")
        bool_fields = {
            "include_related", "export_animations", "require_valid", "overwrite", "material_sidecar", "verify_gltf",
            "khronos", "report_html", "report_pdf",
        }
        values = dict(data)
        for name in bool_fields & set(values):
            if not isinstance(values[name], bool):
                raise BatchSpecError(f"{name} deve ser booleano.")
        return cls(**values)


@dataclass(frozen=True)
class BatchUnit:
    """Uma Collection do lote e o nome-base do arquivo exportado para ela."""

    collection: str
    basename: str

    def __post_init__(self) -> None:
        if not self.collection or not self.collection.strip():
            raise BatchSpecError("Unidade de lote sem nome de Collection.")
        if not self.basename or not self.basename.strip():
            raise BatchSpecError(f"Unidade {self.collection!r} sem nome-base de arquivo.")


@dataclass(frozen=True)
class BatchJobSpec:
    """Especificação lida pelo subprocesso Blender (que roda sobre uma cópia da cena).

    Attributes:
        copy_path: Arquivo .blend com a cópia da cena.
        source_blend: Caminho do .blend original (proveniência no manifesto); vazio se não salvo.
        output_dir: Pasta absoluta de saída.
        status_path: Arquivo JSON-lines onde o subprocesso grava os eventos.
        units: Collections a exportar, na ordem.
        settings: Opções do lote.
    """

    copy_path: str
    source_blend: str
    output_dir: str
    status_path: str
    units: tuple[BatchUnit, ...]
    settings: BatchSettings

    def __post_init__(self) -> None:
        for name in ("copy_path", "output_dir", "status_path"):
            if not getattr(self, name):
                raise BatchSpecError(f"Especificação de lote sem {name}.")
        if not self.units:
            raise BatchSpecError("Especificação de lote sem Collections.")
        names = [unit.collection for unit in self.units]
        if len(set(names)) != len(names):
            raise BatchSpecError("Collections repetidas no lote; cada Collection aparece uma vez.")

    def to_dict(self) -> dict[str, Any]:
        """Dicionário JSON-serializável com versão do protocolo."""
        return {
            "protocol": BATCH_PROTOCOL_VERSION,
            "copy_path": self.copy_path,
            "source_blend": self.source_blend,
            "output_dir": self.output_dir,
            "status_path": self.status_path,
            "units": [asdict(unit) for unit in self.units],
            "settings": self.settings.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BatchJobSpec:
        """Valida e reconstrói a especificação; erros apontam o campo."""
        protocol = data.get("protocol")
        if protocol != BATCH_PROTOCOL_VERSION:
            raise BatchSpecError(f"Protocolo de lote {protocol!r} incompatível; esperado {BATCH_PROTOCOL_VERSION}.")
        try:
            units = tuple(BatchUnit(collection=str(item["collection"]), basename=str(item["basename"])) for item in data["units"])
            settings = BatchSettings.from_dict(data["settings"])
            return cls(
                copy_path=str(data["copy_path"]),
                source_blend=str(data.get("source_blend", "")),
                output_dir=str(data["output_dir"]),
                status_path=str(data["status_path"]),
                units=units,
                settings=settings,
            )
        except KeyError as exc:
            raise BatchSpecError(f"Especificação de lote sem o campo {exc.args[0]!r}.") from exc
        except (TypeError, AttributeError) as exc:
            raise BatchSpecError(f"Especificação de lote malformada: {exc}.") from exc


def write_spec(path: str | Path, spec: BatchJobSpec) -> Path:
    """Grava a especificação em JSON UTF-8 (sobrescreve)."""
    target = Path(path)
    target.write_text(json.dumps(spec.to_dict(), ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return target


def read_spec(path: str | Path) -> BatchJobSpec:
    """Lê e valida a especificação gravada por :func:`write_spec`."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BatchSpecError(f"Não foi possível ler a especificação do lote: {exc}.") from exc
    if not isinstance(data, dict):
        raise BatchSpecError("A especificação do lote deve ser um objeto JSON.")
    return BatchJobSpec.from_dict(data)


def worker_command(binary: str, worker_script: str, copy_path: str, spec_path: str) -> list[str]:
    """Linha de comando do subprocesso Blender: cópia da cena, script worker e especificação.

    ``--factory-startup`` e ``--disable-autoexec`` impedem que preferências do usuário ou
    scripts embutidos no .blend rodem no subprocesso.
    """
    if not binary or not worker_script or not copy_path or not spec_path:
        raise BatchSpecError("Comando do subprocesso incompleto: binário, script, cópia e especificação são obrigatórios.")
    return [binary, "--background", "--factory-startup", "--disable-autoexec", copy_path, "--python", worker_script, "--", "--spec", spec_path]


def status_event(kind: str, **fields_: Any) -> str:
    """Uma linha JSON do canal de eventos (sem quebras de linha internas).

    Raises:
        BatchSpecError: Tipo de evento desconhecido.
    """
    if kind not in _KNOWN_EVENTS:
        raise BatchSpecError(f"Evento de lote desconhecido: {kind!r}.")
    return json.dumps({"event": kind, **fields_}, ensure_ascii=False, sort_keys=True)


def parse_status_line(line: str) -> dict[str, Any] | None:
    """Interpreta uma linha do canal; linhas vazias, parciais ou inválidas devolvem ``None``.

    Linhas inválidas são ignoradas porque o subprocesso pode ser morto no meio de uma escrita.
    """
    text = line.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("event") not in _KNOWN_EVENTS:
        return None
    return data


@dataclass
class BatchTracker:
    """Estado observado do lote, alimentado pelos eventos do subprocesso.

    Attributes:
        units: Collections na ordem do lote.
        states: Estado de cada Collection.
        results: Resultado (``ExportResult.to_dict()``-like) de cada Collection concluída.
        current: Collection em exportação agora (vazio se nenhuma).
        fatal: Mensagem de falha que encerrou o lote inteiro (vazio se não houve).
        skipped: Collections ignoradas (sem malha exportável) com o motivo.
        finished: ``True`` após o evento ``finished``.
    """

    units: tuple[str, ...]
    states: dict[str, UnitState] = field(default_factory=dict)
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    current: str = ""
    fatal: str = ""
    skipped: list[dict[str, str]] = field(default_factory=list)
    finished: bool = False

    def __post_init__(self) -> None:
        if not self.states:
            self.states = {name: UnitState.PENDING for name in self.units}

    def apply(self, event: Mapping[str, Any]) -> None:
        """Aplica um evento; eventos de Collections desconhecidas são ignorados."""
        kind = event.get("event")
        if kind == EVENT_UNIT_STARTED:
            name = str(event.get("unit", ""))
            if name in self.states and self.states[name] is UnitState.PENDING:
                self.states[name] = UnitState.RUNNING
            self.current = name
        elif kind == EVENT_UNIT_FINISHED:
            name = str(event.get("unit", ""))
            if name not in self.states or self.states[name] in _TERMINAL_STATES:
                return
            result = event.get("result")
            result = dict(result) if isinstance(result, dict) else {"success": False, "status": "failed", "message": "Resultado ausente."}
            self.results[name] = result
            reason = str(event.get("skipped", "") or "")
            if reason:
                self.states[name] = UnitState.SKIPPED
                self.reasons[name] = reason
                self.skipped.append({"collection": name, "reason": reason})
            elif result.get("success"):
                self.states[name] = UnitState.SUCCEEDED
            else:
                self.states[name] = UnitState.FAILED
                message = str(result.get("message", "") or "")
                if message:
                    self.reasons[name] = message
            if self.current == name:
                self.current = ""
        elif kind == EVENT_FATAL:
            self.fatal = str(event.get("message", "") or "Falha desconhecida no subprocesso do lote.")
        elif kind == EVENT_FINISHED:
            self.finished = True
            self.current = ""

    def mark_unfinished(self, state: UnitState, reason: str) -> None:
        """Marca as Collections ainda pendentes ou em curso (ex.: após cancelamento ou queda do processo)."""
        if state not in (UnitState.CANCELLED, UnitState.FAILED):
            raise BatchSpecError("Só cancelada ou falha podem encerrar Collections não concluídas.")
        for name in self.units:
            if self.states[name] in (UnitState.PENDING, UnitState.RUNNING):
                self.states[name] = state
                self.reasons[name] = reason
        self.current = ""

    @property
    def total(self) -> int:
        return len(self.units)

    @property
    def completed(self) -> int:
        return sum(1 for state in self.states.values() if state in _TERMINAL_STATES)

    @property
    def fraction(self) -> float:
        """Progresso de 0.0 a 1.0 (unidades em estado terminal sobre o total)."""
        return self.completed / self.total if self.total else 1.0

    def names_in(self, state: UnitState) -> tuple[str, ...]:
        """Collections no estado dado, na ordem do lote."""
        return tuple(name for name in self.units if self.states[name] is state)

    @property
    def failed_units(self) -> tuple[str, ...]:
        """Collections que falharam (candidatas a nova tentativa)."""
        return self.names_in(UnitState.FAILED)

    def retry_names(self) -> tuple[str, ...]:
        """Collections que não concluíram bem (falhas e canceladas), na ordem do lote, para nova tentativa."""
        return tuple(name for name in self.units if self.states[name] in (UnitState.FAILED, UnitState.CANCELLED))

    @property
    def outcome(self) -> str:
        """``succeeded``, ``partial``, ``failed``, ``cancelled`` ou ``running``."""
        if not self.finished and not self.fatal and self.completed < self.total:
            return "running"
        if self.names_in(UnitState.CANCELLED) and not self.fatal:
            return "cancelled"
        ok = len(self.names_in(UnitState.SUCCEEDED))
        if ok == self.total or (ok + len(self.names_in(UnitState.SKIPPED)) == self.total and ok > 0):
            return "succeeded"
        if ok:
            return "partial"
        return "failed"

    def payload(self, target: str) -> dict[str, Any]:
        """Mesmo formato de ``CatalogAnchor_LastBatchExport`` mais o estado do lote."""
        ordered = [self.results[name] for name in self.units if name in self.results]
        succeeded = len(self.names_in(UnitState.SUCCEEDED))
        failed = len(self.failed_units)
        return {
            "target": target.lower(),
            "outcome": self.outcome,
            "collections_total": len(self.units),
            "succeeded": succeeded,
            "failed": failed,
            "cancelled": len(self.names_in(UnitState.CANCELLED)),
            "skipped": list(self.skipped),
            "fatal": self.fatal,
            "retry_candidates": list(self.retry_names()),
            "units": {name: self.states[name].value for name in self.units},
            "reasons": {name: self.reasons[name] for name in self.units if name in self.reasons},
            "results": ordered,
        }


__all__ = [
    "BATCH_FORMATS", "BATCH_PROTOCOL_VERSION", "BATCH_TARGETS", "BatchExportResult", "BatchItem", "BatchJobSpec",
    "BatchSettings", "BatchSpecError", "BatchTracker", "BatchUnit", "EVENT_FATAL", "EVENT_FINISHED",
    "EVENT_STARTED", "EVENT_UNIT_FINISHED", "EVENT_UNIT_STARTED", "UnitState", "execute_batch_export",
    "parse_status_line", "read_spec", "status_event", "write_spec", "worker_command",
]
