"""Estrutura, metadados, documentação e higiene do repositório."""

import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_manifest_toml_is_valid_and_does_not_use_example_url():
    data = tomllib.loads((ROOT / "catalog_anchor/blender_manifest.toml").read_text(encoding="utf-8"))
    assert data["id"] == "catalog_anchor"
    assert data["version"] == "1.2.0"
    assert data["type"] == "add-on"
    assert data["blender_version_min"] == "4.2.0"
    assert data["license"] == ["SPDX:MIT"]
    assert "website" not in data


def test_expected_architecture_is_present():
    required = [
        "catalog_anchor/__init__.py", "catalog_anchor/core/naming.py",
        "catalog_anchor/core/rules.py", "catalog_anchor/core/models.py", "catalog_anchor/core/report.py",
        "catalog_anchor/core/manifest.py", "catalog_anchor/core/profiles.py",
        "catalog_anchor/core/results.py", "catalog_anchor/core/paths.py",
        "catalog_anchor/application/export_service.py", "catalog_anchor/application/batch_service.py",
        "catalog_anchor/adapters/blender/scene_collector.py", "catalog_anchor/exporters/gltf.py",
        "catalog_anchor/exporters/fbx.py", "catalog_anchor/exporters/manifest_writer.py",
        "catalog_anchor/operators/export_op.py", "catalog_anchor/ui/panel.py",
        "catalog_anchor/schemas/catalog-anchor-manifest-v3.schema.json",
        "tests/blender/run_suite.py", "LICENSE", "README.md", "LIMITATIONS.md",
    ]
    missing = [path for path in required if not (ROOT / path).is_file()]
    assert not missing, f"arquivos ausentes: {missing}"


def test_core_never_imports_blender_api():
    for path in (ROOT / "catalog_anchor/core").glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "import bpy" not in source
        assert "from bpy" not in source


def test_manifest_schema_is_valid_json():
    schema = json.loads((ROOT / "catalog_anchor/schemas/catalog-anchor-manifest-v3.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["schema"]["const"] == "catalog_anchor.export_manifest/v3"


def test_no_legacy_stub_exporters_remain():
    assert not (ROOT / "catalog_anchor/exporters/gltf_stub.py").exists()
    assert not (ROOT / "catalog_anchor/exporters/fbx_stub.py").exists()


def test_documentation_is_current_and_substantive():
    for relative, min_chars in [
        ("docs/ARQUITETURA.md", 2500), ("docs/TECNOLOGIAS.md", 1500),
        ("docs/INSTALACAO.md", 1200), ("docs/CONVENCOES.md", 1200),
        ("LIMITATIONS.md", 800), ("README.md", 1500),
    ]:
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert len(text) >= min_chars, f"{relative} muito curto ({len(text)})"


def test_license_is_preserved_as_mit():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in text
    assert "Geraliza Castlevania" in text
