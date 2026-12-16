"""Consistência entre documentação, código e empacotamento.

Os documentos descrevem funções, presets, exportadores, operadores, ferramentas e arquivos; este módulo falha
quando um caminho citado deixa de existir, quando a versão documentada diverge da do projeto ou quando algo
que o código expõe (preset, exportador, operador, ferramenta, schema) não aparece em nenhum guia. Também
confere que todo arquivo de dados do add-on é coberto pelo ``package-data`` do wheel e que o ``.gitignore``
bloqueia caches Python.
"""

from __future__ import annotations

import ast
import fnmatch
from pathlib import Path
import re
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "catalog_anchor"
VERSION = tomllib.loads((ADDON / "blender_manifest.toml").read_text(encoding="utf-8"))["version"]

#: Documentos vivos (o plano mestre e os artefatos legados são históricos e citam arquivos futuros/removidos).
LIVE_DOCS = (
    "README.md", "LIMITATIONS.md", "CONTRIBUTING.md", "SECURITY.md", "release/README.md", "tests/blender/README.md",
    "benchmarks/README.md", "skills/catalog-anchor/SKILL.md",
    "docs/ARQUITETURA.md", "docs/CONVENCOES.md", "docs/DECISOES_TECNICAS.md", "docs/GUIA_DE_USO.md",
    "docs/IMPLEMENTATION_STATUS.md", "docs/INSTALACAO.md", "docs/PLANO_STATUS.md", "docs/RELEASE_CHECKLIST.md",
    "docs/SPEC.md", "docs/TECNOLOGIAS.md", "docs/TESTES_E_QUALIDADE.md",
)
#: Saídas geradas por comandos documentados e modelos com marcador de versão: não precisam existir no repositório.
GENERATED = {
    "benchmarks/results/latest.json",
    "examples/blender/catalog_anchor_demo.blend",
    "release/catalog_anchor-X.Y.Z-extension.zip",
}
_PATH = re.compile(
    r"(?<![\w/.\-])((?:tools|docs|tests|host-tests|catalog_anchor|examples|fixtures|research|release|benchmarks|skills|\.github)"
    r"/[A-Za-z0-9_./\-]+?\.(?:py|md|json|toml|yml|yaml|zip|whl|txt|csv|po|pot|bib|ris|blend|srt))"
)


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _all_docs_text() -> str:
    return "\n".join(_read(name) for name in LIVE_DOCS)


# --- caminhos e versão -------------------------------------------------------------------------------------


@pytest.mark.parametrize("document", LIVE_DOCS)
def test_paths_cited_in_documents_exist(document):
    missing = sorted({match.group(1) for match in _PATH.finditer(_read(document))
                      if match.group(1) not in GENERATED and not (ROOT / match.group(1)).exists()})
    assert not missing, f"{document} cita arquivos inexistentes: {missing}"


def test_documented_version_matches_the_project_version():
    for document in ("README.md", "LIMITATIONS.md", "docs/SPEC.md", "docs/ARQUITETURA.md", "docs/GUIA_DE_USO.md",
                     "docs/IMPLEMENTATION_STATUS.md", "docs/INSTALACAO.md", "docs/PLANO_STATUS.md", "release/README.md"):
        text = _read(document)
        assert VERSION in text, f"{document} não cita a versão {VERSION}"
        stale = sorted({found for found in re.findall(r"catalog_anchor(?:_blender)?-(\d+\.\d+\.\d+)-", text) if found != VERSION})
        assert not stale, f"{document} cita artefatos de outra versão: {stale}"
    assert f"**Versão: {VERSION}**" in _read("README.md")


