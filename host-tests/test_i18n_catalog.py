"""Testes do catálogo i18n: completude, campos, tradução, scanner estático e CLI (P4-6)."""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType

import pytest

from catalog_anchor import i18n

PACKAGE_ROOT = Path(i18n.__file__).resolve().parent
BASELINE_SOURCES = ("operators/validate_op.py", "operators/export_op.py", "ui/panel.py")


# --------------------------------------------------------------------------- catálogo

def test_catalog_is_complete_for_all_locales():
    assert i18n.missing_translations() == {}
    assert i18n.placeholder_mismatches() == ()
    assert len(i18n.CATALOG) >= 100
    for msgid, translations in i18n.CATALOG.items():
        assert set(translations) == set(i18n.SUPPORTED_LOCALES), msgid


def test_catalog_is_read_only():
    with pytest.raises(TypeError):
        i18n.CATALOG["x"] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        i18n.CATALOG["Validate Scene"]["pt_BR"] = "x"  # type: ignore[index]


@pytest.mark.parametrize(
    ("msgid", "pt_br", "en_us"),
    [
        ("Validate Scene", "Validar cena", "Validate Scene"),
        ("Nenhum objeto selecionado.", "Nenhum objeto selecionado.", "No object selected."),
        ("Prepare Scene (Assisted)", "Preparar cena (assistida)", "Prepare Scene (Assisted)"),
        ("Go to Object", "Ir ao objeto", "Go to Object"),
        ("Mobile", "Mobile", "Mobile"),
        ("Web Product", "Produto web", "Web Product"),
    ],
)
def test_known_translations(msgid, pt_br, en_us):
    assert i18n.translate(msgid, "pt_BR") == pt_br
    assert i18n.translate(msgid, "en_US") == en_us


@pytest.mark.parametrize(
    ("msgid", "locale", "expected"),
    [
        ("Validate Scene", "es", "Validar escena"),
        ("Validate Scene", "fr_FR", "Valider la scène"),
        ("Validate Scene", "de_DE", "Szene validieren"),
        ("Validate Scene", "ja_JP", "シーンを検証"),
        ("Validate Scene", "zh_HANS", "验证场景"),
        ("Batch concluído: {succeeded}/{total} Collections exportadas; {skipped} ignorada(s).", "ja_JP",
         "バッチ完了: 2/3 個のコレクションをエクスポート。1 個をスキップ。"),
    ],
)
def test_additional_locales_translate_known_messages(msgid, locale, expected):
    fields = {"succeeded": 2, "total": 3, "skipped": 1} if "{total}" in msgid else {}
    assert i18n.translate(msgid, locale, **fields) == expected


def test_additional_locales_are_loaded_from_json_files():
    assert i18n.JSON_LOCALES == ("es", "fr_FR", "de_DE", "ja_JP", "zh_HANS")
    assert i18n.LOCALE_FILE_PROBLEMS == ()
    for locale in i18n.JSON_LOCALES:
        assert (i18n.LOCALES_DIR / f"{locale}.json").is_file(), locale
        assert all(i18n.CATALOG[msgid][locale].strip() for msgid in i18n.CATALOG), locale


@pytest.mark.parametrize(
    "msgid",
    [
        "Prepare Scene (Assisted)", "Open Report Viewer", "Mark as Asset", "Create Snapshot",
        "Work on Temporary Copy", "OBJ", "USD", "Mobile", "Web Product", "Export HTML Report",
    ],
)
def test_planned_features_are_covered(msgid):
    assert msgid in i18n.CATALOG


def test_build_catalog_rejects_invalid_entries():
    with pytest.raises(i18n.I18nCatalogError, match="duplicado"):
        i18n._build_catalog([("a", "a", "a"), ("a", "b", "b")])
    with pytest.raises(i18n.I18nCatalogError, match="vazio"):
        i18n._build_catalog([("  ", "a", "a")])
    with pytest.raises(i18n.I18nCatalogError, match="vazia"):
        i18n._build_catalog([("a", "", "a")])


# --------------------------------------------------------------------------- locale

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pt_BR", "pt_BR"), ("pt-BR", "pt_BR"), ("PT_br", "pt_BR"), ("pt", "pt_BR"), ("pt_PT", "pt_BR"),
        ("en", "en_US"), ("en-GB", "en_US"), ("EN_us", "en_US"), ("pt_BR.UTF-8", "pt_BR"), ("en_US@x", "en_US"),
        ("  en_US  ", "en_US"), ("es-ES", "es"), ("fr", "fr_FR"), ("de-DE", "de_DE"), ("ja", "ja_JP"),
        ("zh-CN", "zh_HANS"), ("zh_Hans_CN", "zh_HANS"),
    ],
)
def test_normalize_locale(raw, expected):
    assert i18n.normalize_locale(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "it_IT", "xx", None, 3])
