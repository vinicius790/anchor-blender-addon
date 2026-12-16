"""ValidationReport helpers."""

from __future__ import annotations

from catalog_anchor.core.report import Issue, IssueLevel, ValidationReport


def test_report_ok_summary_and_merge():
    a = ValidationReport(checked=2)
    a.add(
        Issue(
            level=IssueLevel.WARNING,
            code="W1",
            message="aviso",
            path="SM_A",
        )
    )
    b = ValidationReport(checked=1)
    b.add(
        Issue(
            level=IssueLevel.ERROR,
            code="E1",
            message="erro",
            path="SM_B",
        )
    )
    assert a.ok is True
    merged = a.merge(b)
    assert merged.ok is False
    assert merged.checked == 3
    d = merged.to_dict()
    assert d["ok"] is False
    assert len(d["issues"]) == 2
    assert "errors=1" in merged.summary()
