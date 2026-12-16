"""Configuração simples de testes host: o núcleo deve funcionar sem Blender."""

from __future__ import annotations

import sys
from pathlib import Path

# Rodar a suíte não deve deixar ``__pycache__`` na árvore (o gate de release e o pacote os rejeitam).
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
