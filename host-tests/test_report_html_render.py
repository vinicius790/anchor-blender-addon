"""Testes de renderização, segurança, acessibilidade, gravação e CLI do relatório HTML (P4-8)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import string
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from catalog_anchor.core import report_html as rh
from catalog_anchor.core.report import Issue, ValidationReport

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_report_html_model import SHA_A, make_manifest, make_validation  # noqa: E402

VOID = {"meta", "br", "link", "img", "input", "hr", "rect", "path"}


class Collector(HTMLParser):
    """Valida balanceamento de tags e coleta ids, cabeçalhos, tabelas e atributos."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.ids: list[str] = []
        self.tags: list[tuple[str, dict]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        self.tags.append((tag, data))
        if "id" in data:
            self.ids.append(data["id"])
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"</{tag}> inesperado; pilha={self.stack[-3:]}")
            return
        self.stack.pop()

    def handle_data(self, data):
        self.text.append(data)


def parse(document: str) -> Collector:
    collector = Collector()
    collector.feed(document)
    collector.close()
    assert collector.errors == [] and collector.stack == []
    return collector


def render(manifest=None, validation=None, **options) -> str:
    manifest = make_manifest() if manifest is None else manifest
    return rh.render_report_html(manifest, validation=validation, options=rh.HtmlReportOptions(**options))


# --------------------------------------------------------------------------- estrutura e acessibilidade

def test_document_is_well_formed_and_accessible():
    document = render(validation=make_validation())
    collector = parse(document)
    assert document.startswith("<!DOCTYPE html>\n") and document.endswith("</html>\n")
    assert len(collector.ids) == len(set(collector.ids)), "ids duplicados"
    html_tag = next(data for tag, data in collector.tags if tag == "html")
    assert html_tag["lang"] == "pt-BR" and html_tag["data-theme"] == "auto"
    assert sum(1 for tag, _ in collector.tags if tag == "h1") == 1
    assert sum(1 for tag, _ in collector.tags if tag == "main") == 1
    skip = next(data for tag, data in collector.tags if tag == "a" and "skip-link" in data.get("class", ""))
    assert skip["href"] == "#main" and "main" in collector.ids
    for tag, data in collector.tags:  # todo link interno aponta para um id existente
        if tag == "a" and data["href"].startswith("#"):
            assert data["href"][1:] in collector.ids
    tables = [data for tag, data in collector.tags if tag == "table"]
    captions = [data for tag, data in collector.tags if tag == "caption"]
    assert tables and len(tables) == len(captions)
    assert all(data.get("scope") in {"col", "row"} for tag, data in collector.tags if tag == "th")
    assert all("aria-labelledby" in data for tag, data in collector.tags if tag == "section")
    assert all(data.get("aria-hidden") == "true" for tag, data in collector.tags if tag == "svg")
    levels = [int(tag[1]) for tag, _ in collector.tags if tag in {"h1", "h2", "h3", "h4"}]
    assert all(b - a <= 1 for a, b in zip(levels, levels[1:])), "salto de nível de cabeçalho"


def test_severity_is_always_written_not_only_colored():
    document = render(validation=make_validation())
    for word in ("Erro", "Aviso", "Informação"):
        assert f'>{word}</span>' in document
    assert 'role="status"' in document and "Resultado: Reprovado" in document


def test_issue_sections_are_grouped_by_severity_in_order():
    document = render(validation=make_validation())
    positions = [document.index(f'id="issues-{level}"') for level in ("error", "warning", "info")]
    assert positions == sorted(positions)
    assert document.index('id="issues-codes"') < positions[0]
    assert "NAME_INVALID" in document and "UV_OVERLAP" in document and "Nome inválido" in document


def test_empty_levels_and_no_issues_messages():
    document = render(validation=ValidationReport(issues=[Issue("warning", "W_X", "m")]))
    assert "Nenhuma issue neste nível." in document
    assert "Nenhuma issue registrada." in render(validation=ValidationReport())
    assert "Nenhum relatório de validação foi fornecido" in render()


