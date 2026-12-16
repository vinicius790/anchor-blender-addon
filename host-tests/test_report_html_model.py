"""Testes do modelo do relatório HTML: normalização do manifesto e da validação (P4-8)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from catalog_anchor.core import report_html as rh
from catalog_anchor.core.report import Issue, IssueLevel, ValidationReport

ROOT = Path(__file__).resolve().parents[1]
SHA_A = "a" * 64
SHA_B = "0123456789abcdef" * 4


def make_manifest() -> dict:
    """Manifesto 3.1 sintético com materiais, texturas, malhas, arquivos e verificação."""
    return {
        "schema": "catalog_anchor.export_manifest/v3.1",
        "schema_version": 3,
        "asset": {"name": "Crate_Demo", "id": "abc123", "source_blend": "crate.blend", "source_scene": "Scene"},
        "export": {
            "target": "godot", "profile": "godot", "format": "GLB", "status": "exported",
            "addon_version": "1.3.0", "blender_version": "4.2.0",
            "options": {"include_related": True, "apply_modifiers": False},
            "output_files": [
                {"path": "crate.glb", "format": "GLB", "size_bytes": 2048, "sha256": SHA_A},
                {"path": "crate.catalog.json", "format": "JSON", "size_bytes": 512, "sha256": "XYZ"},
            ],
            "verification": {
                "level": "local_structural",
                "external_validator": "khronos",
                "external": [
                    {"kind": "gltf_validator", "tool": "gltf-validator", "version": "2.0.0", "passed": True, "details": "ok"},
                    {"kind": "engine_import", "tool": "godot", "version": "4.3", "passed": False},
                ],
            },
        },
        "coordinate_system": {"unit_system": "METRIC", "unit_scale": 1.0, "unit_name": "meter", "file_handedness": "right"},
        "meshes": [
            {"name": "SM_B", "kind": "static_mesh", "triangle_count": 80, "vertex_count": 42, "materials": ["M_Wood"], "dimensions": [1, 2, 3.5]},
            {"name": "SM_A", "kind": "lod_part", "lod_index": 1, "triangle_count": 20, "materials": ["M_Metal"]},
        ],
        "materials": [
            {
                "name": "M_Wood", "used_by": ["SM_B", "SM_A", "SM_B"],
                "values": {"base_color": [0.5, 0.25, 0.1, 0.5], "metallic": 0.0, "roughness": 0.68, "alpha": 1.0,
                           "emission_color": [1, 1, 1, 1], "emission_strength": 2.0, "normal_strength": 1.0, "ior": 1.45},
                "evaluation": "constant", "warnings": ["texture ignored", {"code": "W1", "message": "msg"}],
                "image_names": ["wood.png"],
            },
            {"name": "M_Metal", "diffuse_color": [0.8, 0.8, 0.8, 1.0], "principled_pbr": {"metallic": 1.0}, "evaluation": "not_evaluated"},
        ],
        "textures": [
            {"name": "wood", "image_name": "wood.png", "path_hint": "C:\\Users\\bob\\tex\\wood.png", "file_exists": True,
             "color_space": "sRGB", "users_materials": ["M_Wood"], "size": [2048, 1024]},
            {"name": "packed", "image_name": "p.png", "packed": True},
            {"name": "gen", "generated": True},
            {"name": "udim", "tiled": True, "path_hint": "//tex/udim.<UDIM>.png"},
        ],
        "profile_info": {"label": "Godot 4", "notes": ["Nota A", ""]},
    }


def make_validation() -> ValidationReport:
    report = ValidationReport(checked=7)
    report.add(Issue("warning", "UV_OVERLAP", "UVs sobrepostos", "SM_B"))
    report.add(Issue("error", "NAME_INVALID", "Nome inválido", "Bad Name"))
    report.add(Issue("info", "NOTE_X", "Nota", ""))
    report.add(Issue("error", "NAME_INVALID", "Nome inválido", "Another"))
    return report


# --------------------------------------------------------------------------- modelo

def test_model_from_full_manifest_is_sorted_and_normalized():
    model = rh.build_report_model(make_manifest(), make_validation())
    assert model.has_manifest and model.schema == "catalog_anchor.export_manifest/v3.1"
    assert [m.name for m in model.meshes] == ["SM_A", "SM_B"]
    assert [m.name for m in model.materials] == ["M_Metal", "M_Wood"]
    wood = model.materials[1]
    assert wood.used_by == ("SM_A", "SM_B")
    assert wood.base_color == (0.5, 0.25, 0.1, 0.5) and wood.base_color_source == "values"
    assert wood.textures == ("wood.png",)
    assert wood.warnings == ("texture ignored", "W1: msg")
    assert wood.extra_values == (("ior", 1.45),)
    assert wood.emission_strength == 2.0 and wood.evaluation == "constant"
    metal = model.materials[0]
    assert metal.base_color == (0.8, 0.8, 0.8, 1.0) and metal.base_color_source == "viewport"
    assert metal.metallic == 1.0 and metal.evaluation == "not_evaluated"
    assert model.total_triangles == 100
    assert model.meshes[1].dimensions == (1.0, 2.0, 3.5)
    assert model.profile_label == "Godot 4" and model.profile_notes == ("Nota A",)


def test_texture_rows_origin_and_resolution():
    model = rh.build_report_model(make_manifest())
    by_name = {row.name: row for row in model.textures}
    assert by_name["wood"].origin == "external" and by_name["wood"].resolution == (2048, 1024)
    assert by_name["wood"].materials == ("M_Wood",) and by_name["wood"].file_exists is True
    assert by_name["packed"].origin == "packed"
    assert by_name["gen"].origin == "generated"
    assert by_name["udim"].origin == "udim"
    assert by_name["gen"].resolution is None


def test_file_rows_hash_validity_and_totals():
    model = rh.build_report_model(make_manifest())
    rows = {row.path: row for row in model.files}
    assert rows["crate.glb"].hash_valid and not rows["crate.catalog.json"].hash_valid
    assert model.total_bytes == 2560
    assert rh.FileRow("x", sha256=SHA_B).hash_valid
    assert not rh.FileRow("x", sha256=SHA_B.upper()).hash_valid
    assert not rh.FileRow("x").hash_valid


def test_verification_pairs_keep_external_records():
    model = rh.build_report_model(make_manifest())
    data = dict(model.verification)
    assert data["level"] == "local_structural" and data["external_validator"] == "khronos"
    assert len(data["external"]) == 2


@pytest.mark.parametrize(
    ("issues", "verdict"),
    [
        ([], "passed"),
        ([Issue("info", "NOTE_X", "m")], "passed"),
        ([Issue("warning", "W_X", "m")], "warnings"),
        ([Issue("warning", "W_X", "m"), Issue("error", "E_X", "m")], "failed"),
    ],
)
def test_verdict_from_validation(issues, verdict):
    assert rh.build_report_model(make_manifest(), ValidationReport(issues=list(issues))).verdict == verdict


def test_verdict_without_validation_and_failed_export():
    manifest = make_manifest()
    manifest["export"]["status"] = "prepared"
    assert rh.build_report_model(manifest).verdict == "not_validated"
    manifest["export"]["status"] = "failed"
    assert rh.build_report_model(manifest).verdict == "failed"
    assert rh.build_report_model(manifest, ValidationReport()).export_status == "failed"


def test_issue_ordering_and_code_counts():
    model = rh.build_report_model(make_manifest(), make_validation())
    assert [i.level for i in model.issues] == [IssueLevel.ERROR, IssueLevel.ERROR, IssueLevel.WARNING, IssueLevel.INFO]
    assert model.error_count == 2 and model.warning_count == 1 and model.info_count == 1
    assert model.code_counts == (
        (IssueLevel.ERROR, "NAME_INVALID", 2), (IssueLevel.WARNING, "UV_OVERLAP", 1), (IssueLevel.INFO, "NOTE_X", 1),
    )
    assert model.checked == 7


def test_model_is_deterministic_and_does_not_mutate_input():
    manifest = make_manifest()
    snapshot = copy.deepcopy(manifest)
    assert rh.build_report_model(manifest, make_validation()) == rh.build_report_model(manifest, make_validation())
    assert manifest == snapshot


def test_validation_only_model():
    model = rh.build_report_model(None, make_validation())
    assert not model.has_manifest and model.validation_provided and model.checked == 7
    assert model.verdict == "failed" and model.materials == () and model.total_triangles is None


def test_example_manifests_build_models():
    for name in ("expected_manifest_godot_v3.json", "expected_manifest_godot.json"):
        manifest = json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))
        model = rh.build_report_model(manifest)
        assert model.has_manifest and model.meshes


# --------------------------------------------------------------------------- erros do manifesto

@pytest.mark.parametrize(
    ("mutator", "message"),
    [
        (lambda m: m.pop("schema"), "campo 'schema'"),
        (lambda m: m.update(schema="outro/v3"), "Schema de manifesto desconhecido"),
        (lambda m: m.update(schema="catalog_anchor.export_manifest/v9"), "não é suportado"),
        (lambda m: m.update(asset=[1]), "asset deve ser um objeto"),
        (lambda m: m.update(meshes={"a": 1}), "meshes deve ser uma lista"),
        (lambda m: m.update(meshes=[1]), r"meshes\[0\] deve ser um objeto"),
        (lambda m: m.update(meshes=[{"kind": "x"}]), r"meshes\[0\]\.name"),
        (lambda m: m.update(materials=[{"values": {}}]), r"materials\[0\]\.name"),
        (lambda m: m.update(textures=[{"path_hint": "x"}]), r"textures\[0\]"),
        (lambda m: m["export"].update(output_files=[{"format": "GLB"}]), r"output_files\[0\]\.path"),
        (lambda m: m["export"].update(output_files="x"), "output_files deve ser uma lista"),
    ],
)
def test_invalid_manifests_raise_actionable_errors(mutator, message):
    manifest = make_manifest()
    mutator(manifest)
    with pytest.raises(rh.HtmlReportError, match=message):
        rh.build_report_model(manifest)


def test_non_mapping_manifest_and_missing_inputs():
    with pytest.raises(rh.HtmlReportError, match="objeto JSON"):
        rh.build_report_model([])  # type: ignore[arg-type]
    with pytest.raises(rh.HtmlReportError, match="Forneça um manifesto"):
        rh.build_report_model(None, None)


def test_error_hierarchy():
    assert issubclass(rh.HtmlReportError, ValueError)
    assert issubclass(rh.HtmlReportWriteError, OSError)


def test_v1_and_v2_manifests_are_migrated_in_memory():
    v1 = {
        "schema": "catalog_anchor.export_manifest/v1", "target": "godot", "format": "gltf",
        "source_blend": "/private/work/scene.blend", "asset_basename": "crate",
        "units": {"system": "METRIC", "scale": 1.0, "forward": "-Y", "up": "Z"},
        "meshes": [{"name": "SM_Crate", "kind": "static_mesh", "lod_index": None, "materials": ["M_Wood"], "collections": ["Props"]}],
        "materials": [{"name": "M_Wood", "used_by": ["SM_Crate"]}],
    }
    snapshot = copy.deepcopy(v1)
    model = rh.build_report_model(v1)
    assert model.schema.endswith("/v1") and [m.name for m in model.meshes] == ["SM_Crate"]
    assert dict(model.asset)["source_blend"] == "scene.blend"
    assert v1 == snapshot
    v2 = rh.build_report_model(json.loads((ROOT / "examples/expected_manifest_godot.json").read_text(encoding="utf-8")))
    assert v2.has_manifest


def test_failed_migration_is_reported(monkeypatch):
    from catalog_anchor.core import migrations

    def boom(_manifest):
        raise ValueError("quebrado")

    monkeypatch.setattr(migrations, "migrate_manifest_to_latest", boom)
    with pytest.raises(rh.HtmlReportError, match="Não foi possível migrar o manifesto"):
        rh.build_report_model({"schema": "catalog_anchor.export_manifest/v1"})


# --------------------------------------------------------------------------- coerce_validation

def test_coerce_validation_accepts_all_documented_shapes():
    report = make_validation()
    assert rh.coerce_validation(None) is None
    from_report = rh.coerce_validation(report)
    assert from_report is not report and from_report.checked == 7
    from_dict = rh.coerce_validation(report.to_dict())
    assert len(from_dict.issues) == len(report.issues)
    assert {i.code for i in from_dict.issues} == {"UV_OVERLAP", "NAME_INVALID", "NOTE_X"}
    export_result = {"validation_report": report.to_dict(), "errors": [{"code": "EXTRA_E", "message": "m", "path": "p"}], "warnings": []}
    assert rh.coerce_validation(export_result).has_code("EXTRA_E")
    only_lists = {"errors": [{"code": "E_ONE", "message": "m"}], "warnings": [Issue("warning", "W_ONE", "m")]}
    result = rh.coerce_validation(only_lists)
    assert result.has_code("E_ONE") and result.has_code("W_ONE")
    batch = {"results": [{"validation_report": ValidationReport(issues=[Issue("error", "E_A", "a")]).to_dict()}, {"issues": [], "checked": 2}]}
    merged = rh.coerce_validation(batch)
    assert merged.has_code("E_A")
    seq = rh.coerce_validation([Issue("warning", "W_A", "m"), {"code": "E_B", "message": "x"}, Issue("warning", "W_A", "m")])
    assert set(seq.codes()) == {"E_B", "W_A"}
    assert len(seq.issues) == 2


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (5, "formato não reconhecido"),
        ("texto", "formato não reconhecido"),
        ({"foo": 1}, "não contém"),
        ({"issues": [{"level": "bad", "code": "X", "message": "m", "path": ""}]}, "inválida"),
        ({"errors": [5]}, "objeto de issue"),
        ({"errors": "x"}, "lista JSON"),
        ({"results": [5]}, "objeto JSON"),
        ([{"code": "lower", "message": "m"}], "inválida"),
    ],
)
def test_coerce_validation_rejects_invalid(value, message):
    with pytest.raises(rh.HtmlReportError, match=message):
        rh.coerce_validation(value)


# --------------------------------------------------------------------------- opções e utilidades

@pytest.mark.parametrize(
    ("raw", "expected"),
    [("pt_BR", "pt_BR"), ("pt-br", "pt_BR"), ("pt", "pt_BR"), ("pt_PT", "pt_BR"), ("EN", "en_US"), ("en-GB", "en_US")],
)
def test_normalize_report_locale(raw, expected):
    assert rh.normalize_report_locale(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "de_DE", None])
def test_normalize_report_locale_rejects(raw):
    with pytest.raises(rh.HtmlReportError):
        rh.normalize_report_locale(raw)  # type: ignore[arg-type]


def test_options_defaults_and_normalization():
    options = rh.HtmlReportOptions(locale="en-US", title="  T  ")
    assert options.locale == "en_US" and options.title == "T" and options.max_rows == rh.DEFAULT_MAX_ROWS
    assert rh.HtmlReportOptions().redact_paths is True


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"theme": "neon"}, "Tema inválido"),
        ({"title": ""}, "título"),
        ({"title": "x" * 301}, "excede"),
        ({"generated_at": ""}, "generated_at"),
        ({"generated_at": "x" * 65}, "generated_at excede"),
        ({"max_rows": 0}, "max_rows"),
        ({"max_rows": True}, "max_rows"),
        ({"include_meshes": "yes"}, "include_meshes"),
        ({"redact_paths": 1}, "redact_paths"),
    ],
)
def test_options_reject_invalid_values(kwargs, message):
    with pytest.raises(rh.HtmlReportError, match=message):
        rh.HtmlReportOptions(**kwargs)


@pytest.mark.parametrize(
    ("color", "expected"),
    [((0, 0, 0), "#000000"), ((1, 1, 1, 0.2), "#FFFFFF"), ((0.5, 0.25, 0.1), "#BC8959"), ((2, -1, 0.0031308), "#FF000A"),
     ((0.001, 0.001, 0.001), "#030303")],
)
def test_linear_rgba_to_hex(color, expected):
    assert rh.linear_rgba_to_hex(color) == expected


def test_linear_rgba_to_hex_errors():
    with pytest.raises(ValueError, match="três"):
        rh.linear_rgba_to_hex((1, 1))
    with pytest.raises(ValueError, match="finitos"):
        rh.linear_rgba_to_hex((float("nan"), 0, 0))


@pytest.mark.parametrize(
    ("value", "locale", "expected"),
    [
        (1234567, "en_US", "1,234,567"), (1234567, "pt_BR", "1.234.567"), (1234.5, "pt_BR", "1.234,5"),
        (0.5, "en_US", "0.5"), (-0.00001, "en_US", "0"), (float("inf"), "en_US", "—"), (2.0, "pt_BR", "2"),
    ],
)
def test_format_number(value, locale, expected):
    assert rh._format_number(value, locale) == expected


def test_format_number_rejects_bool_and_format_bytes():
    with pytest.raises(TypeError):
        rh._format_number(True, "en_US")
    assert rh._format_bytes(10, "en_US") == "10 B"
    assert rh._format_bytes(2048, "en_US") == "2.0 KiB"
    assert rh._format_bytes(5 * 1024 * 1024, "pt_BR") == "5,0 MiB"
    assert rh._format_bytes(3 * 1024**4, "en_US") == "3.0 TiB"


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("C:\\Users\\bob\\a.png", "…/a.png"), ("/home/bob/a.png", "…/a.png"), ("~/a.png", "…/a.png"),
        ("//rel/a.png", "//rel/a.png"), ("rel/a.png", "rel/a.png"), ("", ""), ("/", "…"),
    ],
)
def test_display_path_redaction(raw, shown):
    assert rh._display_path(raw, True) == shown
    assert rh._display_path(raw, False) == raw
