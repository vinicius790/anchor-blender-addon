"""Integração de operadores/UI com bpy falso, manifesto da extensão e i18n."""

import ast
import sys
import types
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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
    bpy.data = types.SimpleNamespace(filepath="", texts={})
    bpy.context = types.SimpleNamespace()
    return bpy


def _import_ui():
    sys.modules["bpy"] = _fake_bpy()
    for name in [n for n in sys.modules if n.startswith("catalog_anchor.operators") or n.startswith("catalog_anchor.ui")]:
        del sys.modules[name]
    import catalog_anchor.operators as operators
    import catalog_anchor.ui as ui
    return operators, ui


def test_operators_and_ui_import_lazily_and_expose_integration_options():
    try:
        operators, ui = _import_ui()
        names = {cls.bl_idname for cls in operators.CLASSES}
        assert {"catalog_anchor.prepare_assets", "catalog_anchor.undo_preparation", "catalog_anchor.open_report"} <= names
        export = operators.CATALOG_OT_export_selection
        for attr in ("preset", "exporter", "budget_max_triangles", "material_sidecar", "verify_gltf", "khronos", "report_html"):
            assert attr in export.__annotations__ or hasattr(export, attr)
        assert operators.CATALOG_OT_prepare_assets.__annotations__["dry_run"][1]["default"] is True
        assert ui.CLASSES
    finally:
        sys.modules.pop("bpy", None)
        for name in [n for n in sys.modules if n.startswith("catalog_anchor.operators") or n.startswith("catalog_anchor.ui")]:
            del sys.modules[name]


def test_export_operator_builds_settings_from_properties():
    try:
        sys.modules["bpy"] = fake = _fake_bpy()
        _import_ui()
        from catalog_anchor.operators import export_op

        op = types.SimpleNamespace(
            target="WEB", preset="MOBILE", exporter="GLTF", export_format="AUTO", budget_max_triangles=5000,
            budget_max_materials=0, budget_max_texture_px=1024, material_sidecar=True, verify_gltf=True, khronos=False, report_html=True,
        )
        settings = export_op._settings(op)
        assert settings.target == "web" and settings.preset == "mobile" and settings.exporter_id == "gltf"
        assert settings.overrides == {"budget": {"max_triangles": 5000, "max_texture_size_px": 1024}}
        assert settings.khronos_validator is None and settings.export_format is None and fake
    finally:
        sys.modules.pop("bpy", None)
        for name in [n for n in sys.modules if n.startswith("catalog_anchor.operators") or n.startswith("catalog_anchor.ui")]:
            del sys.modules[name]


def test_ui_strings_are_translated_and_core_never_imports_bpy():
    from catalog_anchor import i18n

    assert i18n.check_sources().ok
    for path in (ROOT / "catalog_anchor").rglob("*.py"):
        relative = path.relative_to(ROOT / "catalog_anchor").parts[0]
        if relative in {"core", "exporters"}:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
            assert not any(getattr(n, "module", None) == "bpy" or any(a.name == "bpy" for a in getattr(n, "names", [])) for n in top), path


def test_extension_manifest_declares_permissions_and_keeps_version():
    data = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))
    assert data["version"] == "1.2.0"
    # As integrações Kitsu/webhook usam rede (opcional, desligada por padrão): a permissão precisa ser declarada.
    assert set(data["permissions"]) == {"files", "network"}
    assert data["permissions"]["files"] and data["permissions"]["network"]
    assert "off by default" in data["permissions"]["network"]


def test_open_report_only_opens_html_files(tmp_path):
    """``path`` pode vir de um .blend de terceiros: abrir um .exe/.bat via ``url_open`` executaria o arquivo."""
    html = tmp_path / "report.html"
    html.write_text("<html></html>", encoding="utf-8")
    script = tmp_path / "run.bat"
    script.write_text("echo hi", encoding="utf-8")
    opened: list[str] = []
    try:
        operators, _ = _import_ui()
        sys.modules["bpy"].ops = types.SimpleNamespace(wm=types.SimpleNamespace(url_open=lambda url: opened.append(url) or {"FINISHED"}))
        from catalog_anchor.operators import export_op

        def run(path):
            reports: list[tuple] = []
            operator = object.__new__(export_op.CATALOG_OT_open_report)
            operator.path = str(path)
            operator.report = lambda level, message: reports.append((level, message))
            return operator.execute(types.SimpleNamespace(window_manager=types.SimpleNamespace(catalog_anchor_last_report_html=""))), reports

        assert run(html)[0] == {"FINISHED"} and opened == [html.resolve().as_uri()]
        result, reports = run(script)
        assert result == {"CANCELLED"} and reports and len(opened) == 1
        assert run(tmp_path / "ausente.html")[0] == {"CANCELLED"} and operators
    finally:
        sys.modules.pop("bpy", None)
        for name in [n for n in sys.modules if n.startswith("catalog_anchor.operators") or n.startswith("catalog_anchor.ui")]:
            del sys.modules[name]
