#!/usr/bin/env python3
"""Empacota ``catalog_anchor/`` como zip de extensão Blender 4.2+.

Não invoca o Blender CLI. Cria um ZIP de conveniência com o manifesto e
``__init__.py`` na raiz do arquivo. Para release, valide e construa também
com ``blender --command extension validate/build``.

O ZIP é reprodutível: membros em ordem alfabética, permissões ``0644``, data
fixa (``SOURCE_DATE_EPOCH`` quando definido; senão ``1980-01-01``) e nenhum
cache Python. Isso mantém o SHA-256 estável entre execuções e evita avisos
``ZIP_UNSAFE_PERMISSIONS`` do ``tools/check_release.py`` em hosts Windows.

Todo arquivo de ``catalog_anchor/`` entra no pacote — inclusive ``presets/*.json``,
``schemas/*.json`` e ``LICENSE`` — exceto ``__pycache__``, ``*.pyc``/``*.pyo``
e lixo de sistema de arquivos (``.DS_Store``, ``Thumbs.db``).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "catalog_anchor"
MANIFEST_NAME = "blender_manifest.toml"
EXCLUDED_NAMES = frozenset({"__pycache__", ".DS_Store", "Thumbs.db", "desktop.ini"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo")
#: Menor data representável em um ZIP (usada quando ``SOURCE_DATE_EPOCH`` não existe).
DEFAULT_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FILE_MODE = (0o100644 & 0xFFFF) << 16


def read_version(addon: Path = ADDON) -> str:
    """Versão declarada em ``blender_manifest.toml`` (fonte do nome padrão do ZIP)."""
    return str(tomllib.loads((addon / MANIFEST_NAME).read_text(encoding="utf-8"))["version"])


def default_output(root: Path = ROOT) -> Path:
    """``dist/catalog_anchor-<versão>-extension.zip`` com a versão do manifesto."""
    return root / "dist" / f"catalog_anchor-{read_version(root / 'catalog_anchor')}-extension.zip"


def _zip_date_time() -> tuple[int, int, int, int, int, int]:
    """Data dos membros: ``SOURCE_DATE_EPOCH`` (padrão reproducible-builds) ou o mínimo do formato ZIP."""
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw.isdigit():
        return DEFAULT_DATE_TIME
    import time

    moment = time.gmtime(max(int(raw), 315532800))  # ZIP não representa datas anteriores a 1980
    return (moment.tm_year, moment.tm_mon, moment.tm_mday, moment.tm_hour, moment.tm_min, moment.tm_sec - moment.tm_sec % 2)


def iter_package_files(addon: Path = ADDON) -> list[Path]:
    """Arquivos do add-on que entram no ZIP, ordenados pelo caminho relativo POSIX."""
    selected: list[Path] = []
    for path in addon.rglob("*"):
        relative = path.relative_to(addon)
        if any(part in EXCLUDED_NAMES for part in relative.parts) or path.suffix in EXCLUDED_SUFFIXES:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        selected.append(path)
    return sorted(selected, key=lambda item: item.relative_to(addon).as_posix())


def pack(output: Path, *, addon: Path = ADDON) -> Path:
    """Grava o ZIP de extensão em ``output`` (substituição atômica) e o devolve."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    files = iter_package_files(addon)
    names = {path.relative_to(addon).as_posix() for path in files}
    missing = {MANIFEST_NAME, "__init__.py"} - names
    if missing:
        raise FileNotFoundError(f"{addon} não contém {', '.join(sorted(missing))}; não é um add-on empacotável.")
    date_time = _zip_date_time()
    temporary = output.with_name(output.name + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in files:
                # O pacote de extensão usa manifesto e __init__.py na raiz do ZIP.
                info = zipfile.ZipInfo(path.relative_to(addon).as_posix(), date_time=date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = FILE_MODE
                archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=default_output(),
        help="ZIP de saída (padrão: dist/catalog_anchor-<versão>-extension.zip).",
    )
    args = p.parse_args()
    out = pack(args.output)
    print(f"packed {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
