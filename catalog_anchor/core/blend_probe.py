"""Sondagem de arquivos ``.blend`` malformados em subprocesso do Blender, com timeout (item P8-5).

Um ``.blend`` vindo de fora pode travar, derrubar ou corromper o Blender que o abriu. Por isso a leitura
acontece num processo separado, em modo ``--background --factory-startup``, com limite de tempo, e o resultado
volta por um arquivo JSON escrito pelo worker (``adapters/blender/blend_probe_worker.py``).

Este módulo é **puro Python** (não importa ``bpy``): ele monta o comando, aplica as checagens baratas antes de
iniciar o Blender (extensão, tamanho e cabeçalho), executa o subprocesso com um executor injetável, interpreta o
resultado e classifica a falha. Nada aqui altera a cena aberta no Blender do usuário.

Estados (``BlendProbeResult.status``)
    ``ok``                 arquivo abre e os datablocks foram contados;
    ``malformed``          cabeçalho inválido ou o Blender recusou o arquivo;
    ``timeout``            o subprocesso excedeu o limite (foi encerrado);
    ``crashed``            o Blender terminou por sinal/exceção do sistema sem gravar resultado;
    ``worker_error``       o worker não gravou um resultado válido (saída inesperada ou esquema diferente);
    ``invalid_input``      caminho inexistente, não é arquivo ou a extensão não é de ``.blend``;
    ``too_large``          arquivo acima de ``max_bytes`` (recusado sem abrir);
    ``blender_not_found``  o executável do Blender informado não existe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

SCHEMA = "catalog_anchor.blend_probe/v1"
WORKER_RELATIVE_PATH = ("adapters", "blender", "blend_probe_worker.py")
BLEND_SUFFIXES = (".blend", ".blend1", ".blend2")
#: Cabeçalho de ``.blend`` sem compressão (``BLENDER`` + ponteiros de 32/64 bits) e os formatos comprimidos.
BLEND_MAGICS = (b"BLENDER", b"\x1f\x8b", b"\x28\xb5\x2f\xfd")
HEADER_BYTES = 12
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024 * 1024
STDERR_TAIL_LINES = 12
REASON_MAX_CHARS = 300

STATUS_OK = "ok"
STATUS_MALFORMED = "malformed"
STATUS_TIMEOUT = "timeout"
STATUS_CRASHED = "crashed"
STATUS_WORKER_ERROR = "worker_error"
STATUS_INVALID_INPUT = "invalid_input"
STATUS_TOO_LARGE = "too_large"
STATUS_BLENDER_NOT_FOUND = "blender_not_found"
STATUSES = frozenset({
    STATUS_OK, STATUS_MALFORMED, STATUS_TIMEOUT, STATUS_CRASHED, STATUS_WORKER_ERROR,
    STATUS_INVALID_INPUT, STATUS_TOO_LARGE, STATUS_BLENDER_NOT_FOUND,
})

#: Códigos de saída de falha fatal no Windows (``0xC0000005`` e similares, sem sinal) e sinais POSIX.
_WINDOWS_CRASH_CODES = frozenset(range(0xC0000000, 0xC0010000))
_ABSOLUTE_PATH = re.compile(r"(?<!\w)(?:[A-Za-z]:[\\/]|/)[^'\"\s]*")

Runner = Callable[[Sequence[str], float, Mapping[str, str]], "subprocess.CompletedProcess[str]"]


class BlendProbeError(ValueError):
    """Erro de uso da sondagem (argumentos inválidos), com mensagem acionável."""


@dataclass(frozen=True)
class BlendProbeResult:
    """Resultado da sondagem de um ``.blend``. Nunca contém o caminho absoluto do arquivo."""

    status: str
    blend_name: str
    blender_version: str | None = None
    counts: Mapping[str, int] = field(default_factory=dict)
    reason: str = ""
    returncode: int | None = None
    duration_s: float = 0.0
    stderr_tail: str = ""

    @property
    def ok(self) -> bool:
        """``True`` quando o arquivo abriu e os datablocks foram contados."""
        return self.status == STATUS_OK

    def to_dict(self) -> dict[str, Any]:
        """Serialização estável para relatórios e para ``--json``."""
        return {
            "schema": SCHEMA,
            "status": self.status,
            "blend": self.blend_name,
            "blender_version": self.blender_version,
            "counts": dict(sorted(self.counts.items())),
            "reason": self.reason,
            "returncode": self.returncode,
            "duration_s": round(self.duration_s, 3),
            "stderr_tail": self.stderr_tail,
        }


def worker_path() -> Path:
    """Caminho do worker que roda dentro do Blender (``adapters/blender/blend_probe_worker.py``)."""
    return Path(__file__).resolve().parent.parent.joinpath(*WORKER_RELATIVE_PATH)


def sanitize_text(text: str, *paths: str | Path) -> str:
    """Mascara caminhos do sistema de arquivos e controles em um texto vindo do Blender.

    Cada caminho informado é trocado por ``<arquivo>`` em três grafias (nativa, barras ``/`` e barras duplicadas);
    os caminhos absolutos que sobrarem viram ``<caminho>``. O resultado tem no máximo ``REASON_MAX_CHARS``.
    """
    cleaned = text or ""
    for raw in paths:
        value = str(raw)
        for variant in {value, value.replace("\\", "/"), value.replace("\\", "\\\\")}:
            cleaned = cleaned.replace(variant, "<arquivo>")
    cleaned = _ABSOLUTE_PATH.sub("<caminho>", cleaned)
    cleaned = "".join(char if char.isprintable() or char == " " else " " for char in cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:REASON_MAX_CHARS]


def check_header(path: Path) -> str | None:
    """Confere o cabeçalho sem abrir o arquivo com o Blender.

    Returns:
        ``None`` se o cabeçalho é de ``.blend`` (comprimido ou não); senão, o motivo em texto.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEADER_BYTES)
    except OSError as exc:
        return f"não foi possível ler o cabeçalho ({exc.strerror or type(exc).__name__})."
    if not head:
        return "arquivo vazio."
    if any(head.startswith(magic) for magic in BLEND_MAGICS):
        return None
    return "cabeçalho não é de .blend (esperado 'BLENDER' ou formato comprimido suportado)."


