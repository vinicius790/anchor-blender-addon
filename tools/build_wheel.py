#!/usr/bin/env python3
"""Constrói o wheel puro-Python do projeto usando apenas a biblioteca padrão (offline, sem setuptools).

Propósito
    ``python -m build`` (usado pela CI) exige ``build`` e ``setuptools``. Em um ambiente sem rede
    e sem esses pacotes este script produz o mesmo layout de wheel (PEP 427/566/376) a partir de
    ``pyproject.toml``: pacotes ``catalog_anchor*`` (diretórios com ``__init__.py``), os
    ``package-data`` declarados (``schemas/*.json``, ``presets/*.json``, ``LICENSE`` e
    ``blender_manifest.toml``), ``METADATA``, ``WHEEL``, ``top_level.txt``, licença e ``RECORD``
    com SHA-256 e tamanhos.

Limites
    Só atende ao layout deste projeto (um pacote ``py3-none-any`` sem extensões C, scripts ou
    entry points). Não substitui ``python -m build`` na CI; o ``Generator`` do ``WHEEL`` identifica
    este script para que a origem do artefato seja rastreável. Reprodutível: membros ordenados,
    permissões ``0644`` e data fixa (``SOURCE_DATE_EPOCH`` quando definido; senão ``1980-01-01``).

Uso
    python tools/build_wheel.py --output-dir release
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
from pathlib import Path
import re
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = "catalog-anchor tools/build_wheel.py (stdlib)"
EXCLUDED_PARTS = frozenset({"__pycache__"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo")
FILE_MODE = (0o100644 & 0xFFFF) << 16
DEFAULT_DATE_TIME = (1980, 1, 1, 0, 0, 0)


def normalize_name(name: str) -> str:
    """Nome de distribuição normalizado para o nome do arquivo e do ``.dist-info`` (PEP 427)."""
    return re.sub(r"[-_.]+", "_", name).lower()


def _date_time() -> tuple[int, int, int, int, int, int]:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw.isdigit():
        return DEFAULT_DATE_TIME
    import time

    moment = time.gmtime(max(int(raw), 315532800))
    return (moment.tm_year, moment.tm_mon, moment.tm_mday, moment.tm_hour, moment.tm_min, moment.tm_sec - moment.tm_sec % 2)


def _is_junk(path: Path, base: Path) -> bool:
    relative = path.relative_to(base)
    return any(part in EXCLUDED_PARTS for part in relative.parts) or path.suffix in EXCLUDED_SUFFIXES


def collect_package_files(root: Path, project: dict) -> list[tuple[str, Path]]:
    """Pares ``(caminho no wheel, arquivo)``: módulos dos pacotes e ``package-data``."""
    setuptools = project.get("tool", {}).get("setuptools", {})
    include = setuptools.get("packages", {}).get("find", {}).get("include", ["*"])
    top_levels = sorted({pattern.rstrip("*").rstrip(".") or "*" for pattern in include})
    package_data = setuptools.get("package-data", {})
    selected: dict[str, Path] = {}
    for top in top_levels:
        base = root / top
        if not (base / "__init__.py").is_file():
            continue
        for init in sorted(base.rglob("__init__.py")):
            package_dir = init.parent
            if _is_junk(package_dir / "x", root):
                continue
            # Um pacote só existe se toda a cadeia de diretórios até a raiz também for pacote.
            chain = package_dir
            while chain != base.parent and (chain / "__init__.py").is_file():
                chain = chain.parent
            if chain != base.parent:
                continue
            for module in sorted(package_dir.glob("*.py")):
                selected[module.relative_to(root).as_posix()] = module
            package_name = package_dir.relative_to(root).as_posix().replace("/", ".")
            for pattern in [*package_data.get(package_name, []), *package_data.get("*", [])]:
                for data_file in sorted(package_dir.glob(pattern)):
                    if data_file.is_file() and not _is_junk(data_file, root):
                        selected[data_file.relative_to(root).as_posix()] = data_file
    return sorted(selected.items())


def render_metadata(project: dict, readme: str | None, license_file: str | None) -> str:
    """Texto do ``METADATA`` (Metadata-Version 2.4) com a descrição longa a partir do README."""
    meta = project["project"]
    lines = ["Metadata-Version: 2.4", f"Name: {meta['name']}", f"Version: {meta['version']}"]
    if meta.get("description"):
        lines.append(f"Summary: {meta['description']}")
    authors = meta.get("authors", [])
    names = [item["name"] for item in authors if item.get("name")]
    emails = [f"{item.get('name', '')} <{item['email']}>".strip() for item in authors if item.get("email")]
    if names:
        lines.append(f"Author: {', '.join(names)}")
    if emails:
        lines.append(f"Author-email: {', '.join(emails)}")
    licence = meta.get("license")
    text = licence.get("text") if isinstance(licence, dict) else licence
    if text:
        lines.append(f"License: {text}")
    if meta.get("requires-python"):
        lines.append(f"Requires-Python: {meta['requires-python']}")
    if readme is not None:
        lines.append("Description-Content-Type: text/markdown")
    if license_file:
        lines.append(f"License-File: {license_file}")
    for extra, requirements in sorted(meta.get("optional-dependencies", {}).items()):
        lines.append(f"Provides-Extra: {extra}")
        lines.extend(f'Requires-Dist: {requirement}; extra == "{extra}"' for requirement in requirements)
    for requirement in meta.get("dependencies", []):
        lines.append(f"Requires-Dist: {requirement}")
    if license_file:
        lines.append("Dynamic: license-file")
    body = "\n" + readme if readme is not None else ""
    return "\n".join(lines) + "\n" + body


def _record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"{name},sha256={digest},{len(data)}"


def build_wheel(output_dir: Path, root: Path = ROOT) -> Path:
    """Grava ``<nome>-<versão>-py3-none-any.whl`` em ``output_dir`` e devolve o caminho."""
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    meta = project["project"]
    dist = normalize_name(meta["name"])
    version = meta["version"]
    dist_info = f"{dist}-{version}.dist-info"
    readme_name = meta.get("readme")
    readme = (root / readme_name).read_text(encoding="utf-8") if isinstance(readme_name, str) else None
    license_path = root / "LICENSE"
    license_bytes = license_path.read_bytes() if license_path.is_file() else None

    members: list[tuple[str, bytes]] = [(name, path.read_bytes()) for name, path in collect_package_files(root, project)]
    if not members:
        raise FileNotFoundError(f"Nenhum pacote encontrado em {root} (conferir [tool.setuptools.packages.find]).")
    metadata = render_metadata(project, readme, "LICENSE" if license_bytes is not None else None)
    wheel_text = f"Wheel-Version: 1.0\nGenerator: {GENERATOR}\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n"
    top_level = "\n".join(sorted({name.split("/", 1)[0] for name, _ in members})) + "\n"
    members += [
        (f"{dist_info}/METADATA", metadata.encode("utf-8")),
        (f"{dist_info}/WHEEL", wheel_text.encode("utf-8")),
        (f"{dist_info}/top_level.txt", top_level.encode("utf-8")),
    ]
    if license_bytes is not None:
        members.append((f"{dist_info}/licenses/LICENSE", license_bytes))
    record = "\n".join([*(_record_line(name, data) for name, data in members), f"{dist_info}/RECORD,,", ""])
    members.append((f"{dist_info}/RECORD", record.encode("utf-8")))

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"{dist}-{version}-py3-none-any.whl"
    temporary = target.with_name(target.name + ".tmp")
    date_time = _date_time()
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in members:
                info = zipfile.ZipInfo(name, date_time=date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = FILE_MODE
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--output-dir", type=Path, default=ROOT / "dist", help="Pasta do wheel (padrão: dist/).")
    args = parser.parse_args(argv)
    wheel = build_wheel(args.output_dir)
    print(f"built {wheel} ({wheel.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
