"""Configuração por projeto, presets e precedência (P2-11, P2-13)."""

import json
from pathlib import Path

import pytest

from catalog_anchor.core import config
from catalog_anchor.core.profiles import RULE_GROUPS, Budget, get_profile

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "catalog_anchor/schemas/catalog-anchor-config-v1.schema.json"

PROJECT_TOML = """
schema_version = 1
profile = "unity"
preset = "character"

[budget]
max_triangles = 40000

[rules]
disabled_groups = ["cad"]
uv_distortion_check = true
export_format = "glb"
"""


@pytest.mark.parametrize("name", config.PRESET_NAMES)
def test_presets_load_and_match_schema(name):
    layer = config.load_preset(name)
    assert layer.source == f"preset:{name}" and layer.budget is not None and not layer.budget.is_empty
    data = json.loads((config.PRESETS_DIR / f"{name}.json").read_text(encoding="utf-8"))
    assert data["id"] == name
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    try:
        import jsonschema
    except ModuleNotFoundError:  # sem o extra ``dev``: validador stdlib do projeto
        from catalog_anchor.integrations import validate_json_schema

        violations = validate_json_schema(data, schema)
        assert not violations, "; ".join(str(item) for item in violations[:10])
    else:
        jsonschema.validate(data, schema)


def test_schema_enums_match_runtime_constants():
    props = json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"]
    assert set(props["rules"]["properties"]["enabled_groups"]["items"]["enum"]) == RULE_GROUPS
    assert tuple(props["preset"]["enum"]) == config.PRESET_NAMES
    assert set(props["budget"]["properties"]) == set(Budget().__dataclass_fields__)
    assert set(props["profile"]["enum"]) == set(config.PROFILES)
    assert tuple(props["rules"]["properties"]["export_format"]["enum"]) == config.KNOWN_EXPORT_FORMATS


def test_package_data_includes_presets_and_schemas():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"presets/*.json"' in text and '"schemas/*.json"' in text


def test_load_project_config_searches_upwards(tmp_path):
    (tmp_path / config.CONFIG_FILENAME).write_text(PROJECT_TOML, encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    layer = config.load_project_config(nested)
    assert Path(layer.source) == (tmp_path / config.CONFIG_FILENAME).resolve()
    assert layer.profile == "unity" and layer.preset == "character"
    assert layer.budget == Budget(max_triangles=40000) and layer.rules["export_format"] == "GLB"
    assert config.load_project_config(tmp_path / config.CONFIG_FILENAME) == layer


def test_missing_config_returns_empty_layer_and_explicit_missing_file_fails(tmp_path):
    empty = config.load_project_config(tmp_path)
    if empty.source:  # um catalog_anchor.toml real em algum ancestral do tmp
        pytest.skip("Há configuração em diretório ancestral do tmp_path.")
    assert empty == config.ConfigLayer()
    with pytest.raises(config.ConfigError, match="não encontrado"):
        config.load_project_config(tmp_path / "nada.toml")


def test_invalid_toml_and_invalid_values_report_all_errors(tmp_path):
    bad = tmp_path / config.CONFIG_FILENAME
    bad.write_text("profile = \n", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="TOML"):
        config.load_project_config(bad)
    bad.write_text('schema_version = 2\nfoo = 1\nprofile = "blender"\n[budget]\nmax_triangles = 0\nmax_lod_ratio = 2\n'
                   '[rules]\nenabled_groups = ["uv", "xyz"]\nexport_format = "STL"\ncad_source = "sim"\n', encoding="utf-8")
    with pytest.raises(config.ConfigError) as info:
        config.load_project_config(bad)
    joined = " | ".join(info.value.errors)
    for fragment in ("schema_version", "'foo'", "profile desconhecido", "budget.max_triangles", "budget.max_lod_ratio",
                     "xyz", "export_format", "cad_source"):
        assert fragment in joined
    assert len(info.value.errors) == 8


def test_validate_config_data_rejects_non_mapping_and_unknown_preset():
    assert config.validate_config_data([1]) == ["O conteúdo deve ser uma tabela/objeto no nível raiz."]
    with pytest.raises(config.ConfigError, match="Preset desconhecido"):
        config.load_preset("../evil")


def test_precedence_profile_preset_project_overrides(tmp_path):
    (tmp_path / config.CONFIG_FILENAME).write_text(PROJECT_TOML, encoding="utf-8")
    project = config.load_project_config(tmp_path)
    character = config.load_preset("character").budget

    only_profile = config.resolve_rule_options("mobile")
    assert only_profile.budget == get_profile("mobile").budget and only_profile.enabled_groups == RULE_GROUPS

    with_preset = config.resolve_rule_options("mobile", preset="character")
    assert with_preset.budget.max_materials == character.max_materials

    resolved = config.resolve_rule_options(project=project)
    assert resolved.budget.max_triangles == 40000  # projeto > preset
    assert resolved.budget.max_materials == character.max_materials  # preset preenche o restante
    assert resolved.uv_distortion_check and resolved.export_format == "GLB"
    assert "cad" not in resolved.enabled_groups and "uv" in resolved.enabled_groups

    final = config.resolve_rule_options(project=project, overrides={
        "budget": Budget(max_triangles=1000), "uv_distortion_check": False, "enabled_groups": {"uv", "cad"}})
    assert final.budget.max_triangles == 1000 and not final.uv_distortion_check
    assert final.enabled_groups == frozenset({"uv", "cad"})
    assert config.resolve_profile(project=project).id == "unity"
    assert config.resolve_profile("godot", project=project).id == "godot"


def test_preset_disabled_groups_and_format_conflict():
    fx = config.resolve_rule_options(preset="fx")
    assert "collision" not in fx.enabled_groups and "lod" not in fx.enabled_groups
    with pytest.raises(config.ConfigError, match="não é suportado"):
        config.resolve_rule_options("unreal", overrides={"export_format": "GLB"})
    with pytest.raises(config.ConfigError, match="rules.foo"):
        config.resolve_rule_options(overrides={"foo": 1})
    assert config.resolve_rule_options() == config.RuleOptions()
