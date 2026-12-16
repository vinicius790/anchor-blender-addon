"""Fundação do núcleo: Issue e ValidationReport (contrato de códigos, ordenação e serialização)."""

import dataclasses
import json

import pytest

from catalog_anchor.core.report import (
    ISSUE_CODE_PATTERN,
    InvalidIssueError,
    Issue,
    IssueLevel,
    ReportFormatError,
    ValidationIssue,
    ValidationReport,
)


def _issue(level=IssueLevel.WARNING, code="CODE_A", message="msg", path="obj"):
    return Issue(level, code, message, path)


# ---------------------------------------------------------------------------
# Issue
# ---------------------------------------------------------------------------


def test_validation_issue_is_the_same_type():
    assert ValidationIssue is Issue


def test_level_conversion_rank_and_serialization():
    assert Issue("error", "A_B", "m").level is IssueLevel.ERROR
    assert Issue(IssueLevel.INFO, "A_B", "m").level is IssueLevel.INFO
    assert [level.rank for level in (IssueLevel.ERROR, IssueLevel.WARNING, IssueLevel.INFO)] == [0, 1, 2]
    assert Issue("warning", "A", "m").to_dict() == {"level": "warning", "code": "A", "message": "m", "path": ""}


@pytest.mark.parametrize("level", ["fatal", "", None, 3, "ERROR"])
def test_invalid_level_is_rejected(level):
    with pytest.raises(InvalidIssueError, match="Nível de issue inválido"):
        Issue(level, "CODE", "m")


@pytest.mark.parametrize("code", ["UV_OVERLAP", "A", "A1", "A_1_B", "RULE_MODULE_FAILED", "X9"])
def test_valid_codes(code):
    assert ISSUE_CODE_PATTERN.fullmatch(code)
    assert Issue("info", code, "m").code == code


@pytest.mark.parametrize("code", ["", "uv_overlap", "Uv_Overlap", "1A", "_A", "A-B", "A B", "A\n", "AÇÃO", None, 5])
def test_invalid_codes_are_rejected(code):
    with pytest.raises(InvalidIssueError, match="Código de issue inválido"):
        Issue("info", code, "m")


def test_message_and_path_must_be_text():
    with pytest.raises(InvalidIssueError, match="mensagem da issue CODE"):
        Issue("info", "CODE", None)  # type: ignore[arg-type]
    with pytest.raises(InvalidIssueError, match="caminho da issue CODE"):
        Issue("info", "CODE", "m", None)  # type: ignore[arg-type]
    assert Issue("info", "CODE", "").path == ""


def test_issue_is_frozen_hashable_and_value_equal():
    issue = _issue()
    assert issue == _issue() and hash(issue) == hash(_issue()) and len({issue, _issue()}) == 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        issue.code = "OTHER"  # type: ignore[misc]
    assert issue != _issue(message="outra")


def test_issue_round_trip_and_format_errors():
    issue = _issue(IssueLevel.ERROR, "UV_MISSING", "sem UV", "SM_A")
    assert Issue.from_dict(issue.to_dict()) == issue
    assert Issue.from_dict(json.loads(json.dumps(issue.to_dict()))) == issue
    with pytest.raises(ReportFormatError, match="deve ser um objeto"):
        Issue.from_dict("texto")  # type: ignore[arg-type]
    with pytest.raises(ReportFormatError, match=r"ausentes=\['path'\]"):
        Issue.from_dict({"level": "info", "code": "A", "message": "m"})
    with pytest.raises(ReportFormatError, match=r"desconhecidas=\['extra'\]"):
        Issue.from_dict({**issue.to_dict(), "extra": 1})
    with pytest.raises(InvalidIssueError):
        Issue.from_dict({**issue.to_dict(), "code": "minusculo"})


def test_sort_key_orders_by_path_then_severity_then_code_then_message():
    issues = [
        Issue("info", "B", "m", "x"), Issue("error", "A", "m", "x"), Issue("info", "Z", "m", "a"),
        Issue("warning", "C", "m", "x"), Issue("error", "A", "a", "x"),
    ]
    ordered = sorted(issues, key=Issue.sort_key)
    assert [(i.path, i.level.value, i.code, i.message) for i in ordered] == [
        ("a", "info", "Z", "m"), ("x", "error", "A", "a"), ("x", "error", "A", "m"),
        ("x", "warning", "C", "m"), ("x", "info", "B", "m"),
    ]
    assert sorted(reversed(issues), key=Issue.sort_key) == ordered  # independe da ordem de entrada


# ---------------------------------------------------------------------------
# ValidationReport
# ---------------------------------------------------------------------------


