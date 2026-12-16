#!/usr/bin/env python3
"""Executa o Khronos glTF Validator em arquivos ou diretórios.

O preflight interno do Catalog Anchor é deliberadamente complementar a este
validador de conformidade; este comando não instala ferramentas externas.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Sequence

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from catalog_anchor.core.paths import find_executable  # noqa: E402

#: Tempo máximo por arquivo; um validador travado não pode bloquear a CLI indefinidamente.
VALIDATOR_TIMEOUT_S = 180


def report_path_for(output_dir: Path, path: Path, used: set[str]) -> Path:
    """Nome único do relatório por arquivo.

    ``a/x.glb`` e ``b/x.glb`` têm o mesmo ``name``: sem desambiguar, o relatório do segundo sobrescrevia o do
    primeiro e um PASS posterior podia apagar um FAIL. O sufixo é um hash estável do caminho (só nas colisões).
    """
    name = f"{path.name}.validation.json"
    if name in used:
        digest = hashlib.sha256(str(path).encode("utf-8", "surrogatepass")).hexdigest()[:10]
        name = f"{path.name}.{digest}.validation.json"
    used.add(name)
    return output_dir / name


def write_report(report_path: Path, report: dict) -> None:
    """Grava o relatório de forma atômica (um relatório parcial nunca fica no lugar do anterior)."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    temp = report_path.with_name(f".{report_path.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temp, report_path)
    finally:
        try:
            temp.unlink()
        except OSError:
            pass


def discover_files(values: Sequence[str]) -> list[Path]:
    files: set[Path] = set()
    for value in values:
        path = Path(value).expanduser().resolve()
        if path.is_file() and path.suffix.lower() in {".gltf", ".glb"}:
            files.add(path)
        elif path.is_dir():
            files.update(item.resolve() for item in path.rglob("*") if item.is_file() and item.suffix.lower() in {".gltf", ".glb"})
        else:
            raise FileNotFoundError(f"Caminho não encontrado ou extensão não suportada: {path}")
    return sorted(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", help="Arquivos .gltf/.glb ou diretórios")
    parser.add_argument("--validator", default=os.environ.get("GLTF_VALIDATOR_BIN", "gltf_validator"))
    parser.add_argument("--output-dir", type=Path, help="Pasta para relatórios JSON individuais")
    parser.add_argument("--include-referenced-resources", action="store_true", help="Solicita validação de recursos referenciados")
    parser.add_argument("--require", action="store_true", help="Falha quando o Khronos Validator não está instalado")
    args = parser.parse_args(argv)

    try:
        files = discover_files(args.paths)
        if not files:
            raise ValueError("Nenhum arquivo glTF/GLB encontrado.")
    except (OSError, ValueError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 2

    executable = find_executable(args.validator)  # ignora um binário de mesmo nome plantado no diretório atual
    if executable is None:
        print(f"SKIPPED: Khronos glTF Validator não encontrado ({args.validator}).", file=sys.stderr)
        return 2 if args.require else 0

    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)

    failures = 0
    used_reports: set[str] = set()
    for path in files:
        command = [executable, "-o"]
        if args.include_referenced_resources:
            command.append("-r")
        command.append(str(path))
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, check=False, timeout=VALIDATOR_TIMEOUT_S, stdin=subprocess.DEVNULL,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            if isinstance(exc, subprocess.TimeoutExpired):
                message = f"O validador excedeu {VALIDATOR_TIMEOUT_S}s e foi encerrado."
            else:
                message = f"Não foi possível executar o validador: {exc}"
            print(f"FAIL: {path}\n{message}", file=sys.stderr)
            failures += 1
            if args.output_dir:  # um relatório PASS antigo não pode sobreviver a uma execução que falhou
                write_report(report_path_for(args.output_dir, path, used_reports), {
                    "file": str(path), "command": command, "returncode": None, "stdout": "", "stderr": message,
                })
            continue
        stdout = completed.stdout.strip()
        stderr = completed.stderr.strip()
        report = {
            "file": str(path),
            "command": command,
            "returncode": completed.returncode,
            "stdout": stdout,
            "stderr": stderr,
        }
        if args.output_dir:
            write_report(report_path_for(args.output_dir, path, used_reports), report)
        label = "PASS" if completed.returncode == 0 else "FAIL"
        print(f"{label}: {path}")
        if stdout:
            print(stdout)
        if stderr:
            print(stderr, file=sys.stderr)
        failures += completed.returncode != 0
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
