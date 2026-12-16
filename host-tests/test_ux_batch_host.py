"""Testes host do lote com progresso, do aviso ao fim, do relatório navegável e das marcas de material (P4-1, P4-2, P4-3, P4-7).

O que é puro (estado do lote, contrato do subprocesso, texto e WAV do aviso, filtros do relatório) roda
sem Blender. Os módulos de operador importam ``bpy``; por isso são carregados com um ``bpy`` falso. O
comportamento real com Blender 5.3.1 está em ``tests/blender/run_suite_ux_batch.py``.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalog_anchor.application import notify
from catalog_anchor.application.batch_service import (
    BATCH_PROTOCOL_VERSION, EVENT_FATAL, EVENT_FINISHED, EVENT_STARTED, EVENT_UNIT_FINISHED, EVENT_UNIT_STARTED,
    BatchJobSpec, BatchSettings, BatchSpecError, BatchTracker, BatchUnit, UnitState, parse_status_line, read_spec,
    status_event, worker_command, write_spec,
)
from catalog_anchor.core.results import ExportStatus

ROOT = Path(__file__).resolve().parents[1]
WORKER_FILE = ROOT / "catalog_anchor" / "operators" / "batch_worker.py"


# --------------------------------------------------------------------------- helpers

def _fake_bpy():
    bpy = types.ModuleType("bpy")

    class _Props:
        def __getattr__(self, kind):
            return lambda **kw: (kind, kw)

    bpy.props = _Props()
    bpy.types = types.SimpleNamespace(
        Operator=object, Panel=object, UIList=object, PropertyGroup=object, WindowManager=type("WM", (), {}),
    )
    bpy.path = types.SimpleNamespace(abspath=lambda value: value)
    bpy.data = types.SimpleNamespace(filepath="", texts={}, materials={})
    bpy.context = types.SimpleNamespace()
    bpy.app = types.SimpleNamespace(tempdir="", binary_path="blender")
    return bpy


@pytest.fixture
def fake_bpy_modules():
    """Importa os operadores com ``bpy`` falso e restaura ``sys.modules`` ao final."""
    saved = {name: module for name, module in sys.modules.items() if name == "bpy" or name.startswith("catalog_anchor")}
    for name in list(saved):
        sys.modules.pop(name, None)
    sys.modules["bpy"] = _fake_bpy()
    try:
        yield sys.modules
    finally:
        for name in [n for n in sys.modules if n == "bpy" or n.startswith("catalog_anchor")]:
            sys.modules.pop(name, None)
        sys.modules.update(saved)


def _load_worker_module():
    """Carrega ``batch_worker.py`` pelo caminho do arquivo (sem importar o pacote de operadores)."""
    spec = importlib.util.spec_from_file_location("batch_worker_under_test", WORKER_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _spec(tmp_path, units=("Good", "Bad")):
    return BatchJobSpec(
        copy_path=str(tmp_path / "copy.blend"),
        source_blend="",
        output_dir=str(tmp_path / "out"),
        status_path=str(tmp_path / "status.jsonl"),
        units=tuple(BatchUnit(collection=name, basename=name) for name in units),
        settings=BatchSettings(target="GODOT", export_format="GLB"),
    )


# --------------------------------------------------------------------------- BatchSettings / BatchJobSpec

def test_batch_settings_round_trip_and_defaults():
    settings = BatchSettings(target="UNITY", export_format="FBX", budget_max_triangles=5000, report_pdf=True)
    assert BatchSettings.from_dict(settings.to_dict()) == settings
    assert BatchSettings().khronos is False and BatchSettings().pre_export_snapshot == "NONE"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"target": "XYZ"}, "Alvo de lote desconhecido"),
        ({"export_format": "OBJ"}, "Formato de lote desconhecido"),
        ({"budget_max_triangles": -1}, "budget_max_triangles deve ser inteiro"),
        ({"budget_max_materials": True}, "budget_max_materials deve ser inteiro"),
        ({"preset": 3}, "preset deve ser texto"),
        ({"report_pdf": "sim"}, "report_pdf deve ser booleano"),
    ],
)
def test_batch_settings_rejects_invalid_values(kwargs, message):
    with pytest.raises(BatchSpecError, match=message):
        BatchSettings(**kwargs)


def test_batch_settings_from_dict_rejects_unknown_keys_and_non_boolean_flags():
    with pytest.raises(BatchSpecError, match="desconhecidas: campo_x"):
        BatchSettings.from_dict({"campo_x": 1})
    with pytest.raises(BatchSpecError, match="khronos deve ser booleano"):
        BatchSettings.from_dict({"khronos": "sim"})


def test_batch_unit_and_spec_validation():
    with pytest.raises(BatchSpecError, match="sem nome de Collection"):
        BatchUnit(collection="  ", basename="x")
    with pytest.raises(BatchSpecError, match="sem nome-base"):
        BatchUnit(collection="A", basename="")
    with pytest.raises(BatchSpecError, match="sem Collections"):
        BatchJobSpec(copy_path="c", source_blend="", output_dir="o", status_path="s", units=(), settings=BatchSettings())
    with pytest.raises(BatchSpecError, match="Collections repetidas"):
        BatchJobSpec(
            copy_path="c", source_blend="", output_dir="o", status_path="s",
            units=(BatchUnit("A", "A"), BatchUnit("A", "A2")), settings=BatchSettings(),
        )
    with pytest.raises(BatchSpecError, match="sem copy_path"):
        BatchJobSpec(copy_path="", source_blend="", output_dir="o", status_path="s", units=(BatchUnit("A", "A"),), settings=BatchSettings())


def test_spec_round_trip_through_json_file(tmp_path):
    spec = _spec(tmp_path)
    path = write_spec(tmp_path / "spec.json", spec)
    assert json.loads(path.read_text(encoding="utf-8"))["protocol"] == BATCH_PROTOCOL_VERSION
    assert read_spec(path) == spec


def test_spec_from_dict_reports_the_missing_field_and_protocol(tmp_path):
    data = _spec(tmp_path).to_dict()
    del data["output_dir"]
    with pytest.raises(BatchSpecError, match="sem o campo 'output_dir'"):
        BatchJobSpec.from_dict(data)
    data = _spec(tmp_path).to_dict()
    data["protocol"] = 99
    with pytest.raises(BatchSpecError, match="Protocolo de lote 99 incompatível"):
        BatchJobSpec.from_dict(data)


def test_read_spec_rejects_broken_or_non_object_files(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{quebrado", encoding="utf-8")
    with pytest.raises(BatchSpecError, match="Não foi possível ler a especificação"):
        read_spec(broken)
    listing = tmp_path / "lista.json"
    listing.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(BatchSpecError, match="objeto JSON"):
        read_spec(listing)


def test_worker_command_isolates_the_subprocess_and_requires_every_argument():
    command = worker_command("blender", "worker.py", "copy.blend", "spec.json")
    assert command[:3] == ["blender", "--background", "--factory-startup"]
    assert "--disable-autoexec" in command and command[command.index("--") + 1:] == ["--spec", "spec.json"]
    with pytest.raises(BatchSpecError, match="incompleto"):
        worker_command("", "worker.py", "copy.blend", "spec.json")


# --------------------------------------------------------------------------- canal de eventos

def test_status_events_are_one_json_line_and_unknown_kinds_are_rejected():
    line = status_event(EVENT_UNIT_FINISHED, unit="A", result={"success": True, "message": "ok\nlinha"})
    assert "\n" not in line and parse_status_line(line) == {
        "event": EVENT_UNIT_FINISHED, "unit": "A", "result": {"success": True, "message": "ok\nlinha"},
    }
    with pytest.raises(BatchSpecError, match="Evento de lote desconhecido"):
        status_event("nao_existe")


@pytest.mark.parametrize("line", ["", "   ", "{parcial", "[1]", '{"event": "nao_existe"}', '{"sem": "evento"}'])
def test_parse_status_line_ignores_partial_and_foreign_lines(line):
    assert parse_status_line(line) is None


# --------------------------------------------------------------------------- BatchTracker

def _finished(name, *, success=True, message="", skipped=""):
    event = {"event": EVENT_UNIT_FINISHED, "unit": name, "result": {"success": success, "status": "succeeded" if success else "failed", "message": message}}
    if skipped:
        event["skipped"] = skipped
    return event


def test_tracker_partial_outcome_keeps_failed_units_for_retry():
    tracker = BatchTracker(units=("Good", "Bad"))
    tracker.apply({"event": EVENT_STARTED, "total": 2})
    tracker.apply({"event": EVENT_UNIT_STARTED, "unit": "Good"})
    assert tracker.states["Good"] is UnitState.RUNNING and tracker.current == "Good"
    tracker.apply(_finished("Good"))
    tracker.apply(_finished("Bad", success=False, message="Mesh sem faces"))
    tracker.apply({"event": EVENT_FINISHED})
    assert tracker.outcome == "partial"
    assert tracker.retry_names() == ("Bad",) and tracker.failed_units == ("Bad",)
    assert tracker.reasons["Bad"] == "Mesh sem faces" and tracker.current == ""
    payload = tracker.payload("GODOT")
    assert payload["target"] == "godot" and payload["succeeded"] == 1 and payload["failed"] == 1
    assert payload["units"] == {"Good": "succeeded", "Bad": "failed"} and payload["retry_candidates"] == ["Bad"]


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([_finished("A"), _finished("B")], "succeeded"),
        ([_finished("A"), _finished("B", skipped="no_exportable_mesh_or_armature")], "succeeded"),
        ([_finished("A", success=False), _finished("B", success=False)], "failed"),
        ([_finished("A")], "running"),
        ([{"event": EVENT_FATAL, "message": "pai morreu"}, _finished("A")], "partial"),
        ([{"event": EVENT_FATAL, "message": "Blender caiu"}], "failed"),
    ],
)
def test_tracker_outcome_from_event_sequences(events, expected):
    tracker = BatchTracker(units=("A", "B"))
    for event in events:
        tracker.apply(event)
    assert tracker.outcome == expected


def test_tracker_skipped_units_are_reported_with_reason_and_do_not_fail_the_batch():
    tracker = BatchTracker(units=("A", "Hidden"))
    tracker.apply(_finished("A"))
    tracker.apply(_finished("Hidden", skipped="excluded_from_view_layer"))
    tracker.apply({"event": EVENT_FINISHED})
    assert tracker.states["Hidden"] is UnitState.SKIPPED
    assert tracker.skipped == [{"collection": "Hidden", "reason": "excluded_from_view_layer"}]
    assert tracker.outcome == "succeeded" and tracker.retry_names() == ()


def test_tracker_ignores_unknown_and_already_closed_units():
    tracker = BatchTracker(units=("A",))
    tracker.apply(_finished("Fantasma"))
    tracker.apply(_finished("A"))
    tracker.apply(_finished("A", success=False))  # evento tardio: estado final não muda
    assert tracker.states["A"] is UnitState.SUCCEEDED and "Fantasma" not in tracker.states


def test_tracker_cancel_marks_unfinished_units_and_keeps_finished_ones():
    tracker = BatchTracker(units=("A", "B", "C"))
    tracker.apply(_finished("A"))
    tracker.apply({"event": EVENT_UNIT_STARTED, "unit": "B"})
    tracker.mark_unfinished(UnitState.CANCELLED, "Cancelado pelo usuário.")
    assert tracker.states == {"A": UnitState.SUCCEEDED, "B": UnitState.CANCELLED, "C": UnitState.CANCELLED}
    assert tracker.outcome == "cancelled"
    assert tracker.retry_names() == ("B", "C") and tracker.reasons["C"] == "Cancelado pelo usuário."
    with pytest.raises(BatchSpecError, match="Só cancelada ou falha"):
        tracker.mark_unfinished(UnitState.SUCCEEDED, "não")


def test_tracker_progress_fraction_counts_terminal_states():
    tracker = BatchTracker(units=("A", "B", "C", "D"))
    assert tracker.fraction == 0.0 and tracker.total == 4
    tracker.apply(_finished("A"))
    tracker.apply(_finished("B", success=False))
    assert tracker.completed == 2 and tracker.fraction == 0.5
    assert BatchTracker(units=()).fraction == 1.0


def test_tracker_treats_a_missing_result_as_a_failure():
    tracker = BatchTracker(units=("A",))
    tracker.apply({"event": EVENT_UNIT_FINISHED, "unit": "A"})
    assert tracker.states["A"] is UnitState.FAILED and tracker.results["A"]["message"] == "Resultado ausente."


# --------------------------------------------------------------------------- worker (subprocesso)

class _FakeCollection:
    def __init__(self, name):
        self.name = name


def _fake_bpy_context(*names):
    collections = [_FakeCollection(name) for name in names]
    scene = SimpleNamespace(collection=SimpleNamespace(children=collections))
    return SimpleNamespace(context=SimpleNamespace(scene=scene))


def test_load_addon_package_registers_the_package_without_touching_sys_path(fake_bpy_modules):
    worker = _load_worker_module()
    before = list(sys.path)
    saved = sys.modules.pop("catalog_anchor", None)
    try:
        worker.load_addon_package(ROOT)
        assert sys.path == before, "o worker não pode alterar sys.path (auditoria SYS_PATH_MUTATION)"
        assert sys.modules["catalog_anchor"].__file__ == str(ROOT / "catalog_anchor" / "__init__.py")
        assert hasattr(sys.modules["catalog_anchor"], "__path__")
    finally:
        for name in [n for n in sys.modules if n == "catalog_anchor" or n.startswith("catalog_anchor.")]:
            sys.modules.pop(name, None)
        if saved is not None:
            sys.modules["catalog_anchor"] = saved


def test_load_addon_package_reports_a_missing_package(tmp_path):
    worker = _load_worker_module()
    with pytest.raises(RuntimeError, match="Pacote catalog_anchor não encontrado"):
        worker.load_addon_package(tmp_path)


def _unit_result(success):
    status = "succeeded" if success else "failed"
    return {"success": success, "status": status, "message": "ok" if success else "malha sem faces", "errors": [], "warnings": []}


def test_run_worker_writes_events_and_isolates_a_failing_unit(tmp_path, monkeypatch, fake_bpy_modules):
    worker = _load_worker_module()
    spec = _spec(tmp_path, units=("Good", "Missing", "Bad"))
    from catalog_anchor.application import batch_service as service
    from catalog_anchor.operators import batch_units

    def fake_units(context, collections, **kwargs):
        # Igual ao caminho real: falhas de uma Collection voltam como resultado, sem derrubar as outras.
        return batch_units.UnitOutcome(results=[_unit_result(collections[0].name == "Good")])

    monkeypatch.setattr(batch_units, "run_collection_units", fake_units)
    worker.load_addon_package(ROOT)

    # "Missing" não existe na cópia da cena: vira falha da unidade, não do lote.
    code = worker.run_worker(spec, _fake_bpy_context("Good", "Bad"))
    events = [parse_status_line(line) for line in Path(spec.status_path).read_text(encoding="utf-8").splitlines()]
    kinds = [event["event"] for event in events]
    assert code == worker.EXIT_OK and kinds[0] == EVENT_STARTED and kinds[-1] == EVENT_FINISHED
    assert kinds.count(service.EVENT_UNIT_STARTED) == 2  # "Missing" nunca chega a iniciar
    tracker = BatchTracker(units=("Good", "Missing", "Bad"))
    for event in events:
        tracker.apply(event)
    assert tracker.states["Good"] is UnitState.SUCCEEDED
    assert tracker.states["Bad"] is UnitState.FAILED and tracker.reasons["Bad"] == "malha sem faces"
    assert tracker.states["Missing"] is UnitState.FAILED and "não encontrada" in tracker.reasons["Missing"]
    assert tracker.outcome == "partial" and tracker.retry_names() == ("Missing", "Bad")  # ordem do lote


def test_run_worker_turns_an_unexpected_exception_into_a_fatal_event(tmp_path, monkeypatch, fake_bpy_modules):
    worker = _load_worker_module()
    spec = _spec(tmp_path, units=("Good", "Next"))
    from catalog_anchor.operators import batch_units

    def exploding(context, collections, **kwargs):
        raise MemoryError("sem memória para a malha")

    monkeypatch.setattr(batch_units, "run_collection_units", exploding)
    worker.load_addon_package(ROOT)
    code = worker.run_worker(spec, _fake_bpy_context("Good", "Next"))
    events = [parse_status_line(line) for line in Path(spec.status_path).read_text(encoding="utf-8").splitlines()]
    assert code == worker.EXIT_FATAL and events[-1]["event"] == EVENT_FATAL
    assert "MemoryError: sem memória" in events[-1]["message"]
    tracker = BatchTracker(units=("Good", "Next"))
    for event in events:
        tracker.apply(event)
    tracker.mark_unfinished(UnitState.FAILED, "Lote interrompido pelo worker.")
    assert tracker.outcome == "failed" and tracker.retry_names() == ("Good", "Next")


def test_run_worker_reports_configuration_errors_as_fatal(tmp_path, fake_bpy_modules):
    worker = _load_worker_module()
    from catalog_anchor.application.integration import IntegrationError
    from catalog_anchor.operators import batch_units

    spec = _spec(tmp_path, units=("Good",))
    worker.load_addon_package(ROOT)
    original = batch_units.run_collection_units

    def broken(*args, **kwargs):
        raise IntegrationError("preset 'x' inexistente")

    batch_units.run_collection_units = broken
    try:
        code = worker.run_worker(spec, _fake_bpy_context("Good"))
    finally:
        batch_units.run_collection_units = original
    events = [parse_status_line(line) for line in Path(spec.status_path).read_text(encoding="utf-8").splitlines()]
    fatal = [event for event in events if event and event["event"] == EVENT_FATAL]
    assert code == worker.EXIT_FATAL and fatal and "Configuração inválida" in fatal[0]["message"]


def test_worker_main_rejects_an_unreadable_spec(tmp_path, capsys, fake_bpy_modules):
    worker = _load_worker_module()
    bad = tmp_path / "spec.json"
    bad.write_text("{nao json", encoding="utf-8")
    assert worker.main(["--spec", str(bad)]) == worker.EXIT_BAD_SPEC
    assert "Não foi possível ler a especificação" in capsys.readouterr().err


# --------------------------------------------------------------------------- aviso ao fim (P4-2)

@pytest.mark.parametrize(
    ("outcome", "level", "success"),
    [("succeeded", "INFO", True), ("partial", "WARNING", False), ("cancelled", "WARNING", False), ("failed", "ERROR", False)],
)
def test_finish_notice_levels_and_success_flag(outcome, level, success):
    notice = notify.finish_notice(outcome, total=3, succeeded=2, skipped=0, cancelled=1, locale="pt_BR")
    assert (notice.level, notice.success) == (level, success) and notice.text


def test_finish_notice_is_localized_and_formats_counts():
    notice = notify.finish_notice("partial", total=4, succeeded=1, skipped=0, locale="ja_JP")
    assert "1/4" in notice.text and notice.text != notify.finish_notice("partial", total=4, succeeded=1, skipped=0).text
    assert "CatalogAnchor_LastBatchExport" in notify.finish_notice("failed", total=1, succeeded=0, skipped=0, locale="en_US").text


def test_notify_modes_are_validated_and_split_toast_from_sound():
    assert [notify.wants_toast(m) for m in notify.NOTIFY_MODES] == [False, True, False, True]
    assert [notify.wants_sound(m) for m in notify.NOTIFY_MODES] == [False, False, True, True]
    with pytest.raises(notify.NotifyError, match="desconhecido"):
        notify.validate_mode("PUSH")
    with pytest.raises(notify.NotifyError):
        notify.finish_notice("talvez", total=1, succeeded=0, skipped=0)


def test_chime_is_a_deterministic_mono_wav_with_rising_or_falling_notes(tmp_path):
    rising = notify.chime_wav_bytes(True)
    falling = notify.chime_wav_bytes(False)
    assert rising == notify.chime_wav_bytes(True) and rising != falling
    with wave.open(io.BytesIO(rising), "rb") as handle:
        assert (handle.getnchannels(), handle.getsampwidth(), handle.getframerate()) == (1, 2, notify.SAMPLE_RATE)
    samples = notify.chime_samples(True)
    assert max(samples) <= 0.3 and min(samples) >= -0.3 and abs(samples[0]) < 1e-9  # envelope sem clique
    path = notify.write_chime_file(tmp_path / "sons", False)
    assert path.name == "chime_failure.wav" and path.read_bytes() == falling
    with pytest.raises(notify.NotifyError, match="8 kHz"):
        notify.chime_samples(True, rate=4000)


# --------------------------------------------------------------------------- relatório navegável (P4-3)

def test_report_viewer_pure_functions(fake_bpy_modules):
    from catalog_anchor.operators import report_viewer_op as rv

    issues = rv.issues_from_report({"issues": [
        {"level": "ERROR", "code": "MESH_EMPTY_FACES", "message": "sem faces", "path": "SM_A"},
        {"level": "fatal", "code": "X", "message": "nível desconhecido vira info"},
    ]})
    assert [item["level"] for item in issues] == ["error", "info"] and issues[1]["path"] == ""
    assert rv.object_name_for_path("SM_A/malha", {"SM_A"}) == "SM_A"
    assert rv.object_name_for_path("SM_A", {"SM_A"}) == "SM_A"
    assert rv.object_name_for_path("Outro", {"SM_A"}) == "" and rv.object_name_for_path("", {"SM_A"}) == ""
    assert rv.matches_severity("error", rv.SEVERITY_ALL) and rv.matches_severity("error", "error")
    assert not rv.matches_severity("info", "error")


@pytest.mark.parametrize(
    ("payload", "message"),
    [({}, "não tem a lista 'issues'"), ({"issues": [{"message": "sem código"}]}, "Issue sem código")],
)
def test_report_viewer_rejects_malformed_reports(fake_bpy_modules, payload, message):
    from catalog_anchor.operators import report_viewer_op as rv

    with pytest.raises(rv.ReportViewerError, match=message):
        rv.issues_from_report(payload)


def test_report_viewer_reports_unreadable_text_actionably(fake_bpy_modules):
    from catalog_anchor.operators import report_viewer_op as rv

    with pytest.raises(rv.ReportViewerError, match="JSON inválido"):
        rv.load_issues_from_text("{quebrado")
    with pytest.raises(rv.ReportViewerError, match="objeto JSON"):
        rv.load_issues_from_text("[]")


# --------------------------------------------------------------------------- marcas de material (P4-7)

def test_problem_materials_keeps_material_errors_and_warnings_only(fake_bpy_modules):
    from catalog_anchor.core.report import IssueLevel
    from catalog_anchor.operators import material_marks_op as marks

    def issue(code, level, path):
        return SimpleNamespace(code=code, level=level, path=path)

    issues = [
        issue("MATERIAL_NODE_NOT_EXPORTABLE", IssueLevel.WARNING, "MatA"),
        issue("MATERIAL_SLOT_COUNT_INCONSISTENT", IssueLevel.ERROR, "MatA"),
        issue("NODE_GROUP_NOT_EXPORTABLE", IssueLevel.WARNING, "MatB"),
        issue("MATERIAL_MISSING", IssueLevel.INFO, "MatC"),  # info: não marca
        issue("NAME_MISSING_PREFIX", IssueLevel.ERROR, "MatD"),  # fora do escopo de material
        issue("MATERIAL_MISSING", IssueLevel.WARNING, ""),  # sem caminho: não há o que marcar
    ]
    found = marks.problem_materials(issues)
    assert found == {
        "MatA": ("MATERIAL_NODE_NOT_EXPORTABLE", "MATERIAL_SLOT_COUNT_INCONSISTENT"),
        "MatB": ("NODE_GROUP_NOT_EXPORTABLE",),
    }
    assert marks.problem_materials([]) == {}


def test_frame_label_lists_codes_in_order(fake_bpy_modules):
    from catalog_anchor.operators import material_marks_op as marks

    assert marks.frame_label(["Z_CODE", "A_CODE"]) == "Catalog Anchor: A_CODE, Z_CODE"
    assert marks.frame_label([]) == marks.FRAME_LABEL_PREFIX
