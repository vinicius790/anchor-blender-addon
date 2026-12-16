"""Testes da integração i18n com ``bpy.app.translations`` usando fakes (sem Blender)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catalog_anchor import i18n


class FakeTranslations:
    """Imita ``bpy.app.translations``: um registro por módulo, recusa duplicatas."""

    def __init__(self, locale: str = "en_US") -> None:
        self.locale = locale
        self.registered: dict[str, dict] = {}
        self.fail_register: Exception | None = None

    def register(self, module_name, translations):
        if self.fail_register is not None:
            raise self.fail_register
        if module_name in self.registered:
            raise ValueError(f"translations message cache already contains some data for addon '{module_name}'")
        self.registered[module_name] = translations

    def unregister(self, module_name):
        if module_name not in self.registered:
            raise ValueError(f"translations message cache not found for addon '{module_name}'")
        del self.registered[module_name]


def make_bpy(language: str = "DEFAULT", locale: str = "en_US", *, translations: bool = True):
    view = SimpleNamespace(language=language)
    app = SimpleNamespace(translations=FakeTranslations(locale)) if translations else SimpleNamespace()
    return SimpleNamespace(app=app, context=SimpleNamespace(preferences=SimpleNamespace(view=view)))


@pytest.fixture(autouse=True)
def _clean_registry():
    i18n._REGISTERED.clear()
    yield
    i18n._REGISTERED.clear()


# --------------------------------------------------------------------------- dicionário

def test_build_translations_dict_shape_and_contexts():
    table = i18n.build_translations_dict()
    assert set(table) == set(i18n.SUPPORTED_LOCALES)
    pt = table["pt_BR"]
    assert pt[("*", "Validate Scene")] == "Validar cena"
    assert pt[("Operator", "Validate Scene")] == "Validar cena"
    assert ("*", "Nenhum objeto selecionado.") not in pt  # idêntico ao msgid: omitido
    en = table["en_US"]
    assert en[("*", "Nenhum objeto selecionado.")] == "No object selected."
    assert ("*", "Validate Scene") not in en
    for locale_table in table.values():
        for (context, msgid), text in locale_table.items():
            assert context in {"*", "Operator"} and msgid and text


def test_build_translations_dict_custom_contexts_and_locales():
    table = i18n.build_translations_dict(locales=["en_US"], contexts=["*"])
    assert set(table) == {"en_US"}
    assert {context for context, _ in table["en_US"]} == {"*"}


def test_build_translations_dict_rejects_incomplete_catalog():
    with pytest.raises(i18n.I18nCatalogError, match="incompleto para en_US"):
        i18n.build_translations_dict({"x": {"pt_BR": "y"}})


# --------------------------------------------------------------------------- register / unregister

def test_register_and_unregister_roundtrip():
    bpy = make_bpy()
    assert i18n.register(bpy) is True
    assert list(bpy.app.translations.registered) == ["catalog_anchor"]
    assert i18n.unregister(bpy) is True
    assert bpy.app.translations.registered == {}
    assert i18n.unregister(bpy) is False  # idempotente


def test_register_twice_replaces_previous_registration():
    bpy = make_bpy()
    assert i18n.register(bpy, module_name="custom_addon")
    assert i18n.register(bpy, module_name="custom_addon")
    assert list(bpy.app.translations.registered) == ["custom_addon"]
    assert i18n.unregister(bpy, module_name="custom_addon")
    assert bpy.app.translations.registered == {}


def test_register_without_bpy_or_translations_is_a_noop(monkeypatch):
    monkeypatch.setattr(i18n, "_import_bpy", lambda: None)
    assert i18n.register() is False
    assert i18n.unregister() is False
    assert i18n.register(make_bpy(translations=False)) is False
    assert i18n.unregister(make_bpy(translations=False)) is False


def test_register_wraps_blender_failures():
    bpy = make_bpy()
    bpy.app.translations.fail_register = ValueError("boom")
    with pytest.raises(i18n.I18nRegistrationError, match="recusou"):
        i18n.register(bpy)
    assert "catalog_anchor" not in i18n._REGISTERED


def test_unregister_tolerates_already_removed_registration():
    bpy = make_bpy()
    i18n.register(bpy)
    del bpy.app.translations.registered["catalog_anchor"]  # removido externamente (ex.: recarga)
    assert i18n.unregister(bpy) is False
    assert "catalog_anchor" not in i18n._REGISTERED


# --------------------------------------------------------------------------- current_locale

@pytest.mark.parametrize(
    ("language", "system", "expected"),
    [
        ("pt_BR", "en_US", "pt_BR"),
        ("en_US", "pt_BR", "en_US"),
        ("DEFAULT", "pt_BR", "pt_BR"),
        ("DEFAULT", "en_US", "en_US"),
        ("DEFAULT", "ja_JP", "ja_JP"),
        ("DEFAULT", "ar_EG", "pt_BR"),  # idioma sem tradução: cai no padrão
        ("fr_FR", "pt_BR", "fr_FR"),
        ("zh_HANS", "pt_BR", "zh_HANS"),
        ("en", "pt_BR", "en_US"),
        ("", "", "pt_BR"),
    ],
)
def test_current_locale(language, system, expected):
    assert i18n.current_locale(make_bpy(language, system)) == expected


def test_current_locale_is_safe_in_restricted_contexts(monkeypatch):
    assert i18n.current_locale(SimpleNamespace()) == i18n.DEFAULT_LOCALE
    monkeypatch.setattr(i18n, "_import_bpy", lambda: None)
    assert i18n.current_locale() == i18n.DEFAULT_LOCALE


def test_tr_uses_blender_language(monkeypatch):
    monkeypatch.setattr(i18n, "_import_bpy", lambda: make_bpy("en_US"))
    assert i18n.tr("Nenhum objeto selecionado.") == "No object selected."
    monkeypatch.setattr(i18n, "_import_bpy", lambda: make_bpy("pt_BR"))
    assert i18n.tr("Fixes applied: {count}.", count=4) == "Correções aplicadas: 4."
