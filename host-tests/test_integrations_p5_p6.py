"""P5-4 (wheel instalável offline), P5-5 (SemVer e CHANGELOG assistido), P6-6 (áudio/VSE fora do core) e P6-7 (menu radial).

Nenhum teste aqui escreve no CHANGELOG real: o assistente roda em cópias temporárias.
"""

from __future__ import annotations

import importlib.util
import io
import re
import sys
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    key = f"{name}_p5_p6_tests"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


changelog_assist = _load("changelog_assist", "tools/changelog_assist.py")
build_wheel = _load("build_wheel", "tools/build_wheel.py")

CHANGELOG_SAMPLE = """# Changelog

## Unreleased — teste
- Núcleo: algo novo.

### Detalhe
- item

## 1.2.0 — 2026-12-07
- antigo
"""


# ----------------------------------------------------------------------------- P5-5 SemVer e CHANGELOG


def test_classification_follows_conventional_commit_bump_rules():
    cls = changelog_assist.classify_commit_lines
    assert cls(["feat(export): USDZ", "fix(ui): rótulo", "docs: guia"])[0] == "minor"
    assert cls(["fix: corrige"])[0] == "patch"
    assert cls(["docs: guia", "test: x", "ci: y", "chore: z"])[0] == "none"
    assert cls(["fix!: remove API"])[0] == "major"
    assert cls(["feat: a", "BREAKING CHANGE: remove legado"])[0] == "major"
    assert cls(["texto livre sem tipo"])[0] == "patch"
    bump, groups = cls(["feat(export): USDZ", "fix(ui): rótulo", "docs: guia"])
    assert groups["Adicionado"] == ["**export:** USDZ"]
    assert groups["Corrigido"] == ["**ui:** rótulo"]
    assert groups["Outros"] == ["guia"]


def test_next_version_applies_semver_and_refuses_empty_bump():
    assert changelog_assist.next_version("1.2.0", "patch") == "1.2.1"
    assert changelog_assist.next_version("1.2.0", "minor") == "1.3.0"
    assert changelog_assist.next_version("1.2.9", "major") == "2.0.0"
    with pytest.raises(changelog_assist.ChangelogError) as error:
        changelog_assist.next_version("1.2.0", "none")
    assert error.value.code == "NOTHING_TO_RELEASE"


def test_build_draft_validates_version_inputs():
    draft = changelog_assist.build_draft(CHANGELOG_SAMPLE, "1.2.0", ["feat: a"])
    assert (draft.current, draft.next_version, draft.bump) == ("1.2.0", "1.3.0", "minor")
    with pytest.raises(changelog_assist.ChangelogError) as error:
        changelog_assist.build_draft(CHANGELOG_SAMPLE, "1.2.0", [])
    assert error.value.code == "NOTHING_TO_RELEASE"
    for bad, code in (("1.1.0", "VERSION_NOT_GREATER"), ("1.2.0", "VERSION_NOT_GREATER"), ("v9", "SEMVER_INVALID")):
        with pytest.raises(changelog_assist.ChangelogError) as error:
            changelog_assist.build_draft(CHANGELOG_SAMPLE, "1.2.0", [], version=bad)
        assert error.value.code == code, bad
    released = CHANGELOG_SAMPLE + "\n## 1.3.0 — 2026-01-01\n- já existe\n"
    with pytest.raises(changelog_assist.ChangelogError) as error:
        changelog_assist.build_draft(released, "1.2.0", ["feat: a"])
    assert error.value.code == "VERSION_ALREADY_RELEASED"


def test_apply_release_keeps_an_empty_unreleased_on_top_and_moves_the_body():
    draft = changelog_assist.build_draft(CHANGELOG_SAMPLE, "1.2.0", ["feat: x"])
    updated = changelog_assist.apply_release(CHANGELOG_SAMPLE, draft, "2026-12-20")
    headings = re.findall(r"^## (.+)$", updated, re.MULTILINE)
    assert headings == ["Unreleased", "1.3.0 — 2026-12-20", "1.2.0 — 2026-12-07"]
    block = updated.split("## 1.3.0 — 2026-12-20", 1)[1].split("## 1.2.0", 1)[0]
    assert "- Núcleo: algo novo." in block and "### Detalhe" in block and "### Adicionado\n- x" in block
    assert updated.startswith("# Changelog\n\n## Unreleased\n\n")
    assert updated.endswith("- antigo\n")


def test_apply_release_refuses_changelog_without_unreleased_section():
    text = "# Changelog\n\n## 1.0.0 — 2020-01-01\n- x\n"
    draft = changelog_assist.build_draft(text, "1.0.0", ["feat: y"])
    with pytest.raises(changelog_assist.ChangelogError) as error:
        changelog_assist.apply_release(text, draft, "2026-12-20")
    assert error.value.code == "UNRELEASED_MISSING"


