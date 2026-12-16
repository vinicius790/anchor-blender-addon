#!/usr/bin/env python3
"""Checksums SHA-256 e assinatura OpenPGP destacada para os artefatos de release do Catalog Anchor.

Propósito
    Implementa a parte de assinatura do item P5-2 do plano. A ferramenta:

    - **gera** o ``SHA256SUMS.txt`` (formato GNU, compatível com ``sha256sum -c``) para ZIP/WHL/SBOM;
    - **verifica** um ``SHA256SUMS.txt`` existente, recalculando cada hash e recusando nomes que saiam do
      diretório do arquivo (``..``, caminhos absolutos, nomes de unidade do Windows);
    - **assina** um arquivo com OpenPGP destacado (``<arquivo>.asc``) usando **a chave que você fornecer**
      (``--key-id``) e o ``gpg`` instalado; a senha e o ``gpg-agent`` ficam com o ``gpg``;
    - **verifica** a assinatura destacada reaproveitando :func:`check_release.verify_detached_signature`.

Limites
    - Nunca cria, importa, exporta nem apaga chaves (não há ``--gen-key``, ``--import`` ou ``--passphrase``).
    - Não acessa a rede. O ``gpg`` é chamado sem shell, com argumentos em lista e timeout.
    - Sem ``gpg`` no PATH (ou sem ``--gpg``) os subcomandos de assinatura/verificação saem com código 4 e uma
      mensagem acionável; os checksums continuam funcionando, pois são puro Python.
    - A assinatura só prova o que foi assinado com aquela chave; confirme a impressão digital publicada pelo
      mantenedor (``--trusted-fingerprint``) antes de confiar nela.

Subcomandos
    checksums         gera SHA256SUMS para artefatos (padrão: ``release/*.zip``, ``*.whl`` e ``*.cdx.json``)
    verify-checksums  confere os hashes listados em um SHA256SUMS
    sign              gera ``<arquivo>.asc`` com a chave informada em ``--key-id``
    verify            verifica ``<arquivo>.asc`` ao lado do arquivo

Códigos de saída
    0  tudo conferido / assinado;
    1  hash divergente, assinatura inválida/não confiável ou nome inseguro;
    2  uso inválido da linha de comando;
    3  falha de E/S;
    4  ``gpg`` ausente ou não executável (somente assinatura/verificação de assinatura).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import subprocess
import sys
from types import ModuleType
from typing import Callable, Sequence

TOOL_NAME = "catalog-anchor-sign-release"
TOOL_VERSION = "1.0.0"

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RELEASE_DIR = ROOT / "release"
CHECKSUM_NAME = "SHA256SUMS.txt"
SIGNATURE_SUFFIX = ".asc"
DEFAULT_GPG_TIMEOUT_S = 120.0
RELEASE_SUFFIXES = (".zip", ".whl", ".cdx.json")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_IO_ERROR = 3
EXIT_GPG_UNAVAILABLE = 4

FINGERPRINT_RE = re.compile(r"^[0-9A-Fa-f]{8,40}$")
USER_ID_RE = re.compile(r"^[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")

GpgRunner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


def _load_sibling(name: str) -> ModuleType:
    """Carrega ``tools/<name>.py`` pelo caminho (funciona com ``python -I`` e fora de ``sys.path``)."""
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - ambiente de importação quebrado
        raise ImportError(f"Não foi possível carregar {path.name}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


cr = _load_sibling("check_release")


class SigningError(Exception):
    """Erro acionável da ferramenta (uso, chave, gpg ausente ou falha do gpg)."""

    def __init__(self, message: str, exit_code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class ChecksumProblem:
    """Um problema encontrado ao verificar um SHA256SUMS."""

    name: str
    status: str  # "mismatch", "missing", "unsafe"
    detail: str


@dataclass
class ChecksumReport:
    """Resultado de :func:`verify_checksum_file`."""

    checksum_file: str
    checked: int = 0
    problems: list[ChecksumProblem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """``True`` quando todas as entradas conferem."""
        return not self.problems

    def to_dict(self) -> dict[str, object]:
        """Serializa o relatório para ``--json``."""
        return {
            "tool": TOOL_NAME,
            "checksum_file": self.checksum_file,
            "checked": self.checked,
            "ok": self.ok,
            "problems": [problem.__dict__ for problem in self.problems],
        }


def normalize_key_id(value: str) -> str:
    """Valida a chave informada pelo usuário (impressão digital ou e-mail de UID) e a normaliza.

    Raises:
        SigningError: Valor vazio, com espaços/opções inesperadas ou em formato não reconhecido.
    """
    text = str(value or "").strip()
    if not text:
        raise SigningError(
            "--key-id é obrigatório para assinar. Este script não cria chaves: informe a impressão digital "
            "(40 caracteres hex) ou o e-mail do UID de uma chave que já esteja no seu chaveiro gpg."
        )
    compact = re.sub(r"\s+", "", text)
    if FINGERPRINT_RE.fullmatch(compact):
        return compact.upper()
    if USER_ID_RE.fullmatch(text):
        return text
    raise SigningError(f"--key-id {text!r} não é uma impressão digital hex nem um e-mail de UID válido.")


def normalize_fingerprint(value: str) -> str:
    """Normaliza uma impressão digital para comparação (sem espaços, maiúscula)."""
    return re.sub(r"\s+", "", str(value)).upper()


def locate_gpg(explicit: str | None = None) -> str:
    """Retorna o caminho do ``gpg`` a usar.

    Raises:
        SigningError: ``--gpg`` aponta para algo que não é arquivo, ou nenhum ``gpg``/``gpg2`` foi encontrado
            fora do diretório atual (código 4).
    """
    if explicit:
        candidate = Path(explicit)
        if not candidate.is_file():
            raise SigningError(f"--gpg aponta para um arquivo inexistente: {candidate.name}.", EXIT_GPG_UNAVAILABLE)
        return str(candidate)
    found = cr._which_outside_cwd("gpg") or cr._which_outside_cwd("gpg2")
    if not found:
        raise SigningError(
            "gpg não encontrado no PATH. Instale o GnuPG (ou informe o executável com --gpg) para assinar e "
            "verificar assinaturas; os checksums SHA-256 não dependem dele.",
            EXIT_GPG_UNAVAILABLE,
        )
    return found


def _default_gpg_runner(command: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Executa o gpg sem shell, sem stdin interativo e com timeout."""
    return subprocess.run(
        list(command), capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL,
        env=dict(os.environ, LC_ALL="C", LANG="C"), encoding="utf-8", errors="replace",
    )


