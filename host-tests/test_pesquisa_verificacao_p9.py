"""Artefatos de pesquisa da Fase 9 (P9-1, P9-2, P9-3): consistência entre catálogo, verificação e mapeamento.

Confere se os números publicados batem com o catálogo ``research/references.json`` (somente leitura) e se o
cenário de benchmark cita o PDF local que existe. Nenhuma referência é consultada na rede.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
CATALOG = json.loads((RESEARCH / "references.json").read_text(encoding="utf-8"))["records"]
VERIFICATION = json.loads((RESEARCH / "verificacao_referencias.json").read_text(encoding="utf-8"))
MAPPING = json.loads((RESEARCH / "mapeamento_jogos_educacionais.json").read_text(encoding="utf-8"))
SCENARIOS = json.loads((RESEARCH / "cenarios_benchmark_cycles.json").read_text(encoding="utf-8"))

KNOWN_CATEGORIES = {
    "educacional_sério_inclusão", "educacional_conteúdo", "processo_desenvolvimento",
    "tecnologia_infraestrutura", "fora_do_escopo",
}


def test_verification_counts_match_the_catalog_metadata_status():
    assert VERIFICATION["schema"] == "catalog-anchor.reference-verification/v1"
    assert VERIFICATION["unique_references"] == len(CATALOG) == 40
    expected_verified = sum(1 for record in CATALOG if record["metadata_status"] == "verified_primary_record")
    assert VERIFICATION["verified_primary_record"] == expected_verified == 2
    assert VERIFICATION["unverified"] == sum(1 for record in CATALOG if record["metadata_status"] == "unverified")
    assert VERIFICATION["percent_verified"] == round(100.0 * expected_verified / 40, 1)


def test_verification_rows_are_one_per_reference_and_none_claims_offline_verification():
    rows = VERIFICATION["references"]
    assert [row["id"] for row in rows] == [record["id"] for record in CATALOG]
    assert all(row["verifiable_offline"] is False for row in rows)
    assert all(row["offline_reason"] for row in rows)


def test_verification_markdown_reports_the_same_numbers():
    text = (RESEARCH / "verificacao_referencias.md").read_text(encoding="utf-8")
    verified = VERIFICATION["verified_primary_record"]
    assert f"**{verified} de 40 ({VERIFICATION['percent_verified']}%)**" in text
    assert "Verificáveis offline: **0**" in text
    assert text.count("\n| ") >= 41  # cabeçalho da tabela mais uma linha por referência


def test_inspected_local_sources_point_to_files_that_exist_or_are_documented():
    evidence = json.loads((RESEARCH / "evidence_sources.json").read_text(encoding="utf-8"))["sources"]
    for source in evidence:
        local = source.get("local_file")
        if local:
            assert (ROOT / local).is_file(), local


def test_educational_games_mapping_covers_every_reference_once_and_never_claims_text_was_read():
    assert MAPPING["total"] == len(CATALOG) == 40
    rows = MAPPING["rows"]
    assert [row["id"] for row in rows] == [record["id"] for record in CATALOG]
    assert all(row["text_read"] is False for row in rows)
    assert {row["category"] for row in rows} <= KNOWN_CATEGORIES
    assert dict(Counter(row["category"] for row in rows)) == MAPPING["counts"]
    assert sum(MAPPING["counts"].values()) == 40
    assert "nenhum resultado experimental" in MAPPING["method"]


def test_benchmark_scenarios_cite_the_local_paper_and_keep_the_paper_numbers_as_context_only():
    source = SCENARIOS["source"]
    assert (ROOT / source["local_file"]).is_file()
    assert "Blender 2.73" in source["historical_context"]
    assert SCENARIOS["paper_setup"]["scene_textured"]["triangles"] == 1200000
    assert SCENARIOS["paper_setup"]["scene_untextured"]["triangles"] == 7700000
    assert SCENARIOS["paper_setup"]["tile_sizes_px"] == [32, 64, 128, 256, 512, 1024]
    ids = [scenario["id"] for scenario in SCENARIOS["scenarios"]]
    assert len(ids) == len(set(ids)) == 5
    assert any("não reaproveitado" in limit or "não servem como meta" in limit for limit in SCENARIOS["limits"])


def test_benchmark_scenario_markdown_is_present_and_lists_every_scenario():
    text = (RESEARCH / "cenarios_benchmark_cycles.md").read_text(encoding="utf-8")
    for scenario in SCENARIOS["scenarios"]:
        assert scenario["id"].split("-")[0] in text, scenario["id"]
    assert "bench_bpy.py" in text
