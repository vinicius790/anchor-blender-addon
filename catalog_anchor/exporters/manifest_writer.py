"""Escrita atômica de manifestos JSON."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any


def write_manifest(path: str | Path, payload: dict[str, Any]) -> Path:
    """Grava em arquivo temporário e substitui o destino somente após flush."""
    if not isinstance(payload, dict):
        raise TypeError("O manifesto deve ser um dicionário JSON.")
    out = Path(path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=out.parent, prefix=f".{out.name}.", suffix=".tmp", delete=False) as stream:
            temp_name = stream.name
            json.dump(payload, stream, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, out)
        temp_name = None
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
    return out