def build_command(blender: str | Path, blend: str | Path, output: str | Path, *,
                  worker: str | Path | None = None) -> list[str]:
    """Monta o comando do subprocesso como lista (sem shell).

    O ``--`` separa as opções do Blender dos argumentos do worker: ``<arquivo.blend> <saida.json>``.
    """
    return [
        str(blender), "--background", "--factory-startup", "--python-exit-code", "1",
        "--python", str(worker or worker_path()), "--", str(blend), str(output),
    ]


def _default_runner(command: Sequence[str], timeout_s: float, environment: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command), capture_output=True, text=True, timeout=timeout_s, check=False, stdin=subprocess.DEVNULL,
        env=dict(environment), encoding="utf-8", errors="replace",
    )


def _is_crash(returncode: int | None) -> bool:
    if returncode is None:
        return False
    if returncode < 0:  # sinal POSIX encerrou o processo
        return True
    return returncode in _WINDOWS_CRASH_CODES


def _read_worker_payload(output: Path) -> Mapping[str, Any] | None:
    """Lê o JSON do worker. ``None`` quando ausente, malformado ou com esquema diferente."""
    try:
        payload = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        return None
    return payload


def _counts_from(payload: Mapping[str, Any]) -> dict[str, int]:
    raw = payload.get("counts", {})
    if not isinstance(raw, dict):
        return {}
    return {str(key): int(value) for key, value in raw.items() if isinstance(value, int) and not isinstance(value, bool)}


