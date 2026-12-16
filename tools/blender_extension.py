#!/usr/bin/env python3
"""Validate/build the extension with Blender's official command-line interface.

``build`` usa somente ``--output-filepath``: o Blender recusa (``FATAL_ERROR: Both output directory &
output filepath set``) a combinação com ``--output-dir``. O nome padrão do pacote segue a versão do
``blender_manifest.toml``.

Localização do Blender (P1-3), na ordem de precedência:

1. ``--blender <caminho>`` (explícito: se não existir, falha em vez de procurar outro);
2. variável ``BLENDER_EXE`` (``BLENDER_BIN`` é aceita por compatibilidade);
3. ``blender`` no ``PATH``;
4. instalações padrão: biblioteca Steam (incluindo as bibliotecas listadas em ``libraryfolders.vdf``)
   e ``Blender Foundation`` no Windows, ``Blender.app`` no macOS.

``locate_blender`` devolve também a *origem* do achado, para que relatórios e a CI registrem de onde veio o binário.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
ADDON_SOURCE = ROOT / "catalog_anchor"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from catalog_anchor.core.paths import find_executable  # noqa: E402

#: Variáveis de ambiente que apontam para o executável do Blender, em ordem de precedência.
BLENDER_ENV_VARS: tuple[str, ...] = ("BLENDER_EXE", "BLENDER_BIN")
_VDF_PATH_RE = re.compile(r'"path"\s+"((?:[^"\\]|\\.)*)"')
_VERSION_DIR_RE = re.compile(r"Blender\s+(\d+(?:\.\d+)*)")


class BlenderNotFoundError(FileNotFoundError):
    """Nenhum executável do Blender foi encontrado; a mensagem diz onde procurou e como informar o caminho."""


@dataclass(frozen=True)
class BlenderLocation:
    """Executável localizado e de onde veio a indicação (``--blender``, ``BLENDER_EXE``, ``PATH``, Steam...)."""

    path: str
    source: str


def default_output(source: Path = ADDON_SOURCE) -> Path:
    """``dist/catalog_anchor-<versão>-official.zip`` com a versão do manifesto de ``source``."""
    version = tomllib.loads((source / "blender_manifest.toml").read_text(encoding="utf-8"))["version"]
    return ROOT / "dist" / f"catalog_anchor-{version}-official.zip"


def blender_command(executable: str | Path) -> str:
    """Resolve um executável **informado explicitamente** (nunca procura em outros lugares).

    Raises:
        BlenderNotFoundError: O caminho/nome não existe no ``PATH`` nem como arquivo.
    """
    candidate = str(executable)
    # ``find_executable`` ignora um ``blender.exe`` plantado no diretório atual (o Windows o procura primeiro).
    resolved = find_executable(candidate)
    if resolved:
        return resolved
    raise BlenderNotFoundError(
        f"Blender não encontrado: {candidate!r}. Instale o Blender ou informe --blender /caminho/para/blender."
    )


def _steam_roots(environ: Mapping[str, str], platform: str) -> list[Path]:
    """Diretórios de instalação do Steam conhecidos nesta plataforma."""
    home = Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())
    if platform.startswith("win"):
        roots = [environ.get("ProgramFiles(x86)"), environ.get("ProgramFiles")]
        return [Path(root) / "Steam" for root in roots if root]
    if platform == "darwin":
        return [home / "Library" / "Application Support" / "Steam"]
    return [home / ".steam" / "steam", home / ".local" / "share" / "Steam"]


def _steam_library_roots(steam_root: Path) -> list[Path]:
    """Bibliotecas do Steam: a instalação principal mais as listadas em ``steamapps/libraryfolders.vdf``."""
    libraries = [steam_root]
    manifest = steam_root / "steamapps" / "libraryfolders.vdf"
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return libraries
    for match in _VDF_PATH_RE.finditer(text):
        libraries.append(Path(match.group(1).replace("\\\\", "\\")))
    return libraries


def _version_key(path: Path) -> tuple[int, ...]:
    found = _VERSION_DIR_RE.search(path.parent.name)
    return tuple(int(part) for part in found.group(1).split(".")) if found else (0,)


def default_install_candidates(environ: Mapping[str, str] | None = None, platform: str | None = None) -> list[tuple[str, Path]]:
    """Caminhos de instalação padrão como ``(origem, caminho)``, na ordem em que devem ser testados.

    Não verifica existência; quem chama decide. ``environ`` e ``platform`` são injetáveis em testes.
    """
    env = os.environ if environ is None else environ
    name = platform or sys.platform
    candidates: list[tuple[str, Path]] = []
    if name.startswith("win"):
        executable = "blender.exe"
        for root in _steam_roots(env, name):
            for library in _steam_library_roots(root):
                candidates.append(("biblioteca Steam", library / "steamapps" / "common" / "Blender" / executable))
        program_files = env.get("ProgramFiles")
        if program_files:
            foundation = Path(program_files) / "Blender Foundation"
            versions = sorted(foundation.glob("Blender */blender.exe"), key=_version_key, reverse=True) if foundation.is_dir() else []
            candidates.extend(("Blender Foundation", path) for path in versions)
    elif name == "darwin":
        candidates.append(("Blender.app", Path("/Applications/Blender.app/Contents/MacOS/Blender")))
        for root in _steam_roots(env, name):
            for library in _steam_library_roots(root):
                candidates.append(("biblioteca Steam", library / "steamapps" / "common" / "Blender" / "Blender.app" / "Contents" / "MacOS" / "Blender"))
    else:
        for root in _steam_roots(env, name):
            for library in _steam_library_roots(root):
                candidates.append(("biblioteca Steam", library / "steamapps" / "common" / "Blender" / "blender"))
    return candidates


def locate_blender(
    explicit: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> BlenderLocation:
    """Localiza o executável do Blender (ordem de precedência no docstring do módulo).

    Args:
        explicit: Caminho informado pelo usuário (``--blender``); quando dado, é o único critério.
        environ: Ambiente injetável (padrão ``os.environ``).
        platform: Plataforma injetável (padrão ``sys.platform``).

    Raises:
        BlenderNotFoundError: Nada foi encontrado ou a variável/argumento aponta para um arquivo inexistente.
    """
    env = os.environ if environ is None else environ
    if explicit and explicit.strip():
        resolved = find_executable(explicit.strip())
        if resolved is None:
            raise BlenderNotFoundError(f"Blender não encontrado: {explicit!r} (argumento --blender).")
        return BlenderLocation(resolved, "argumento --blender")
    for variable in BLENDER_ENV_VARS:
        value = env.get(variable, "").strip()
        if value:
            resolved = find_executable(value)
            if resolved is None:
                raise BlenderNotFoundError(f"{variable} aponta para um arquivo inexistente: {value!r}.")
            return BlenderLocation(resolved, variable)
    on_path = find_executable("blender")
    if on_path:
        return BlenderLocation(on_path, "PATH")
    searched: list[str] = []
    for source, candidate in default_install_candidates(env, platform):
        searched.append(str(candidate))
        if candidate.is_file():
            return BlenderLocation(str(candidate.resolve()), source)
    tried = "; ".join(searched[:6]) if searched else "nenhum local padrão nesta plataforma"
    raise BlenderNotFoundError(
        "Blender não encontrado. Defina BLENDER_EXE=/caminho/para/blender, informe --blender ou coloque-o no PATH. "
        f"Locais verificados: {tried}."
    )


def validate_command(blender: str, source: Path = ADDON_SOURCE) -> list[str]:
    return [blender, "--command", "extension", "validate", str(source.resolve())]


def build_command(blender: str, source: Path, output: Path) -> list[str]:
    output = output.expanduser().resolve()
    return [
        blender,
        "--command",
        "extension",
        "build",
        "--source-dir",
        str(source.resolve()),
        "--output-filepath",
        str(output),
    ]


#: Tempo máximo de um comando do Blender (validar/construir a extensão leva segundos; isto só evita travar a CI).
COMMAND_TIMEOUT_S = 1800


def run(command: list[str], *, dry_run: bool = False) -> None:
    print("$ " + subprocess.list2cmdline(command))
    if not dry_run:
        subprocess.run(command, cwd=ROOT, check=True, timeout=COMMAND_TIMEOUT_S, stdin=subprocess.DEVNULL)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("validate", "build", "all"))
    parser.add_argument(
        "--blender",
        default=None,
        help="Executável Blender. Sem esta opção: BLENDER_EXE, depois o PATH e as instalações padrão (Steam, Blender Foundation).",
    )
    parser.add_argument("--source", type=Path, default=ADDON_SOURCE)
    parser.add_argument("--output", type=Path, default=None, help="ZIP de saída (padrão: dist/catalog_anchor-<versão>-official.zip)")
    parser.add_argument("--dry-run", action="store_true", help="Mostra os comandos sem executá-los")
    args = parser.parse_args(argv)

    try:
        blender = blender_command(args.blender) if args.blender else locate_blender().path
        source = args.source.expanduser().resolve()
        if not (source / "blender_manifest.toml").is_file():
            raise FileNotFoundError(f"Manifesto Blender ausente em: {source}")
        if args.action in {"validate", "all"}:
            run(validate_command(blender, source), dry_run=args.dry_run)
        requested_output = args.output if args.output is not None else default_output(source)
        if args.action in {"build", "all"}:
            output = requested_output.expanduser().resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            run(build_command(blender, source, output), dry_run=args.dry_run)
        if not args.dry_run and args.action in {"build", "all"} and not requested_output.expanduser().resolve().is_file():
            raise RuntimeError(f"Blender encerrou sem criar o pacote esperado: {requested_output}")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:  # inclui CalledProcessError e TimeoutExpired
        print(f"ERRO: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
