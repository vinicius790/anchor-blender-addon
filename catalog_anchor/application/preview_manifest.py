"""Anexa artefatos opcionais ao manifesto publicado, no bloco raiz ``artifacts`` (P4-5, P4-9, P4-11, P7-7).

Artefatos: ``pre_export_snapshot`` (P4-5), ``previews`` (vistas ortográficas, P4-9), ``turntable`` (renders por
asset, P4-11/P7-7) e ``report_pdf`` (relatório BOM, P4-8). O manifesto v3.1 não aceita chaves raiz fora do
contrato; por isso tudo fica dentro de ``artifacts``, que é opcional e validado pelo JSON Schema.

A escrita é atômica e preserva o restante do manifesto byte a byte no que importa ao contrato (o hash do
``.blend`` e os hashes dos arquivos exportados não são recalculados aqui).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..exporters.manifest_writer import write_manifest

ARTIFACTS_KEY = "artifacts"
ALLOWED_ARTIFACTS = frozenset({"pre_export_snapshot", "previews", "turntable", "report_pdf"})


class ManifestAttachError(ValueError):
    """Falha acionável ao anexar artefatos ao manifesto."""


def attach_artifacts(manifest_path: str | Path, updates: Mapping[str, Any]) -> dict[str, Any]:
    """Grava ``updates`` em ``artifacts`` do manifesto JSON, substituindo as mesmas chaves.

    Args:
        manifest_path: Manifesto ``.json`` já publicado.
        updates: Mapeamento ``nome do artefato -> valor serializável``; nomes fora de
            :data:`ALLOWED_ARTIFACTS` são recusados.

    Returns:
        O manifesto completo já gravado.

    Raises:
        ManifestAttachError: Manifesto ilegível/inválido, chave desconhecida ou valor não serializável.
    """
    unknown = sorted(set(updates) - ALLOWED_ARTIFACTS)
    if unknown:
        raise ManifestAttachError(f"Artefato desconhecido: {', '.join(unknown)}. Use: {', '.join(sorted(ALLOWED_ARTIFACTS))}.")
    path = Path(manifest_path).expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestAttachError(f"Não foi possível ler o manifesto '{path}': {exc}.") from exc
    if not isinstance(data, dict):
        raise ManifestAttachError(f"O manifesto '{path.name}' deve ser um objeto JSON.")
    artifacts = data.get(ARTIFACTS_KEY, {})
    if not isinstance(artifacts, dict):
        raise ManifestAttachError(f"'{ARTIFACTS_KEY}' do manifesto '{path.name}' deve ser um objeto.")
    try:
        json.dumps(dict(updates), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ManifestAttachError(f"Valor de artefato não serializável em JSON: {exc}.") from exc
    artifacts.update(updates)
    data[ARTIFACTS_KEY] = artifacts
    write_manifest(path, data)
    return data


__all__ = ["ALLOWED_ARTIFACTS", "ARTIFACTS_KEY", "ManifestAttachError", "attach_artifacts"]