def test_english_locale_labels():
    document = render(validation=make_validation(), locale="en_US")
    assert 'lang="en-US"' in document
    for text in ("Issues by severity", "Material BOM", "Texture BOM", "Published files", "Verification", "Result: Failed", "Skip to content"):
        assert text in document
    assert "BOM de materiais" not in document
    assert "1,234" not in document and "2.0 KiB" in document


def test_portuguese_number_formatting():
    document = render()
    assert "2,0 KiB" in document and "0,68" in document


def test_bom_tables_content():
    document = render()
    assert "<code>#BC8959</code>" in document and "M_Wood" in document and "M_Metal" in document
    assert "cor do viewport" in document  # fallback de diffuse_color
    assert "Constante" in document and "Não avaliado" in document
    assert "ior: 1,45" in document and "W1: msg" in document
    assert "2.048 × 1.024" in document  # resolução apenas quando conhecida
    for origin in ("Empacotada no .blend", "Gerada", "UDIM (tiles)", "Arquivo externo"):
        assert origin in document
    assert "1 × 2 × 3,5" in document


def test_files_table_shows_sha256_and_flags_invalid_hash():
    document = render()
    assert f'<code class="hash">{SHA_A}</code>' in document
    assert "inválido" in document.lower()
    assert "2.560" not in document and "2,5 KiB" in document


def test_verification_section_renders_external_records():
    document = render()
    assert 'id="verification"' in document and "gltf-validator" in document and "2.0.0" in document
    assert "table-verification-external" in document
    assert "Estrutural local" in document or "local_structural" in document


def test_meshes_section_can_be_omitted_and_summary_counts():
    with_meshes = render()
    without = render(include_meshes=False)
    assert 'id="meshes"' in with_meshes and 'id="meshes"' not in without
    assert ">100<" in with_meshes  # total de triângulos


def test_validation_only_document():
    document = rh.render_report_html(None, validation=make_validation())
    parse(document)
    assert 'id="materials"' not in document and 'id="issues"' in document and "NAME_INVALID" in document


def test_example_manifest_renders_in_both_locales():
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "examples/expected_manifest_godot_v3.json").read_text(encoding="utf-8"))
    for locale in rh.SUPPORTED_LOCALES:
        parse(rh.render_report_html(manifest, options=rh.HtmlReportOptions(locale=locale)))


def test_table_truncation_is_explicit():
    manifest = make_manifest()
    manifest["meshes"] = [{"name": f"M{i:03d}", "triangle_count": 1} for i in range(10)]
    document = render(manifest, max_rows=3)
    assert document.count("<tr><th scope=\"row\">M0") == 3
    section = re.search(r'<section id="meshes".*?</section>', document, re.S).group(0)
    note = re.search(r'<p class="note" role="note">(.*?)</p>', section).group(1)
    assert "3" in note and "10" in note and "7" in note
    parse(document)


# --------------------------------------------------------------------------- segurança

HOSTILE = '<script>alert(1)</script>"><img src=x onerror=alert(2)>&amp;'


def hostile_manifest() -> dict:
    manifest = make_manifest()
    manifest["asset"]["name"] = HOSTILE
    manifest["export"]["target"] = HOSTILE
    manifest["export"]["output_files"][0]["path"] = HOSTILE
    manifest["meshes"][0]["name"] = HOSTILE
    manifest["materials"][0]["name"] = HOSTILE
    manifest["materials"][0]["warnings"] = [HOSTILE]
    manifest["textures"][0]["path_hint"] = HOSTILE
    manifest["profile_info"]["notes"] = [HOSTILE]
    manifest["export"]["options"]["<b>key</b>"] = HOSTILE
    return manifest