def is_safe_checksum_name(name: str) -> bool:
    """``True`` quando o nome listado fica dentro do diretório do SHA256SUMS (sem ``..`` nem caminho absoluto)."""
    if not name or "\x00" in name or name.startswith(("/", "\\")):
        return False
    if PureWindowsPath(name).drive or PureWindowsPath(name).is_absolute():
        return False
    parts = PurePosixPath(name.replace("\\", "/")).parts
    return bool(parts) and ".." not in parts


def verify_checksum_file(checksum_file: Path) -> ChecksumReport:
    """Recalcula o SHA-256 de cada entrada de um SHA256SUMS (caminhos relativos ao próprio arquivo).

    Raises:
        SigningError: Arquivo ilegível ou malformado (código 3 ou 1, conforme o caso).
    """
    path = Path(checksum_file)
    try:
        entries = cr.parse_checksum_file(path)
    except cr.ChecksumFileError as exc:
        raise SigningError(str(exc), EXIT_FAILED) from exc
    report = ChecksumReport(checksum_file=path.name)
    base = path.parent.resolve(strict=False)
    for name, expected in sorted(entries.items()):
        if not is_safe_checksum_name(name):
            report.problems.append(ChecksumProblem(name, "unsafe", "nome fora do diretório do SHA256SUMS."))
            continue
        target = (base / name).resolve(strict=False)
        try:
            target.relative_to(base)
        except ValueError:
            report.problems.append(ChecksumProblem(name, "unsafe", "o caminho resolvido escapa do diretório."))
            continue
        if not target.is_file():
            report.problems.append(ChecksumProblem(name, "missing", "arquivo listado não existe."))
            continue
        try:
            actual = cr.sha256_file(target)
        except OSError as exc:
            raise SigningError(f"Falha ao ler {name}: {exc.strerror or exc}.", EXIT_IO_ERROR) from exc
        report.checked += 1
        if actual != expected:
            report.problems.append(ChecksumProblem(
                name, "mismatch", f"SHA-256 {actual[:16]}… difere do registrado {expected[:16]}…."))
    return report