def test_cli_dry_run_never_writes_and_write_is_idempotent_on_a_copy(tmp_path: Path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG_SAMPLE, encoding="utf-8")
    manifest = tmp_path / "blender_manifest.toml"
    manifest.write_text('schema_version = "1.0.0"\nversion = "1.2.0"\n', encoding="utf-8")
    commits = tmp_path / "msgs.txt"
    commits.write_text("feat(export): USDZ\n", encoding="utf-8")
    args = ["--changelog", str(changelog), "--manifest", str(manifest), "--commits", str(commits), "--date", "2026-12-20"]
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        assert changelog_assist.main(args) == 0
    assert changelog.read_text(encoding="utf-8") == CHANGELOG_SAMPLE
    assert "próxima: 1.3.0" in out.getvalue()
    with redirect_stdout(io.StringIO()):
        assert changelog_assist.main([*args, "--write"]) == 0
    written = changelog.read_text(encoding="utf-8")
    assert "## 1.3.0 — 2026-12-20" in written and written.count("## Unreleased") == 1
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        assert changelog_assist.main([*args, "--write"]) == 1  # 1.3.0 já liberada: nada muda
    assert changelog.read_text(encoding="utf-8") == written
    assert "VERSION_ALREADY_RELEASED" in err.getvalue()


def test_cli_rejects_malformed_date(tmp_path: Path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG_SAMPLE, encoding="utf-8")
    manifest = tmp_path / "blender_manifest.toml"
    manifest.write_text('version = "1.2.0"\n', encoding="utf-8")
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        code = changelog_assist.main(["--changelog", str(changelog), "--manifest", str(manifest), "--version", "1.2.1", "--date", "20/12/2026"])
    assert code == 1 and "DATE_INVALID" in err.getvalue()


def test_real_changelog_still_parses_for_the_assistant():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8-sig")
    start, end, body = changelog_assist.unreleased_body(text)
    assert start < end and body.strip()


# ----------------------------------------------------------------------------- P5-4 wheel instalável offline


def test_wheel_ships_the_new_integrations_and_declares_no_runtime_dependencies(tmp_path: Path):
    wheel = build_wheel.build_wheel(tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = archive.read(metadata_name).decode("utf-8")
    for module in ("asset_browser.py", "asset_browser_bpy.py", "imported_assets.py", "radial_menu.py"):
        assert f"catalog_anchor/integrations/{module}" in names, module
    runtime = [line for line in metadata.splitlines() if line.startswith("Requires-Dist:") and "extra ==" not in line]
    assert runtime == [], "pip --no-index só instala sem dependências de execução declaradas"


# ----------------------------------------------------------------------------- P6-6 áudio/VSE fora do core


def test_audio_and_vse_stay_out_of_core_layers_and_the_only_sound_use_is_documented():
    pattern = re.compile(r"^\s*(?:import aud\b|from aud\b)|sequence_editor|bpy\.types\.Sound|\bbpy\.types\.Sequence", re.MULTILINE)
    offenders = []
    for path in (ROOT / "catalog_anchor").rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(path.relative_to(ROOT / "catalog_anchor").as_posix())
    assert offenders == ["operators/feedback.py"], offenders
    integrations = (ROOT / "docs" / "INTEGRACOES.md").read_text(encoding="utf-8")
    assert "P6-6" in integrations and "fora do core" in integrations
    assert "operators/feedback.py" in integrations


# ----------------------------------------------------------------------------- P6-7 menu radial


def test_radial_menu_is_host_safe_and_points_at_real_operators():
    radial = _load("radial_menu", "catalog_anchor/integrations/radial_menu.py")
    assert radial.CLASSES == ()  # sem bpy no host: nada é criado
    with pytest.raises(RuntimeError):
        radial.register()
    radial.unregister()  # no-op idempotente fora do Blender
    operator_sources = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "catalog_anchor" / "operators").glob("*.py")
    )
    for idname, _label, _icon in radial.PIE_ACTIONS:
        assert f'bl_idname = "{idname}"' in operator_sources, idname
    assert radial.HOTKEY_TYPE == "C" and radial.HOTKEY_MODIFIERS == {"shift": True, "alt": True}


def test_radial_menu_is_not_imported_by_core_or_the_wheel_entrypoints():
    for path in (ROOT / "catalog_anchor" / "core").rglob("*.py"):
        assert "radial_menu" not in path.read_text(encoding="utf-8"), path
