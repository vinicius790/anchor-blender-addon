"""P6-2: CLI headless do Asset Browser (``python -m catalog_anchor.integrations.asset_browser``) sem ``bpy``.

A CLI gera o catálogo ``blender_assets.cats.txt`` e mostra o plano. A marcação dos objetos no Blender é coberta por
``tests/blender/run_suite_integrations.py``.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from catalog_anchor.integrations import asset_browser as ab

ROOT = Path(__file__).resolve().parents[1]


def _manifest(status: str = "verified") -> dict:
    return {
        "schema": "catalog_anchor.export_manifest/v3.1",
        "asset": {"name": "Cadeira"},
        "export": {"status": status, "target": "web", "profile": "web_product", "format": "GLB"},
        "meshes": [
            {"name": "SM_Chair", "kind": "static_mesh", "asset_id": "id-1"},
            {"name": "UCX_SM_Chair", "kind": "collision_convex", "asset_id": "id-2"},
        ],
    }


def _write(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_cli_prints_text_plan_without_writing_anything(tmp_path, capsys):
    manifest = _write(tmp_path / "cadeira.catalog.json", _manifest())
    assert ab.main([str(manifest)]) == 0
    out = capsys.readouterr().out
    assert "SM_Chair -> Catalog Anchor/web/web_product" in out
    assert "UCX_SM_Chair: " in out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cadeira.catalog.json"]


def test_cli_json_plan_matches_the_library_plan(tmp_path, capsys):
    manifest_path = _write(tmp_path / "cadeira.catalog.json", _manifest())
    assert ab.main([str(manifest_path), "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == ab.plan_to_dict(ab.plan_asset_marks(_manifest()))
    assert [mark["object_name"] for mark in printed["marks"]] == ["SM_Chair"]
    assert printed["skipped"][0]["object_name"] == "UCX_SM_Chair"


def test_cli_writes_catalog_file_keeps_user_catalogs_and_is_idempotent(tmp_path, capsys):
    manifest = _write(tmp_path / "cadeira.catalog.json", _manifest())
    library = tmp_path / "biblioteca"
    library.mkdir()
    (library / ab.CATALOG_FILE_NAME).write_text(
        "VERSION 1\n\n11111111-2222-4333-8444-555555555555:Projeto/Props:Props\n", encoding="utf-8",
    )
    assert ab.main([str(manifest), "--library", str(library)]) == 0
    first = (library / ab.CATALOG_FILE_NAME).read_text(encoding="utf-8")
    paths = {entry.path for entry in ab.parse_catalog_file(first)}
    assert paths == {"Catalog Anchor", "Catalog Anchor/web", "Catalog Anchor/web/web_product", "Projeto/Props"}
    assert "gravados" in capsys.readouterr().out
    assert ab.main([str(manifest), "--library", str(library)]) == 0
    assert (library / ab.CATALOG_FILE_NAME).read_text(encoding="utf-8") == first
    assert not (library / (ab.CATALOG_FILE_NAME + ".tmp")).exists()


def test_cli_json_write_reports_destination_and_count(tmp_path, capsys):
    manifest = _write(tmp_path / "cadeira.catalog.json", _manifest())
    library = tmp_path / "lib"
    assert ab.main([str(manifest), "--library", str(library), "--json"]) == 0
    reported = json.loads(capsys.readouterr().out)
    assert reported["catalog_count"] == 3
    assert Path(reported["catalog_file"]).name == ab.CATALOG_FILE_NAME
    assert Path(reported["catalog_file"]).is_file()


def test_cli_refuses_unverified_export_and_writes_nothing(tmp_path, capsys):
    manifest = _write(tmp_path / "rascunho.catalog.json", _manifest(status="draft"))
    library = tmp_path / "lib"
    assert ab.main([str(manifest), "--library", str(library)]) == 1
    err = capsys.readouterr().err
    assert "[EXPORT_NOT_VERIFIED]" in err
    assert not library.exists()


def test_cli_refuses_to_write_when_no_mesh_becomes_an_asset(tmp_path, capsys):
    payload = _manifest()
    payload["meshes"] = [{"name": "UCX_Only", "kind": "collision_box", "asset_id": "id-9"}]
    manifest = _write(tmp_path / "so_colisao.catalog.json", payload)
    library = tmp_path / "lib"
    assert ab.main([str(manifest)]) == 0  # o plano mostra só o item ignorado
    assert ab.main([str(manifest), "--library", str(library)]) == 1
    assert "[NOTHING_MARKED]" in capsys.readouterr().err
    assert not library.exists()


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b'{"schema": ', "MANIFEST_INVALID"),
        (b"[1, 2, 3]", "MANIFEST_INVALID"),
        ("{\"nome\": \"ç\"}".encode("latin-1"), "MANIFEST_INVALID"),
    ],
)
def test_cli_reports_invalid_manifest_with_stable_code(tmp_path, capsys, content, code):
    path = tmp_path / "ruim.catalog.json"
    path.write_bytes(content)
    assert ab.main([str(path)]) == 1
    assert f"[{code}]" in capsys.readouterr().err


def test_cli_accepts_manifest_and_existing_catalog_saved_with_utf8_bom(tmp_path, capsys):
    """PowerShell 5.1 e alguns editores gravam BOM; o BOM não pode quebrar o manifesto nem o catálogo do usuário."""
    manifest = tmp_path / "bom.catalog.json"
    manifest.write_bytes(b"\xef\xbb\xbf" + json.dumps(_manifest(), ensure_ascii=False).encode("utf-8"))
    library = tmp_path / "lib"
    library.mkdir()
    (library / ab.CATALOG_FILE_NAME).write_bytes(
        b"\xef\xbb\xbfVERSION 1\n\n11111111-2222-4333-8444-555555555555:Projeto/Props:Props\n",
    )
    assert ab.main([str(manifest), "--library", str(library)]) == 0
    paths = {entry.path for entry in ab.parse_catalog_file((library / ab.CATALOG_FILE_NAME).read_text(encoding="utf-8"))}
    assert "Projeto/Props" in paths and "Catalog Anchor/web/web_product" in paths


def test_cli_reports_missing_manifest_as_unreadable(tmp_path, capsys):
    assert ab.main([str(tmp_path / "nao_existe.catalog.json")]) == 1
    assert "[MANIFEST_UNREADABLE]" in capsys.readouterr().err


def test_cli_invalid_json_points_to_line_and_column(tmp_path, capsys):
    path = tmp_path / "quebrado.catalog.json"
    path.write_text('{\n  "schema": ,\n}', encoding="utf-8")
    assert ab.main([str(path)]) == 1
    assert "linha 2" in capsys.readouterr().err


def test_cli_usage_error_exits_with_two(capsys):
    with pytest.raises(SystemExit) as error:
        ab.main([])
    assert error.value.code == 2


def test_asset_browser_planning_module_imports_only_the_standard_library():
    tree = ast.parse((ROOT / "catalog_anchor/integrations/asset_browser.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])
    assert "bpy" not in imported
    assert imported <= {"__future__", "argparse", "contextlib", "json", "os", "re", "sys", "uuid", "collections", "dataclasses", "pathlib", "typing"}