def test_normalize_locale_rejects_invalid(raw):
    with pytest.raises(i18n.I18nLocaleError, match="Idioma"):
        i18n.normalize_locale(raw)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- translate / tr

def test_translate_formats_fields_in_both_locales():
    assert i18n.translate("Fixes applied: {count}.", "pt_BR", count=3) == "Correções aplicadas: 3."
    assert i18n.translate("Fixes applied: {count}.", "en_US", count=3) == "Fixes applied: 3."
    assert i18n.translate("Catalog Anchor OK — {summary} (perfil {target})", "en_US", summary="s", target="GODOT") == (
        "Catalog Anchor OK — s (profile GODOT)"
    )


def test_translate_default_locale_and_unknown_msgid():
    assert i18n.translate("Validate Scene") == i18n.CATALOG["Validate Scene"][i18n.DEFAULT_LOCALE]
    assert i18n.translate("Texto novo", "en_US") == "Texto novo"
    assert i18n.translate("Texto {x}", "en_US", x=1) == "Texto 1"
    assert i18n.translate("Chaves {{literais}}", "en_US") == "Chaves {literais}"


def test_translate_allows_fields_named_like_parameters():
    assert i18n.translate("Snapshot saved: {name}", "en_US", name="v001") == "Snapshot saved: v001"


def test_translate_errors_are_actionable():
    with pytest.raises(i18n.I18nFormatError, match="Faltam campos count"):
        i18n.translate("Fixes applied: {count}.", "pt_BR")
    with pytest.raises(i18n.I18nLocaleError):
        i18n.translate("Validate Scene", "it_IT")
    with pytest.raises(i18n.I18nFormatError):
        i18n.translate("Quebrado {", "pt_BR", x=1)


def test_tr_never_raises_and_uses_current_locale(monkeypatch):
    monkeypatch.setattr(i18n, "current_locale", lambda bpy_module=None: "en_US")
    assert i18n.tr("Nenhum objeto selecionado.") == "No object selected."
    assert i18n.tr("Fixes applied: {count}.", count=2) == "Fixes applied: 2."
    assert i18n.tr("Fixes applied: {count}.") == "Fixes applied: {count}."  # campo ausente: devolve o modelo


def test_format_fields():
    assert i18n.format_fields("a {x} b {y:>3} {{c}}") == frozenset({"x", "y"})
    assert i18n.format_fields("sem campos") == frozenset()
    for bad in ("{", "{0}", "{a.b}", "{a[0]}"):
        with pytest.raises(i18n.I18nFormatError):
            i18n.format_fields(bad)


# --------------------------------------------------------------------------- funções puras de chaves faltantes

def test_missing_translations_detects_absent_empty_and_blank():
    catalog = {
        "ok": {"pt_BR": "a", "en_US": "b"},
        "no_en": {"pt_BR": "a"},
        "blank_pt": {"pt_BR": "   ", "en_US": "b"},
        "empty_both": {"pt_BR": "", "en_US": ""},
    }
    assert i18n.missing_translations(catalog, ["pt_BR", "en_US"]) == {
        "pt_BR": ("blank_pt", "empty_both"),
        "en_US": ("empty_both", "no_en"),
    }
    # Por padrão todos os idiomas suportados são exigidos: nenhum desses textos tem es/fr/de/ja/zh.
    assert set(i18n.missing_translations(catalog)) == set(i18n.SUPPORTED_LOCALES)
    assert i18n.missing_translations(catalog, ["pt_BR"]) == {"pt_BR": ("blank_pt", "empty_both")}
    assert i18n.missing_translations({}) == {}


def test_placeholder_mismatches_detects_divergence_and_bad_syntax():
    catalog = {
        "Total {n}": {"pt_BR": "Total {n}", "en_US": "Total {n}"},
        "Soma {n}": {"pt_BR": "Soma {n}", "en_US": "Sum {m}"},
        "Falta {n}": {"pt_BR": "Falta", "en_US": "Missing {n}"},
        "Quebra": {"pt_BR": "Quebra {", "en_US": "Break"},
        "Ruim {": {"pt_BR": "x", "en_US": "y"},
    }
    problems = i18n.placeholder_mismatches(catalog)
    joined = "\n".join(problems)
    assert "[en_US] 'Soma {n}'" in joined
    assert "[pt_BR] 'Falta {n}'" in joined
    assert "[pt_BR] Modelo de mensagem inválido" in joined
    assert "Ruim {" in joined
    assert not any("Total" in item for item in problems)


