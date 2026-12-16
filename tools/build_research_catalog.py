#!/usr/bin/env python3
"""Normalize the Blender.rar bibliography while preserving provenance and uncertainty."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "research/source_data/references_raw.json"
DEFAULT_OUT = ROOT / "research"

# Only facts checked against primary university records are promoted to verified metadata.
VERIFIED: dict[str, dict[str, Any]] = {
    "http://www.teses.usp.br/teses/disponiveis/3/3141/tde-07122006-142908/publico/Dissertacao_REV_2.pdf": {
        "metadata_status": "verified_primary_record",
        "authors": ["Thiago Matias Busso"],
        "year": 2006,
        "institution": "Universidade de São Paulo",
        "document_type": "Dissertação de mestrado",
        "doi": "10.11606/D.3.2006.tde-07122006-142908",
        "relevance_to_catalog_anchor": "indirect_architecture_patterns",
        "relevance_note": "A pesquisa trata de padrões de projeto em motores de jogos; pode informar modularidade, extensibilidade e separação de responsabilidades, mas não valida o add-on nem a API do Blender.",
        "verification_source": "https://www.teses.usp.br/teses/disponiveis/3/3141/tde-07122006-142908/",
    },
    "https://www.teses.usp.br/teses/disponiveis/55/55134/tde-28032023-091310/publico/LeonardoTortoroPereira_do.pdf": {
        "metadata_status": "verified_primary_record",
        "authors": ["Leonardo Tortoro Pereira"],
        "year": 2022,
        "institution": "Universidade de São Paulo",
        "document_type": "Dissertação acadêmica sobre geração procedural para jogos",
        "relevance_to_catalog_anchor": "indirect_scope_adjacent",
        "relevance_note": "A geração procedural em tempo real é adjacente à produção de assets; não é justificativa para adicionar geração procedural ao escopo do add-on sem requisito concreto.",
        "verification_source": "https://www.teses.usp.br/teses/disponiveis/55/55134/tde-28032023-091310/",
    },
}


def _stable_id(title: str, url: str) -> str:
    digest = hashlib.sha256((title.strip() + "\n" + url.strip()).encode("utf-8")).hexdigest()[:12]
    return f"ref-{digest}"


def classify_unverified(title: str, url: str) -> tuple[str, str]:
    """A transparent title/URL triage, never a claim of full-paper review."""
    text = f"{title} {url}".lower()
    if any(token in text for token in ("blender", "cycles", "cycles path-tracing")):
        return (
            "possible_direct_blender",
            "O título/URL menciona Blender; o texto integral e a relação técnica ainda precisam ser verificados.",
        )
    if any(token in text for token in ("padrões de projeto", "arquitetura", "métricas", "riscos", "processo de desenvolvimento", "boas práticas")):
        return (
            "indirect_game_software_engineering",
            "O título sugere relação indireta com engenharia de software ou desenvolvimento de jogos; não comprova aplicabilidade ao pipeline 3D.",
        )
    if any(token in text for token in ("jogos", "game", "jogo")):
        return (
            "peripheral_game_development",
            "O título sugere contexto geral de jogos; a conexão com Blender/Catalog Anchor não foi demonstrada.",
        )
    return ("unassessed", "Não foi possível classificar relevância técnica apenas pelo título e URL.")


def normalize(raw: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    occurrences = raw.get("openAccessReferences")
    if not isinstance(occurrences, list):
        raise ValueError("O JSON de origem não contém openAccessReferences como lista.")
    grouped: dict[tuple[str, str], list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    source_rows: list[dict[str, Any]] = []
    for row_number, item in enumerate(occurrences, start=1):
        if not isinstance(item, dict) or not item.get("title") or not item.get("url"):
            raise ValueError(f"Registro de origem inválido na linha {row_number}.")
        title = str(item["title"]).strip()
        url = str(item["url"]).strip()
        grouped[(title, url)].append((row_number, item))
        source_rows.append({
            "source_row": row_number,
            "title": title,
            "url": url,
            "source_claimed_score": item.get("score"),
            "source_claimed_subject": [raw.get("area"), raw.get("subArea"), raw.get("topic")],
        })

    records: list[dict[str, Any]] = []
    for (title, url), rows in sorted(grouped.items(), key=lambda item: min(x[0] for x in item[1])):
        scores = sorted({x[1].get("score") for x in rows if isinstance(x[1].get("score"), (int, float))})
        record: dict[str, Any] = {
            "id": _stable_id(title, url),
            "title_as_supplied": title,
            "url_as_supplied": url,
            "host": urlparse(url).netloc.lower(),
            "source_occurrences": len(rows),
            "source_row_numbers": [x[0] for x in rows],
            "source_claimed_scores": scores,
            "score_method": None,
            "score_interpretation": "Pontuação declarada no arquivo de origem; método, escala e significado não foram informados. Não usar como métrica de qualidade ou relevância.",
            "source_claimed_subjects": [raw.get("area"), raw.get("subArea"), raw.get("topic")],
            "metadata_status": "unverified",
            "authors": None,
            "year": None,
            "institution_or_venue": None,
            "document_type": None,
            "doi": None,
            "relevance_to_catalog_anchor": None,
            "relevance_note": None,
            "verification_source": None,
        }
        if url in VERIFIED:
            record.update(VERIFIED[url])
        else:
            relevance, note = classify_unverified(title, url)
            record["relevance_to_catalog_anchor"] = relevance
            record["relevance_note"] = note
        records.append(record)
    return records, source_rows


def write_catalog(input_path: Path, output_dir: Path) -> dict[str, int]:
    raw = json.loads(input_path.read_text(encoding="utf-8-sig"))
    records, occurrences = normalize(raw)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "references.json").write_text(
        json.dumps({
            "schema": "catalog-anchor.research-catalog/v1",
            "source_file": "research/source_data/references_raw.json",
            "source_occurrence_count": len(occurrences),
            "unique_title_url_count": len(records),
            "source_area_claims": {"area": raw.get("area"), "sub_area": raw.get("subArea"), "topic": raw.get("topic")},
            "score_policy": "Source scores are preserved as uninterpreted provenance only; they are not a quality, citation, confidence or relevance metric.",
            "records": records,
        }, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (output_dir / "source_occurrences.json").write_text(
        json.dumps({"schema": "catalog-anchor.research-source-occurrences/v1", "records": occurrences}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with (output_dir / "references.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        fields = ["id", "title", "url", "host", "source_occurrences", "source_claimed_scores", "metadata_status", "relevance_to_catalog_anchor", "relevance_note"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in records:
            writer.writerow({key: (json.dumps(record.get(key), ensure_ascii=False) if isinstance(record.get(key), (list, dict)) else record.get(key)) for key in fields if key != "title"} | {"title": record["title_as_supplied"]})
    with (output_dir / "references.bib").open("w", encoding="utf-8") as stream:
        stream.write("% Normalized from user-supplied Blender.rar. Unknown bibliographic fields are intentionally omitted.\n")
        for record in records:
            stream.write(f"@misc{{{record['id']},\n")
            stream.write(f"  title = {{{record['title_as_supplied']}}},\n")
            stream.write(f"  url = {{{record['url_as_supplied']}}},\n")
            if record.get("authors"):
                stream.write(f"  author = {{{' and '.join(record['authors'])}}},\n")
            if record.get("year"):
                stream.write(f"  year = {{{record['year']}}},\n")
            if record.get("institution"):
                stream.write(f"  school = {{{record['institution']}}},\n")
            if record.get("document_type"):
                stream.write(f"  type = {{{record['document_type']}}},\n")
            if record.get("doi"):
                stream.write(f"  doi = {{{record['doi']}}},\n")
            note = "Metadados verificados em registro primário." if record.get("metadata_status") == "verified_primary_record" else "Metadados não verificados; título e URL transcritos do catálogo de origem."
            stream.write(f"  note = {{{note}}}\n")
            stream.write("}\n\n")
    with (output_dir / "references.ris").open("w", encoding="utf-8") as stream:
        for record in records:
            verified = record.get("metadata_status") == "verified_primary_record"
            stream.write("TY  - THES\n" if verified and record.get("document_type") else "TY  - GEN\n")
            stream.write(f"ID  - {record['id']}\n")
            stream.write(f"TI  - {record['title_as_supplied']}\n")
            stream.write(f"UR  - {record['url_as_supplied']}\n")
            if record.get("authors"):
                for author in record["authors"]:
                    stream.write(f"AU  - {author}\n")
            if record.get("year"):
                stream.write(f"PY  - {record['year']}\n")
            if record.get("institution"):
                stream.write(f"PB  - {record['institution']}\n")
            if record.get("doi"):
                stream.write(f"DO  - {record['doi']}\n")
            note = "Metadados verificados em registro primário." if verified else "Metadados não verificados; título e URL transcritos do catálogo de origem."
            stream.write(f"N1  - {note}\n")
            stream.write("ER  - \n\n")
    evidence_path = ROOT / "research/evidence_sources.json"
    if evidence_path.exists():
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        with (output_dir / "evidence_sources.bib").open("w", encoding="utf-8") as stream:
            stream.write("% Primary/inspected sources used to inform engineering decisions.\n")
            for source in evidence.get("sources", []):
                source_type = "inproceedings" if source["id"].startswith("cycles-") else "techreport" if source["id"].startswith("green-") else "misc"
                stream.write(f"@{source_type}{{{source['id']},\n")
                stream.write(f"  title = {{{source['title']}}},\n")
                if source.get("authors"):
                    stream.write(f"  author = {{{' and '.join(source['authors'])}}},\n")
                if source.get("year"):
                    stream.write(f"  year = {{{source['year']}}},\n")
                if source.get("publication"):
                    stream.write(f"  booktitle = {{{source['publication']}}},\n")
                if source.get("institution"):
                    stream.write(f"  school = {{{source['institution']}}},\n")
                if source.get("doi"):
                    stream.write(f"  doi = {{{source['doi']}}},\n")
                url = source.get("repository_url")
                if url:
                    stream.write(f"  url = {{{url}}},\n")
                stream.write(f"  note = {{{source.get('content_status', 'status not specified')}; relevance and limitations are documented in evidence_sources.json}}\n")
                stream.write("}\n\n")
        with (output_dir / "evidence_sources.ris").open("w", encoding="utf-8") as stream:
            for source in evidence.get("sources", []):
                kind = "CONF" if source["id"].startswith("cycles-") else "RPRT" if source["id"].startswith("green-") else "THES"
                stream.write(f"TY  - {kind}\n")
                stream.write(f"ID  - {source['id']}\n")
                stream.write(f"TI  - {source['title']}\n")
                for author in source.get("authors", []):
                    stream.write(f"AU  - {author}\n")
                if source.get("year"):
                    stream.write(f"PY  - {source['year']}\n")
                if source.get("doi"):
                    stream.write(f"DO  - {source['doi']}\n")
                url = source.get("repository_url")
                if url:
                    stream.write(f"UR  - {url}\n")
                stream.write(f"N1  - {source.get('content_status', 'status not specified')}; verify scope and limitations before citation.\n")
                stream.write("ER  - \n\n")
    return {"source_occurrences": len(occurrences), "unique_records": len(records)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    counts = write_catalog(args.input, args.output_dir)
    print(json.dumps(counts, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
