"""Testes host do parser/contrato de linha de comando headless."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("headless_export_tool", ROOT / "tools/run_headless_export.py")
module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(module)


def test_blender_arguments_after_separator_are_isolated():
    assert module.blender_user_args([
        "--background", "scene.blend", "--python", "tools/run_headless_export.py", "--",
        "--target", "godot", "--scope", "scene",
    ]) == ["--target", "godot", "--scope", "scene"]


def test_headless_parser_exposes_target_scope_and_output():
    args = module.build_parser().parse_args([
        "--target", "godot", "--scope", "selection", "--output-dir", "//out", "--overwrite"
    ])
    assert args.target == "godot"
    assert args.scope == "selection"
    assert args.output_dir == "//out"
    assert args.overwrite is True


def test_headless_refuses_blend_relative_output_when_blend_is_unsaved(monkeypatch, capsys):
    """``//`` num .blend não salvo vira caminho relativo ao cwd do Blender; deve falhar antes de coletar/exportar."""
    import json
    import sys
    from types import SimpleNamespace

    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(selected_objects=(), scene=SimpleNamespace(objects=())),
        data=SimpleNamespace(filepath=""),
        path=SimpleNamespace(abspath=lambda value: value.replace("//", "")),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    import catalog_anchor.adapters.blender.scene_collector as collector
    import catalog_anchor.application.integration as integration

    monkeypatch.setattr(collector, "collect_scene_facts", lambda *a, **k: (_ for _ in ()).throw(AssertionError("não deveria coletar")))
    monkeypatch.setattr(integration, "run_export", lambda *a, **k: (_ for _ in ()).throw(AssertionError("não deveria exportar")))
    code = module.main(["--target", "godot", "--output-dir", "//exports"])
    payload = json.loads(capsys.readouterr().out.split("CATALOG_ANCHOR_RESULT=", 1)[1])
    assert code == 2 and payload["success"] is False and ".blend" in payload["error"]


def test_headless_target_accepts_every_registered_profile():
    """``--target`` segue o registro de perfis (inclui ``mobile`` e ``web_product``), igual a ``--list-options``."""
    from catalog_anchor.application.integration import ui_choices

    assert set(module.target_choices()) == set(ui_choices()["profiles"])
    assert {"mobile", "web_product"} <= set(module.target_choices())
    parser = module.build_parser()
    for target in module.target_choices():
        assert parser.parse_args(["--target", target, "--output-dir", "//out"]).target == target
