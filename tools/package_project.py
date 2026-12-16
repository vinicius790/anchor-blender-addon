#!/usr/bin/env python3
"""Cria um ZIP reprodutível do repositório, sem caches ou artefatos temporários."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", "build", "dist", "node_modules",
}
EXCLUDED_FILES = {".coverage", "*.pyc", "*.pyo", "*.egg-info"}
#: Nomes que costumam guardar segredos; um ZIP de transferência/publicação nunca deve levá-los (padrões ``fnmatch``).
SECRET_FILE_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.jks", "*.keystore", "id_rsa*", "id_dsa*", "id_ecdsa*",
    "id_ed25519*", "credentials.json", "*.credentials", ".netrc", "_netrc", ".npmrc", ".pypirc", "secrets.*",
)
EXCLUDED_ROOT_ZIPS = {"Catalog-Anchor-1.2.0.zip"}


def include(path: Path, *, include_git: bool = False) -> bool:
    relative = path.relative_to(ROOT)
    parts = relative.parts
    excluded_dirs = EXCLUDED_DIRS - ({".git"} if include_git else set())
    if path.is_symlink() or any(part in excluded_dirs or part.endswith(".egg-info") for part in parts):
        return False
    if path.name.endswith((".pyc", ".pyo")) or path.name in EXCLUDED_FILES:
        return False
    lowered = path.name.lower()
    if any(fnmatch.fnmatchcase(lowered, pattern) for pattern in SECRET_FILE_PATTERNS) and not (
        # chaves *públicas* de verificação de assinatura são parte legítima do projeto
        lowered.endswith(".pub")
    ):
        return False
    if len(parts) == 1 and path.name in EXCLUDED_ROOT_ZIPS:
        return False
    return path.is_file()


def build(output: Path, *, include_git: bool = False) -> tuple[Path, str, int]:
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    files = sorted(path for path in ROOT.rglob("*") if include(path, include_git=include_git) and path.resolve() != output and path.resolve() != temporary)
    try:
        return _build_archive(output, temporary, files, include_git=include_git)
    finally:
        # Falha no meio (disco cheio, arquivo que sumiu): o temporário parcial nunca fica ao lado do pacote bom.
        try:
            temporary.unlink()
        except OSError:
            pass


def _build_archive(output: Path, temporary: Path, files: list[Path], *, include_git: bool) -> tuple[Path, str, int]:
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        if include_git:
            git_dir = ROOT / ".git"
            if git_dir.is_dir():
                # Git needs empty directories such as refs/heads and objects/pack
                # to survive extraction; a ZIP otherwise stores files only.
                for directory in sorted(path for path in git_dir.rglob("*") if path.is_dir()):
                    relative = directory.relative_to(ROOT)
                    arcname = (Path(ROOT.name) / relative).as_posix().rstrip("/") + "/"
                    info = zipfile.ZipInfo(arcname, date_time=(2026, 12, 7, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_STORED
                    info.external_attr = ((0o40755 & 0xFFFF) << 16) | 0x10
                    archive.writestr(info, b"")
        for path in files:
            relative = path.relative_to(ROOT)
            arcname = Path(ROOT.name) / relative
            info = zipfile.ZipInfo(arcname.as_posix(), date_time=(2026, 12, 7, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 & 0xFFFF) << 16
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    # Verifica o temporário ANTES de substituir: um ZIP corrompido nunca pode sobrescrever o pacote anterior (bom).
    with zipfile.ZipFile(temporary) as archive:
        count = len(archive.namelist())
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"ZIP corrompido no membro {bad}")
    digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
    temporary.replace(output)
    return output, digest, count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "Catalog-Anchor-1.2.0.zip")
    parser.add_argument("--checksum-file", type=Path, default=ROOT.parent / "Catalog-Anchor-1.2.0-SHA256SUMS.txt")
    parser.add_argument("--include-git", action="store_true", help="Inclui os metadados .git no ZIP de transferência.")
    args = parser.parse_args()
    output, digest, count = build(args.output, include_git=args.include_git)
    checksum = args.checksum_file.expanduser().resolve()
    checksum_temp = checksum.with_name(f".{checksum.name}.tmp")
    checksum_temp.write_text(f"{digest}  {output.name}\n", encoding="utf-8")
    os.replace(checksum_temp, checksum)
    print(f"Projeto: {output}\nArquivos: {count}\nBytes: {output.stat().st_size}\nSHA-256: {digest}\nChecksum: {checksum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