def write_checksums(artifacts: Sequence[Path], destination: Path) -> Path:
    """Grava o SHA256SUMS para ``artifacts`` (nomes relativos a ``destination``), de forma atômica.

    Raises:
        SigningError: Algum artefato não existe ou não pode ser lido (código 3 ou 2).
    """
    missing = [item for item in artifacts if not Path(item).is_file()]
    if missing or not artifacts:
        names = ", ".join(Path(item).name for item in missing) or "nenhum arquivo"
        raise SigningError(f"Artefato(s) para checksum não encontrado(s): {names}.", EXIT_USAGE)
    try:
        return cr.write_checksum_file(list(artifacts), destination)
    except OSError as exc:
        raise SigningError(f"Falha ao gravar {destination.name}: {exc.strerror or exc}.", EXIT_IO_ERROR) from exc


def sign_file(
    target: Path,
    key_id: str,
    *,
    gpg_binary: str,
    timeout_s: float = DEFAULT_GPG_TIMEOUT_S,
    runner: GpgRunner | None = None,
) -> Path:
    """Gera ``<target>.asc`` (OpenPGP destacado, ASCII) com a chave ``key_id``.

    O ``gpg`` escreve primeiro em um temporário ao lado; só substitui o ``.asc`` se o comando terminar com
    sucesso, de modo que uma assinatura antiga nunca fica pela metade.

    Raises:
        SigningError: Chave inexistente no chaveiro, senha não disponível sem interação, timeout ou erro de E/S.
    """
    source = Path(target)
    if not source.is_file():
        raise SigningError(f"Arquivo a assinar não encontrado: {source.name}.", EXIT_USAGE)
    signature = source.with_name(source.name + SIGNATURE_SUFFIX)
    temporary = source.with_name(source.name + SIGNATURE_SUFFIX + ".tmp")
    command = [
        gpg_binary, "--batch", "--no-tty", "--yes", "--armor", "--detach-sign",
        "--local-user", key_id, "--output", str(temporary), "--", str(source),
    ]
    try:
        completed = (runner or _default_gpg_runner)(command, timeout_s)
    except subprocess.TimeoutExpired as exc:
        temporary.unlink(missing_ok=True)
        raise SigningError(f"gpg excedeu {timeout_s:.0f}s; verifique o gpg-agent e a senha da chave.", EXIT_FAILED) from exc
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise SigningError(f"Falha ao executar gpg: {exc.strerror or exc}.", EXIT_GPG_UNAVAILABLE) from exc
    if completed.returncode != 0 or not temporary.is_file():
        temporary.unlink(missing_ok=True)
        hint = "a chave não está no chaveiro ou não é de assinatura" if "No secret key" in (completed.stderr or "") \
            else "confira a chave, a senha e o gpg-agent"
        raise SigningError(f"gpg não assinou {source.name} (código {completed.returncode}); {hint}.", EXIT_FAILED)
    os.replace(temporary, signature)
    return signature


def verify_signature(
    target: Path,
    *,
    gpg_binary: str | None = None,
    trusted_fingerprints: Sequence[str] = (),
    timeout_s: float = DEFAULT_GPG_TIMEOUT_S,
    runner: GpgRunner | None = None,
) -> cr.SignatureResult:
    """Verifica ``<target>.asc`` ao lado do arquivo (delegando a :func:`check_release.verify_detached_signature`).

    Raises:
        SigningError: Quando o gpg não está disponível (código 4), para que a CLI não confunda com "inválida".
    """
    executable = locate_gpg(gpg_binary)
    return cr.verify_detached_signature(
        Path(target),
        gpg_binary=executable,
        trusted_fingerprints=[normalize_fingerprint(item) for item in trusted_fingerprints],
        timeout_s=timeout_s,
        runner=runner,
    )


# =============================================================================
# CLI
# =============================================================================


def _emit(payload: dict[str, object], as_json: bool, text: str) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(text)


def _cmd_checksums(args: argparse.Namespace) -> int:
    inputs = list(args.paths) or [DEFAULT_RELEASE_DIR]
    artifacts = [item for item in cr.discover_artifacts(inputs)
                 if Path(item).name.lower().endswith(RELEASE_SUFFIXES) and Path(item).name != CHECKSUM_NAME]
    destination = args.output or (Path(inputs[0]) / CHECKSUM_NAME if Path(inputs[0]).is_dir()
                                  else Path(inputs[0]).parent / CHECKSUM_NAME)
    write_checksums(artifacts, destination)
    _emit({"output": destination.name, "entries": len(artifacts), "ok": True}, args.json,
          f"SHA256SUMS gravado em {destination.name} ({len(artifacts)} arquivo(s)).")
    return EXIT_OK