def test_all_user_text_is_escaped():
    validation = ValidationReport(issues=[Issue("error", "E_X", HOSTILE, HOSTILE)])
    document = rh.render_report_html(
        hostile_manifest(), validation=validation,
        options=rh.HtmlReportOptions(title=HOSTILE, generated_at=HOSTILE[:60]),
    )
    collector = parse(document)
    tag_names = {tag for tag, _ in collector.tags}
    assert "script" not in tag_names and "img" not in tag_names
    assert "onerror" not in {key for _, data in collector.tags for key in data}
    assert "&lt;script&gt;" in document and "&amp;amp;" in document
    assert "<b>key</b>" not in document and "&lt;b&gt;key&lt;/b&gt;" in document
    assert HOSTILE not in document


def test_control_characters_and_surrogates_are_neutralized():
    manifest = make_manifest()
    manifest["asset"]["name"] = "a\x00b\x07c\u0085d\ud800e"
    document = render(manifest)
    assert "\x00" not in document and "\x07" not in document and "\u0085" not in document
    assert "\ud800" not in document
    document.encode("utf-8")  # não levanta
    parse(document)


def test_document_is_self_contained_with_strict_csp():
    document = render(validation=make_validation())
    forbidden = ("<script", "<link", "<iframe", "<object", "<embed", "<form", "@import", "url(", "http://", "https://", "src=")
    lowered = document.lower()
    for token in forbidden:
        assert token not in lowered, token
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', document).group(1)
    assert csp == rh.CONTENT_SECURITY_POLICY
    assert "default-src 'none'" in csp and "script-src" not in csp and "'unsafe-inline'" not in csp
    css = re.search(r"<style>(.*?)</style>", document, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(css.encode("utf-8")).digest()).decode("ascii")
    assert f"'sha256-{digest}'" in csp
    assert "style=" not in lowered  # sem estilos inline que a CSP bloquearia


def test_css_has_dark_mode_print_and_forced_colors():
    css = rh.REPORT_CSS
    assert "prefers-color-scheme: dark" in css and '[data-theme="dark"]' in css
    assert "@media print" in css and "table-header-group" in css and "break-inside:avoid" in css
    assert "forced-colors" in css and ":focus-visible" in css


@pytest.mark.parametrize(("theme", "scheme"), [("auto", "light dark"), ("light", "light"), ("dark", "dark")])
def test_theme_option_sets_attributes(theme, scheme):
    document = render(theme=theme)
    assert f'data-theme="{theme}"' in document and f'<meta name="color-scheme" content="{scheme}">' in document


def test_paths_are_redacted_by_default_and_optionally_shown():
    assert "C:\\Users\\bob" not in render() and "…/wood.png" in render()
    assert "C:\\Users\\bob\\tex\\wood.png" in render(redact_paths=False)
    assert "//tex/udim.&lt;UDIM&gt;.png" in render()


def test_rendering_is_deterministic_and_does_not_mutate_inputs():
    manifest, validation = make_manifest(), make_validation()
    before = json.dumps(manifest, sort_keys=True)
    first = rh.render_report_html(manifest, validation=validation)
    second = rh.render_report_html(manifest, validation=validation)
    assert first == second and json.dumps(manifest, sort_keys=True) == before
    assert "20" not in re.findall(r"\b20\d\d-\d\d-\d\d", first)  # nenhuma data inserida
    stamped = render(generated_at="2026-12-13T10:00:00Z")
    assert "2026-12-13T10:00:00Z" in stamped and "2026-12-13T10:00:00Z" not in first


def test_render_rejects_bad_options_type():
    with pytest.raises(rh.HtmlReportError, match="HtmlReportOptions"):
        rh.render_report_html(make_manifest(), options={"theme": "dark"})  # type: ignore[arg-type]


# --------------------------------------------------------------------------- rótulos

def _label_keys_used() -> set[str]:
    source = Path(rh.__file__).read_text(encoding="utf-8")
    keys = set(re.findall(r'\bt\("([a-z0-9_]+)"', source))
    keys |= set(re.findall(r'self\.t\(f"([a-z0-9_]*)\{', source))
    return keys