def test_find_missing_keys_is_sorted_unique_and_catalog_aware():
    assert i18n.find_missing_keys(["Validate Scene", "Zeta", "Alfa", "Zeta"]) == ("Alfa", "Zeta")
    assert i18n.find_missing_keys([]) == ()
    assert i18n.find_missing_keys(["a"], MappingProxyType({"a": {}})) == ()


# --------------------------------------------------------------------------- scanner estático

SAMPLE = '''
import bpy

_ITEMS = (("A", "Name A", "Desc A"), ("B", "Name B", "Desc B", "ICON", 1))
_TARGET_ITEMS = (("G", "Godot", "Descrição G"),)
_OTHER = (("X", "Ignored", "Ignored"),)


class Op(bpy.types.Operator):
    bl_idname = "x.y"
    bl_label = "Op Label"
    bl_description = "Op description"
    bl_category = "Catalog"
    flag: bpy.props.BoolProperty(name="Flag", description="Flag desc", default=False)
    mode: bpy.props.EnumProperty(name="Mode", items=(("M", "Mode M", "Desc M"),), default="M")
    nothing: bpy.props.IntProperty(name=dynamic_name, description=f"{x} dinâmico")

    def draw(self, context):
        self.layout.label(text="Title", icon="INFO")
        self.layout.operator("x.y", text="Run it")
        self.layout.prop(self, "flag", text="Flag text")
        self.layout.label(text=f"Scene: {context.scene.name}")
        self.layout.label(text=variable)
        self.layout.label(text="123 ---")
        bpy.data.texts.new(name="Not_UI_Name")
        other(text="Not UI text")
        Foo(name="Not a property")

    def execute(self, context):
        self.report({"ERROR"}, "Report message")
        self.report({"INFO"}, f"Dynamic {context}")
        self.report({"INFO"})
        msg = tr("Template {a}", a=1)
        translate("Other template", "pt_BR")
        _("Gettext style")
        tr()
        return {"FINISHED"}
'''


def test_extract_ui_strings_collects_only_translatable_literals():
    found = i18n.extract_ui_strings(SAMPLE)
    assert found == frozenset({
        "Name A", "Desc A", "Name B", "Desc B", "Godot", "Descrição G",
        "Op Label", "Op description", "Flag", "Flag desc", "Mode", "Mode M", "Desc M",
        "Title", "Run it", "Flag text", "Report message", "Template {a}", "Other template", "Gettext style",
    })


def test_extract_ui_strings_on_invalid_source():
    with pytest.raises(SyntaxError):
        i18n.extract_ui_strings("def broken(:\n", "broken.py")
    assert i18n.extract_ui_strings("") == frozenset()


@pytest.mark.parametrize("relative", BASELINE_SOURCES)
def test_baseline_ui_strings_are_covered(relative):
    strings = i18n.extract_ui_strings((PACKAGE_ROOT / relative).read_text(encoding="utf-8"), relative)
    assert strings, f"o scanner não encontrou textos em {relative}"
    assert i18n.find_missing_keys(strings) == ()


def test_check_sources_reports_ok_for_baseline_files_only(tmp_path):
    for relative in BASELINE_SOURCES:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((PACKAGE_ROOT / relative).read_text(encoding="utf-8"), encoding="utf-8")
    report = i18n.check_sources(tmp_path)
    assert report.ok
    assert set(report.files_scanned) == set(BASELINE_SOURCES)
    assert report.entries == len(i18n.CATALOG)
    assert report.to_dict()["ok"] is True


def test_check_sources_reports_uncovered_strings(tmp_path):
    folder = tmp_path / "operators"
    folder.mkdir()
    (folder / "new_op.py").write_text('class A:\n    bl_label = "Texto sem chave"\n    bl_description = "Validate Scene"\n', encoding="utf-8")
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "panel.py").write_text('def draw(l):\n    l.label(text="Outra chave")\n', encoding="utf-8")
    report = i18n.check_sources(tmp_path)
    assert not report.ok
    assert report.uncovered == {"operators/new_op.py": ("Texto sem chave",), "ui/panel.py": ("Outra chave",)}
    assert report.files_scanned == ("operators/new_op.py", "ui/panel.py")


def test_check_sources_flags_incomplete_custom_catalog(tmp_path):
    catalog = {"Só PT": {"pt_BR": "Só PT"}, "Campo {a}": {"pt_BR": "Campo {a}", "en_US": "Field"}}
    report = i18n.check_sources(tmp_path, catalog=catalog, locales=("pt_BR", "en_US"))
    assert report.files_scanned == ()
    assert report.missing_translations == {"en_US": ("Só PT",)}
    assert len(report.placeholder_problems) == 1 and not report.ok