def _report():
    report = ValidationReport(checked=3)
    report.add(Issue("warning", "W_B", "w", "b"))
    report.add(Issue("error", "E_A", "e", "a"))
    report.add(Issue("info", "I_C", "i", "c"))
    report.add(Issue("warning", "W_B", "w2", "b"))
    return report


def test_empty_report_is_ok():
    report = ValidationReport()
    assert report.ok and report.checked == 0 and report.issues == []
    assert report.summary() == "checked=0 errors=0 warnings=0 infos=0"
    assert report.to_dict() == {"ok": True, "checked": 0, "summary": "checked=0 errors=0 warnings=0 infos=0", "issues": []}
    assert report.count_by_level() == {"error": 0, "warning": 0, "info": 0}


def test_reports_do_not_share_default_issue_lists():
    first, second = ValidationReport(), ValidationReport()
    first.add(_issue())
    assert second.issues == []


def test_queries_by_level_and_code():
    report = _report()
    assert not report.ok
    assert [i.code for i in report.errors] == ["E_A"]
    assert [i.code for i in report.warnings] == ["W_B", "W_B"]
    assert [i.code for i in report.infos] == ["I_C"]
    assert report.has_code("W_B") and not report.has_code("OUTRO")
    assert [i.message for i in report.issues_with_code("W_B")] == ["w", "w2"]
    assert report.issues_with_code("OUTRO") == []
    assert report.codes() == ("E_A", "I_C", "W_B")
    assert report.count_by_level() == {"error": 1, "warning": 2, "info": 1}
    assert report.summary() == "checked=3 errors=1 warnings=2 infos=1"


def test_warnings_and_infos_do_not_block():
    report = ValidationReport(issues=[Issue("warning", "W", "m"), Issue("info", "I", "m")])
    assert report.ok


def test_sorted_issues_does_not_mutate_report():
    report = _report()
    before = list(report.issues)
    assert [i.path for i in report.sorted_issues()] == ["a", "b", "b", "c"]
    assert report.issues == before


def test_extend_preserves_order_and_duplicates_but_extend_unique_does_not():
    report = ValidationReport()
    one, two = _issue(code="ONE"), _issue(code="TWO")
    report.extend([one, two, one])
    assert report.issues == [one, two, one]
    fresh = ValidationReport(issues=[one])
    assert fresh.extend_unique([one, two, two, _issue(code="THREE")]) == 2
    assert [i.code for i in fresh.issues] == ["ONE", "TWO", "THREE"]
    assert fresh.extend_unique([]) == 0 and fresh.extend_unique(iter([one])) == 0


def test_extend_unique_rejects_non_issues_without_corrupting_the_report():
    report = ValidationReport(issues=[_issue()])
    with pytest.raises(InvalidIssueError, match="Esperada uma Issue; recebido: str"):
        report.extend_unique([_issue(code="NEW"), "texto"])  # type: ignore[list-item]
    assert [i.code for i in report.issues] == ["CODE_A", "NEW"]  # válidos anteriores ao erro já entraram


def test_deduplicate_keeps_first_occurrence():
    report = _report()
    report.add(report.issues[0])
    assert report.deduplicate() == 1
    assert [i.code for i in report.issues] == ["W_B", "E_A", "I_C", "W_B"]
    assert report.deduplicate() == 0


def test_to_dict_has_exact_stable_keys_and_round_trips():
    report = _report()
    payload = report.to_dict()
    assert list(payload) == ["ok", "checked", "summary", "issues"]
    assert payload["ok"] is False and payload["checked"] == 3 and len(payload["issues"]) == 4
    assert json.loads(json.dumps(payload)) == payload
    restored = ValidationReport.from_dict(json.loads(json.dumps(payload)))
    assert restored.issues == report.issues and restored.checked == 3
    assert ValidationReport.from_dict({}).issues == [] and ValidationReport.from_dict({}).checked == 0


@pytest.mark.parametrize("data,fragment", [
    ("texto", "deve ser um objeto"),
    ({"checked": -1}, "checked deve ser um inteiro não negativo"),
    ({"checked": True}, "checked deve ser um inteiro não negativo"),
    ({"checked": "3"}, "checked deve ser um inteiro não negativo"),
    ({"issues": "x"}, "issues deve ser uma lista"),
    ({"issues": [3]}, "Issue serializada deve ser um objeto"),
])
def test_from_dict_rejects_malformed_reports(data, fragment):
    with pytest.raises(ReportFormatError, match=fragment):
        ValidationReport.from_dict(data)


def test_merge_creates_new_report_with_summed_checked():
    left, right = _report(), ValidationReport(issues=[_issue(code="RIGHT")], checked=2)
    merged = left.merge(right)
    assert merged.checked == 5 and len(merged.issues) == 5 and merged.issues[-1].code == "RIGHT"
    assert len(left.issues) == 4 and len(right.issues) == 1 and merged is not left