def test_version_gate_detects_stale_document_titles_and_tool_defaults(tmp_path):
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("docs_consistency_quality_gate", ROOT / "tools/quality_gate.py")
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    assert gate.check_version_consistency(ROOT)[0] == gate.STATUS_PASSED

    for relative in ("catalog_anchor/blender_manifest.toml", "pyproject.toml", "catalog_anchor/__init__.py"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_read(relative), encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/SPEC.md").write_text("# Especificação funcional — Catalog Anchor 0.9.0\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("**Versão: 0.9.0** · Extensão\n", encoding="utf-8")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/package_project.py").write_text('default="Catalog-Anchor-0.9.0.zip"\n', encoding="utf-8")
    with pytest.raises(ValueError) as error:
        gate.check_version_consistency(tmp_path)
    message = str(error.value)
    for needle in ("docs/SPEC.md", "README.md", "tools/package_project.py", "0.9.0"):
        assert needle in message


# --- o que o código expõe precisa estar documentado -----------------------------------------------------------


def test_every_preset_exporter_and_profile_is_documented():
    from catalog_anchor.application.integration import ui_choices

    docs = _all_docs_text()
    choices = ui_choices()
    for kind in ("presets", "exporters", "profiles"):
        for name in choices[kind]:
            assert re.search(rf"`{re.escape(name)}`", docs), f"{kind[:-1]} '{name}' não aparece nos documentos"


def test_every_rule_group_is_documented():
    from catalog_anchor.core.models import RULE_GROUPS

    guide = _read("docs/GUIA_DE_USO.md")
    for group in sorted(RULE_GROUPS):
        assert f"`{group}`" in guide, f"grupo de regras '{group}' não está em docs/GUIA_DE_USO.md"


def test_every_operator_is_documented_by_label_or_idname():
    guide = _read("docs/GUIA_DE_USO.md") + _read("docs/INSTALACAO.md") + _read("docs/ARQUITETURA.md")
    for path in sorted((ADDON / "operators").glob("*_op.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            values = {}
            for item in node.body:
                if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name) \
                        and isinstance(item.value, ast.Constant):
                    values[item.targets[0].id] = item.value.value
            if "bl_idname" in values:
                idname = str(values["bl_idname"]).split(".", 1)[1]
                label = str(values.get("bl_label", ""))
                assert idname in guide or label in guide, f"operador {values['bl_idname']} ({label}) sem documentação"


def test_every_tool_and_schema_is_mentioned_in_the_documentation():
    docs = _all_docs_text()
    for tool in sorted((ROOT / "tools").glob("*.py")):
        assert f"tools/{tool.name}" in docs or tool.name in docs, f"tools/{tool.name} não é citada nos documentos"
    for schema in sorted((ADDON / "schemas").glob("*.json")):
        name = schema.name.replace(".schema.json", "")
        assert name in docs or schema.name in docs or "schemas/" in docs, schema.name
    for required in ("catalog-anchor-manifest-v3.1.schema.json", "catalog-anchor-config-v1.schema.json"):
        assert required in docs, f"{required} não é citado nos documentos"


def test_limitations_does_not_deny_features_that_exist():
    """LIMITATIONS não pode declarar 'não implementados' recursos que o código já tem (e vice-versa)."""
    text = _read("LIMITATIONS.md")
    assert "UV overlap/texel density, atlas" not in text, "texel density e overlap de UV já estão implementados"
    for implemented in ("texel density", "gltfpack", "OBJ", "USD", "v3.1", "presets"):
        assert implemented in text, f"LIMITATIONS.md deveria listar o recurso implementado: {implemented}"
    # O que ainda não existe precisa continuar dito com todas as letras.
    for honest in ("UV2", "LOD", "run_suite_features.py", "not_available", "QUALITY_REPORT.json"):
        assert honest in text, f"LIMITATIONS.md deveria mencionar {honest}"
    # O script de showcase existe (P7); a documentação não pode dizer o contrário.
    assert (ROOT / "tools/showcase.py").exists()
    assert "showcase.py" in text
    assert not list(ADDON.rglob("*decimate*"))


# --- empacotamento ---------------------------------------------------------------------------------------------


def test_package_data_covers_every_non_python_file_of_the_addon():
    patterns = tomllib.loads(_read("pyproject.toml"))["tool"]["setuptools"]["package-data"]["catalog_anchor"]
    uncovered = []
    for path in sorted(ADDON.rglob("*")):
        if not path.is_file() or path.suffix in {".py", ".pyc", ".pyo"} or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(ADDON).as_posix()
        if not any(fnmatch.fnmatchcase(relative, pattern) for pattern in patterns):
            uncovered.append(relative)
    assert not uncovered, f"arquivos do add-on fora de [tool.setuptools.package-data]: {uncovered}"


def test_every_addon_directory_with_python_is_an_importable_package():
    """``packages.find`` só inclui diretórios com ``__init__.py``; um módulo fora deles sumiria do wheel."""
    orphans = []
    for path in sorted(ADDON.rglob("*.py")):
        directory = path.parent
        while directory != ADDON.parent:
            if not (directory / "__init__.py").exists():
                orphans.append(path.relative_to(ADDON).as_posix())
                break
            directory = directory.parent
    assert not orphans, f"módulos em diretórios sem __init__.py: {orphans}"


def test_gitignore_blocks_python_caches_and_the_tree_has_no_stale_bytecode_in_release_inputs():
    ignore = _read(".gitignore")
    assert "__pycache__" in ignore and re.search(r"\*\.py\[?co?\]?|\*\.pyc", ignore)
    manifest = tomllib.loads((ADDON / "blender_manifest.toml").read_text(encoding="utf-8"))
    excluded = manifest["build"]["paths_exclude_pattern"]
    assert "__pycache__/" in excluded and "*.pyc" in excluded
    for needed in ("/host-tests/", "/tests/", "/docs/", "/tools/"):
        assert needed in excluded, f"{needed} deveria ficar fora do pacote oficial da extensão"


def test_extension_build_excludes_do_not_hide_runtime_files():
    """O ``paths_exclude_pattern`` da CLI oficial é relativo ao diretório da extensão: nada que o add-on precisa em runtime pode casar."""
    manifest = tomllib.loads((ADDON / "blender_manifest.toml").read_text(encoding="utf-8"))
    patterns = manifest["build"]["paths_exclude_pattern"]
    runtime = [path.relative_to(ADDON).as_posix() for path in ADDON.rglob("*")
               if path.is_file() and path.suffix not in {".pyc", ".pyo"} and "__pycache__" not in path.parts]
    for relative in runtime:
        for pattern in patterns:
            anchored = pattern.startswith("/")
            candidate = "/" + relative if anchored else relative
            target = pattern if anchored else pattern
            matched = fnmatch.fnmatchcase(candidate, target) or (target.endswith("/") and candidate.startswith(target))
            assert not matched, f"o padrão {pattern!r} excluiria {relative} do pacote oficial"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
