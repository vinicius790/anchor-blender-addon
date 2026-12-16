"""P3-5: fluxo mobile analisar -> LOD -> exportar com coleta, geração e exportação injetadas (sem Blender)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catalog_anchor.application.lod_generation import LodGenerationError, LodSession, plan_lods
from catalog_anchor.application.lod_mobile_flow import MobileFlowError, run_mobile_flow
from catalog_anchor.core.lod_plan import LodLevel
from catalog_anchor.core.models import ObjectFact, SceneFacts
from catalog_anchor.core.results import ExportResult, ExportStatus

_NO_BPY = SimpleNamespace(data=SimpleNamespace(objects={}))  # nenhum nome ocupado no dublê


def _mesh(name, triangles=1000, **extra):
    """Malha completa para a análise mobile: UV, material e Collection presentes (sem erros de validação)."""
    values = dict(
        has_uv_map=True, uv_count=1, uv_layer_names=("UVMap",), material_names=("M_Test",),
        collection_names=("Coleção",),
    )
    values.update(extra)
    return ObjectFact(name=name, object_type="MESH", triangle_count=triangles, **values)


def _broken(name):
    """Malha com contagem de shape keys inconsistente: gera SHAPE_KEY_COUNT_INCONSISTENT (erro)."""
    return _mesh(name, 100, shape_key_names=("Basis",), shape_key_count=5)


def _collect(*, broken=()):
    def collect(names):
        facts = []
        for name in names:
            if name in broken:
                facts.append(_broken(name))
            elif name.endswith("_LOD1"):
                facts.append(_mesh(name, 500))
            elif name.endswith("_LOD2"):
                facts.append(_mesh(name, 200))
            else:
                facts.append(_mesh(name))
        return SceneFacts(objects=tuple(facts))

    return collect


def _generator(*, fail=False):
    calls: list[dict] = []

    def generate(names, levels, *, enabled=False, dry_run=True, base_facts=None, bpy_module=None):
        calls.append({"names": tuple(names), "enabled": enabled, "dry_run": dry_run})
        session = LodSession(items=plan_lods(names, levels, base_facts=base_facts, bpy_module=_NO_BPY), dry_run=dry_run)
        if dry_run:
            return session
        if fail:
            raise LodGenerationError("falha simulada na geração")
        session.created.extend(item.lod_name for item in session.applicable)
        return session

    generate.calls = calls  # type: ignore[attr-defined]
    return generate


def _exporter(*, success=True):
    calls: list[tuple[str, ...]] = []

    def export(names, *, output_dir, basename, export_format, overwrite):
        calls.append(tuple(names))
        status = ExportStatus.SUCCESS if success else ExportStatus.BLOCKED
        return ExportResult(
            success=success, status=status, target="mobile", profile="mobile",
            message="" if success else "bloqueado",
        )

    export.calls = calls  # type: ignore[attr-defined]
    return export


def _run(names=("SM_A",), **kwargs):
    defaults = dict(output_dir="unused", basename="SM_A", collect=_collect(), generate=_generator(), export=_exporter())
    defaults.update(kwargs)
    return run_mobile_flow(list(names), **defaults)


def test_default_run_is_a_dry_run_that_plans_lods_and_exports_nothing():
    generate, export = _generator(), _exporter()
    result = _run(generate_lods=True, generate=generate, export=export)
    assert result.ok
    assert result.stage("analyze").status in ("ok", "warning")
    assert result.stage("lod").status == "dry_run"
    assert result.stage("export").status == "dry_run"
    assert export.calls == []
    assert generate.calls == [{"names": ("SM_A",), "enabled": False, "dry_run": True}]
    assert [item.lod_name for item in result.lod_items] == ["SM_A_LOD1", "SM_A_LOD2"]
    assert result.created_lods == ()


def test_without_opt_in_the_lod_stage_is_skipped_but_the_plan_is_still_shown():
    result = _run(generate_lods=False, dry_run=True)
    assert result.stage("lod").status == "skipped"
    assert len(result.lod_items) == 2


def test_real_run_generates_checks_and_exports_base_then_its_lods_in_order():
    generate, export = _generator(), _exporter()
    result = _run(
        ("SM_A", "SM_B"), generate_lods=True, dry_run=False, generate=generate, export=export,
        basename="SM_A_B",
    )
    assert result.ok
    assert result.created_lods == ("SM_A_LOD1", "SM_A_LOD2", "SM_B_LOD1", "SM_B_LOD2")
    assert result.stage("lod_check").status in ("ok", "warning")
    assert export.calls == [(
        "SM_A", "SM_A_LOD1", "SM_A_LOD2", "SM_B", "SM_B_LOD1", "SM_B_LOD2",
    )]
    assert result.export_result is not None and result.export_result.success
    assert result.stage("export").status == "ok"


def test_validation_errors_block_every_later_stage():
    generate, export = _generator(), _exporter()
    result = _run(("SM_Bad",), collect=_collect(broken={"SM_Bad"}), generate=generate, export=export,
                  generate_lods=True, dry_run=False)
    assert not result.ok
    assert result.stage("analyze").status == "blocked"
    assert [result.stage(name).status for name in ("lod", "lod_check", "export")] == ["skipped"] * 3
    assert generate.calls == [] and export.calls == []


def test_lod_generation_failure_stops_the_flow_before_export():
    export = _exporter()
    result = _run(generate_lods=True, dry_run=False, generate=_generator(fail=True), export=export)
    assert not result.ok
    assert result.stage("lod").status == "failed"
    assert "falha simulada" in result.stage("lod").message
    assert result.stage("export").status == "skipped"
    assert export.calls == []


def test_lods_that_break_the_chain_block_the_export():
    export = _exporter()

    def collect(names):
        facts = [_mesh(name, 500 if name.endswith("_LOD1") else 1000) for name in names]
        facts = [_broken(item.name) if item.name.endswith("_LOD2") else item for item in facts]
        return SceneFacts(objects=tuple(facts))

    result = _run(generate_lods=True, dry_run=False, collect=collect, export=export)
    assert result.stage("lod_check").status == "blocked"
    assert result.stage("export").status == "skipped"
    assert export.calls == []
    assert not result.ok


def test_export_refusal_is_reported_as_a_failed_stage():
    result = _run(generate_lods=False, dry_run=False, export=_exporter(success=False))
    assert not result.ok
    assert result.stage("export").status == "failed"
    assert result.export_result is not None and not result.export_result.success


def test_result_serialises_to_json_and_stage_lookup_is_strict():
    result = _run(generate_lods=True, dry_run=True)
    document = json.loads(json.dumps(result.to_dict()))
    assert document["ok"] is True
    assert {stage["name"] for stage in document["stages"]} == {"analyze", "lod", "export"}
    with pytest.raises(KeyError):
        result.stage("nao_existe")


def test_an_empty_selection_is_refused_with_an_actionable_message():
    with pytest.raises(MobileFlowError, match="ao menos uma malha"):
        run_mobile_flow([], output_dir="unused", basename="x", collect=_collect(), generate=_generator(), export=_exporter())


def test_custom_levels_are_honoured_and_validated():
    result = _run(generate_lods=True, levels=[LodLevel(1, 0.3)])
    assert [item.lod_name for item in result.lod_items] == ["SM_A_LOD1"]
    assert result.lod_items[0].expected_triangles == 300