def _cmd_verify_checksums(args: argparse.Namespace) -> int:
    report = verify_checksum_file(args.checksum_file)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        for problem in report.problems:
            print(f"- {problem.status}: {problem.name}: {problem.detail}", file=sys.stderr)
        print(f"{report.checked} arquivo(s) conferido(s); " + ("todos os hashes conferem." if report.ok
                                                             else f"{len(report.problems)} problema(s)."))
    return EXIT_OK if report.ok else EXIT_FAILED


def _cmd_sign(args: argparse.Namespace) -> int:
    key_id = normalize_key_id(args.key_id)
    gpg_binary = locate_gpg(args.gpg)
    signature = sign_file(args.file, key_id, gpg_binary=gpg_binary, timeout_s=args.timeout)
    _emit({"signature": signature.name, "key_id": key_id, "ok": True}, args.json,
          f"Assinatura gravada em {signature.name} (chave informada por --key-id).")
    return EXIT_OK


def _cmd_verify(args: argparse.Namespace) -> int:
    result = verify_signature(args.file, gpg_binary=args.gpg, trusted_fingerprints=args.trusted_fingerprint,
                              timeout_s=args.timeout)
    ok = result.status == "verified"
    if args.json:
        print(json.dumps({"file": Path(args.file).name, **result.to_dict(), "ok": ok},
                         indent=2, ensure_ascii=False))
    else:
        print(f"{Path(args.file).name}: {result.status} — {result.detail}")
    return EXIT_OK if ok else EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser da CLI."""
    parser = argparse.ArgumentParser(
        prog="sign_release.py",
        description="Gera e verifica SHA256SUMS e assinaturas OpenPGP destacadas dos artefatos de release.",
        epilog="Códigos de saída: 0 ok; 1 falha de verificação; 2 uso inválido; 3 E/S; 4 gpg indisponível.",
    )
    parser.add_argument("--json", action="store_true", help="Saída em JSON no stdout.")
    sub = parser.add_subparsers(dest="command", required=True)

    checksums = sub.add_parser("checksums", help="Gera SHA256SUMS.txt para os artefatos.")
    checksums.add_argument("paths", nargs="*", type=Path, help="Arquivos ou diretórios (padrão: release/).")
    checksums.add_argument("--output", "-o", type=Path, help="SHA256SUMS de saída (padrão: junto ao diretório).")
    checksums.set_defaults(handler=_cmd_checksums)

    verify_sums = sub.add_parser("verify-checksums", help="Confere os hashes de um SHA256SUMS.txt.")
    verify_sums.add_argument("checksum_file", type=Path)
    verify_sums.set_defaults(handler=_cmd_verify_checksums)

    sign = sub.add_parser("sign", help="Gera <arquivo>.asc com a chave informada (não cria chaves).")
    sign.add_argument("file", type=Path)
    sign.add_argument("--key-id", required=True, help="Impressão digital (hex) ou e-mail do UID da sua chave.")
    sign.add_argument("--gpg", help="Executável gpg (padrão: gpg/gpg2 no PATH).")
    sign.add_argument("--timeout", type=float, default=DEFAULT_GPG_TIMEOUT_S)
    sign.set_defaults(handler=_cmd_sign)

    verify = sub.add_parser("verify", help="Verifica <arquivo>.asc ao lado do arquivo.")
    verify.add_argument("file", type=Path)
    verify.add_argument("--gpg", help="Executável gpg (padrão: gpg/gpg2 no PATH).")
    verify.add_argument("--trusted-fingerprint", action="append", default=[],
                        help="Impressão digital aceita (pode repetir). Sem ela, vale qualquer chave do chaveiro.")
    verify.add_argument("--timeout", type=float, default=DEFAULT_GPG_TIMEOUT_S)
    verify.set_defaults(handler=_cmd_verify)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI (códigos de saída no docstring do módulo)."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except SigningError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"Falha de E/S: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR


__all__ = [
    "ChecksumProblem", "ChecksumReport", "EXIT_FAILED", "EXIT_GPG_UNAVAILABLE", "EXIT_IO_ERROR", "EXIT_OK",
    "EXIT_USAGE", "SigningError", "build_parser", "is_safe_checksum_name", "locate_gpg", "main",
    "normalize_fingerprint", "normalize_key_id", "sign_file", "verify_checksum_file", "verify_signature",
    "write_checksums",
]


if __name__ == "__main__":
    raise SystemExit(main())
