"""Testes dos leitores ZIP/RAR 5 e do motor de auditoria de ``tools/audit_research_archive.py``."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import io
import json
import sys
import zipfile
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
Rar = S.RarMember
GREEN_TITLE = "Green Software Lab: Final Report"


# --------------------------------------------------------------------------------------
# Auxiliares
# --------------------------------------------------------------------------------------
def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity_for(data, *, title=GREEN_TITLE, blender=False, identifiers=("arXiv:2108.03028",), subject="Software verde"):
    digest = sha256(data)
    return {
        digest: T.VerifiedIdentity(
            sha256=digest, title=title, subject=subject, blender_related=blender, verification="Lido no PDF",
            identifiers=tuple(identifiers), year=2021,
        )
    }


def audit_zip(tmp_path, members, *, identities=None, compression=zipfile.ZIP_DEFLATED, **options):
    path = tmp_path / "acervo.zip"
    path.write_bytes(S.make_zip(members, compression=compression))
    return T.audit_archive(path, T.AuditOptions(root=tmp_path, identities=identities or {}, **options))


def audit_rar(tmp_path, members, *, runner=None, unrar=Path("unrar-falso"), allow_partial=False, **rar_options):
    path = tmp_path / "acervo.rar"
    path.write_bytes(S.make_rar5(members, **rar_options))
    options = T.AuditOptions(
        root=tmp_path, identities={}, unrar=unrar, runner=runner or T.run_bounded_process, name_separator="/",
        allow_partial=allow_partial,
    )
    return T.audit_archive(path, options)


def codes(report):
    return sorted(issue["code"] for issue in report["issues"])


def issues_of(report, code):
    return [issue for issue in report["issues"] if issue["code"] == code]


def members_by_name(report):
    return {Path(member["path"]).name: member for content in report["pdf_contents"] for member in content["members"]}


# --------------------------------------------------------------------------------------
# ZipArchiveReader
# --------------------------------------------------------------------------------------
def test_zip_reader_lists_and_reads_with_verification(tmp_path):
    reader = T.ZipArchiveReader(S.make_zip({"a/b.txt": "oi", "pasta/": b""}))
    entries = {entry.path: entry for entry in reader.entries()}
    assert entries["pasta"].is_dir and entries["a/b.txt"].size == 2 and entries["a/b.txt"].crc32 is not None
    assert reader.read(entries["a/b.txt"]) == b"oi"
    path = tmp_path / "x.zip"
    path.write_bytes(S.make_zip({"k.txt": "v"}))
    from_path = T.ZipArchiveReader(path)
    assert from_path.read(from_path.entries()[0]) == b"v"
    from_path.close()
    reader.close()


def test_zip_reader_detects_corruption_and_mismatches():
    data = bytearray(S.make_zip({"a.txt": "hello"}, compression=zipfile.ZIP_STORED))
    position = bytes(data).index(b"hello")
    data[position + 4] ^= 0x01
    corrupted = T.ZipArchiveReader(bytes(data))
    with pytest.raises(T.ArchiveIntegrityError):
        corrupted.read(corrupted.entries()[0])
    reader = T.ZipArchiveReader(S.make_zip({"a.txt": "hello"}))
    entry = reader.entries()[0]
    with pytest.raises(T.ArchiveIntegrityError, match="Tamanho"):
        reader.read(dataclasses.replace(entry, size=99))
    with pytest.raises(T.ArchiveIntegrityError, match="CRC32"):
        reader.read(dataclasses.replace(entry, crc32=0))


def test_zip_reader_refuses_unreadable_entries_and_limits():
    reader = T.ZipArchiveReader(S.make_zip({"a.txt": "hello", "d/": b""}), max_entry_bytes=3)
    by_path = {entry.path: entry for entry in reader.entries()}
    with pytest.raises(T.ArchiveLimitError, match="acima do limite"):
        reader.read(by_path["a.txt"])
    unlimited = T.ZipArchiveReader(S.make_zip({"a.txt": "hello", "d/": b""}))
    by_path = {entry.path: entry for entry in unlimited.entries()}
    with pytest.raises(T.ArchiveEntryUnreadableError):
        unlimited.read(by_path["d"])
    with pytest.raises(T.ArchiveEntryUnreadableError, match="criptografado"):
        unlimited.read(dataclasses.replace(by_path["a.txt"], encrypted=True))
    with pytest.raises(T.ArchiveEntryUnreadableError):
        unlimited.read(dataclasses.replace(by_path["a.txt"], index=None))


def test_zip_reader_rejects_bad_sources(tmp_path):
    with pytest.raises(T.ArchiveFormatError, match="ZIP inválido"):
        T.ZipArchiveReader(b"PK\x03\x04lixo")
    with pytest.raises(T.ArchiveFormatError, match="Não foi possível abrir"):
        T.ZipArchiveReader(tmp_path / "inexistente.zip")
    with pytest.raises(T.ArchiveLimitError, match="acima do limite"):
        T.ZipArchiveReader(S.make_zip({"a": "1", "b": "2", "c": "3"}), max_entries=2)


# --------------------------------------------------------------------------------------
# RAR 5: cabeçalhos
# --------------------------------------------------------------------------------------
def test_rar5_listing_reports_every_entry_kind():
    data = S.make_rar5(
        [
            Rar("dir", is_dir=True),
            Rar("dir\\a.txt", data=b"abc", with_mtime=True),
            Rar("dir/c.bin", data=b"hello", method=3, packed=b"\x01\x02"),
            Rar("dir/l", link=True),
            Rar("dir/e.bin", data=b"zz", encrypted=True),
            Rar("dir/u.bin", data=b"data", unknown_size=True),
            Rar("dir/s.bin", data=b"data", header_flags=0x8),
        ],
        solid=True,
    )
    listing = T.parse_rar5_listing(io.BytesIO(data))
    by_path = {entry.path: entry for entry in listing.entries}
    assert listing.solid and listing.end_marker_found and listing.signature_offset == 0
    assert by_path["dir"].is_dir and by_path["dir"].size == 0
    stored = by_path["dir/a.txt"]
    assert (stored.method, stored.size, stored.packed_size, stored.split) == ("stored", 3, 3, False)
    assert by_path["dir/c.bin"].method == "compressed" and by_path["dir/c.bin"].packed_size == 2
    assert by_path["dir/l"].is_link and by_path["dir/e.bin"].encrypted
    assert by_path["dir/u.bin"].size is None and by_path["dir/s.bin"].split


def test_rar5_listing_tolerates_sfx_prefix_and_missing_end_marker():
    prefix = b"MZ" + b"\x00" * 100
    listing = T.parse_rar5_listing(io.BytesIO(S.make_rar5([Rar("a.txt", data=b"abc")], prefix=prefix, end_marker=False)))
    assert listing.signature_offset == len(prefix) and listing.end_marker_found is False
    assert listing.entries[0].data_offset is not None


@pytest.mark.parametrize(
    ("builder", "error", "message"),
    [
        (lambda: b"nada a ver" * 10, T.ArchiveFormatError, "Assinatura RAR"),
        (lambda: b"Rar!\x1a\x07\x00" + b"\x00" * 20, T.ArchiveFormatError, "RAR 1.5"),
        (lambda: S.make_rar5([Rar("a", data=b"x")], volume=True), T.ArchiveFormatError, "multivolume"),
        (lambda: S.make_rar5([Rar("a", data=b"x")], encrypted_headers=True), T.ArchiveFormatError, "criptografados"),
        (lambda: b"Rar!\x1a\x07\x01\x00\x01\x02\x03", T.ArchiveFormatError, "truncado"),
        (lambda: S.make_rar5([Rar("a.txt", data=b"abcdef")])[:-30], T.ArchiveFormatError, "truncado"),
    ],
)
def test_rar5_listing_rejects_unsupported_or_damaged_files(builder, error, message):
    with pytest.raises(error, match=message):
        T.parse_rar5_listing(io.BytesIO(builder()))


def test_rar5_listing_detects_header_crc_damage_and_entry_limit():
    data = bytearray(S.make_rar5([Rar("a.txt", data=b"abc")]))
    data[data.index(b"a.txt")] ^= 0x20
    with pytest.raises(T.ArchiveIntegrityError, match="CRC do cabeçalho"):
        T.parse_rar5_listing(io.BytesIO(bytes(data)))
    two = S.make_rar5([Rar("a", data=b"1"), Rar("b", data=b"2")])
    with pytest.raises(T.ArchiveLimitError):
        T.parse_rar5_listing(io.BytesIO(two), max_entries=1)


# --------------------------------------------------------------------------------------
# RAR 5: leitura
# --------------------------------------------------------------------------------------
def _reader(tmp_path, members, *, runner=None, unrar=Path("unrar-falso"), **kwargs):
    path = tmp_path / "x.rar"
    path.write_bytes(S.make_rar5(members))
    return T.Rar5ArchiveReader(path, unrar=unrar, runner=runner or T.run_bounded_process, name_separator="\\", **kwargs)


def test_rar5_reader_reads_stored_natively_and_compressed_through_unrar(tmp_path):
    runner = S.FakeRunner(T, {"d\\c.bin": b"hello"})
    reader = _reader(tmp_path, [Rar("a.txt", data=b"abc"), Rar("d/c.bin", data=b"hello", method=3, packed=b"\x01")], runner=runner)
    by_path = {entry.path: entry for entry in reader.entries()}
    assert reader.needs_unrar() is True
    assert reader.read(by_path["a.txt"]) == b"abc" and runner.calls == []
    assert reader.read(by_path["d/c.bin"]) == b"hello"
    assert len(runner.calls) == 1 and runner.calls[0][1:5] == ["p", "-inul", "-p-", "-c-"] and runner.calls[0][-1] == "d\\c.bin"
    only_stored = _reader(tmp_path, [Rar("a.txt", data=b"abc")])
    assert only_stored.needs_unrar() is False


@pytest.mark.parametrize(
    ("runner_kwargs", "error", "message"),
    [
        ({"stdout": b"hellp"}, T.ArchiveIntegrityError, "CRC32"),
        ({"returncode": 3}, T.ArchiveIntegrityError, "CRC inválido"),
        ({"returncode": 11}, T.ArchiveToolError, "senha"),
        ({"returncode": 2}, T.ArchiveToolError, "erro fatal"),
        ({"returncode": 99}, T.ArchiveToolError, "erro desconhecido"),
        ({"truncated": True, "stdout": b"he"}, T.ArchiveLimitError, "excedeu"),
    ],
)
def test_rar5_reader_maps_unrar_failures(tmp_path, runner_kwargs, error, message):
    runner = S.FakeRunner(T, {"c.bin": b"hello"}, **runner_kwargs)
    reader = _reader(tmp_path, [Rar("c.bin", data=b"hello", method=3, packed=b"\x01")], runner=runner)
    with pytest.raises(error, match=message):
        reader.read(reader.entries()[0])


def test_rar5_reader_refuses_what_it_cannot_read(tmp_path):
    reader = _reader(
        tmp_path,
        [Rar("d", is_dir=True), Rar("l", link=True), Rar("e", data=b"z", encrypted=True),
         Rar("w*.bin", data=b"x", method=3, packed=b"p"), Rar("grande.bin", data=b"12345")],
        unrar=None,
        max_entry_bytes=4,
    )
    by_path = {entry.path: entry for entry in reader.entries()}
    for name in ("d", "l", "e"):
        with pytest.raises(T.ArchiveEntryUnreadableError):
            reader.read(by_path[name])
    with pytest.raises(T.ArchiveToolError, match="nenhum UnRAR"):
        reader.read(by_path["w*.bin"])
    with pytest.raises(T.ArchiveLimitError, match="acima do limite"):
        reader.read(by_path["grande.bin"])
    with_tool = _reader(tmp_path, [Rar("w*.bin", data=b"x", method=3, packed=b"p")], runner=S.FakeRunner(T, {}))
    with pytest.raises(T.ArchiveEntryUnreadableError, match="curinga"):
        with_tool.read(with_tool.entries()[0])


def test_rar5_reader_reads_unknown_size_through_unrar_and_rejects_bad_files(tmp_path):
    runner = S.FakeRunner(T, {"u.bin": b"data"})
    reader = _reader(tmp_path, [Rar("u.bin", data=b"data", unknown_size=True)], runner=runner)
    assert reader.read(reader.entries()[0]) == b"data"
    with pytest.raises(T.ArchiveFormatError, match="Não foi possível ler"):
        T.Rar5ArchiveReader(tmp_path / "inexistente.rar", unrar=None)


def test_open_archive_selects_reader_by_signature(tmp_path):
    zip_path = tmp_path / "enganoso.rar"  # extensão mentirosa: vale a assinatura
    zip_path.write_bytes(S.make_zip({"a": "1"}))
    rar_path = tmp_path / "x.dat"
    rar_path.write_bytes(S.make_rar5([Rar("a", data=b"1")]))
    assert isinstance(T.open_archive(zip_path, unrar=None), T.ZipArchiveReader)
    assert isinstance(T.open_archive(rar_path, unrar=None), T.Rar5ArchiveReader)
    text = tmp_path / "t.txt"
    text.write_text("nada", encoding="utf-8")
    with pytest.raises(T.ArchiveFormatError, match="não é um arquivo RAR 5 nem ZIP"):
        T.open_archive(text, unrar=None)
    with pytest.raises(T.ArchiveFormatError, match="não encontrado"):
        T.open_archive(tmp_path / "ausente.zip", unrar=None)
    rar4 = tmp_path / "old.rar"
    rar4.write_bytes(b"Rar!\x1a\x07\x00" + b"\x00" * 30)
    with pytest.raises(T.ArchiveFormatError, match="RAR 1.5"):
        T.open_archive(rar4, unrar=None)


# --------------------------------------------------------------------------------------
# Motor: PDFs
# --------------------------------------------------------------------------------------
def test_mislabeled_duplicate_pdfs_are_flagged_and_counted(tmp_path):
    pdf = S.make_pdf(info_title="Green Software Lab Final Report", stamp=S.ARXIV_GREEN)
    members = {
        "Blender/Jogos educacionais (Blender).pdf": pdf,
        "Blender/Ensino de fisica.pdf": pdf,
        "Blender/Green Software Lab Final Report.pdf": pdf,
    }
    report = audit_zip(tmp_path, members, identities=identity_for(pdf))
    assert codes(report) == [
        "PDF_CLAIMS_BLENDER_UNRELATED", "PDF_DUPLICATE_CONTENT", "PDF_MISLABELED", "PDF_MISLABELED",
        "PDF_SAME_CONTENT_DIFFERENT_CLAIMS",
    ]
    statuses = {name: member["status"] for name, member in members_by_name(report).items()}
    assert statuses == {
        "Jogos educacionais (Blender).pdf": "mislabeled", "Ensino de fisica.pdf": "mislabeled",
        "Green Software Lab Final Report.pdf": "consistent",
    }
    summary = report["summary"]
    assert (summary["pdf_file_count"], summary["distinct_pdf_contents"], summary["duplicate_pdf_copies"]) == (3, 1, 2)
    assert (summary["mislabeled_pdf_files"], summary["consistent_pdf_files"], summary["blender_evidence"]) == (2, 1, [])
    content = report["pdf_contents"][0]
    assert content["evidence_role"] == "not_blender_evidence" and content["identity_checks"]["arxiv"] == "match"
    assert content["member_count"] == 3 and content["distinct_claim_count"] == 3
    (group,) = report["duplicate_groups"]
    assert group["id"] == "dup-" + content["sha1"][:10] and group["member_count"] == 3
    assert {row["duplicate_group"] for row in report["files"]} == {group["id"]}
    assert all(issue["severity"] == "error" for issue in issues_of(report, "PDF_MISLABELED"))
    assert T.exceeds_fail_threshold(report, "error") and not T.exceeds_fail_threshold(report, "never")


def test_blender_evidence_requires_matching_name_and_blender_identity(tmp_path):
    pdf = S.make_pdf(info_title="Acceleration of Blender Cycles", info_subject="doi:10.1000/x")
    identity = identity_for(
        pdf, title="Acceleration of Blender Cycles Path Tracing", blender=True, identifiers=("doi:10.1000/x",)
    )
    report = audit_zip(tmp_path, {"Acceleration of Blender Cycles Path Tracing.pdf": pdf}, identities=identity)
    assert report["issues"] == []
    (evidence,) = report["summary"]["blender_evidence"]
    assert evidence["title"].startswith("Acceleration of Blender") and evidence["identifiers"] == ["doi:10.1000/x"]
    assert report["pdf_contents"][0]["evidence_role"] == "blender_evidence"
    assert report["pdf_contents"][0]["identity_checks"] == {"arxiv": "not_applicable", "doi": "match"}


def test_unverified_and_no_claim_pdfs(tmp_path):
    pdf = S.make_pdf(info_title="Totally Different Thing")
    report = audit_zip(tmp_path, {"Jogos educacionais.pdf": pdf, "dir/de.pdf": pdf + b"\n%extra"})
    assert codes(report).count("PDF_IDENTITY_UNVERIFIED") == 2
    assert [issue["path"] for issue in issues_of(report, "PDF_FILENAME_TITLE_MISMATCH")] == ["Jogos educacionais.pdf"]
    statuses = {name: member["status"] for name, member in members_by_name(report).items()}
    assert statuses == {"Jogos educacionais.pdf": "unverified", "de.pdf": "no_claim"}
    assert report["summary"]["unverified_pdf_files"] == 1
    assert all(content["evidence_role"] == "unverified" for content in report["pdf_contents"])
    identity_report = audit_zip(tmp_path, {"de.pdf": pdf}, identities=identity_for(pdf, identifiers=()))
    assert members_by_name(identity_report)["de.pdf"]["status"] == "no_claim"


@pytest.mark.parametrize(
    ("identifiers", "arxiv_check", "conflict"),
    [
        (("arXiv:1111.11111",), "conflict", True),
        (("arXiv:2108.03028",), "match", False),
        ((), "conflict", True),  # registro sem arXiv, mas o PDF carrega carimbo
        (("doi:10.9/zzz", "arXiv:2108.03028"), "match", True),  # DOI do registro contradiz o PDF
    ],
)
def test_registry_is_cross_checked_against_stamps_and_dois(tmp_path, identifiers, arxiv_check, conflict):
    pdf = S.make_pdf(info_title="Relatorio", stamp=S.ARXIV_GREEN, info_subject="10.1000/real")
    report = audit_zip(tmp_path, {"Relatorio.pdf": pdf}, identities=identity_for(pdf, title="Relatorio", identifiers=identifiers))
    assert report["pdf_contents"][0]["identity_checks"]["arxiv"] == arxiv_check
    assert bool(issues_of(report, "PDF_IDENTITY_CONFLICT")) is conflict


def test_registry_expecting_a_stamp_the_pdf_lacks_is_reported_as_not_stamped(tmp_path):
    pdf = S.make_pdf(info_title="Relatorio")
    report = audit_zip(tmp_path, {"Relatorio.pdf": pdf}, identities=identity_for(pdf, title="Relatorio"))
    assert report["pdf_contents"][0]["identity_checks"]["arxiv"] == "not_stamped"
    assert issues_of(report, "PDF_IDENTITY_CONFLICT") == []


def test_pdf_quality_issues(tmp_path):
    members = {
        "cifrado.pdf": S.make_pdf(info_title="Segredo", encrypt=True),
        "semtitulo.pdf": S.make_pdf(),
        "parcial.pdf": S.make_pdf(info_title="Parcial", extra_filter="LZWDecode"),
        "falso.pdf": b"isto nao e um pdf",
    }
    report = audit_zip(tmp_path, members)
    found = set(codes(report))
    assert {"PDF_ENCRYPTED", "PDF_TITLE_UNAVAILABLE", "PDF_PARSE_INCOMPLETE", "PDF_INVALID_HEADER"} <= found
    assert next(row for row in report["files"] if row["path"] == "falso.pdf")["kind"] == "other"
    assert report["summary"]["pdf_file_count"] == 3


# --------------------------------------------------------------------------------------
# Motor: coleções, aninhados, limites
# --------------------------------------------------------------------------------------
def _ficha(index):
    return f"# Ficha #{index:04d}\nTexto fixo do modelo\nURL https://exemplo.org/{index}\n"


def test_template_collection_is_detected_and_omitted_from_summary(tmp_path):
    members = {f"fichas/ficha_{index:03d}.md": _ficha(index) for index in range(25)}
    members["fichas/real.json"] = "{}"
    report = audit_zip(tmp_path, members)
    (issue,) = issues_of(report, "TEXT_TEMPLATE_COLLECTION")
    assert issue["evidence"]["template_distinct_count"] == 1 and issue["evidence"]["markdown_file_count"] == 25
    (collection,) = report["text_collections"]
    assert collection["template_generated"] and collection["exact_distinct_count"] == 25
    assert collection["distinct_url_count"] == 25 and collection["template_distinct_ratio"] == 0.04
    assert report["files_omitted_as_template_members"] == 25 and [row["path"] for row in report["files"]] == ["fichas/real.json"]
    assert report["summary"]["template_collections"][0]["markdown_file_count"] == 25
    full = audit_zip(tmp_path, members, detail="full")
    assert full["files_omitted_as_template_members"] == 0 and len(full["files"]) == 26


def test_independent_and_small_text_collections_are_not_templates(tmp_path):
    distinct = {f"e/estudo_{index}.md": f"Texto {'x' * index}" for index in range(25)}
    assert issues_of(audit_zip(tmp_path, distinct), "TEXT_TEMPLATE_COLLECTION") == []
    small = {f"e/ficha_{index}.md": _ficha(index) for index in range(5)}
    report = audit_zip(tmp_path, small)
    assert issues_of(report, "TEXT_TEMPLATE_COLLECTION") == [] and report["text_collections"][0]["template_generated"] is False


def test_nested_zip_is_expanded_with_depth_limit_and_corruption_handling(tmp_path):
    pdf = S.make_pdf(info_title="Dentro")
    inner = S.make_zip({"x.pdf": pdf})
    outer = {"inner.zip": inner, "bad.zip": b"PK\x03\x04lixo", "n.rar": b"Rar!\x1a\x07\x01\x00resto"}
    report = audit_zip(tmp_path, outer)
    assert [item["path"] for item in report["nested_archives"]] == ["inner.zip"]
    assert report["nested_archives"][0]["file_count"] == 1
    assert any(row["path"] == "inner.zip!/x.pdf" for row in report["files"])
    assert {"NESTED_ARCHIVE_UNREADABLE", "NESTED_RAR_NOT_EXPANDED"} <= set(codes(report))
    shallow = audit_zip(tmp_path, outer, limits=T.AuditLimits(max_nested_depth=0))
    assert "NESTED_ARCHIVE_DEPTH_LIMIT" in codes(shallow) and shallow["nested_archives"] == []
    deep = audit_zip(tmp_path, {"l1.zip": S.make_zip({"l2.zip": S.make_zip({"l3.zip": S.make_zip({"f.txt": "x"})})})})
    assert len(deep["nested_archives"]) == 3
    assert any(row["path"] == "l1.zip!/l2.zip!/l3.zip!/f.txt" for row in deep["files"])


def test_nested_corruption_aborts_unless_partial_results_are_allowed(tmp_path):
    inner = bytearray(S.make_zip({"a.txt": "hello"}, compression=zipfile.ZIP_STORED))
    inner[bytes(inner).index(b"hello") + 4] ^= 0x01
    with pytest.raises(T.ArchiveIntegrityError):
        audit_zip(tmp_path, {"inner.zip": bytes(inner)})
    report = audit_zip(tmp_path, {"inner.zip": bytes(inner)}, allow_partial=True)
    (issue,) = issues_of(report, "ENTRY_UNREADABLE")
    assert issue["path"] == "inner.zip!/a.txt" and issue["evidence"]["error_type"] == "ArchiveIntegrityError"


def test_limits_skip_or_abort(tmp_path):
    members = {"grande.txt": "x" * 50, "pequeno.txt": "y"}
    report = audit_zip(tmp_path, members, limits=T.AuditLimits(max_entry_bytes=10))
    (issue,) = issues_of(report, "ENTRY_SKIPPED_TOO_LARGE")
    assert issue["evidence"]["size_bytes"] == 50 and report["summary"]["unread_file_count"] == 1
    with pytest.raises(T.ArchiveLimitError, match="Orçamento total"):
        audit_zip(tmp_path, {"a.txt": "x" * 10, "b.txt": "y" * 10}, limits=T.AuditLimits(max_total_bytes=15))
    with pytest.raises(T.ArchiveLimitError):
        audit_zip(tmp_path, {"a": "1", "b": "2", "c": "3"}, limits=T.AuditLimits(max_entries=2))
    nested = {"in.zip": S.make_zip({"a": "1", "b": "2"}), "c": "3"}
    with pytest.raises(T.ArchiveLimitError, match="Mais de"):
        audit_zip(tmp_path, nested, limits=T.AuditLimits(max_entries=3))


def test_unsafe_member_paths_are_reported_without_writing_anything(tmp_path):
    report = audit_zip(tmp_path, {"../evil.txt": "x", "a/../b.txt": "y", "ok.txt": "z"})
    assert sorted(issue["path"] for issue in issues_of(report, "ENTRY_UNSAFE_PATH")) == ["../evil.txt", "a/../b.txt"]
    assert not (tmp_path.parent / "evil.txt").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["acervo.zip"]


def test_duplicate_non_pdf_files_are_informational(tmp_path):
    report = audit_zip(tmp_path, {"a.txt": "mesmo", "b.txt": "mesmo", "c.txt": "outro"})
    (issue,) = issues_of(report, "ARCHIVE_DUPLICATE_CONTENT")
    assert issue["severity"] == "info" and issue["evidence"]["paths"] == ["a.txt", "b.txt"]
    assert report["duplicate_groups"][0]["kind"] == "text"


# --------------------------------------------------------------------------------------
# Motor: cruzamento com o catálogo de pesquisa
# --------------------------------------------------------------------------------------
def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_references_crosscheck_flags_local_copies_of_other_works(tmp_path):
    pdf = S.make_pdf(info_title="Green Software Lab Final Report")
    references = _write_json(
        tmp_path / "refs.json",
        {"records": [
            {"id": "ref-1", "title_as_supplied": "Jogos educacionais Blender", "metadata_status": "unverified"},
            {"id": "ref-2", "title_as_supplied": "Outro trabalho", "metadata_status": "verified_primary_record"},
        ]},
    )
    report = audit_zip(
        tmp_path, {"Jogos educacionais (Blender).pdf": pdf}, identities=identity_for(pdf), references_path=references
    )
    (issue,) = issues_of(report, "REFERENCE_LOCAL_COPY_IS_DIFFERENT_WORK")
    assert issue["evidence"]["reference_ids"] == ["ref-1"]
    assert members_by_name(report)["Jogos educacionais (Blender).pdf"]["catalog_reference_ids"] == ["ref-1"]
    assert report["summary"]["reference_verification"] == {
        "total": 2, "by_status": {"unverified": 1, "verified_primary_record": 1}, "verified": 1, "verified_percent": 50.0,
    }
    assert report["research_crosscheck"]["references_file"] == "refs.json"


@pytest.mark.parametrize(
    "payload",
    ["{", json.dumps({"outra_chave": []}), json.dumps({"records": [1, 2]}), json.dumps([])],
)
def test_invalid_catalogs_raise_research_catalog_error(tmp_path, payload):
    broken = tmp_path / "refs.json"
    broken.write_text(payload, encoding="utf-8")
    with pytest.raises(T.ResearchCatalogError):
        audit_zip(tmp_path, {"a.txt": "x"}, references_path=broken)
    with pytest.raises(T.ResearchCatalogError):
        audit_zip(tmp_path, {"a.txt": "x"}, evidence_path=broken)
    with pytest.raises(T.ResearchCatalogError, match="Não foi possível ler"):
        audit_zip(tmp_path, {"a.txt": "x"}, references_path=tmp_path / "ausente.json")


def test_evidence_local_files_are_verified_by_hash(tmp_path):
    consistent = S.make_pdf(info_title="Obra A")
    mismatch = S.make_pdf(info_title="Obra B")
    unverified = S.make_pdf(info_title="Obra C")
    (tmp_path / "research" / "papers").mkdir(parents=True)
    for name, data in (("ok.pdf", consistent), ("errada.pdf", mismatch), ("livre.pdf", unverified)):
        (tmp_path / "research" / "papers" / name).write_bytes(data)
    identities = {
        **identity_for(consistent, title="Obra A Completa", blender=True, identifiers=()),
        **identity_for(mismatch, title="Obra B Completa", identifiers=()),
    }
    evidence = _write_json(
        tmp_path / "evidence.json",
        {"sources": [
            {"id": "e-ok", "title": "Obra A Completa", "local_file": "research/papers/ok.pdf"},
            {"id": "e-erro", "title": "Algo Totalmente Diferente", "local_file": "research/papers/errada.pdf"},
            {"id": "e-livre", "title": "Obra C", "local_file": "research/papers/livre.pdf"},
            {"id": "e-falta", "title": "X", "local_file": "research/papers/nao_existe.pdf"},
            {"id": "e-fora", "title": "X", "local_file": "../fora.pdf"},
            {"id": "e-sem-arquivo", "title": "Sem arquivo local"},
        ]},
    )
    report = audit_zip(tmp_path, {"a.txt": "x"}, identities=identities, evidence_path=evidence)
    rows = {row["source_id"]: row["status"] for row in report["research_crosscheck"]["evidence_local_files"]}
    assert rows == {"e-erro": "mismatch", "e-falta": "missing", "e-fora": "unsafe_path", "e-livre": "unverified",
                    "e-ok": "consistent"}
    assert {"RESEARCH_LOCAL_FILE_MISMATCH", "RESEARCH_LOCAL_FILE_MISSING", "RESEARCH_LOCAL_FILE_UNSAFE_PATH",
            "RESEARCH_LOCAL_FILE_UNVERIFIED"} == set(codes(report))
    assert report["research_crosscheck"]["evidence_file"] == "evidence.json"


# --------------------------------------------------------------------------------------
# Motor: RAR 5 de ponta a ponta
# --------------------------------------------------------------------------------------
def test_rar_audit_reads_stored_and_compressed_members(tmp_path):
    pdf = S.make_pdf(info_title="Doc")
    runner = S.FakeRunner(T, {"Blender/ficha.md": b"# x"})
    members = [
        Rar("Blender", is_dir=True), Rar("Blender/doc.pdf", data=pdf),
        Rar("Blender/ficha.md", data=b"# x", method=3, packed=b"\x01"),
    ]
    report = audit_rar(tmp_path, members, runner=runner, solid=True)
    assert report["source"]["format"] == "rar5" and report["source"]["solid"] is True
    assert {row["kind"] for row in report["files"]} == {"pdf", "markdown"} and len(runner.calls) == 1
    assert report["summary"]["top_level_directory_count"] == 1 and report["summary"]["top_level_file_count"] == 2
    assert "ARCHIVE_NO_END_MARKER" not in codes(report)


def test_rar_audit_requires_unrar_for_compressed_members_unless_partial(tmp_path):
    members = [Rar("a.txt", data=b"ok"), Rar("c.bin", data=b"zz", method=3, packed=b"p")]
    with pytest.raises(T.ArchiveToolError, match="nenhum UnRAR"):
        audit_rar(tmp_path, members, unrar=None)
    report = audit_rar(tmp_path, members, unrar=None, allow_partial=True)
    (issue,) = issues_of(report, "ENTRY_UNREADABLE")
    assert issue["evidence"]["error_type"] == "ArchiveToolError" and report["summary"]["unread_file_count"] == 1


def test_rar_audit_reports_links_encryption_wildcards_and_missing_end_marker(tmp_path):
    runner = S.FakeRunner(T, {})
    members = [
        Rar("l", link=True), Rar("e.bin", data=b"zz", encrypted=True), Rar("w*.bin", data=b"x", method=3, packed=b"p"),
        Rar("../x.txt", data=b"u"), Rar("ok.txt", data=b"fine"),
    ]
    report = audit_rar(tmp_path, members, runner=runner, end_marker=False)
    assert {"ENTRY_LINK_SKIPPED", "ENTRY_ENCRYPTED", "ENTRY_UNADDRESSABLE", "ENTRY_UNSAFE_PATH",
            "ARCHIVE_NO_END_MARKER"} == set(codes(report))
    assert runner.calls == [] and report["summary"]["unread_file_count"] == 2


def test_rar_audit_integrity_failure_aborts_or_becomes_issue(tmp_path):
    members = [Rar("a.txt", data=b"abc", crc=1234)]
    with pytest.raises(T.ArchiveIntegrityError):
        audit_rar(tmp_path, members)
    report = audit_rar(tmp_path, members, allow_partial=True)
    assert issues_of(report, "ENTRY_UNREADABLE")[0]["evidence"]["error_type"] == "ArchiveIntegrityError"


# --------------------------------------------------------------------------------------
# Determinismo, gravação atômica e limiares
# --------------------------------------------------------------------------------------
def test_report_is_deterministic_and_independent_of_member_order(tmp_path):
    pdf = S.make_pdf(info_title="Relatorio", stamp=S.ARXIV_GREEN)
    members = {"b/z.pdf": pdf, "a/y.md": "# a", "a/x.txt": "texto", "w.pdf": pdf}
    first = audit_zip(tmp_path, members, identities=identity_for(pdf))
    second = audit_zip(tmp_path, dict(reversed(list(members.items()))), identities=identity_for(pdf))
    for key in ("files", "pdf_contents", "issues", "duplicate_groups", "summary"):
        assert first[key] == second[key]
    text = T.render_report_json(first)
    assert text == T.render_report_json(second | {"source": first["source"]}) and text.endswith("}\n")
    assert str(tmp_path) not in text and json.loads(text) == first
    assert first["schema"] == T.SCHEMA_ID and "generated_at" not in first


def test_atomic_write_text_replaces_and_cleans_up(tmp_path, monkeypatch):
    target = tmp_path / "audit" / "r.json"
    T.atomic_write_text(target, "um\n")
    T.atomic_write_text(target, "dois\n")
    assert target.read_text(encoding="utf-8") == "dois\n" and [p.name for p in target.parent.iterdir()] == ["r.json"]

    def boom(*_args, **_kwargs):
        raise OSError("disco cheio")

    monkeypatch.setattr(T.os, "replace", boom)
    with pytest.raises(T.ReportWriteError, match="Falha ao gravar"):
        T.atomic_write_text(target, "tres\n")
    assert target.read_text(encoding="utf-8") == "dois\n" and [p.name for p in target.parent.iterdir()] == ["r.json"]
    monkeypatch.setattr(T.os, "unlink", boom)  # limpeza que também falha: só registra aviso
    with pytest.raises(T.ReportWriteError):
        T.atomic_write_text(target, "quatro\n")


def test_atomic_write_text_fails_when_parent_is_a_file(tmp_path):
    blocker = tmp_path / "arquivo"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(T.ReportWriteError):
        T.atomic_write_text(blocker / "r.json", "x")


@pytest.mark.parametrize(
    ("severities", "fail_on", "expected"),
    [
        (["info"], "warning", False), (["warning"], "warning", True), (["warning"], "error", False),
        (["info", "error"], "error", True), (["error"], "never", False), ([], "warning", False),
    ],
)
def test_exceeds_fail_threshold(severities, fail_on, expected):
    report = {"issues": [{"severity": severity} for severity in severities]}
    assert T.exceeds_fail_threshold(report, fail_on) is expected
