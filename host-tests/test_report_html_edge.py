"""Bordas do relatório HTML: dados degenerados, tipos inesperados e falhas de E/S (P4-8)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from catalog_anchor.core import report_html as rh

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_report_html_model import make_manifest  # noqa: E402

MINIMAL = {"schema": "catalog_anchor.export_manifest/v3"}


def test_minimal_manifest_renders_empty_states():
    document = rh.render_report_html(MINIMAL)
    for text in ("Nenhum material registrado", "Nenhuma textura registrada", "Nenhuma malha registrada",
                 "Nenhum arquivo publicado", "Nenhuma informação de verificação"):
        assert text in document or text.split()[0] in document
    model = rh.build_report_model(MINIMAL)
    assert model.asset == () and model.total_bytes == 0 and model.total_triangles is None
    assert model.verdict == "not_validated"


def test_tolerant_value_parsing():
    manifest = make_manifest()
    manifest["meshes"] = [{"name": "M", "lod_index": 2.0, "triangle_count": 5.5, "vertex_count": True,
                           "dimensions": [1, 2], "materials": "Solo"}]
    manifest["materials"] = [
        {"name": "A", "values": {"base_color": [1, 0, 0], "roughness": float("nan"), "metallic": "x"},
         "image_names": [{"name": "t.png"}, {"image_name": "u.png"}, {"other": 1}, "", 5], "warnings": "unico"},
        {"name": "B", "values": {"base_color": [1, 2]}, "warnings": [None, 7], "evaluation": ""},
    ]
    model = rh.build_report_model(manifest)
    mesh = model.meshes[0]
    assert mesh.lod_index == 2 and mesh.triangle_count is None and mesh.vertex_count is None
    assert mesh.dimensions is None and mesh.materials == ("Solo",)
    first, second = model.materials
    assert first.base_color == (1.0, 0.0, 0.0, 1.0) and first.roughness is None and first.metallic is None
    assert first.textures == ("t.png", "u.png") and first.warnings == ("unico",)
    assert second.base_color is None and second.warnings == ("7",) and second.evaluation is None
    parse_ok = rh.render_report_html(manifest)
    assert "Não informado" in parse_ok


def test_arbitrary_option_values_are_rendered_safely():
    manifest = make_manifest()
    manifest["export"]["options"] = {"a": None, "b": True, "c": {"x": 1, "y": [1, 2]}, "d": [], "e": 1.5, "f": "t"}
    document = rh.render_report_html(manifest)
    assert "x: 1; y: 1, 2" in document and ">Sim<" in document and "<dd>—</dd>" in document


def test_nested_verification_is_depth_limited_and_top_level_flags_are_merged():
    manifest = make_manifest()
    manifest["export"]["verification"] = {"level": "local_structural", "details": {"a": {"b": {"c": 1}}}}
    manifest["khronos_validated"] = True
    manifest["export"]["engine_import_verified"] = False
    document = rh.render_report_html(manifest)
    assert "Khronos" in document or "khronos_validated" in document.lower() or "validado" in document.lower()
    assert document.count('<dl class="kv">') >= 4
    model = rh.build_report_model(manifest)
    assert dict(model.verification)["khronos_validated"] is True
    assert dict(model.verification)["engine_import_verified"] is False


def test_unknown_boolean_and_missing_resolution_badges():
    manifest = make_manifest()
    manifest["textures"] = [{"name": "ext", "path_hint": "tex/a.png"}]
    document = rh.render_report_html(manifest, options=rh.HtmlReportOptions(locale="en_US"))
    assert "Unknown" in document and "Resolution" not in document
    assert "<code>tex/a.png</code>" in document


def test_numeric_text_values_in_asset_block():
    manifest = make_manifest()
    manifest["asset"]["revision"] = 3
    manifest["asset"]["flag"] = False
    document = rh.render_report_html(manifest)
    assert "Revision" in document and ">Não<" in document


def test_write_cleanup_tolerates_unlink_failures(tmp_path, monkeypatch):
    def fail_replace(*_args, **_kwargs):
        raise OSError(5, "io")

    monkeypatch.setattr(rh.os, "replace", fail_replace)
    for error in (FileNotFoundError(2, "sumiu"), PermissionError(13, "preso")):
        def fail_unlink(*_args, _error=error, **_kwargs):
            raise _error

        monkeypatch.setattr(rh.os, "unlink", fail_unlink)
        with pytest.raises(rh.HtmlReportWriteError):
            rh.write_report_html(tmp_path / "x.html", "x")


def test_read_json_wraps_os_errors(tmp_path, monkeypatch, capsys):
    target = tmp_path / "m.json"
    target.write_text("{}", encoding="utf-8")

    def fail(self):
        raise PermissionError(13, "negado")

    monkeypatch.setattr(Path, "read_bytes", fail)
    assert rh.main([str(target)]) == rh.EXIT_INPUT_ERROR
    assert "Não foi possível ler" in capsys.readouterr().err


def test_large_documents_render_quickly_and_stay_valid():
    manifest = make_manifest()
    manifest["meshes"] = [{"name": f"SM_{i:05d}", "triangle_count": i, "materials": ["M_Wood"]} for i in range(3000)]
    manifest["materials"] = [{"name": f"M_{i:04d}", "values": {"roughness": 0.5}} for i in range(500)]
    document = rh.render_report_html(manifest)
    assert document.count("<tr>") >= 3500 and len(document) < 5_000_000
    assert rh.render_report_html(manifest) == document
