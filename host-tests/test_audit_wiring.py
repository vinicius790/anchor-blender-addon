"""Regressões da auditoria de consistência: recursos configuráveis precisam chegar à validação.

* ``rules.naming_preset`` (``catalog_anchor.toml``/preset) era aceito e validado, mas nenhuma regra o consumia.
* Métricas de UV e convexidade de colisão são opt-in no coletor; a UI e a CLI headless nunca as ligavam,
  então ``UV_OVERLAP``/``UV_TEXEL_DENSITY_*`` (presets ``mobile``) e ``COLLISION_NOT_CONVEX`` nunca disparavam.
"""

from __future__ import annotations

from pathlib import Path
import sys
import types

import pytest

from catalog_anchor.adapters.blender.scene_collector import collect_options_for_rules
from catalog_anchor.core.config import resolve_config
from catalog_anchor.core.models import Budget, ObjectFact, RuleOptions, SceneFacts
from catalog_anchor.core.profiles import get_profile
from catalog_anchor.core.rules import validate_scene_facts

ROOT = Path(__file__).resolve().parents[1]


def _mesh(name, **kwargs):
    base = dict(object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",))
    base.update(kwargs)
    return ObjectFact(name=name, **base)


# --- naming_preset ---------------------------------------------------------------------------------------


def test_naming_preset_option_is_enforced_by_validation():
    scene = SceneFacts(objects=(_mesh("Crate Big"),))
    without = {issue.code for issue in validate_scene_facts(scene, options=RuleOptions()).issues}
    with_preset = {issue.code for issue in validate_scene_facts(scene, options=RuleOptions(naming_preset="unreal")).issues}
    assert not any(code.startswith("NAMING_") for code in without)
    assert {"NAMING_PREFIX_MISSING", "NAMING_INVALID_CHARS"} <= with_preset


def test_naming_preset_respects_the_naming_group_switch():
    scene = SceneFacts(objects=(_mesh("Crate Big"),))
    options = RuleOptions(naming_preset="unreal").with_groups(disable=["naming"])
    codes = {issue.code for issue in validate_scene_facts(scene, options=options).issues}
    assert not any(code.startswith("NAMING_") for code in codes)


def test_naming_preset_from_resolved_project_config_reaches_the_rules(tmp_path):
    (tmp_path / "catalog_anchor.toml").write_text('schema_version = 1\n[rules]\nnaming_preset = "unreal"\n', encoding="utf-8")
    from catalog_anchor.application.integration import ExportSettings, resolve_settings

    config = resolve_settings(ExportSettings(target="unreal", project_dir=str(tmp_path)))
    assert config.options.naming_preset == "unreal"
    report = validate_scene_facts(SceneFacts(objects=(_mesh("Crate"),)), profile=config.profile, options=config.options)
    assert any(issue.code == "NAMING_PREFIX_MISSING" for issue in report.issues)


# --- opções de coleta derivadas das regras ---------------------------------------------------------------


def test_collect_options_enable_convexity_only_for_ucx_when_collision_group_is_on():
    options = collect_options_for_rules(RuleOptions())
    assert options.convexity is True and options.deep_topology is False
    assert options.convexity_filter("UCX_SM_Crate_01") is True
    assert options.convexity_filter("UBX_SM_Crate") is False and options.convexity_filter("SM_Crate") is False
    off = collect_options_for_rules(RuleOptions().with_groups(disable=["collision"]))
    assert off.convexity is False and off.convexity_filter is None


def test_collect_options_enable_uv_metrics_only_when_a_rule_consumes_them():
    assert collect_options_for_rules(RuleOptions()).uv_metrics is False
    assert collect_options_for_rules(RuleOptions(uv_distortion_check=True)).uv_metrics is True
    assert collect_options_for_rules(RuleOptions(budget=Budget(max_uv_overlap_ratio=0.1))).uv_metrics is True
    assert collect_options_for_rules(RuleOptions(budget=Budget(min_texel_density_px_per_m=64.0))).uv_metrics is True
    disabled = RuleOptions(uv_distortion_check=True).with_groups(disable=["uv"])
    assert collect_options_for_rules(disabled).uv_metrics is False


def test_collect_options_inherit_the_profile_budget_and_keep_deep_topology():
    # O perfil mobile traz limites de UV; sem herança do orçamento a análise ficaria desligada.
    mobile = get_profile("mobile")
    assert collect_options_for_rules(RuleOptions(), mobile).uv_metrics is True
    assert collect_options_for_rules(RuleOptions(), get_profile("unreal")).uv_metrics is False
    assert collect_options_for_rules(RuleOptions(), deep_topology=True).deep_topology is True


def test_mobile_preset_turns_uv_analysis_on():
    config = resolve_config("unity", preset="mobile")
    assert collect_options_for_rules(config.options, config.profile).uv_metrics is True


# --- operadores e CLI passam as opções ao coletor ---------------------------------------------------------


def _fake_bpy():
    bpy = types.ModuleType("bpy")

    class _Props:
        def __getattr__(self, kind):
            return lambda **kw: (kind, kw)

    bpy.props = _Props()
    bpy.types = types.SimpleNamespace(Operator=object, Panel=object, WindowManager=type("WM", (), {}))
    bpy.path = types.SimpleNamespace(abspath=lambda value: value)
    bpy.data = types.SimpleNamespace(filepath="", texts={})
    bpy.context = types.SimpleNamespace()
    return bpy


def _purge_ui_modules():
    for name in [n for n in sys.modules if n.startswith("catalog_anchor.operators") or n.startswith("catalog_anchor.ui")]:
        del sys.modules[name]


def test_export_operator_derives_collect_options_from_the_selected_preset():
    try:
        sys.modules["bpy"] = _fake_bpy()
        _purge_ui_modules()
        from catalog_anchor.operators import export_op

        op = types.SimpleNamespace(
            target="UNITY", preset="MOBILE", exporter="AUTO", export_format="AUTO", budget_max_triangles=0,
            budget_max_materials=0, budget_max_texture_px=0, material_sidecar=False, verify_gltf=False, khronos=False, report_html=False,
        )
        assert export_op._collect_options(op).uv_metrics is True
        op.preset = "NONE"
        default = export_op._collect_options(op)
        assert default.uv_metrics is False and default.convexity is True
        op.preset = "NONEXISTENT"
        assert export_op._collect_options(op) is None  # configuração inválida: run_export reporta o erro acionável
    finally:
        sys.modules.pop("bpy", None)
        _purge_ui_modules()


def test_validate_and_headless_entry_points_pass_collect_options_to_the_collector():
    validate_source = (ROOT / "catalog_anchor/operators/validate_op.py").read_text(encoding="utf-8")
    export_source = (ROOT / "catalog_anchor/operators/export_op.py").read_text(encoding="utf-8")
    headless_source = (ROOT / "tools/run_headless_export.py").read_text(encoding="utf-8")
    export_settings_source = (ROOT / "catalog_anchor/operators/export_settings.py").read_text(encoding="utf-8")
    assert "collect_options_for_rules" in validate_source
    assert "collect_options_for_rules" in headless_source
    # export_op delega a collect_options_for (export_settings), que chama collect_options_for_rules.
    assert "collect_options_for as _collect_options" in export_source
    assert "collect_options_for_rules(" in export_settings_source
    # Nenhuma chamada de coleta destinada a validar/exportar pode ignorar as opções derivadas.
    assert validate_source.count("collect_scene_facts(context, options=collect_options)") == 1
    assert "collect_scene_facts(context, objects=objects, options=collect_options)" in validate_source
    assert export_source.count("options=_collect_options(self)") == 1
    assert headless_source.count("options=collect_options") == 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
