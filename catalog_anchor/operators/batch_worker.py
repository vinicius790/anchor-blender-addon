"""Worker do lote com progresso (P4-1): roda dentro do subprocesso Blender, sobre a cópia da cena.

O processo pai (``batch_op``) salva uma cópia do .blend, grava a especificação JSON e inicia::

    blender --background --factory-startup --disable-autoexec <copia.blend> \\
        --python batch_worker.py -- --spec <spec.json>

Este script exporta cada Collection com :func:`run_collection_units` e grava um evento JSON por
linha em ``status_path`` (início, fim de cada unidade, fim do lote ou erro fatal). O pai acompanha
esse arquivo para mostrar progresso e, se o processo for morto, marca o que faltou. Por rodar
sobre uma cópia, a cena original nunca é tocada, mesmo que o exportador altere o estado do Blender.

Códigos de saída: ``0`` lote concluído (com ou sem falhas por Collection); ``2`` erro fatal
(configuração inválida ou falha inesperada, descrita no evento ``fatal``); ``3`` especificação ilegível.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

#: Pasta que contém o pacote ``catalog_anchor`` (carregado a partir dela no subprocesso).
PACKAGE_PARENT = Path(__file__).resolve().parents[2]

EXIT_OK = 0
EXIT_FATAL = 2
EXIT_BAD_SPEC = 3


def load_addon_package(parent: Path = PACKAGE_PARENT) -> None:
    """Registra o pacote ``catalog_anchor`` em ``sys.modules`` sem alterar ``sys.path``.

    O subprocesso Blender não tem o pacote no caminho de importação. Em vez de inserir a pasta em
    ``sys.path`` (proibido nas extensões, ver ``tools/check_release.py``), o ``__init__.py`` é carregado
    com ``submodule_search_locations``: os imports absolutos e relativos do pacote passam a funcionar.

    Args:
        parent: Pasta que contém ``catalog_anchor/``.

    Raises:
        RuntimeError: ``catalog_anchor/__init__.py`` ausente em ``parent``.
    """
    import importlib.util

    package_dir = parent / "catalog_anchor"
    init_file = package_dir / "__init__.py"
    if not init_file.is_file():
        raise RuntimeError(f"Pacote catalog_anchor não encontrado em {parent}; reinstale a extensão.")
    spec = importlib.util.spec_from_file_location("catalog_anchor", init_file, submodule_search_locations=[str(package_dir)])
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Não foi possível preparar o pacote catalog_anchor em {parent}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules["catalog_anchor"] = module
    spec.loader.exec_module(module)


class _StatusChannel:
    """Escreve eventos JSON-lines com ``flush`` a cada linha (o pai lê enquanto o worker roda)."""

    def __init__(self, path: str) -> None:
        self._handle = open(path, "a", encoding="utf-8")  # noqa: SIM115 - fechado em close()

    def emit(self, kind: str, **fields: Any) -> None:
        from catalog_anchor.application.batch_service import status_event

        self._handle.write(status_event(kind, **fields) + "\n")
        self._handle.flush()

    def close(self) -> None:
        self._handle.close()


def run_worker(spec: Any, bpy_module: Any) -> int:
    """Exporta as Collections da especificação e devolve o código de saída.

    Args:
        spec: :class:`~catalog_anchor.application.batch_service.BatchJobSpec` já validada.
        bpy_module: Módulo ``bpy`` do subprocesso.
    """
    # Imports absolutos: este arquivo roda como ``__main__`` no subprocesso, sem pacote pai.
    from catalog_anchor.application.batch_service import (
        EVENT_FATAL, EVENT_FINISHED, EVENT_STARTED, EVENT_UNIT_FINISHED, EVENT_UNIT_STARTED,
    )
    from catalog_anchor.application.integration import IntegrationError
    from catalog_anchor.operators.batch_units import run_collection_units

    channel = _StatusChannel(spec.status_path)
    try:
        channel.emit(EVENT_STARTED, total=len(spec.units), units=[unit.collection for unit in spec.units])
        children = {collection.name: collection for collection in bpy_module.context.scene.collection.children}
        for unit in spec.units:
            collection = children.get(unit.collection)
            if collection is None:
                channel.emit(EVENT_UNIT_FINISHED, unit=unit.collection, result={
                    "success": False,
                    "status": "failed",
                    "message": f"Collection não encontrada na cópia da cena: {unit.collection}",
                    "errors": [{"code": "BATCH_UNIT_NOT_FOUND", "message": "Collection ausente", "path": unit.collection}],
                    "warnings": [],
                })
                continue
            channel.emit(EVENT_UNIT_STARTED, unit=unit.collection)
            outcome = run_collection_units(
                bpy_module.context,
                [collection],
                settings=spec.settings,
                output_dir=spec.output_dir,
                basenames=[unit.basename],
                source_blend=spec.source_blend,
            )
            if outcome.results:
                channel.emit(EVENT_UNIT_FINISHED, unit=unit.collection, result=outcome.results[0])
            else:
                reason = outcome.skipped[0]["reason"] if outcome.skipped else "unknown"
                channel.emit(EVENT_UNIT_FINISHED, unit=unit.collection, skipped=reason, result={
                    "success": False,
                    "status": "skipped",
                    "message": f"Collection '{unit.collection}' ignorada: {reason}",
                    "errors": [],
                    "warnings": [],
                })
        channel.emit(EVENT_FINISHED)
        return EXIT_OK
    except IntegrationError as exc:
        channel.emit(EVENT_FATAL, message=f"Configuração inválida: {exc}")
        return EXIT_FATAL
    except Exception as exc:  # erro inesperado vira evento; o pai decide o que fazer com as unidades restantes
        channel.emit(EVENT_FATAL, message=f"{type(exc).__name__}: {exc}")
        return EXIT_FATAL
    finally:
        channel.close()


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="batch_worker", description="Worker do lote Catalog Anchor (uso interno).")
    parser.add_argument("--spec", required=True, help="Especificação JSON gerada pelo processo pai.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada do subprocesso (argumentos após ``--``)."""
    raw = sys.argv[sys.argv.index("--") + 1:] if argv is None and "--" in sys.argv else (argv or [])
    args = _parse_args(raw)
    load_addon_package()
    from catalog_anchor.application.batch_service import BatchSpecError, read_spec

    try:
        spec = read_spec(args.spec)
    except BatchSpecError as exc:
        print(f"batch_worker: {exc}", file=sys.stderr)
        return EXIT_BAD_SPEC
    import bpy

    return run_worker(spec, bpy)


if __name__ == "__main__":
    raise SystemExit(main())
