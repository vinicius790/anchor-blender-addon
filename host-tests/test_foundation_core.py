"""Fundação do núcleo: extensão de regras por módulos (RULE_MODULES), opções efetivas e isolamento de falhas."""

import importlib
import inspect
import logging
import sys
import types

import pytest

from catalog_anchor.core import rules
from catalog_anchor.core.models import Budget, BudgetError, ObjectFact, RuleOptions, SceneFacts
from catalog_anchor.core.profiles import GENERIC_PROFILE, MOBILE_BUDGET, TargetProfile, get_profile
from catalog_anchor.core.report import Issue, IssueLevel, ValidationReport


def _mesh(**kwargs):
    base = dict(name="SM_Crate", object_type="MESH", has_uv_map=True, uv_count=1, material_names=("M_Wood",),
                material_slot_count=1, collection_names=("Assets",), is_selected=True)
    base.update(kwargs)
    return ObjectFact(**base)


def _scene(*objects):
    return SceneFacts(objects=objects or (_mesh(),))


def _install(monkeypatch, name, check=None, *, attribute=True):
    """Registra um módulo falso em ``sys.modules`` e o devolve."""
    module = types.ModuleType(name)
    if attribute:
        module.check_scene = check
    monkeypatch.setitem(sys.modules, name, module)
    return module


def _use_modules(monkeypatch, *names):
    monkeypatch.setattr(rules, "RULE_MODULES", tuple(names))


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _capture_logs(monkeypatch):
    handler = _Records()
    handler.previous_level = rules.LOGGER.level
    monkeypatch.setattr(rules.LOGGER, "propagate", False)
    rules.LOGGER.addHandler(handler)
    rules.LOGGER.setLevel(logging.DEBUG)
    return handler


def _release_logs(handler):
    rules.LOGGER.removeHandler(handler)
    rules.LOGGER.setLevel(handler.previous_level)


# ---------------------------------------------------------------------------
# Contrato público
# ---------------------------------------------------------------------------