def probe_blend(
    blend: str | Path,
    *,
    blender: str | Path,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_bytes: int = DEFAULT_MAX_BYTES,
    worker: str | Path | None = None,
    runner: Runner | None = None,
    user_resources: str | Path | None = None,
) -> BlendProbeResult:
    """Sonda um ``.blend`` num subprocesso do Blender com timeout. Nunca levanta por causa do arquivo.

    Args:
        blend: Arquivo a sondar (somente leitura; nada é salvo).
        blender: Executável do Blender (``bpy.app.binary_path`` dentro do Blender, ou o caminho do ``blender.exe``).
        timeout_s: Limite do subprocesso em segundos (``> 0``); ao estourar, o processo é encerrado.
        max_bytes: Tamanho máximo aceito antes de iniciar o Blender.
        worker: Script do worker (padrão: o do próprio add-on).
        runner: Executor injetável para testes; recebe ``(comando, timeout, ambiente)``.
        user_resources: Diretório de recursos do usuário isolado para o subprocesso (padrão: temporário).

    Raises:
        BlendProbeError: ``timeout_s`` ou ``max_bytes`` não positivos.
    """
    if timeout_s <= 0:
        raise BlendProbeError("timeout_s deve ser maior que zero.")
    if max_bytes <= 0:
        raise BlendProbeError("max_bytes deve ser maior que zero.")
    source = Path(blend)
    name = source.name
    started = time.monotonic()

    def finish(status: str, **fields: Any) -> BlendProbeResult:
        return BlendProbeResult(status=status, blend_name=name, duration_s=time.monotonic() - started, **fields)

    if not source.is_file():
        return finish(STATUS_INVALID_INPUT, reason="arquivo não encontrado ou não é um arquivo comum.")
    if source.suffix.lower() not in BLEND_SUFFIXES:
        return finish(STATUS_INVALID_INPUT, reason="a extensão não é de .blend.")
    size = source.stat().st_size
    if size > max_bytes:
        return finish(STATUS_TOO_LARGE, reason=f"{size} bytes excede o limite de {max_bytes} bytes.")
    header_problem = check_header(source)
    if header_problem is not None:
        return finish(STATUS_MALFORMED, reason=header_problem)
    blender_path = Path(blender)
    if not (blender_path.is_file() or shutil.which(str(blender))):
        return finish(STATUS_BLENDER_NOT_FOUND, reason="executável do Blender não encontrado; informe o caminho.")

    scratch = Path(tempfile.mkdtemp(prefix="catalog_anchor_probe_"))
    try:
        output = scratch / "resultado.json"
        resources = Path(user_resources) if user_resources else scratch / "usuario"
        resources.mkdir(parents=True, exist_ok=True)
        environment = dict(os.environ, BLENDER_USER_RESOURCES=str(resources), PYTHONDONTWRITEBYTECODE="1")
        command = build_command(blender, source, output, worker=worker)
        try:
            completed = (runner or _default_runner)(command, timeout_s, environment)
        except subprocess.TimeoutExpired as exc:
            tail = sanitize_text(_tail(getattr(exc, "stderr", None)), source, scratch)
            return finish(STATUS_TIMEOUT, reason=f"o Blender excedeu {timeout_s:.0f}s e foi encerrado.",
                          stderr_tail=tail)
        except OSError as exc:
            return finish(STATUS_BLENDER_NOT_FOUND, reason=f"falha ao iniciar o Blender ({exc.strerror or exc}).")
        returncode = completed.returncode
        tail = sanitize_text(_tail(completed.stderr), source, scratch)
        payload = _read_worker_payload(output)
        if payload is None:
            if _is_crash(returncode):
                return finish(STATUS_CRASHED, returncode=returncode, stderr_tail=tail,
                              reason="o Blender terminou com falha fatal antes de gravar o resultado.")
            return finish(STATUS_WORKER_ERROR, returncode=returncode, stderr_tail=tail,
                          reason="o worker não gravou um resultado válido; veja stderr_tail.")
        version = payload.get("blender_version")
        if payload.get("status") == STATUS_OK:
            return finish(STATUS_OK, blender_version=str(version or "") or None, counts=_counts_from(payload),
                          returncode=returncode, stderr_tail=tail)
        if payload.get("status") == STATUS_MALFORMED:
            reason = sanitize_text(str(payload.get("reason", "")), source, scratch) or "Blender recusou o arquivo."
            return finish(STATUS_MALFORMED, blender_version=str(version or "") or None, reason=reason,
                          returncode=returncode, stderr_tail=tail)
        return finish(STATUS_WORKER_ERROR, returncode=returncode, stderr_tail=tail,
                      reason="estado desconhecido no resultado do worker.")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _tail(stream: str | bytes | None) -> str:
    if stream is None:
        return ""
    text = stream.decode("utf-8", "replace") if isinstance(stream, bytes) else str(stream)
    return "\n".join(text.splitlines()[-STDERR_TAIL_LINES:])


__all__ = [
    "BLEND_SUFFIXES", "BlendProbeError", "BlendProbeResult", "DEFAULT_MAX_BYTES", "DEFAULT_TIMEOUT_S", "SCHEMA",
    "STATUSES", "STATUS_BLENDER_NOT_FOUND", "STATUS_CRASHED", "STATUS_INVALID_INPUT", "STATUS_MALFORMED",
    "STATUS_OK", "STATUS_TIMEOUT", "STATUS_TOO_LARGE", "STATUS_WORKER_ERROR", "build_command", "check_header",
    "probe_blend", "sanitize_text", "worker_path",
]
