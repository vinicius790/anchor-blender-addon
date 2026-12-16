from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_normalized_research_catalog_preserves_occurrences_and_deduplicates(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "tools/build_research_catalog.py"), "--output-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    catalog = json.loads((tmp_path / "references.json").read_text(encoding="utf-8"))
    occurrences = json.loads((tmp_path / "source_occurrences.json").read_text(encoding="utf-8"))
    assert catalog["source_occurrence_count"] == 74
    assert catalog["unique_title_url_count"] == 40
    assert len(catalog["records"]) == 40
    assert len(occurrences["records"]) == 74
    assert len({record["id"] for record in catalog["records"]}) == 40
    assert (tmp_path / "evidence_sources.bib").is_file()
    assert (tmp_path / "evidence_sources.ris").is_file()


def test_unverified_research_does_not_invent_bibliographic_metadata():
    catalog = json.loads((ROOT / "research/references.json").read_text(encoding="utf-8"))
    unverified = [record for record in catalog["records"] if record["metadata_status"] == "unverified"]
    assert unverified
    assert all(record["authors"] is None for record in unverified)
    assert all(record["year"] is None for record in unverified)
    assert all(record["score_method"] is None for record in catalog["records"])


def test_raw_research_archive_and_audit_are_present():
    assert (ROOT / "research/source_archive/Blender.rar").is_file()
    assert (ROOT / "research/source_archive/SHA256SUMS.txt").is_file()
    audit = json.loads((ROOT / "research/audit/archive_audit.json").read_text(encoding="utf-8"))
    assert audit["archive_entry_count"] == 37
    assert audit["catalog_unique_title_url_pairs"] == 40
    assert len(audit["pdf_hash_groups"]) == 3
    checksum_line = (ROOT / "research/source_archive/SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()[0]
    expected_hash = checksum_line.split()[0]
    actual_hash = hashlib.sha256((ROOT / "research/source_archive/Blender.rar").read_bytes()).hexdigest()
    assert actual_hash == expected_hash
