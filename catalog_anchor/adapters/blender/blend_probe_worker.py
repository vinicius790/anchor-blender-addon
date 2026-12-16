"""Worker do sondador de ``.blend`` (item P8-5): roda DENTRO de um Blender em segundo plano, em subprocesso.

Uso (feito por :mod:`catalog_anchor.core.blend_probe`, nunca pelo usuário)::

    blender --background --factory-startup --python-exit-code 1 \\
        --python blend_probe_worker.py -- <arquivo.blend> <saida.json>

Contrato
    - Abre o ``.blend`` **somente leitura**: nunca salva, nunca altera o arquivo de origem e não toca na cena
      do Blender que chamou o add-on (é outro processo).
    - Não executa scripts embutidos no arquivo (``use_scripts=False``): drivers e scripts do ``.blend`` não rodam.
    - Não carrega a interface (``load_ui=False``) e ignora preferências do usuário (``--factory-startup``).
    - Grava o resultado em ``<saida.json>`` (escrita atômica). O código de saída do Blender não é confiável para
      distinguir falha de leitura (o Blender 5.x em modo background devolve 0 mesmo quando o arquivo é inválido),
      por isso a classificação fica com o chamador, lendo este JSON.

Este módulo importa ``bpy``; por isso mora em ``adapters/blender`` e não em ``core``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

import bpy

SCHEMA = "catalog_anchor.blend_probe/v1"
COUNTED_COLLECTIONS = (
    "objects", "meshes", "materials", "images", "collections", "scenes", "armatures", "actions", "node_groups",
)
REASON_MAX_CHARS = 300


def _worker_arguments() -> tuple[str, str]:
    """Lê ``<arquivo.blend> <saida.json>`` depois do ``--`` que o Blender repassa em ``sys.argv``."""
    if "--" not in sys.argv:
        raise SystemExit("blend_probe_worker: uso: blender --python blend_probe_worker.py -- <arquivo.blend> <saida.json>")
    tail = sys.argv[sys.argv.index("--") + 1:]
    if len(tail) != 2:
        raise SystemExit("blend_probe_worker: esperados exatamente 2 argumentos após '--'.")
    return tail[0], tail[1]


#: Caminho absoluto Windows (``C:\...``) ou POSIX (``/...``) com fronteira de palavra; ``and/or`` não casa.
_ABSOLUTE_PATH = re.compile(r"(?<!\w)(?:[A-Za-z]:[\\/]|/)[^'\"\s]*")


def _sanitize(message: str, blend_path: str) -> str:
    """Remove caminhos do sistema de arquivos e caracteres de controle da mensagem de erro do Blender.

    O Blender repete o caminho com barras duplicadas (``C:\\\\Users\\\\...``) dentro de aspas; por isso o caminho
    exato é trocado em duas grafias e, depois, qualquer caminho absoluto remanescente é mascarado.
    """
    cleaned = message
    for variant in {blend_path, blend_path.replace("\\", "/"), blend_path.replace("\\", "\\\\")}:
        cleaned = cleaned.replace(variant, "<arquivo>")
    cleaned = _ABSOLUTE_PATH.sub("<caminho>", cleaned)
    cleaned = "".join(char if char.isprintable() or char == " " else " " for char in cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:REASON_MAX_CHARS] or "erro sem mensagem"


def probe_blend(blend_path: str) -> dict[str, Any]:
    """Abre o ``.blend`` sem scripts nem interface e conta os datablocks principais.

    Returns:
        Dicionário ``status`` ∈ {``ok``, ``malformed``}; em ``ok`` traz ``counts``; em ``malformed`` traz ``reason``.
    """
    result: dict[str, Any] = {
        "schema": SCHEMA,
        "blender_version": ".".join(str(part) for part in bpy.app.version),
        "file_size": os.path.getsize(blend_path),
    }
    try:
        outcome = bpy.ops.wm.open_mainfile(filepath=blend_path, load_ui=False, use_scripts=False)
    except RuntimeError as exc:
        result.update(status="malformed", reason=_sanitize(str(exc), blend_path))
        return result
    if "FINISHED" not in outcome:
        result.update(status="malformed", reason=f"open_mainfile não concluiu: {sorted(outcome)}")
        return result
    result.update(
        status="ok",
        counts={name: len(getattr(bpy.data, name, ())) for name in COUNTED_COLLECTIONS},
    )
    return result


def _write_atomic(destination: str, payload: dict[str, Any]) -> None:
    temporary = f"{destination}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
    os.replace(temporary, destination)


def main() -> None:
    """Ponto de entrada executado pelo Blender."""
    blend_path, output_path = _worker_arguments()
    if not os.path.isfile(blend_path):
        payload = {"schema": SCHEMA, "status": "malformed", "reason": "arquivo não encontrado pelo worker"}
    else:
        payload = probe_blend(blend_path)
    _write_atomic(output_path, payload)


if __name__ == "__main__":
    main()
