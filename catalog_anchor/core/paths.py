"""Validação pura e segura dos nomes e caminhos de saída."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

_INVALID = re.compile(r"[^A-Za-z0-9._-]+")
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_basename(value: str) -> str:
    """Normaliza nome simples; rejeita tentativas explícitas de traversal."""
    raw = str(value or "").strip()
    if not raw or raw in {".", ".."}:
        raise ValueError("O nome-base não pode ser vazio, '.' ou '..'.")
    if "/" in raw or "\\" in raw or "\x00" in raw:
        raise ValueError("O nome-base não pode conter separadores ou NUL.")
    if Path(raw).is_absolute() or re.match(r"^[A-Za-z]:", raw):
        raise ValueError("Caminhos absolutos não são permitidos no nome-base.")
    cleaned = _INVALID.sub("_", raw).strip(" ._")
    if not cleaned:
        raise ValueError("O nome-base não contém caracteres válidos.")
    if cleaned.split(".", 1)[0].upper() in _RESERVED:
        raise ValueError("O nome-base corresponde a um nome reservado do sistema.")
    if ".." in cleaned:
        raise ValueError("O nome-base não pode conter sequências '..'.")
    cleaned = cleaned[:120].rstrip(" ._")
    if not cleaned:
        raise ValueError("O nome-base não contém caracteres válidos após a normalização.")
    if cleaned.split(".", 1)[0].upper() in _RESERVED:
        raise ValueError("O nome-base corresponde a um nome reservado do sistema.")
    return cleaned


def confined_output_path(directory: str | Path, filename: str) -> Path:
    """Retorna o caminho resolvido e garante que permanece no diretório destino."""
    if "\x00" in str(directory) or "\x00" in str(filename):
        raise ValueError("O caminho de saída contém um byte nulo.")
    root = Path(directory).expanduser().resolve()
    candidate = (root / filename).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("O arquivo de saída escaparia do diretório escolhido.") from exc
    return candidate


def find_executable(
    name: str,
    *,
    which: Callable[[str], str | None] = shutil.which,
    path_env: str | None = None,
) -> str | None:
    """Resolve ``name`` no ``PATH`` sem aceitar o diretório atual implícito.

    No Windows ``shutil.which`` procura primeiro no diretório atual; isso deixaria um
    ``blender.exe``/``gltfpack.exe`` plantado na pasta do projeto ser executado no lugar da
    ferramenta instalada. Um resultado que mora no diretório atual só é aceito quando esse
    diretório consta explicitamente no ``PATH`` (ou quando ``name`` já contém separador, o que
    é uma decisão explícita do chamador).

    Args:
        name: Nome do executável (ou caminho).
        which: Resolvedor (injetável em testes).
        path_env: Valor de ``PATH`` consultado na verificação (padrão ``os.environ["PATH"]``).

    Returns:
        Caminho encontrado ou ``None`` (ausente ou plantado no diretório atual). Um ``name`` com
        separador (caminho explícito, inclusive com ``~``) é aceito se for um arquivo existente.
    """
    explicit = os.sep in name or (os.altsep is not None and os.altsep in name)
    found = which(name)
    if not found:
        if explicit:
            candidate = Path(name).expanduser()
            return str(candidate.resolve()) if candidate.is_file() else None
        return None
    if explicit:
        return found
    try:
        folder = Path(found).resolve().parent
        cwd = Path.cwd().resolve()
    except (OSError, RuntimeError):
        return found
    if folder != cwd:
        return found
    raw = os.environ.get("PATH", "") if path_env is None else path_env
    for entry in raw.split(os.pathsep):
        try:
            if Path(entry or os.curdir).resolve() == cwd:
                return found
        except (OSError, RuntimeError):
            continue
    return None


def unique_sanitized_basenames(values: list[str] | tuple[str, ...]) -> list[str]:
    """Gera nomes seguros e únicos para vários rótulos (ex.: Collections).

    Diferentemente de `sanitize_basename`, rótulos internos podem conter
    separadores; eles são convertidos em underscore, nunca tratados como path.
    Colisões após normalização recebem sufixo determinístico.
    """
    raw_values = [str(value or "") for value in values]
    normalized: list[str] = []
    for raw in raw_values:
        candidate = _INVALID.sub("_", raw.strip()).strip(" ._")
        candidate = candidate.replace("..", "_")
        if not candidate:
            candidate = "collection"
        if candidate.split(".", 1)[0].upper() in _RESERVED:
            candidate = f"asset_{candidate}"
        # Truncar pode deixar '.', '_' ou espaço no fim (inválido no Windows e diferente do que sanitize_basename grava).
        normalized.append(candidate[:120].rstrip(" ._") or "collection")

    counts: dict[str, int] = {}
    for name in normalized:
        counts[name.casefold()] = counts.get(name.casefold(), 0) + 1

    result: list[str] = []
    used: set[str] = set()
    for index, (raw, name) in enumerate(zip(raw_values, normalized)):
        candidate = name
        if counts[name.casefold()] > 1:
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
            candidate = f"{name[:109]}__{digest}"
        if candidate.casefold() in used:
            candidate = f"{candidate[:108]}_{index + 1}"
        attempt = 0
        stem = candidate[:100]
        while candidate.casefold() in used:
            attempt += 1  # sufixo cresce a cada tentativa: o laço sempre termina
            candidate = f"{stem}_{index + 1}x{attempt}"
        used.add(candidate.casefold())
        result.append(candidate)
    return result