def test_labels_are_complete_in_both_locales_with_matching_fields():
    fields = lambda text: {name for _, name, _, _ in string.Formatter().parse(text) if name}  # noqa: E731
    for key, translations in rh._LABELS.items():
        assert set(translations) == set(rh.SUPPORTED_LOCALES), key
        assert all(text.strip() for text in translations.values()), key
        assert fields(translations["pt_BR"]) == fields(translations["en_US"]), key


def test_every_label_key_used_in_code_exists():
    missing = sorted(key for key in _label_keys_used() if key not in rh._LABELS and not any(k.startswith(key) for k in rh._LABELS))
    assert missing == []
    for key in rh._FIELD_LABEL_KEYS.values():
        assert key in rh._LABELS


# --------------------------------------------------------------------------- gravação

def test_write_report_html_is_atomic_and_replaces_existing(tmp_path):
    target = tmp_path / "out" / "r.html"
    document = render()
    written = rh.write_report_html(target, document)
    assert written == target.resolve() and target.read_text(encoding="utf-8") == document
    rh.write_report_html(target, "<p>novo</p>\n")
    assert target.read_text(encoding="utf-8") == "<p>novo</p>\n"
    assert [p.name for p in target.parent.iterdir()] == ["r.html"]  # sem temporários


def test_write_report_html_confines_to_root(tmp_path):
    assert rh.write_report_html("sub/r.htm", "x", root=tmp_path) == (tmp_path / "sub" / "r.htm").resolve()
    with pytest.raises(rh.HtmlReportError, match="Destino do relatório inválido"):
        rh.write_report_html("../escape.html", "x", root=tmp_path)


@pytest.mark.parametrize(("name", "document", "message"), [
    ("r.txt", "x", "extensão"), ("r.html", b"x", "deve ser texto"),
])
def test_write_report_html_validates_inputs(tmp_path, name, document, message):
    with pytest.raises(rh.HtmlReportError, match=message):
        rh.write_report_html(tmp_path / name, document)  # type: ignore[arg-type]


def test_write_report_html_rejects_directory_target(tmp_path):
    (tmp_path / "dir.html").mkdir()
    with pytest.raises(rh.HtmlReportError, match="não é um arquivo"):
        rh.write_report_html(tmp_path / "dir.html", "x")


