"""Testes da CLI de ``tools/audit_research_archive.py`` e do relatório versionado em ``research/audit/``."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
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
REPORT_PATH = ROOT / "research" / "audit" / "pdf_identity_audit.json"
PAPER_PATH = ROOT / "research" / "papers" / "acceleration-of-blender-cycles-path-tracing-2015.pdf"
REAL_ARCHIVE_ENV = "CATALOG_ANCHOR_AUDIT_REAL_ARCHIVE"


# --------------------------------------------------------------------------------------
# Auxiliares
# --------------------------------------------------------------------------------------
PDF = S.make_pdf(info_title="Green Software Lab Final Report", stamp=S.ARXIV_GREEN)


def make_archive(tmp_path, extra=None):
    members = {"Blender/Jogos educacionais (Blender).pdf": PDF, "Blender/Ensino de fisica.pdf": PDF, "Blender/n.txt": "x"}
    members.update(extra or {})
    path = tmp_path / "acervo.zip"
    path.write_bytes(S.make_zip(members))
    return path


def single_archive(tmp_path):
    path = tmp_path / "unico.zip"
    path.write_bytes(S.make_zip({"Blender/Green Software Lab Final Report.pdf": PDF}))
    return path


def registry_file(tmp_path):
    path = tmp_path / "ids.json"
    path.write_text(
        json.dumps({
            "schema": T.IDENTITY_SCHEMA_ID,
            "identities": [{
                "sha256": hashlib.sha256(PDF).hexdigest(), "title": "Green Software Lab Final Report",
                "subject": "Software verde", "blender_related": False, "verification": "Lido no PDF",
                "identifiers": ["arXiv:2108.03028"], "year": 2021,
            }],
        }),
        encoding="utf-8",
    )
    return path


def cli(tmp_path, capsys, *args, archive=None):
    """Invoca ``main`` com raiz e catálogos isolados; retorna ``(código, stdout, stderr)``."""
    archive_path = archive or make_archive(tmp_path)
    code = T.main([str(archive_path), "--root", str(tmp_path), "--no-references", "--no-evidence", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
def test_cli_writes_report_then_check_detects_drift(tmp_path, capsys):
    code, out, _ = cli(tmp_path, capsys, "--output", "out/relatorio.json")
    assert code == 0 and "Relatório gravado em out/relatorio.json" in out
    report_file = tmp_path / "out" / "relatorio.json"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["schema"] == T.SCHEMA_ID and report["summary"]["pdf_file_count"] == 2
    assert [p.name for p in report_file.parent.iterdir()] == ["relatorio.json"]
    code, out, _ = cli(tmp_path, capsys, "--output", "out/relatorio.json", "--check")
    assert code == 0 and "atualizado" in out
    report_file.write_text(report_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
    code, out, _ = cli(tmp_path, capsys, "--output", "out/relatorio.json", "--check")
    assert code == T.EXIT_DRIFT and "desatualizado" in out
    report_file.unlink()
    assert cli(tmp_path, capsys, "--output", "out/relatorio.json", "--check")[0] == T.EXIT_DRIFT
    assert not report_file.exists()  # --check nunca grava


def test_cli_stdout_mode_prints_report_and_does_not_write(tmp_path, capsys):
    code, out, err = cli(tmp_path, capsys, "--stdout", "--json")
    assert code == 0 and json.loads(out)["schema"] == T.SCHEMA_ID
    assert json.loads(err)["schema"] == T.CLI_SCHEMA_ID and json.loads(err)["output"] is None
    assert sorted(p.name for p in tmp_path.iterdir()) == ["acervo.zip"]
    code, out, err = cli(tmp_path, capsys, "--stdout")
    assert code == 0 and out.endswith("}\n") and "Auditoria de 'acervo.zip'" in err


def test_cli_json_summary_and_human_summary(tmp_path, capsys):
    code, out, _ = cli(tmp_path, capsys, "--output", "r.json", "--json")
    payload = json.loads(out)
    assert code == 0 and payload["status"] == "ok" and payload["exit_code"] == 0 and payload["output"] == "r.json"
    assert payload["summary"]["distinct_pdf_contents"] == 1
    code, out, _ = cli(tmp_path, capsys, "--output", "r.json")
    assert "2 PDF(s) em 1 conteúdo(s) distinto(s)" in out and "Evidência sobre Blender: nenhuma." in out


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--fail-on", "never"], 0),
        (["--fail-on", "warning"], 1),  # PDF_IDENTITY_UNVERIFIED é aviso
        (["--fail-on", "error"], 0),  # sem registro curado não há erro
    ],
)
def test_cli_fail_on_thresholds(tmp_path, capsys, args, expected):
    assert cli(tmp_path, capsys, "--stdout", *args, archive=single_archive(tmp_path))[0] == expected


def test_cli_same_content_under_different_names_is_an_error_even_without_registry(tmp_path, capsys):
    code, out, _ = cli(tmp_path, capsys, "--stdout", "--fail-on", "error")
    assert code == T.EXIT_ISSUES and "PDF_SAME_CONTENT_DIFFERENT_CLAIMS" in json.loads(out)["summary"]["issue_codes"]


def test_cli_extra_identity_registry_turns_mislabeled_pdfs_into_errors(tmp_path, capsys):
    registry = registry_file(tmp_path)
    code, out, _ = cli(tmp_path, capsys, "--stdout", "--identities", str(registry), "--fail-on", "error")
    report = json.loads(out)
    assert code == T.EXIT_ISSUES and report["summary"]["mislabeled_pdf_files"] == 2
    assert "PDF_MISLABELED" in report["summary"]["issue_codes"]
    code, _, err = cli(tmp_path, capsys, "--stdout", "--json", "--fail-on", "error", archive=single_archive(tmp_path))
    assert code == 0 and json.loads(err)["status"] == "ok"


def test_cli_uses_default_catalogs_from_root_when_present(tmp_path, capsys):
    research = tmp_path / "research"
    research.mkdir()
    (research / "references.json").write_text(json.dumps({"records": []}), encoding="utf-8")
    (research / "evidence_sources.json").write_text(json.dumps({"sources": []}), encoding="utf-8")
    assert T.main([str(make_archive(tmp_path)), "--root", str(tmp_path), "--stdout"]) == 0
    crosscheck = json.loads(capsys.readouterr().out)["research_crosscheck"]
    assert crosscheck["references_file"] == "research/references.json" and crosscheck["evidence_file"] == "research/evidence_sources.json"


def test_cli_maps_invalid_inputs_to_exit_code_3(tmp_path, capsys):
    code, _, err = cli(tmp_path, capsys, "--stdout", archive=tmp_path / "nao_existe.zip")
    assert code == T.EXIT_INPUT and "ArchiveFormatError" in err
    code, _, err = cli(tmp_path, capsys, "--stdout", "--identities", str(tmp_path / "nao_existe.json"))
    assert code == T.EXIT_INPUT and "IdentityRegistryError" in err
    broken = tmp_path / "quebrado.json"
    broken.write_text("{", encoding="utf-8")
    code, _, err = cli(tmp_path, capsys, "--stdout", "--identities", str(broken))
    assert code == T.EXIT_INPUT and "IdentityRegistryError" in err
    code = T.main([str(make_archive(tmp_path)), "--root", str(tmp_path), "--references", str(tmp_path / "x.json"), "--stdout"])
    assert code == T.EXIT_INPUT and "ResearchCatalogError" in capsys.readouterr().err
    code = T.main([str(make_archive(tmp_path)), "--root", str(tmp_path), "--evidence", str(tmp_path / "x.json"), "--stdout"])
    assert code == T.EXIT_INPUT and "ResearchCatalogError" in capsys.readouterr().err


def test_cli_confines_output_to_the_root_with_exit_code_2(tmp_path, capsys):
    outside = tmp_path.parent / "fora.json"
    code, _, err = cli(tmp_path, capsys, "--output", str(outside))
    assert code == T.EXIT_USAGE and "OutputPathError" in err and not outside.exists()
    code, _, err = cli(tmp_path, capsys, "--output", "../fora.json")
    assert code == T.EXIT_USAGE and "fora da raiz" in err


def test_cli_limits_are_forwarded_to_the_audit(tmp_path, capsys):
    code, out, _ = cli(tmp_path, capsys, "--stdout", "--max-entry-mib", "1", "--max-total-mib", "1", "--max-depth", "0")
    assert code == 0 and json.loads(out)["limits"]["max_entry_bytes"] == 1024 * 1024
    big = {"Blender/grande.bin": os.urandom(2 * 1024 * 1024)}
    code, out, _ = cli(tmp_path, capsys, "--stdout", "--max-entry-mib", "1", archive=make_archive(tmp_path, big))
    assert code == 0 and "ENTRY_SKIPPED_TOO_LARGE" in json.loads(out)["summary"]["issue_codes"]
    code, _, err = cli(tmp_path, capsys, "--stdout", "--max-total-mib", "1", archive=make_archive(tmp_path, {"Blender/a.bin": os.urandom(700_000), "Blender/b.bin": os.urandom(700_000)}))
    assert code == T.EXIT_INPUT and "ArchiveLimitError" in err


def test_cli_json_error_payload_goes_to_stdout_without_stdout_mode(tmp_path, capsys):
    code = T.main([str(tmp_path / "nao_existe.zip"), "--root", str(tmp_path), "--json", "--output", "r.json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == T.EXIT_INPUT and payload["status"] == "error" and payload["exit_code"] == T.EXIT_INPUT
    assert payload["error_type"] == "ArchiveFormatError" and payload["output"] == "r.json" and "não encontrado" in payload["message"]


def test_cli_rar_failures_map_to_tool_and_integrity_codes(tmp_path, capsys):
    compressed = tmp_path / "c.rar"
    compressed.write_bytes(S.make_rar5([S.RarMember("c.bin", data=b"zz", method=3, packed=b"p")]))
    base = ["--root", str(tmp_path), "--no-references", "--no-evidence", "--stdout"]
    assert T.main([str(compressed), *base, "--unrar", str(tmp_path / "sem_unrar.exe")]) == T.EXIT_TOOL
    assert "ArchiveToolError" in capsys.readouterr().err
    # Um executável que falha (Python recebendo argumentos do UnRAR) também vira código 4.
    assert T.main([str(compressed), *base, "--unrar", sys.executable]) == T.EXIT_TOOL
    capsys.readouterr()
    assert T.main([str(compressed), *base, "--unrar", sys.executable, "--allow-partial"]) == 0
    assert "ENTRY_UNREADABLE" in json.loads(capsys.readouterr().out)["summary"]["issue_codes"]
    damaged = tmp_path / "d.rar"
    damaged.write_bytes(S.make_rar5([S.RarMember("a.txt", data=b"abc", crc=1)]))
    assert T.main([str(damaged), *base]) == T.EXIT_INTEGRITY
    assert "ArchiveIntegrityError" in capsys.readouterr().err


def test_cli_write_failure_returns_exit_code_7(tmp_path, capsys):
    (tmp_path / "ocupado").mkdir()
    code, _, err = cli(tmp_path, capsys, "--output", "ocupado")
    assert code == T.EXIT_WRITE and "ReportWriteError" in err


@pytest.mark.parametrize(
    "bad",
    [["--timeout", "0"], ["--timeout", "x"], ["--max-depth", "-1"], ["--max-entry-mib", "abc"], ["--max-total-mib", "0"],
     ["--stdout", "--check"], ["--fail-on", "sempre"], ["--detail", "tudo"]],
)
def test_cli_rejects_invalid_arguments(capsys, bad):
    with pytest.raises(SystemExit) as raised:
        T.main(["x.zip", *bad])
    assert raised.value.code == 2
    capsys.readouterr()


def test_cli_help_documents_exit_codes(capsys):
    with pytest.raises(SystemExit) as raised:
        T.main(["--help"])
    assert raised.value.code == 0
    text = capsys.readouterr().out
    assert "Códigos de saída" in text and "--check" in text and "--identities" in text


def test_cli_runs_as_script_with_help():
    completed = subprocess.run(
        [sys.executable, "-I", "-B", str(S.TOOL_PATH), "--help"], capture_output=True, text=True, encoding="utf-8", check=False
    )
    assert completed.returncode == 0 and "Códigos de saída" in completed.stdout


# --------------------------------------------------------------------------------------
# Relatório versionado (regressão dos fatos verificados no Blender.rar)
# --------------------------------------------------------------------------------------
def _report():
    return json.loads(REPORT_PATH.read_text(encoding="utf-8"))


def test_committed_report_matches_the_verified_facts_about_the_rar():
    report = _report()
    assert report["schema"] == T.SCHEMA_ID and report["source"]["format"] == "rar5"
    assert report["source"]["file"] == "research/source_archive/Blender.rar"
    sums = (ROOT / "research" / "source_archive" / "SHA256SUMS.txt").read_text(encoding="utf-8")
    assert f"{report['source']['sha256']}  research/source_archive/Blender.rar" in sums
    summary = report["summary"]
    assert (summary["top_level_entry_count"], summary["top_level_file_count"], summary["top_level_directory_count"]) == (37, 36, 1)
    assert (summary["pdf_file_count"], summary["distinct_pdf_contents"], summary["duplicate_pdf_copies"]) == (15, 4, 11)
    assert (summary["mislabeled_pdf_files"], summary["consistent_pdf_files"], summary["unverified_pdf_files"]) == (14, 1, 0)
    assert summary["unread_file_count"] == 0 and summary["nested_archive_count"] == 2


def test_committed_report_identifies_each_distinct_pdf_by_hash():
    contents = {content["sha1"][:10]: content for content in _report()["pdf_contents"]}
    assert set(contents) == {"a3a4209bf6", "a70c77bcda", "790a592136", "f68e9f4831"}
    green = contents["a3a4209bf6"]
    assert green["member_count"] == 11 and green["evidence_role"] == "not_blender_evidence"
    assert [stamp["identifier"] for stamp in green["pdf"]["arxiv_stamps"]] == ["2108.03028"]
    assert green["pdf"]["arxiv_stamps"][0]["category"] == "cs.SE" and green["distinct_claim_count"] > 1
    assert all(member["status"] == "mislabeled" for member in green["members"])
    tomo = contents["a70c77bcda"]
    assert tomo["member_count"] == 2 and tomo["evidence_role"] == "not_blender_evidence"
    assert [stamp["identifier"] for stamp in tomo["pdf"]["arxiv_stamps"]] == ["2201.00001"]
    assert all(member["status"] == "mislabeled" for member in tomo["members"])
    cycles = contents["f68e9f4831"]
    assert cycles["evidence_role"] == "blender_evidence" and cycles["members"][0]["status"] == "consistent"
    assert cycles["sha256"] == hashlib.sha256(PAPER_PATH.read_bytes()).hexdigest()


def test_committed_report_only_blender_evidence_is_the_cycles_paper():
    report = _report()
    (evidence,) = report["summary"]["blender_evidence"]
    assert evidence["sha1"].startswith("f68e9f4831") and "doi:10.1007/978-3-319-24369-6_7" in evidence["identifiers"]
    roles = [content["evidence_role"] for content in report["pdf_contents"]]
    assert roles.count("blender_evidence") == 1 and "unverified" not in roles


def test_committed_report_flags_the_template_generated_super_acervo():
    report = _report()
    (collection,) = [row for row in report["text_collections"] if row["template_generated"]]
    assert collection["container"].endswith("Super_Acervo_1000_Artigos_Pesquisas_e_Estudos_Blender.zip")
    assert (collection["markdown_file_count"], collection["template_distinct_count"], collection["distinct_url_count"]) == (1001, 371, 40)
    assert report["files_omitted_as_template_members"] == 1001
    assert report["summary"]["reference_verification"]["total"] == 40
    assert report["summary"]["reference_verification"]["verified_percent"] == 5.0


def test_committed_report_is_portable_and_uses_only_known_issue_codes():
    text = REPORT_PATH.read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z]:[\\/]|/Users/|/home/", text)
    assert text == T.render_report_json(json.loads(text))  # canônico: reserializar não altera nada
    for issue in _report()["issues"]:
        assert issue["code"] in T.ISSUE_CATALOG and issue["severity"] == T.ISSUE_CATALOG[issue["code"]][0]


def test_research_tree_references_no_local_pdf_of_another_subject():
    registry = T.embedded_identity_registry()
    sources = json.loads((ROOT / "research" / "evidence_sources.json").read_text(encoding="utf-8"))["sources"]
    local_files = [source["local_file"] for source in sources if source.get("local_file")]
    assert local_files == ["research/papers/acceleration-of-blender-cycles-path-tracing-2015.pdf"]
    for local in local_files:
        identity = registry[hashlib.sha256((ROOT / local).read_bytes()).hexdigest()]
        assert identity.blender_related, f"{local} não é sobre Blender"
    pdfs = sorted(path.name for path in (ROOT / "research").rglob("*.pdf") if "source_archive" not in path.parts)
    assert pdfs == ["acceleration-of-blender-cycles-path-tracing-2015.pdf"]


def test_source_audit_documents_every_audited_hash_and_issue_family():
    text = (ROOT / "research" / "SOURCE_AUDIT.md").read_text(encoding="utf-8")
    for content in _report()["pdf_contents"]:
        assert content["sha256"] in text, content["sha256"]
    for needle in ("pdf_identity_audit.json", "tools/audit_research_archive.py", "PDF_MISLABELED", "rotulado errado",
                   "2108.03028", "Super_Acervo_1000"):
        assert needle in text, needle
    readme = (ROOT / "research" / "README.md").read_text(encoding="utf-8")
    assert "pdf_identity_audit.json" in readme and "audit_research_archive.py" in readme


def test_real_archive_matches_committed_report_when_unrar_is_available(tmp_path, capsys):
    """Auditoria completa do ``Blender.rar`` (~30 s); habilite com CATALOG_ANCHOR_AUDIT_REAL_ARCHIVE=1."""
    if not os.environ.get(REAL_ARCHIVE_ENV):
        pytest.skip(f"defina {REAL_ARCHIVE_ENV}=1 para auditar o Blender.rar real")
    if T.find_unrar() is None:
        pytest.skip("UnRAR/WinRAR não encontrado")
    assert T.main(["--check", "--fail-on", "never"]) == 0
    capsys.readouterr()