def test_check_sources_raises_on_syntax_error_and_unreadable(tmp_path):
    folder = tmp_path / "ui"
    folder.mkdir()
    (folder / "bad.py").write_text("def x(:\n", encoding="utf-8")
    with pytest.raises(i18n.I18nError, match="Erro de sintaxe em ui/bad.py"):
        i18n.check_sources(tmp_path)
    (folder / "bad.py").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(i18n.I18nError, match="Não foi possível ler"):
        i18n.check_sources(tmp_path)


def test_check_sources_rejects_oversized_source(tmp_path, monkeypatch):
    folder = tmp_path / "ui"
    folder.mkdir()
    (folder / "big.py").write_text("x = 1\n" * 10, encoding="utf-8")
    monkeypatch.setattr(i18n, "MAX_SOURCE_BYTES", 5)
    with pytest.raises(i18n.I18nError, match="excede"):
        i18n.check_sources(tmp_path)


# --------------------------------------------------------------------------- CLI

def test_cli_ok_text_and_json(capsys):
    assert i18n.main(["--check"]) == i18n.EXIT_OK
    out = capsys.readouterr().out
    assert "OK" in out and "mensagens" in out
    assert i18n.main(["--json"]) == i18n.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["locales"] == list(i18n.SUPPORTED_LOCALES)


def test_cli_reports_problems_with_exit_one(tmp_path, capsys):
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "panel.py").write_text('def draw(l):\n    l.label(text="Sem chave")\n', encoding="utf-8")
    assert i18n.main(["--root", str(tmp_path)]) == i18n.EXIT_MISSING
    out = capsys.readouterr().out
    assert "PROBLEMAS" in out and "ui/panel.py" in out and "'Sem chave'" in out


def test_cli_usage_and_source_errors(tmp_path, capsys):
    assert i18n.main(["--root", str(tmp_path / "nao_existe")]) == i18n.EXIT_USAGE
    assert i18n.main(["--bogus"]) == i18n.EXIT_USAGE
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "x.py").write_text("def (:\n", encoding="utf-8")
    assert i18n.main(["--root", str(tmp_path)]) == i18n.EXIT_SOURCE_ERROR
    assert "Erro de sintaxe" in capsys.readouterr().err
    assert i18n.main(["--help"]) == 0


def test_translate_wraps_unexpected_format_failures():
    with pytest.raises(i18n.I18nFormatError, match="Não foi possível formatar"):
        i18n.translate("{a:d}", "en_US", a="texto")


def test_cli_prints_every_problem_class(tmp_path, monkeypatch, capsys):
    broken = {"Só PT": {"pt_BR": "Só PT"}, "Campo {a}": {"pt_BR": "Campo {a}", "en_US": "Field"}}
    monkeypatch.setattr(i18n, "CATALOG", broken)
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "p.py").write_text('def d(l):\n    l.label(text="Fora")\n', encoding="utf-8")
    assert i18n.main(["--root", str(tmp_path)]) == i18n.EXIT_MISSING
    out = capsys.readouterr().out
    assert "[en_US] sem tradução: 'Só PT'" in out and "campos:" in out and "ui/p.py: fora do catálogo: 'Fora'" in out


def test_extract_ui_strings_ignores_unpacked_keyword_arguments():
    assert i18n.extract_ui_strings('layout.label(**options)\nlayout.label(text="Texto")\n') == frozenset({"Texto"})


def test_extract_ui_strings_handles_calls_without_a_name():
    assert i18n.extract_ui_strings('handlers[0](text="Ignorado")\nlayout.label(text="Ok")\n') == frozenset({"Ok"})


def test_import_bpy_returns_none_when_blender_is_missing(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "bpy", None)  # força ImportError no import preguiçoso
    assert i18n._import_bpy() is None
    assert i18n.current_locale() == i18n.DEFAULT_LOCALE


def test_load_locale_files_reports_missing_broken_and_invalid_files(tmp_path):
    (tmp_path / "es.json").write_text('{"Validate Scene": "Validar escena"}', encoding="utf-8")
    (tmp_path / "fr_FR.json").write_text("{quebrado", encoding="utf-8")
    (tmp_path / "de_DE.json").write_text('["lista"]', encoding="utf-8")
    translations, problems = i18n.load_locale_files(tmp_path)
    assert translations == {"es": {"Validate Scene": "Validar escena"}}
    assert any(item.startswith("fr_FR:") and "ilegível" in item for item in problems)
    assert any(item.startswith("de_DE:") and "objeto JSON" in item for item in problems)
    assert any(item.startswith("ja_JP:") and "ausente" in item for item in problems)
    assert any(item.startswith("zh_HANS:") and "ausente" in item for item in problems)


def test_orphan_locale_keys_are_reported_as_problems():
    orphans = i18n._orphan_locale_keys({"es": {"Chave inexistente": "x"}}, i18n._ENTRIES)
    assert orphans == ("es: msgid sem entrada no catálogo: 'Chave inexistente'.",)