def test_write_failure_is_wrapped_and_temp_file_removed(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise PermissionError(13, "negado")

    monkeypatch.setattr(rh.os, "replace", fail)
    with pytest.raises(rh.HtmlReportWriteError, match="Não foi possível gravar"):
        rh.write_report_html(tmp_path / "r.html", "x")
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------- CLI

def write_json(path: Path, data) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_cli_generates_file_with_json_summary(tmp_path, capsys):
    manifest = write_json(tmp_path / "m.catalog.json", make_manifest())
    validation = write_json(tmp_path / "v.json", make_validation().to_dict())
    output = tmp_path / "report.html"
    code = rh.main([str(manifest), "-v", str(validation), "-o", str(output), "--locale", "en_US", "--theme", "dark", "--json",
                    "--title", "Meu relatório", "--generated-at", "2026-01-01T00:00:00Z"])
    assert code == rh.EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["verdict"] == "failed" and summary["locale"] == "en_US" and summary["issues"]["error"] == 2
    assert summary["materials"] == 2 and summary["files"] == 2 and summary["output"] == str(output.resolve())
    document = output.read_text(encoding="utf-8")
    assert "<title>Meu relatório</title>" in document and 'data-theme="dark"' in document
    parse(document)


def test_cli_stdout_and_validation_only(tmp_path, capsys):
    validation = write_json(tmp_path / "v.json", make_validation().to_dict())
    assert rh.main(["-v", str(validation)]) == rh.EXIT_OK
    assert capsys.readouterr().out.startswith("<!DOCTYPE html>")


def test_cli_fail_on_errors_exit_code(tmp_path):
    manifest = write_json(tmp_path / "m.json", make_manifest())
    bad = write_json(tmp_path / "bad.json", make_validation().to_dict())
    good = write_json(tmp_path / "good.json", ValidationReport().to_dict())
    out = tmp_path / "o.html"
    assert rh.main([str(manifest), "-v", str(bad), "-o", str(out), "--fail-on-errors"]) == rh.EXIT_VALIDATION_ERRORS
    assert out.exists()
    assert rh.main([str(manifest), "-v", str(good), "-o", str(out), "--fail-on-errors"]) == rh.EXIT_OK
    assert rh.main([str(manifest), "-v", str(bad), "-o", str(out)]) == rh.EXIT_OK


def test_cli_usage_errors(tmp_path, capsys):
    manifest = write_json(tmp_path / "m.json", make_manifest())
    assert rh.main([]) == rh.EXIT_USAGE
    assert rh.main([str(manifest), "--json"]) == rh.EXIT_USAGE
    assert rh.main([str(manifest), "--locale", "de_DE"]) == rh.EXIT_USAGE
    assert rh.main([str(manifest), "--theme", "neon"]) == rh.EXIT_USAGE
    assert rh.main([str(manifest), "--max-rows", "0"]) == rh.EXIT_USAGE
    assert rh.main([str(manifest), "-o", str(tmp_path / "r.txt")]) == rh.EXIT_USAGE
    err = capsys.readouterr().err
    assert "informe um manifesto" in err and "--json exige" in err and "Idioma" in err and "extensão" in err
    assert rh.main(["--help"]) == 0
    assert "Códigos de saída" in capsys.readouterr().out


def test_cli_input_errors(tmp_path, capsys):
    assert rh.main([str(tmp_path / "ausente.json")]) == rh.EXIT_INPUT_ERROR
    broken = tmp_path / "broken.json"
    broken.write_text("{nope", encoding="utf-8")
    assert rh.main([str(broken)]) == rh.EXIT_INPUT_ERROR
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe\x00")
    assert rh.main([str(binary)]) == rh.EXIT_INPUT_ERROR
    assert rh.main([str(tmp_path)]) == rh.EXIT_INPUT_ERROR  # pasta
    wrong_schema = write_json(tmp_path / "w.json", {"schema": "nada"})
    assert rh.main([str(wrong_schema)]) == rh.EXIT_INPUT_ERROR
    err = capsys.readouterr().err
    assert "não é JSON válido" in err and "não está em UTF-8" in err and "Schema de manifesto desconhecido" in err


def test_cli_rejects_oversized_input(tmp_path, monkeypatch, capsys):
    big = write_json(tmp_path / "big.json", make_manifest())
    monkeypatch.setattr(rh, "MAX_INPUT_BYTES", 10)
    assert rh.main([str(big)]) == rh.EXIT_INPUT_ERROR
    assert "excede" in capsys.readouterr().err


def test_cli_output_write_error(tmp_path, monkeypatch, capsys):
    manifest = write_json(tmp_path / "m.json", make_manifest())

    def fail(*_args, **_kwargs):
        raise OSError(28, "disco cheio")

    monkeypatch.setattr(rh.os, "replace", fail)
    assert rh.main([str(manifest), "-o", str(tmp_path / "r.html")]) == rh.EXIT_OUTPUT_ERROR
    assert "Não foi possível gravar" in capsys.readouterr().err


def test_cli_accepts_bom_prefixed_json(tmp_path):
    manifest = tmp_path / "m.json"
    manifest.write_bytes(b"\xef\xbb\xbf" + json.dumps(make_manifest()).encode("utf-8"))
    assert rh.main([str(manifest), "-o", str(tmp_path / "o.html"), "--no-meshes", "--show-full-paths"]) == rh.EXIT_OK
    document = (tmp_path / "o.html").read_text(encoding="utf-8")
    assert 'id="meshes"' not in document and "C:\\Users\\bob" in document
