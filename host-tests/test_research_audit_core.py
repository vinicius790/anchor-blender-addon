"""Testes das primitivas de ``tools/audit_research_archive.py``: texto, registro, processos e PDF."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest


def _load_support():
    name = "research_audit_support"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("test_research_audit_support.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


S = _load_support()
T = S.load_tool()
ROOT = S.ROOT


# --------------------------------------------------------------------------------------
# Caminhos e texto
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a/b/c.pdf", "a/b/c.pdf"),
        ("a\\b\\c.pdf", "a/b/c.pdf"),
        ("./a//b/./c/", "a/b/c"),
        ("/abs/x", "/abs/x"),
        ("", ""),
    ],
)
def test_normalize_member_path(raw, expected):
    assert T.normalize_member_path(raw) == expected


@pytest.mark.parametrize(
    ("path", "unsafe"),
    [("a/b.txt", False), ("/etc/passwd", True), ("C:/x", True), ("a/../b", True), ("..", True), ("a/..b/c", False)],
)
def test_is_unsafe_member_path(path, unsafe):
    assert T.is_unsafe_member_path(path) is unsafe


def test_display_path_and_confine_path(tmp_path):
    inside = tmp_path / "research" / "x.json"
    assert T.display_path(inside, tmp_path) == "research/x.json"
    outside = tmp_path.parent / "fora.json"
    assert T.display_path(outside, tmp_path) == "fora.json"
    assert T.confine_path(Path("research/x.json"), tmp_path) == inside.resolve()
    assert T.confine_path(inside, tmp_path) == inside.resolve()
    with pytest.raises(T.OutputPathError, match="fora da raiz"):
        T.confine_path(outside, tmp_path)
    with pytest.raises(T.OutputPathError, match="fora da raiz"):
        T.confine_path(Path("..") / "x.json", tmp_path)


def test_title_tokens_strip_accents_stopwords_and_case():
    assert T.title_tokens("Avaliação de Experiência DO Jogador (PDF)") == ("avaliacao", "experiencia", "jogador")
    assert T.title_tokens("") == ()
    assert T.title_tokens("de a o") == ()


def test_claimed_title_and_blender_claim():
    assert T.claimed_title_from_path("Blender/Jogos_didaticos  de  Fisica.pdf") == "Jogos didaticos de Fisica"
    assert T.claims_blender("Blender/Jogos (Blender).pdf") is True
    assert T.claims_blender("Blender/Jogos didaticos.pdf") is False  # diretório não conta
    assert T.claims_blender("x/Tomo_I_Blender.pdf") is True


@pytest.mark.parametrize(
    ("claimed", "actual", "expected"),
    [
        ("Green Software Lab", "Green Software Lab: Towards an Engineering Discipline", 1.0),
        ("Avaliação de experiência de jogador", "Green Software Lab", 0.0),
        ("", "qualquer", None),
        ("de a o", "qualquer", None),
        ("alpha beta gamma delta", "alpha beta", 0.5),
        ("Acceleration of Blender Cycles Path-Tracing Engine Using Intel Many Integrated Cor",
         "Acceleration of Blender Cycles Path-Tracing Engine Using Intel Many Integrated Core Architecture", 1.0),
        ("alpha", "", 0.0),
    ],
)
def test_claim_match_score(claimed, actual, expected):
    assert T.claim_match_score(claimed, actual) == expected


def test_claims_equivalent_and_clusters():
    assert T.claims_equivalent(("a", "b", "cor"), ("a", "b", "core", "x")) is True
    assert T.claims_equivalent(("a", "b"), ("a", "c")) is False
    assert T.claims_equivalent((), ()) is True
    assert T.claims_equivalent((), ("a",)) is False
    clusters = T.cluster_claims(
        ["Jogos de Bioquimica (Blender)", "Jogos de Bioquimica - Blender", "Outro titulo qualquer"]
    )
    assert sorted(len(cluster) for cluster in clusters) == [1, 2]
    assert T.cluster_claims([]) == []


def test_template_fingerprint_ignores_numbering_and_line_endings():
    first = T.template_fingerprint("Ficha #0001\nURL: https://x.org/1  \nFim\n")
    second = T.template_fingerprint("Ficha #0002\r\nURL: https://x.org/2\r\nFim\r\n")
    assert first == second
    assert first != T.template_fingerprint("Ficha #0001\nOutro texto\nFim\n")


def test_extract_urls_strips_trailing_punctuation():
    text = "Veja https://a.org/x, e (http://b.org/y). Fim https://c.org/z."
    assert T.extract_urls(text) == {"https://a.org/x", "http://b.org/y", "https://c.org/z"}
    assert T.extract_urls("sem links") == set()


@pytest.mark.parametrize(
    ("path", "data", "kind"),
    [
        ("a.pdf", b"%PDF-1.4\n", "pdf"),
        ("a.pdf", b"\n%PDF-1.4\n", "pdf"),
        ("a.pdf", b"lixo", "other"),
        ("renomeado.bin", b"%PDF-1.7", "pdf"),
        ("a.zip", b"PK\x03\x04rest", "zip"),
        ("a.zip", b"PK\x05\x06rest", "zip"),
        ("a.rar", b"Rar!\x1a\x07\x01\x00", "rar"),
        ("a.md", b"# t", "markdown"),
        ("a.json", b"{}", "json"),
        ("a.txt", b"x", "text"),
        ("a.csv", b"a,b", "csv"),
        ("a.xyz", b"x", "other"),
        ("a.md", b"", "empty"),
    ],
)
def test_detect_kind(path, data, kind):
    assert T.detect_kind(path, data) == kind


# --------------------------------------------------------------------------------------
# Limites e opções
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "overrides",
    [
        {"max_entry_bytes": 0},
        {"max_total_bytes": -1},
        {"max_entries": 0},
        {"pdf_max_stream_bytes": 0},
        {"pdf_max_decoded_bytes": 0},
        {"pdf_max_objects": 0},
        {"template_min_files": 0},
        {"max_nested_depth": -1},
        {"template_max_distinct_ratio": 0.0},
        {"template_max_distinct_ratio": 1.5},
        {"title_match_threshold": 0.0},
    ],
)
def test_audit_limits_reject_invalid_values(overrides):
    with pytest.raises(ValueError):
        T.AuditLimits(**overrides)


def test_audit_limits_defaults_and_options_validation():
    limits = T.AuditLimits()
    assert limits.max_nested_depth == 3 and 0 < limits.title_match_threshold <= 1
    assert T.AuditLimits(max_nested_depth=0).max_nested_depth == 0
    with pytest.raises(ValueError, match="detail"):
        T.AuditOptions(detail="tudo")
    with pytest.raises(ValueError, match="timeout"):
        T.AuditOptions(timeout_seconds=0)


# --------------------------------------------------------------------------------------
# Registro de identidades
# --------------------------------------------------------------------------------------
def _identity_item(**overrides):
    item = {
        "sha256": "a" * 64,
        "title": "Um título",
        "subject": "Assunto",
        "blender_related": False,
        "verification": "Lido no PDF",
        "identifiers": ["arXiv:2108.03028"],
        "year": 2021,
    }
    item.update(overrides)
    return item


def _write_registry(tmp_path, items, schema=None):
    path = tmp_path / "ids.json"
    path.write_text(
        json.dumps({"schema": schema or T.IDENTITY_SCHEMA_ID, "identities": items}, ensure_ascii=False), encoding="utf-8"
    )
    return path


def test_load_identity_registry_accepts_valid_file(tmp_path):
    path = _write_registry(tmp_path, [_identity_item(), _identity_item(sha256="b" * 64, identifiers=[], year=None)])
    registry = T.load_identity_registry(path)
    assert sorted(registry) == ["a" * 64, "b" * 64]
    identity = registry["a" * 64]
    assert identity.identifiers_with_prefix("ARXIV") == ("2108.03028",)
    assert identity.identifiers_with_prefix("doi") == ()
    assert identity.to_json()["year"] == 2021 and registry["b" * 64].year is None


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ("nao-lista", "lista"),
        ([42], "objeto"),
        ([_identity_item(sha256="ABC")], "sha256"),
        ([_identity_item(), _identity_item()], "duplicado"),
        ([_identity_item(title=" ")], "title"),
        ([_identity_item(subject=None)], "subject"),
        ([_identity_item(verification=3)], "verification"),
        ([_identity_item(blender_related="sim")], "blender_related"),
        ([_identity_item(identifiers=["semprefixo"])], "identifiers"),
        ([_identity_item(identifiers="arXiv:1")], "identifiers"),
        ([_identity_item(year=1500)], "year"),
        ([_identity_item(year=True)], "year"),
        ([_identity_item(year="2021")], "year"),
    ],
)
def test_load_identity_registry_rejects_invalid_items(tmp_path, items, message):
    with pytest.raises(T.IdentityRegistryError, match=message):
        T.load_identity_registry(_write_registry(tmp_path, items))


def test_load_identity_registry_rejects_bad_files(tmp_path):
    with pytest.raises(T.IdentityRegistryError, match="Não foi possível ler"):
        T.load_identity_registry(tmp_path / "inexistente.json")
    broken = tmp_path / "quebrado.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(T.IdentityRegistryError, match="JSON válido"):
        T.load_identity_registry(broken)
    with pytest.raises(T.IdentityRegistryError, match="schema"):
        T.load_identity_registry(_write_registry(tmp_path, [], schema="outro/v9"))
    wrong_type = tmp_path / "lista.json"
    wrong_type.write_text("[]", encoding="utf-8")
    with pytest.raises(T.IdentityRegistryError, match="schema"):
        T.load_identity_registry(wrong_type)


def test_embedded_registry_is_curated_and_matches_local_paper():
    registry = T.embedded_identity_registry()
    assert len(registry) == 4
    assert all(len(key) == 64 and key == key.lower() for key in registry)
    assert [item.blender_related for item in registry.values()].count(True) == 1
    green = registry["71254754ddc3c3c0bd58e9f0c09b02abe440e0b3e5221a0931eb85a52cd42490"]
    assert green.identifiers_with_prefix("arXiv") == ("2108.03028",) and not green.blender_related
    paper = ROOT / "research" / "papers" / "acceleration-of-blender-cycles-path-tracing-2015.pdf"
    identity = registry[hashlib.sha256(paper.read_bytes()).hexdigest()]
    assert identity.blender_related and identity.identifiers_with_prefix("doi") == ("10.1007/978-3-319-24369-6_7",)
    registry.clear()
    assert len(T.embedded_identity_registry()) == 4  # cópia, não o registro interno


# --------------------------------------------------------------------------------------
# UnRAR e processos
# --------------------------------------------------------------------------------------
def test_find_unrar_resolution_order(tmp_path):
    exe = tmp_path / "unrar.exe"
    exe.write_bytes(b"x")
    other = tmp_path / "outro.exe"
    other.write_bytes(b"x")
    assert T.find_unrar(exe, environ={}, which=lambda name: None) == exe
    assert T.find_unrar(None, environ={T.UNRAR_ENV_VAR: str(other)}, which=lambda name: str(exe)) == other
    assert T.find_unrar(None, environ={}, which=lambda name: str(exe) if name == "unrar" else None) == exe
    program_files = tmp_path / "pf"
    (program_files / "WinRAR").mkdir(parents=True)
    (program_files / "WinRAR" / "UnRAR.exe").write_bytes(b"x")
    found = T.find_unrar(None, environ={"ProgramFiles": str(program_files)}, which=lambda name: None)
    assert found == program_files / "WinRAR" / "UnRAR.exe"
    assert T.find_unrar(None, environ={"ProgramFiles": str(tmp_path / "vazio")}, which=lambda name: None) is None
    with pytest.raises(T.ArchiveToolError, match="--unrar"):
        T.find_unrar(tmp_path / "nao_existe.exe", environ={}, which=lambda name: None)
    with pytest.raises(T.ArchiveToolError, match=T.UNRAR_ENV_VAR):
        T.find_unrar(None, environ={T.UNRAR_ENV_VAR: str(tmp_path / "nao_existe.exe")}, which=lambda name: None)


def test_build_unrar_print_command_and_addressability():
    command = T.build_unrar_print_command(Path("bin/UnRAR.exe"), Path("a.rar"), "dir/sub/f.pdf", "\\")
    assert command[0] == str(Path("bin/UnRAR.exe"))
    assert command[1:5] == ["p", "-inul", "-p-", "-c-"]
    assert command[5] == "--" and command[-1] == "dir\\sub\\f.pdf"
    assert T.is_unrar_addressable("dir/ok.pdf") is True
    for name in ("", "a*.pdf", "a?.pdf", "@lista.txt"):
        assert T.is_unrar_addressable(name) is False


def test_run_bounded_process_captures_streams_and_return_code():
    result = T.run_bounded_process(
        [sys.executable, "-c", "import sys; sys.stdout.write('abc'); sys.stderr.write('err'); sys.exit(3)"], 30.0, 1024
    )
    assert (result.returncode, result.stdout, result.stderr, result.truncated) == (3, b"abc", b"err", False)


def test_run_bounded_process_truncates_large_output():
    result = T.run_bounded_process([sys.executable, "-c", "import sys; sys.stdout.write('x' * 2000000)"], 30.0, 1000)
    assert result.truncated is True and len(result.stdout) <= 1000


def test_run_bounded_process_errors():
    with pytest.raises(T.ArchiveToolError, match="tempo limite"):
        T.run_bounded_process([sys.executable, "-c", "import time; time.sleep(60)"], 0.5, 1024)
    with pytest.raises(T.ArchiveToolError, match="Não foi possível executar"):
        T.run_bounded_process(["__executavel_inexistente__"], 5.0, 1024)
    with pytest.raises(T.ArchiveToolError, match="Comando vazio"):
        T.run_bounded_process([], 5.0, 1024)


# --------------------------------------------------------------------------------------
# Vint e hierarquia de erros
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize("value", [0, 1, 127, 128, 300, 16384, 2**35])
def test_read_vint_roundtrip(value):
    encoded = S.vint(value)
    assert T.read_vint(b"\xff" + encoded + b"\x01", 1) == (value, 1 + len(encoded))


def test_read_vint_rejects_truncated_and_overlong():
    with pytest.raises(T.ArchiveFormatError, match="truncado"):
        T.read_vint(b"\x80\x80", 0)
    with pytest.raises(T.ArchiveFormatError, match="10 bytes"):
        T.read_vint(b"\x80" * 11 + b"\x01", 0)


def test_error_hierarchy_and_exit_codes():
    expected = {
        T.ArchiveFormatError: T.EXIT_INPUT, T.ArchiveLimitError: T.EXIT_INPUT, T.ArchiveEntryUnreadableError: T.EXIT_INPUT,
        T.IdentityRegistryError: T.EXIT_INPUT, T.ResearchCatalogError: T.EXIT_INPUT, T.ArchiveToolError: T.EXIT_TOOL,
        T.ArchiveIntegrityError: T.EXIT_INTEGRITY, T.OutputPathError: T.EXIT_USAGE, T.ReportWriteError: T.EXIT_WRITE,
    }
    for error_type, code in expected.items():
        assert issubclass(error_type, T.ResearchAuditError) and error_type.exit_code == code
    assert len({T.EXIT_OK, T.EXIT_ISSUES, T.EXIT_USAGE, T.EXIT_INPUT, T.EXIT_TOOL, T.EXIT_INTEGRITY, T.EXIT_DRIFT,
                T.EXIT_WRITE}) == 8


def test_issue_catalog_is_consistent():
    assert all(code == code.upper() for code in T.ISSUE_CATALOG)
    assert {severity for severity, _ in T.ISSUE_CATALOG.values()} <= {"error", "warning", "info"}
    issue = T.AuditIssue("PDF_MISLABELED", "error", "a.pdf", "msg", {"k": 1})
    assert issue.to_json() == {"code": "PDF_MISLABELED", "severity": "error", "path": "a.pdf", "message": "msg",
                               "evidence": {"k": 1}}


# --------------------------------------------------------------------------------------
# Texto e objetos PDF
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"\xfe\xff" + "Título".encode("utf-16-be"), "Título"),
        (b"\xff\xfe" + "Título".encode("utf-16-le"), "Título"),
        (b"\xef\xbb\xbfOl\xc3\xa1", "Olá"),
        (b"\x80 item", "• item"),
        (b"A\x00B\tC", "A B C"),
        (b"  muitos   espacos ", "muitos espacos"),
        (b"\xfe\xff" + "e\u0301".encode("utf-16-be"), "é"),
    ],
)
def test_decode_pdf_text(raw, expected):
    assert T.decode_pdf_text(raw) == expected


def test_parse_pdf_object_dictionary_with_all_types():
    value, end = T.parse_pdf_object(
        b"<< /A 1 /B [1 2 0 R (x)] /C /Nome#20X /D <48656C6C6F> /E null /F true /G -5 /H 3.5 /I +7 >>"
    )
    assert value["A"] == 1 and value["G"] == -5 and value["H"] == 3.5 and value["I"] == 7
    assert value["B"] == [1, T.PdfRef(2, 0), T.PdfString(b"x")]
    assert value["C"] == T.PdfName("Nome X") and value["D"].raw == b"Hello"
    assert value["E"] is None and value["F"] is True
    assert end > 0


def test_parse_pdf_object_strings_and_comments():
    parsed, end = T.parse_pdf_object(b"(a\\(b\\)\\n\\101\\\n(c))")
    assert parsed.raw == b"a(b)\nA(c)" and end == len(b"(a\\(b\\)\\n\\101\\\n(c))")
    assert T.parse_pdf_object(b"<414>")[0].raw == b"A@"
    assert T.parse_pdf_object(b"%comentario\n 42")[0] == 42
    assert T.parse_pdf_object(b"false")[0] is False
    assert T.PdfString(b"abc").text() == "abc"


@pytest.mark.parametrize(
    "data",
    [b"<< /A", b"[1 2", b"(abc", b"<41", b"<ZZ>", b"bogus", b"", b"<< 1 2 >>", b"[" * 100 + b"]" * 100, b"1e"],
)
def test_parse_pdf_object_rejects_malformed_input(data):
    with pytest.raises(ValueError):
        T.parse_pdf_object(data)


# --------------------------------------------------------------------------------------
# inspect_pdf
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize("compress", [False, True])
def test_inspect_pdf_extracts_identity_metadata(compress):
    data = S.make_pdf(
        info_title="Título Info", outline_title="Outline T", xmp_title="XMP &amp; Co", stamp=S.ARXIV_GREEN,
        info_subject="doi:10.1000/ABC.def.", pages=3, compress=compress,
    )
    facts = T.inspect_pdf(data)
    assert facts.info_title == "Título Info" and facts.outline_first_title == "Outline T"
    assert facts.xmp_title == "XMP & Co" and facts.page_count == 3 and facts.pdf_version == "1.4"
    assert facts.dois == ("10.1000/abc.def",) and not facts.encrypted and facts.incomplete_reasons == ()
    (stamp,) = facts.arxiv_stamps
    assert (stamp.identifier, stamp.version, stamp.category, stamp.date) == ("2108.03028", "v1", "cs.SE", "6 Aug 2021")
    assert facts.best_title == ("Título Info", "info")
    payload = facts.to_json()
    assert payload["best_title_source"] == "info" and payload["arxiv_stamps"][0]["identifier"] == "2108.03028"
    json.dumps(payload)  # serializável


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"outline_title": "So Outline"}, ("So Outline", "outline")),
        ({"xmp_title": "So XMP"}, ("So XMP", "xmp")),
        ({"xmp_title": "XMP", "outline_title": "Out"}, ("XMP", "xmp")),
        ({}, (None, None)),
    ],
)
def test_pdf_best_title_priority(kwargs, expected):
    assert T.inspect_pdf(S.make_pdf(**kwargs)).best_title == expected


@pytest.mark.parametrize("compress", [False, True])
def test_inspect_pdf_reads_object_streams_and_xref_streams(compress):
    facts = T.inspect_pdf(S.make_pdf(info_title="Dentro do ObjStm", pages=2, objstm=True, compress=compress))
    assert facts.info_title == "Dentro do ObjStm" and facts.page_count == 2 and facts.incomplete_reasons == ()


def test_inspect_pdf_encrypted_skips_metadata():
    facts = T.inspect_pdf(S.make_pdf(info_title="Segredo", stamp=S.ARXIV_GREEN, encrypt=True))
    assert facts.encrypted is True and facts.info_title is None and facts.arxiv_stamps == ()


@pytest.mark.parametrize("data", [b"", b"%PDF-1.4\nlixo sem objetos", b"\x00\xff" * 500, b"%PDF-9.9\n1 0 obj\n<< /A\nendobj"])
def test_inspect_pdf_never_raises_on_malformed_input(data):
    facts = T.inspect_pdf(data)
    assert facts.info_title is None and facts.arxiv_stamps == () and facts.page_count is None


def test_inspect_pdf_counts_typed_pages_without_count():
    data = (
        b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n2 0 obj\n<< /Type /Page >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n"
    )
    assert T.inspect_pdf(data).page_count == 2


def test_inspect_pdf_finds_stamps_outside_pages_and_old_style_ids():
    content = b"BT (arXiv:hep-th/9901001v2 [hep-th] 5 Jan 1999) Tj ET"
    data = b"%PDF-1.4\n5 0 obj\n<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream\nendobj\n"
    (stamp,) = T.inspect_pdf(data).arxiv_stamps
    assert (stamp.identifier, stamp.version, stamp.category, stamp.date) == ("hep-th/9901001", "v2", "hep-th", "5 Jan 1999")


def test_inspect_pdf_later_object_wins_after_incremental_update():
    first = S.make_pdf(info_title="Antigo")
    second = b"7 0 obj\n<< /Title " + S.pdf_text_hex("Novo") + b" >>\nendobj\ntrailer\n<< /Root 1 0 R /Info 7 0 R >>\n"
    assert T.inspect_pdf(first + second).info_title == "Novo"


def test_inspect_pdf_budgets_report_incomplete_reasons():
    stamped = S.make_pdf(stamp=S.ARXIV_GREEN, compress=True)
    assert "stream_truncated" in T.inspect_pdf(stamped, max_stream_bytes=10).incomplete_reasons
    assert "stream_truncated" in T.inspect_pdf(S.make_pdf(stamp=S.ARXIV_GREEN), max_stream_bytes=10).incomplete_reasons
    budget = T.inspect_pdf(S.make_pdf(xmp_title="X", stamp=S.ARXIV_GREEN, compress=True), max_decoded_bytes=1)
    assert "decode_budget_exhausted" in budget.incomplete_reasons
    limited = T.inspect_pdf(S.make_pdf(info_title="X"), max_objects=2)
    assert "object_limit" in limited.incomplete_reasons and limited.object_count == 2
    assert "unsupported_filter" in T.inspect_pdf(S.make_pdf(extra_filter="LZWDecode")).incomplete_reasons


@pytest.mark.parametrize(
    ("dictionary", "payload", "reason"),
    [
        (b"/Filter /FlateDecode /DecodeParms << /Predictor 12 >>", b"abcde", "unsupported_predictor"),
        (b"/Filter /FlateDecode", b"abcde", "corrupt_stream"),
    ],
)
def test_inspect_pdf_reports_unsupported_or_corrupt_streams(dictionary, payload, reason):
    data = (
        b"%PDF-1.4\n1 0 obj\n<< " + dictionary + b" /Length %d >>\nstream\n" % len(payload) + payload
        + b"\nendstream\nendobj\ntrailer\n<< /Root 9 0 R >>\n"
    )
    assert reason in T.inspect_pdf(data).incomplete_reasons