def test_rule_module_registry_and_signature_contract():
    assert rules.RULE_MODULES == ("catalog_anchor.core.rules_geometry", "catalog_anchor.core.rules_data")
    assert rules.RULE_ENTRY_POINT == "check_scene"
    signature = inspect.signature(rules.validate_scene_facts)
    assert list(signature.parameters) == ["scene", "selection_only", "profile", "options"]
    assert signature.parameters["options"].default is None and signature.parameters["selection_only"].default is False
    assert signature.parameters["scene"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert signature.parameters["options"].kind is inspect.Parameter.KEYWORD_ONLY
    assert {"RULE_MODULES", "RuleModuleError", "run_rule_modules", "effective_rule_options"} <= set(rules.__all__)


@pytest.mark.parametrize("name", list(rules.RULE_MODULES))
def test_existing_rule_modules_follow_the_contract(name):
    try:
        module = importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:
            pytest.skip(f"{name} ainda não existe")
        raise
    check = getattr(module, "check_scene")
    assert callable(check)
    result = check(SceneFacts(), GENERIC_PROFILE, RuleOptions())
    assert isinstance(result, list) and all(isinstance(item, Issue) for item in result)
    assert not [item for item in result if item.level is IssueLevel.ERROR]  # cena vazia nunca bloqueia


def test_real_modules_run_end_to_end_without_blocking_a_clean_scene():
    report = rules.validate_scene_facts(_scene(), profile=get_profile("mobile"))
    assert not report.has_code(rules.CODE_RULE_MODULE_FAILED) and not report.has_code(rules.CODE_RULE_MODULE_INVALID)


# ---------------------------------------------------------------------------
# Importação preguiçosa
# ---------------------------------------------------------------------------


def test_missing_rule_modules_are_ignored_and_legacy_signature_works(monkeypatch):
    _use_modules(monkeypatch, "catalog_anchor.core._modulo_inexistente_xyz")
    report = rules.validate_scene_facts(_scene())
    assert not report.errors
    assert rules.validate_scene_facts(_scene(), selection_only=True, profile=None).checked == 1


def test_load_rule_module_ignores_only_the_module_itself():
    assert rules._load_rule_module("catalog_anchor.core._modulo_inexistente_xyz") is None
    with pytest.raises(ModuleNotFoundError):  # pacote-pai ausente: instalação quebrada, não "módulo opcional"
        rules._load_rule_module("catalog_anchor_pacote_ausente_xyz.sub")


def test_nested_module_not_found_is_not_swallowed(monkeypatch):
    name = "catalog_anchor_fake_rules_broken"

    def _import(requested):
        raise ModuleNotFoundError("No module named 'dep_inexistente'", name="dep_inexistente")

    monkeypatch.setattr(rules.importlib, "import_module", _import)
    _use_modules(monkeypatch, name)
    with pytest.raises(ModuleNotFoundError, match="dep_inexistente"):
        rules.validate_scene_facts(_scene())


def test_other_import_errors_propagate(monkeypatch):
    def _import(requested):
        raise ImportError("cannot import name 'x'")

    monkeypatch.setattr(rules.importlib, "import_module", _import)
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_import_error")
    with pytest.raises(ImportError, match="cannot import name"):
        rules.validate_scene_facts(_scene())


def test_missing_modules_are_logged_at_debug_only(monkeypatch):
    handler = _capture_logs(monkeypatch)
    try:
        rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor.core._modulo_inexistente_xyz",))
    finally:
        _release_logs(handler)
    assert [r.levelno for r in handler.records] == [logging.DEBUG]


# ---------------------------------------------------------------------------
# Argumentos entregues aos módulos e ordenação
# ---------------------------------------------------------------------------


def test_modules_receive_scope_profile_and_effective_options(monkeypatch):
    calls = []

    def check_scene(facts, profile, options):
        calls.append((tuple(o.name for o in facts.objects), profile, options))
        return [Issue(IssueLevel.WARNING, "FAKE_B", "b", "z"), Issue(IssueLevel.WARNING, "FAKE_A", "a", "a")]

    _install(monkeypatch, "catalog_anchor_fake_rules_a", check_scene)
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_a")
    scene = _scene(_mesh(), _mesh(name="SM_Other", is_selected=False))
    mobile = get_profile("mobile")

    report = rules.validate_scene_facts(scene, selection_only=True, profile=mobile,
                                        options=RuleOptions(budget=Budget(max_triangles=500)))
    names, profile, options = calls[-1]
    assert names == ("SM_Crate",) and profile is mobile
    assert options.budget.max_triangles == 500 and options.budget.max_materials == MOBILE_BUDGET.max_materials
    assert options.inherit_profile_budget is False
    assert [i.code for i in report.issues if i.code.startswith("FAKE_")] == ["FAKE_A", "FAKE_B"]

    rules.validate_scene_facts(scene)
    names, profile, options = calls[-1]
    assert names == ("SM_Crate", "SM_Other") and profile is GENERIC_PROFILE and options == RuleOptions()


def test_validation_is_reproducible_and_does_not_touch_the_scene(monkeypatch):
    def check_scene(facts, profile, options):
        return [Issue(IssueLevel.INFO, "FAKE_C", "c", "q"), Issue(IssueLevel.ERROR, "FAKE_A", "a", "q")]

    _install(monkeypatch, "catalog_anchor_fake_rules_repeat", check_scene)
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_repeat")
    scene = _scene(_mesh(), _mesh(name="SM_Other", is_selected=False))
    snapshot = hash(scene)
    first = rules.validate_scene_facts(scene, selection_only=True, profile=get_profile("mobile"))
    second = rules.validate_scene_facts(scene, selection_only=True, profile=get_profile("mobile"))
    assert first.to_dict() == second.to_dict() and hash(scene) == snapshot
    assert [i.code for i in first.issues if i.path == "q"] == ["FAKE_A", "FAKE_C"]


def test_module_order_is_the_declared_order_and_each_module_is_sorted(monkeypatch):
    def first(facts, profile, options):
        return [Issue("warning", "Z_LAST", "m", "z"), Issue("warning", "A_FIRST", "m", "a")]

    def second(facts, profile, options):
        return [Issue("warning", "M_SECOND", "m", "m")]

    _install(monkeypatch, "catalog_anchor_fake_rules_first", first)
    _install(monkeypatch, "catalog_anchor_fake_rules_second", second)
    forward = rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_first", "catalog_anchor_fake_rules_second"))
    backward = rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_second", "catalog_anchor_fake_rules_first"))
    assert [i.code for i in forward] == ["A_FIRST", "Z_LAST", "M_SECOND"]
    assert [i.code for i in backward] == ["M_SECOND", "A_FIRST", "Z_LAST"]


def test_duplicates_are_removed_within_between_modules_and_against_basic_rules(monkeypatch):
    duplicate = Issue("warning", "DUP_CODE", "igual", "obj")
    basic = Issue("warning", "OBJECT_WITHOUT_COLLECTION", "Objeto sem Collection de usuário identificada.", "SM_Loose")

    _install(monkeypatch, "catalog_anchor_fake_rules_dup_a", lambda f, p, o: [duplicate, duplicate, basic])
    _install(monkeypatch, "catalog_anchor_fake_rules_dup_b", lambda f, p, o: [duplicate, Issue("info", "ONLY_B", "b")])
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_dup_a", "catalog_anchor_fake_rules_dup_b")
    report = rules.validate_scene_facts(_scene(_mesh(name="SM_Loose", collection_names=())))
    assert report.issues.count(duplicate) == 1 and report.issues.count(basic) == 1 and report.has_code("ONLY_B")
    assert len(report.issues) == len(set(report.issues))


# ---------------------------------------------------------------------------
# Falhas isoladas em módulos
# ---------------------------------------------------------------------------


def test_failing_module_becomes_a_blocking_issue_and_other_modules_still_run(monkeypatch):
    def boom(facts, profile, options):
        raise RuntimeError("falha interna")

    _install(monkeypatch, "catalog_anchor_fake_rules_boom", boom)
    _install(monkeypatch, "catalog_anchor_fake_rules_ok", lambda f, p, o: [Issue("info", "STILL_RUNS", "m")])
    handler = _capture_logs(monkeypatch)
    try:
        issues = rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_boom", "catalog_anchor_fake_rules_ok"))
    finally:
        _release_logs(handler)
    failed = [i for i in issues if i.code == rules.CODE_RULE_MODULE_FAILED]
    assert len(failed) == 1 and failed[0].level is IssueLevel.ERROR and failed[0].path == rules.RULES_PATH
    assert "catalog_anchor_fake_rules_boom" in failed[0].message and "RuntimeError: falha interna" in failed[0].message
    assert "bloqueada" in failed[0].message
    assert any(i.code == "STILL_RUNS" for i in issues)
    error_records = [r for r in handler.records if r.levelno == logging.ERROR]
    assert error_records and error_records[0].exc_info is not None  # traceback preservado no log


def test_failing_module_blocks_the_report(monkeypatch):
    def boom(facts, profile, options):
        raise ValueError("x")

    _install(monkeypatch, "catalog_anchor_fake_rules_block", boom)
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_block")
    handler = _capture_logs(monkeypatch)
    try:
        report = rules.validate_scene_facts(_scene())
    finally:
        _release_logs(handler)
    assert not report.ok and report.has_code(rules.CODE_RULE_MODULE_FAILED)


@pytest.mark.parametrize("attribute,value", [(True, None), (True, "nao-chamavel"), (False, None)])
def test_module_without_callable_entry_point_is_invalid(monkeypatch, attribute, value):
    _install(monkeypatch, "catalog_anchor_fake_rules_noentry", value, attribute=attribute)
    handler = _capture_logs(monkeypatch)
    try:
        issues = rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_noentry",))
    finally:
        _release_logs(handler)
    assert [i.code for i in issues] == [rules.CODE_RULE_MODULE_INVALID]
    assert "não expõe a função check_scene" in issues[0].message and issues[0].level is IssueLevel.ERROR


@pytest.mark.parametrize("result,expected_codes", [
    (None, []),
    ([], []),
    ((Issue("info", "TUPLE_OK", "m"),), ["TUPLE_OK"]),
    (iter([Issue("info", "ITER_OK", "m")]), ["ITER_OK"]),
    ("texto", [rules.CODE_RULE_MODULE_INVALID]),
    (5, [rules.CODE_RULE_MODULE_INVALID]),
    (Issue("info", "SOLO", "m"), [rules.CODE_RULE_MODULE_INVALID]),
    ([Issue("info", "GOOD", "m"), {"code": "X"}, 3], ["GOOD", rules.CODE_RULE_MODULE_INVALID]),
])
def test_module_results_are_validated(monkeypatch, result, expected_codes):
    _install(monkeypatch, "catalog_anchor_fake_rules_result", lambda f, p, o: result)
    handler = _capture_logs(monkeypatch)
    try:
        issues = rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_result",))
    finally:
        _release_logs(handler)
    assert sorted(i.code for i in issues) == sorted(expected_codes)
    if rules.CODE_RULE_MODULE_INVALID in expected_codes:
        invalid = next(i for i in issues if i.code == rules.CODE_RULE_MODULE_INVALID)
        assert "não são ValidationIssue" in invalid.message and invalid.level is IssueLevel.ERROR


def test_strict_mode_raises_instead_of_converting(monkeypatch):
    def boom(facts, profile, options):
        raise KeyError("k")

    _install(monkeypatch, "catalog_anchor_fake_rules_strict_boom", boom)
    with pytest.raises(rules.RuleModuleError, match="falhou com KeyError") as info:
        rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_strict_boom",), strict=True)
    assert info.value.module == "catalog_anchor_fake_rules_strict_boom" and isinstance(info.value.__cause__, KeyError)

    _install(monkeypatch, "catalog_anchor_fake_rules_strict_bad", lambda f, p, o: ["x"])
    with pytest.raises(rules.RuleModuleError, match="não são ValidationIssue"):
        rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_strict_bad",), strict=True)

    _install(monkeypatch, "catalog_anchor_fake_rules_strict_none", None)
    with pytest.raises(rules.RuleModuleError, match="não expõe a função check_scene"):
        rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_strict_none",), strict=True)

    _install(monkeypatch, "catalog_anchor_fake_rules_strict_ok", lambda f, p, o: [Issue("info", "FINE", "m")])
    ok = rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_strict_ok",), strict=True)
    assert [i.code for i in ok] == ["FINE"]
    assert issubclass(rules.RuleModuleError, RuntimeError)


def test_run_rule_modules_defaults_use_generic_profile_and_default_options(monkeypatch):
    seen = []
    _install(monkeypatch, "catalog_anchor_fake_rules_defaults", lambda f, p, o: seen.append((p, o)) or [])
    assert rules.run_rule_modules(SceneFacts(), modules=("catalog_anchor_fake_rules_defaults",)) == []
    assert seen == [(GENERIC_PROFILE, RuleOptions())]


# ---------------------------------------------------------------------------
# Opções efetivas (orçamento do perfil x explícito)
# ---------------------------------------------------------------------------


def test_effective_options_defaults_and_inheritance():
    assert rules.effective_rule_options(None, None) == RuleOptions()
    explicit = RuleOptions(budget=Budget(max_triangles=10), uv_distortion_check=True)
    assert rules.effective_rule_options(None, explicit) is explicit
    assert rules.effective_rule_options(get_profile("web"), explicit) is explicit  # perfil sem orçamento

    inherited = rules.effective_rule_options(get_profile("mobile"), None)
    assert inherited.budget == MOBILE_BUDGET and inherited.inherit_profile_budget is False

    merged = rules.effective_rule_options(get_profile("mobile"), explicit)
    assert merged.budget.max_triangles == 10 and merged.budget.max_texture_size_px == MOBILE_BUDGET.max_texture_size_px
    assert merged.uv_distortion_check is True and merged.inherit_profile_budget is False


def test_effective_options_respect_already_resolved_budgets():
    resolved = RuleOptions(budget=Budget(max_triangles=77), inherit_profile_budget=False)
    assert rules.effective_rule_options(get_profile("mobile"), resolved) is resolved  # nada reaplicado
    stripped = RuleOptions(inherit_profile_budget=False)
    assert rules.effective_rule_options(get_profile("mobile"), stripped).budget is None


def test_effective_options_do_not_mutate_inputs():
    explicit = RuleOptions(budget=Budget(max_materials=9))
    rules.effective_rule_options(get_profile("mobile"), explicit)
    assert explicit.budget == Budget(max_materials=9) and explicit.inherit_profile_budget is True
    assert get_profile("mobile").budget is MOBILE_BUDGET


def test_inconsistent_profile_and_explicit_budget_raise_budget_error():
    explicit = RuleOptions(budget=Budget(max_texel_density_px_per_m=10.0))
    with pytest.raises(BudgetError, match="maior que"):
        rules.effective_rule_options(get_profile("mobile"), explicit)
    with pytest.raises(BudgetError):
        rules.validate_scene_facts(_scene(), profile=get_profile("mobile"), options=explicit)
    with pytest.raises(BudgetError):
        rules.run_rule_modules(SceneFacts(), get_profile("mobile"), explicit)


def test_custom_profile_budget_is_inherited_by_modules(monkeypatch):
    seen = []
    _install(monkeypatch, "catalog_anchor_fake_rules_budget", lambda f, p, o: seen.append(o) or [])
    profile = TargetProfile(id="studio", label="Studio", default_format="GLB", supported_formats=("GLB",),
                            budget=Budget(max_triangles=123, max_materials=3))
    rules.run_rule_modules(SceneFacts(), profile, RuleOptions(budget=Budget(max_materials=5)),
                           modules=("catalog_anchor_fake_rules_budget",))
    assert seen[0].budget == Budget(max_triangles=123, max_materials=5)


# ---------------------------------------------------------------------------
# Integração com as regras básicas
# ---------------------------------------------------------------------------


def test_basic_rules_still_report_before_module_issues(monkeypatch):
    _install(monkeypatch, "catalog_anchor_fake_rules_tail", lambda f, p, o: [Issue("info", "TAIL_RULE", "m", "aaa")])
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_tail")
    report = rules.validate_scene_facts(_scene(_mesh(uv_count=0, has_uv_map=False)))
    codes = [i.code for i in report.issues]
    assert "UV_MISSING" in codes and codes[-1] == "TAIL_RULE"


def test_selection_scope_is_applied_before_rule_modules(monkeypatch):
    seen = []
    _install(monkeypatch, "catalog_anchor_fake_rules_scope", lambda f, p, o: seen.append(f.objects) or [])
    _use_modules(monkeypatch, "catalog_anchor_fake_rules_scope")
    scene = _scene(_mesh(is_selected=False), _mesh(name="SM_B", is_selected=True))
    rules.validate_scene_facts(scene, selection_only=True)
    assert [o.name for o in seen[-1]] == ["SM_B"]
    rules.validate_scene_facts(scene, selection_only=False)
    assert len(seen[-1]) == 2 and seen[-1] is scene.objects


def test_empty_scene_still_reports_nothing_to_check(monkeypatch):
    _use_modules(monkeypatch)
    report = rules.validate_scene_facts(SceneFacts())
    assert isinstance(report, ValidationReport) and report.has_code("NOTHING_TO_CHECK") and report.ok
