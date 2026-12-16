"""Testes das convenções canônicas e da API de compatibilidade."""

from catalog_anchor.naming import suggest, valid
from catalog_anchor.core.naming import AssetKind, classify_name, validate_name


def test_asset_names_use_canonical_rules():
    assert valid("SM_Crate")
    assert not valid("Wood")
    assert classify_name("SKEL_Hero").kind is AssetKind.SKELETON
    assert classify_name("SM_Crate_LOD1").kind is AssetKind.LOD_PART


def test_suggest_control_name_remains_available():
    assert suggest("Hip") == "CTRL_C_Hip"


def test_name_validation_rejects_wrong_kind_and_invalid_characters():
    wrong = validate_name("M_Wood", allowed_kinds={AssetKind.STATIC_MESH})
    assert any(issue.code == "NAME_WRONG_KIND" for issue in wrong)
    invalid = validate_name("SM_Crate/../../escape")
    assert any(issue.code == "NAME_INVALID" for issue in invalid)


def test_validate_name_never_raises_for_non_text_names():
    for bad in (None, 5, 1.5, b"SM_A", ["SM_A"]):
        issues = validate_name(bad)
        assert [issue.code for issue in issues] == ["NAME_INVALID"], bad
        assert all(isinstance(issue.path, str) for issue in issues)
    assert classify_name(None).kind is AssetKind.UNKNOWN
    assert [issue.code for issue in validate_name("")] == ["NAME_INVALID"]
