"""Pós-processamento OPCIONAL de GLB/glTF com o executável externo ``gltfpack``.

Propósito
    Reduzir o tamanho de um GLB já exportado (e validado) aplicando quantização,
    compressão de malha ``EXT_meshopt_compression`` e texturas KTX2/Basis Universal
    (``KHR_texture_basisu``) por meio do ``gltfpack`` do projeto meshoptimizer. O
    executável é sempre externo: é detectado (argumento explícito, variáveis de
    ambiente ou ``PATH``), nunca embutido no add-on nem baixado.

Garantias
    * **Nunca destrói o original.** Toda execução acontece em uma pasta de *staging*
      temporária; o resultado só substitui o destino na etapa ``commit``, por troca
      atômica (``os.replace``) com rollback automático. A substituição "no lugar"
      exige backup do original (``<nome>.original.glb``) e ``restore_original`` o
      restaura.
    * **Preview não destrutivo.** ``stage_optimization`` valida e mede o resultado sem
      tocar no disco do projeto; o chamador decide entre ``commit`` e ``discard``.
    * **Verificação estrutural da saída**: contêiner GLB, limites de ``bufferViews``,
      ``extensionsRequired`` ⊆ ``extensionsUsed``, extensões obrigatórias esperadas
      (ou permitidas pela política do perfil), nomes de nós/materiais preservados e
      texturas efetivamente convertidas. O Khronos glTF Validator continua sendo a
      validação de conformidade (``tools/validate_gltf.py``).
    * ``subprocess`` sem ``shell=True``, com timeout; comandos registrados sem
      caminhos absolutos; versão do ``gltfpack`` registrada para o manifesto.

Limites
    * ``gltfpack`` implementa meshopt e KTX2, mas **não** Draco: ``KHR_draco_mesh_compression``
      deve ser aplicado por outra ferramenta e entradas já Draco são recusadas.
    * A saída é sempre GLB autocontido; entradas ``.gltf`` são aceitas (recursos
      relativos e confinados).
    * As opções de linha de comando seguem a CLI documentada do ``gltfpack`` 0.20+; a
      disponibilidade de cada opção é conferida na ajuda do executável detectado.
    * Este módulo não importa ``bpy``.

Códigos adicionais (estáveis)
    ``GLTFPACK_ALREADY_OPTIMIZED``, ``GLTFPACK_NOT_SMALLER``, ``GLTFPACK_NAMES_LOST`` e
    ``GLTFPACK_TEXTURES_NOT_COMPRESSED`` são avisos/informações do resultado; ``GLTFPACK_ENV_VARS`` lista as
    variáveis de ambiente consultadas para localizar o executável.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Any
from urllib.parse import unquote_to_bytes, urlsplit

from ..core.paths import find_executable
from ..core.report import Issue, IssueLevel
from ..core.results import ExportArtifact
from .gltf import ExportError as GltfExportError

LOGGER = logging.getLogger(__name__)

#: Variáveis de ambiente consultadas (em ordem) para localizar o executável.
GLTFPACK_ENV_VARS: tuple[str, ...] = ("CATALOG_ANCHOR_GLTFPACK", "GLTFPACK_BIN")
#: Nomes procurados no ``PATH``.
GLTFPACK_EXECUTABLE_NAMES: tuple[str, ...] = ("gltfpack", "gltfpack.exe")
#: Tempo máximo da sondagem de versão/capacidades (segundos).
PROBE_TIMEOUT_S = 20.0
#: Tempo máximo padrão de uma otimização (segundos).
DEFAULT_TIMEOUT_S = 900.0
#: Máximo de caracteres de stdout/stderr incluídos em mensagens de erro.
MAX_DIAGNOSTIC_CHARS = 2000
#: Tamanho dos blocos usados no cálculo de hash.
HASH_CHUNK_BYTES = 1024 * 1024
#: Limite defensivo do chunk JSON de um GLB (protege contra documentos hostis).
MAX_JSON_CHUNK_BYTES = 256 * 1024 * 1024
#: Sufixo do arquivo de saída (sempre GLB autocontido).
OUTPUT_SUFFIX = ".glb"
#: Extensões de entrada aceitas.
INPUT_SUFFIXES = frozenset({".glb", ".gltf"})
#: Sufixo do destino padrão (``modelo.glb`` -> ``modelo.optimized.glb``).
OPTIMIZED_INFIX = ".optimized"
#: Infixo do backup do original em substituição no lugar.
BACKUP_INFIX = ".original"

#: Opções mínimas que qualquer ``gltfpack`` utilizável precisa oferecer.
REQUIRED_TOOL_FLAGS = frozenset({"-i", "-o"})
#: Extensões que o ``gltfpack`` pode marcar como obrigatórias na saída.
EXT_MESHOPT = "EXT_meshopt_compression"
EXT_QUANTIZATION = "KHR_mesh_quantization"
EXT_BASISU = "KHR_texture_basisu"
EXT_TEXTURE_TRANSFORM = "KHR_texture_transform"
EXT_GPU_INSTANCING = "EXT_mesh_gpu_instancing"
GLTFPACK_REQUIRED_EXTENSIONS = frozenset({EXT_MESHOPT, EXT_QUANTIZATION, EXT_BASISU, EXT_TEXTURE_TRANSFORM, EXT_GPU_INSTANCING})
#: Extensões de entrada que o ``gltfpack`` não consegue ler.
UNSUPPORTED_INPUT_EXTENSIONS = frozenset({"KHR_draco_mesh_compression"})
#: MIME de imagens KTX2.
KTX2_MIME = "image/ktx2"

#: Modos de compressão de malha aceitos e a opção de linha de comando correspondente.
COMPRESSION_MODES: Mapping[str, tuple[str, ...]] = {"none": (), "meshopt": ("-c",), "meshopt_extra": ("-cc",)}
#: Modos de compressão de textura aceitos e as opções correspondentes (ordem importa).
TEXTURE_MODES: Mapping[str, tuple[str, ...]] = {"none": (), "etc1s": ("-tc",), "uastc": ("-tc", "-tu")}

_VERSION_PATTERN = re.compile(r"gltfpack\s+v?(\d+(?:\.\d+){1,2})", re.IGNORECASE)
_FLAG_PATTERN = re.compile(r"(?<![\w-])(-[A-Za-z]{1,4})(?![\w-])")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")

#: Assinatura do executor injetável: ``runner(args, timeout=..., cwd=...)``.
Runner = Callable[..., "subprocess.CompletedProcess[str]"]


# ---------------------------------------------------------------------------
# Erros
# ---------------------------------------------------------------------------


class GltfpackError(GltfExportError):
    """Base das falhas do pós-processamento ``gltfpack``.

    Attributes:
        code: Código estável em MAIÚSCULAS (por exemplo ``GLTFPACK_TOOL_FAILED``).
    """

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class GltfpackOptionError(GltfpackError, ValueError):
    """Opções de otimização inválidas ou incompatíveis entre si."""


class GltfpackUnavailableError(GltfpackError):
    """Executável ``gltfpack`` ausente, inválido ou sem as opções necessárias."""


class GltfpackInputError(GltfpackError):
    """Entrada ausente, corrompida ou que o ``gltfpack`` não consegue processar."""


class GltfpackExecutionError(GltfpackError):
    """O ``gltfpack`` falhou, excedeu o tempo limite ou não gerou saída."""


class GltfpackValidationError(GltfpackError):
    """A saída do ``gltfpack`` não passou na verificação estrutural."""


class GltfpackCommitError(GltfpackError):
    """Falha ao promover o resultado de staging ao destino (com rollback aplicado)."""


# ---------------------------------------------------------------------------
# Opções e política por perfil
# ---------------------------------------------------------------------------


def _check_range(name: str, value: int | float | None, low: float, high: float, *, integer: bool, exclusive_low: bool = False) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
        kind = "inteiro" if integer else "número"
        raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", f"{name} deve ser {kind}; recebido {value!r}.")
    below = value <= low if exclusive_low else value < low
    if below or value > high:
        bound = f"({low}" if exclusive_low else f"[{low}"
        raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", f"{name}={value!r} fora do intervalo {bound}, {high}].")


@dataclass(frozen=True)
class GltfpackOptions:
    """Parâmetros de otimização traduzidos para a linha de comando do ``gltfpack``.

    Attributes:
        compression: ``"none"``, ``"meshopt"`` (``-c``) ou ``"meshopt_extra"`` (``-cc``).
        texture_compression: ``"none"``, ``"etc1s"`` (``-tc``) ou ``"uastc"`` (``-tc -tu``).
        texture_quality: Qualidade de 1 a 10 (``-tq``); exige compressão de textura.
        texture_scale: Fator de escala de (0, 1] (``-ts``); exige compressão de textura.
        texture_max_size: Lado máximo em pixels (``-tl``); exige compressão de textura.
        texture_pot: Redimensiona para potência de dois (``-tp``); exige compressão de textura.
        texture_threads: Threads de compressão (``-tj``); exige compressão de textura.
        quantize: ``False`` usa ``-noq`` (sem ``KHR_mesh_quantization``).
        position_bits: Bits de posição (``-vp``, 1 a 16).
        texcoord_bits: Bits de UV (``-vt``, 1 a 16).
        normal_bits: Bits de normal (``-vn``, 1 a 16).
        color_bits: Bits de cor (``-vc``, 1 a 16).
        keep_nodes: Mantém nós nomeados (``-kn``); preserva âncoras/sockets do catálogo.
        keep_materials: Mantém materiais nomeados (``-km``).
        keep_extras: Mantém ``extras`` (``-ke``); preserva metadados do catálogo.
        simplify_ratio: Razão de triângulos de (0, 1) (``-si``); altera a geometria.
        simplify_error: Erro máximo de simplificação de (0, 1] (``-se``); exige ``simplify_ratio``.
        mesh_instancing: Usa ``EXT_mesh_gpu_instancing`` (``-mi``).
        animation_fps: Reamostragem de animações em Hz (``-af``, 1 a 240).

    Raises:
        GltfpackOptionError: Valor fora do intervalo ou combinação incompatível
            (Draco não é suportado pelo ``gltfpack``).
    """

    compression: str = "none"
    texture_compression: str = "none"
    texture_quality: int | None = None
    texture_scale: float | None = None
    texture_max_size: int | None = None
    texture_pot: bool = False
    texture_threads: int | None = None
    quantize: bool = True
    position_bits: int | None = None
    texcoord_bits: int | None = None
    normal_bits: int | None = None
    color_bits: int | None = None
    keep_nodes: bool = True
    keep_materials: bool = True
    keep_extras: bool = True
    simplify_ratio: float | None = None
    simplify_error: float | None = None
    mesh_instancing: bool = False
    animation_fps: int | None = None

    def __post_init__(self) -> None:
        if self.compression == "draco":
            raise GltfpackOptionError(
                "GLTFPACK_OPTION_INVALID",
                "O gltfpack não implementa Draco. Use compression='meshopt' ou aplique KHR_draco_mesh_compression "
                "com outra ferramenta (por exemplo gltf-transform).",
            )
        if self.compression not in COMPRESSION_MODES:
            raise GltfpackOptionError(
                "GLTFPACK_OPTION_INVALID",
                f"compression={self.compression!r} inválido; use {', '.join(sorted(COMPRESSION_MODES))}.",
            )
        if self.texture_compression not in TEXTURE_MODES:
            raise GltfpackOptionError(
                "GLTFPACK_OPTION_INVALID",
                f"texture_compression={self.texture_compression!r} inválido; use {', '.join(sorted(TEXTURE_MODES))}.",
            )
        _check_range("texture_quality", self.texture_quality, 1, 10, integer=True)
        _check_range("texture_scale", self.texture_scale, 0, 1, integer=False, exclusive_low=True)
        _check_range("texture_max_size", self.texture_max_size, 1, 16384, integer=True)
        _check_range("texture_threads", self.texture_threads, 1, 256, integer=True)
        for name in ("position_bits", "texcoord_bits", "normal_bits", "color_bits"):
            _check_range(name, getattr(self, name), 1, 16, integer=True)
        _check_range("simplify_ratio", self.simplify_ratio, 0, 1, integer=False, exclusive_low=True)
        _check_range("simplify_error", self.simplify_error, 0, 1, integer=False, exclusive_low=True)
        _check_range("animation_fps", self.animation_fps, 1, 240, integer=True)
        if self.simplify_ratio is not None and self.simplify_ratio >= 1:
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", "simplify_ratio deve ser menor que 1 (1 não simplifica).")
        if self.texture_compression == "none":
            dependent = {
                "texture_quality": self.texture_quality,
                "texture_scale": self.texture_scale,
                "texture_max_size": self.texture_max_size,
                "texture_threads": self.texture_threads,
                "texture_pot": self.texture_pot or None,
            }
            used = sorted(name for name, value in dependent.items() if value is not None)
            if used:
                raise GltfpackOptionError(
                    "GLTFPACK_OPTION_INVALID",
                    f"{', '.join(used)} só têm efeito com texture_compression='etc1s' ou 'uastc'.",
                )
        if not self.quantize and any(
            value is not None for value in (self.position_bits, self.texcoord_bits, self.normal_bits, self.color_bits)
        ):
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", "Os parâmetros *_bits exigem quantize=True.")
        if self.simplify_error is not None and self.simplify_ratio is None:
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", "simplify_error exige simplify_ratio.")

    def to_args(self) -> tuple[str, ...]:
        """Opções de linha de comando (sem ``-i``/``-o``), em ordem determinística."""
        args: list[str] = [*COMPRESSION_MODES[self.compression], *TEXTURE_MODES[self.texture_compression]]
        pairs: tuple[tuple[str, int | float | None], ...] = (
            ("-tq", self.texture_quality),
            ("-ts", self.texture_scale),
            ("-tl", self.texture_max_size),
            ("-tj", self.texture_threads),
            ("-vp", self.position_bits),
            ("-vt", self.texcoord_bits),
            ("-vn", self.normal_bits),
            ("-vc", self.color_bits),
            ("-si", self.simplify_ratio),
            ("-se", self.simplify_error),
            ("-af", self.animation_fps),
        )
        values = dict(pairs)
        if self.texture_pot:
            args.append("-tp")
        if not self.quantize:
            args.append("-noq")
        for flag, flag_value in values.items():
            if flag_value is not None:
                args.extend((flag, _format_number(flag_value)))
        if self.keep_nodes:
            args.append("-kn")
        if self.keep_materials:
            args.append("-km")
        if self.keep_extras:
            args.append("-ke")
        if self.mesh_instancing:
            args.append("-mi")
        return tuple(args)

    def required_flags(self) -> frozenset[str]:
        """Opções que o executável precisa oferecer para atender a esta configuração."""
        return frozenset(item for item in self.to_args() if item.startswith("-"))

    def expected_required_extensions(self) -> frozenset[str]:
        """Extensões que a saída pode declarar como obrigatórias por causa das opções."""
        expected: set[str] = set()
        if self.quantize:
            expected.add(EXT_QUANTIZATION)
        if self.compression != "none":
            expected.add(EXT_MESHOPT)
        if self.texture_compression != "none":
            expected.add(EXT_BASISU)
        if self.mesh_instancing:
            expected.add(EXT_GPU_INSTANCING)
        return frozenset(expected)

    @property
    def lossy(self) -> bool:
        """``True`` quando a geometria/texturas deixam de ser idênticas ao original."""
        return bool(
            self.quantize
            or self.compression != "none"
            or self.texture_compression != "none"
            or self.simplify_ratio is not None
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável (inclui a linha de comando derivada)."""
        data = {name: getattr(self, name) for name in self.__dataclass_fields__}
        data["command_flags"] = list(self.to_args())
        return data

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> GltfpackOptions:
        """Cria opções a partir de um dicionário (JSON de perfil/CLI).

        Args:
            data: Mapeamento com nomes de campos de ``GltfpackOptions``.

        Raises:
            GltfpackOptionError: Chave desconhecida ou valor inválido.
        """
        if not isinstance(data, Mapping):
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", f"As opções devem ser um objeto; recebido {type(data).__name__}.")
        known = set(cls.__dataclass_fields__)
        unknown = sorted(str(key) for key in data if key not in known)
        if unknown:
            raise GltfpackOptionError(
                "GLTFPACK_OPTION_INVALID", f"Opções desconhecidas: {', '.join(unknown)} (válidas: {', '.join(sorted(known))})."
            )
        return cls(**{str(key): value for key, value in data.items()})


def _format_number(value: int | float) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


@dataclass(frozen=True)
class OptimizationPolicy:
    """Política de otimização por perfil de destino.

    Attributes:
        target: Identificador do perfil (``web``, ``mobile`` ...).
        recommended: ``True`` quando o runtime típico do perfil suporta as extensões usadas.
        options: Opções sugeridas.
        allowed_required_extensions: Extensões que a saída pode exigir para este perfil.
        rationale: Justificativa em pt-BR exibida ao usuário.
    """

    target: str
    recommended: bool
    options: GltfpackOptions
    allowed_required_extensions: frozenset[str]
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável."""
        return {
            "target": self.target,
            "recommended": self.recommended,
            "options": self.options.to_dict(),
            "allowed_required_extensions": sorted(self.allowed_required_extensions),
            "rationale": self.rationale,
        }


_WEB_EXTENSIONS = frozenset({EXT_QUANTIZATION, EXT_MESHOPT, EXT_BASISU})
_PLAIN_OPTIONS = GltfpackOptions(quantize=False)

#: Políticas padrão. Perfis sem suporte amplo a extensões ficam em modo conservador (opt-in).
OPTIMIZATION_POLICIES: Mapping[str, OptimizationPolicy] = {
    "web": OptimizationPolicy(
        "web",
        True,
        GltfpackOptions(compression="meshopt", texture_compression="etc1s", texture_max_size=2048),
        _WEB_EXTENSIONS,
        "three.js, Babylon.js e <model-viewer> carregam meshopt e KTX2; reduz download e memória de GPU.",
    ),
    "web_product": OptimizationPolicy(
        "web_product",
        True,
        GltfpackOptions(compression="meshopt", texture_compression="etc1s", texture_max_size=2048, texture_quality=8),
        _WEB_EXTENSIONS,
        "Visualizadores de produto aceitam meshopt/KTX2; limite de 2048 px respeita o orçamento do perfil.",
    ),
    "mobile": OptimizationPolicy(
        "mobile",
        True,
        GltfpackOptions(compression="meshopt", texture_compression="etc1s", texture_max_size=1024, texture_pot=True),
        _WEB_EXTENSIONS,
        "KTX2/Basis transcodifica para ASTC/ETC2 no aparelho; texturas em potência de dois e até 1024 px.",
    ),
    "unity": OptimizationPolicy(
        "unity",
        False,
        _PLAIN_OPTIONS,
        frozenset(),
        "Depende do pacote de importação glTF e dos decodificadores instalados; sem extensões obrigatórias por padrão.",
    ),
    "godot": OptimizationPolicy(
        "godot",
        False,
        _PLAIN_OPTIONS,
        frozenset(),
        "Suporte a meshopt/KTX2 varia entre versões do Godot; sem extensões obrigatórias por padrão.",
    ),
    "unreal": OptimizationPolicy(
        "unreal",
        False,
        _PLAIN_OPTIONS,
        frozenset(),
        "O importador glTF padrão não decodifica meshopt/KTX2; sem extensões obrigatórias por padrão.",
    ),
    "generic": OptimizationPolicy(
        "generic",
        False,
        _PLAIN_OPTIONS,
        frozenset(),
        "Sem conhecimento do runtime consumidor; mantém glTF puro, sem extensões obrigatórias.",
    ),
}


def policy_for_target(target: str) -> OptimizationPolicy:
    """Retorna a política de otimização de um perfil.

    Args:
        target: Identificador do perfil (``web``, ``mobile``, ``unity`` ...).

    Raises:
        GltfpackOptionError: Perfil sem política.
    """
    policy = OPTIMIZATION_POLICIES.get(str(target).strip().lower())
    if policy is None:
        raise GltfpackOptionError(
            "GLTFPACK_OPTION_INVALID", f"Perfil {target!r} sem política de otimização (válidos: {', '.join(sorted(OPTIMIZATION_POLICIES))})."
        )
    return policy


# ---------------------------------------------------------------------------
# Detecção e sondagem do executável
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GltfpackTool:
    """Executável ``gltfpack`` detectado e sondado.

    Attributes:
        path: Caminho absoluto do executável.
        version: Versão lida da ajuda (``None`` quando não informada).
        flags: Opções de linha de comando listadas na ajuda.
    """

    path: str
    version: str | None = None
    flags: frozenset[str] = frozenset()

    def missing_flags(self, required: Iterable[str]) -> tuple[str, ...]:
        """Opções exigidas que a ajuda do executável não lista (ordenadas)."""
        return tuple(sorted(set(required) - self.flags))

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável, sem o caminho absoluto (apenas o nome do executável)."""
        return {"name": Path(self.path).name, "version": self.version, "flags": sorted(self.flags)}


def _validated_executable(value: str | Path, origin: str) -> Path:
    candidate = Path(value).expanduser()
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise GltfpackUnavailableError("GLTFPACK_TOOL_NOT_FOUND", f"Caminho do gltfpack ({origin}) inválido: {exc}") from exc
    if not resolved.is_file():
        raise GltfpackUnavailableError("GLTFPACK_TOOL_NOT_FOUND", f"gltfpack indicado em {origin} não é um arquivo: {resolved.name}.")
    if not os.access(resolved, os.X_OK):
        raise GltfpackUnavailableError("GLTFPACK_TOOL_NOT_FOUND", f"gltfpack indicado em {origin} não é executável: {resolved.name}.")
    return resolved


def find_gltfpack(
    explicit: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path | None:
    """Localiza o executável ``gltfpack`` sem baixá-lo nem embuti-lo.

    Ordem: argumento ``explicit``, variáveis ``CATALOG_ANCHOR_GLTFPACK`` e
    ``GLTFPACK_BIN`` e, por fim, o ``PATH``. No ``PATH`` um ``gltfpack.exe`` plantado no
    diretório atual (que o Windows pesquisa implicitamente) é ignorado.

    Args:
        explicit: Caminho informado pelo usuário (preferências/CLI).
        environ: Ambiente (padrão ``os.environ``).
        which: Resolvedor de ``PATH`` (injetável em testes).

    Returns:
        Caminho absoluto do executável ou ``None`` quando não instalado.

    Raises:
        GltfpackUnavailableError: Um caminho informado explicitamente (argumento ou
            variável de ambiente) não existe ou não é executável.
    """
    env = os.environ if environ is None else environ
    if explicit is not None and str(explicit).strip():
        return _validated_executable(explicit, "argumento")
    for name in GLTFPACK_ENV_VARS:
        value = env.get(name, "").strip()
        if value:
            return _validated_executable(value, f"variável {name}")
    path_env = env.get("PATH")  # ``None`` usa o PATH real do processo
    for name in GLTFPACK_EXECUTABLE_NAMES:
        found = find_executable(name, which=which, path_env=path_env)
        if found:
            return _validated_executable(found, "PATH")
    return None


def _default_runner(args: Sequence[str], *, timeout: float, cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    """Executa um comando sem shell, com timeout e captura de saída."""
    return subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=cwd,
        check=False,
        shell=False,
        stdin=subprocess.DEVNULL,
    )


def probe_gltfpack(path: str | Path, *, runner: Runner | None = None, timeout: float = PROBE_TIMEOUT_S) -> GltfpackTool:
    """Executa ``gltfpack -h`` e extrai versão e opções disponíveis.

    Args:
        path: Executável detectado.
        runner: Executor injetável (padrão: ``subprocess.run`` sem shell).
        timeout: Limite de tempo em segundos.

    Returns:
        ``GltfpackTool`` com versão (quando impressa) e opções listadas.

    Raises:
        GltfpackUnavailableError: Falha ao executar, tempo excedido, saída que não é
            do ``gltfpack`` ou ``-i``/``-o`` ausentes (versão antiga demais).
    """
    executable = _validated_executable(path, "sondagem")
    run = runner or _default_runner
    try:
        completed = run([str(executable), "-h"], timeout=timeout, cwd=None)
    except subprocess.TimeoutExpired as exc:
        raise GltfpackUnavailableError("GLTFPACK_TOOL_NOT_FOUND", f"gltfpack não respondeu a -h em {timeout:g}s.") from exc
    except OSError as exc:
        raise GltfpackUnavailableError("GLTFPACK_TOOL_NOT_FOUND", f"Não foi possível executar o gltfpack: {exc}") from exc
    output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    if "gltfpack" not in output.lower():
        raise GltfpackUnavailableError(
            "GLTFPACK_TOOL_NOT_FOUND", f"{executable.name} não parece ser o gltfpack (a saída de -h não o identifica)."
        )
    match = _VERSION_PATTERN.search(output)
    flags = frozenset(_FLAG_PATTERN.findall(output))
    tool = GltfpackTool(path=str(executable), version=match.group(1) if match else None, flags=flags)
    missing = tool.missing_flags(REQUIRED_TOOL_FLAGS)
    if missing:
        raise GltfpackUnavailableError(
            "GLTFPACK_TOOL_MISSING_FLAG",
            f"gltfpack sem as opções {', '.join(missing)}; atualize para a versão 0.20 ou superior.",
        )
    return tool


def require_gltfpack(
    explicit: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner | None = None,
) -> GltfpackTool:
    """Localiza e sonda o ``gltfpack`` exigindo que exista.

    Raises:
        GltfpackUnavailableError: Não encontrado (com instruções) ou inválido.
    """
    found = find_gltfpack(explicit, environ=environ, which=which)
    if found is None:
        raise GltfpackUnavailableError(
            "GLTFPACK_TOOL_NOT_FOUND",
            "gltfpack não encontrado. Instale o gltfpack (projeto meshoptimizer) e informe o caminho no argumento, em "
            f"{' ou '.join(GLTFPACK_ENV_VARS)}, ou coloque-o no PATH. O add-on nunca baixa nem embute o executável.",
        )
    return probe_gltfpack(found, runner=runner)


# ---------------------------------------------------------------------------
# Leitura estrutural de GLB/glTF
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GltfSummary:
    """Resumo estrutural de um GLB/glTF (sem os dados binários).

    Attributes:
        size_bytes: Tamanho do arquivo principal.
        generator: Valor de ``asset.generator`` (ou vazio).
        node_names: Nomes de nós (ordenados, únicos).
        material_names: Nomes de materiais (ordenados, únicos).
        mesh_count: Quantidade de malhas.
        image_count: Quantidade de imagens.
        ktx2_image_count: Imagens declaradas como ``image/ktx2``.
        extensions_used: ``extensionsUsed`` ordenado.
        extensions_required: ``extensionsRequired`` ordenado.
        resources: Recursos externos relativos (apenas ``.gltf``), confinados.
    """

    size_bytes: int
    generator: str = ""
    node_names: tuple[str, ...] = ()
    material_names: tuple[str, ...] = ()
    mesh_count: int = 0
    image_count: int = 0
    ktx2_image_count: int = 0
    extensions_used: tuple[str, ...] = ()
    extensions_required: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()


def _read_glb_container(path: Path) -> tuple[dict[str, Any], int | None]:
    """Lê o contêiner GLB e retorna ``(documento_json, tamanho_do_chunk_BIN)``.

    Raises:
        ValueError: Cabeçalho, alinhamento ou chunks inconsistentes.
    """
    actual = path.stat().st_size
    if actual < 20:
        raise ValueError("GLB pequeno demais para conter cabeçalho e chunk JSON.")
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"glTF":
            raise ValueError("cabeçalho GLB inválido (magic 'glTF' ausente).")
        version = int.from_bytes(header[4:8], "little")
        declared = int.from_bytes(header[8:12], "little")
        if version != 2 or declared != actual:
            raise ValueError(f"cabeçalho GLB inconsistente (versão={version}, declarado={declared}, real={actual}).")
        document: dict[str, Any] | None = None
        bin_length: int | None = None
        position = 12
        index = 0
        while position < declared:
            chunk_header = stream.read(8)
            if len(chunk_header) != 8:
                raise ValueError("cabeçalho de chunk GLB incompleto.")
            length = int.from_bytes(chunk_header[:4], "little")
            kind = chunk_header[4:8]
            position += 8
            if length % 4 or position + length > declared:
                raise ValueError("tamanho ou alinhamento de chunk GLB inválido.")
            if index == 0:
                if kind != b"JSON":
                    raise ValueError("o primeiro chunk do GLB deve ser JSON.")
                if length > MAX_JSON_CHUNK_BYTES:
                    raise ValueError(f"chunk JSON de {length} bytes excede o limite de {MAX_JSON_CHUNK_BYTES}.")
                payload = stream.read(length)
                if len(payload) != length:
                    raise ValueError("chunk JSON truncado.")
                try:
                    value = json.loads(payload.decode("utf-8").rstrip("\x00 \t\r\n"))
                except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # JSONDecodeError é ValueError
                    raise ValueError(f"chunk JSON inválido: {exc}") from exc
                if not isinstance(value, dict):
                    raise ValueError("o documento JSON do GLB deve ser um objeto.")
                document = value
            else:
                if kind == b"BIN\x00":
                    if bin_length is not None:
                        raise ValueError("GLB com mais de um chunk BIN.")
                    bin_length = length
                stream.seek(length, os.SEEK_CUR)
            position += length
            index += 1
        if position != declared or document is None:
            raise ValueError("estrutura de chunks GLB inconsistente.")
    return document, bin_length


def _is_int(value: Any, *, minimum: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _external_resource(uri: str, root: Path) -> Path:
    parsed = urlsplit(uri)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or not parsed.path:
        raise ValueError(f"URI não portátil ou vazia: {uri!r}.")
    try:
        decoded = unquote_to_bytes(parsed.path).decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError(f"URI com bytes inválidos: {uri!r}.") from exc
    normalized = decoded.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PATH.match(normalized) or "\x00" in normalized:
        raise ValueError(f"URI com caminho absoluto: {uri!r}.")
    try:
        candidate = (root / normalized).resolve()
    except (OSError, RuntimeError) as exc:  # nome inválido no sistema de arquivos / laço de symlink
        raise ValueError(f"URI não resolvível: {uri!r}.") from exc
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"URI escapa da pasta do arquivo: {uri!r}.") from exc
    if not candidate.is_file():
        raise ValueError(f"recurso referenciado não encontrado: {uri!r}.")
    return candidate


def _check_data_uri(uri: str) -> None:
    header, separator, payload = uri.partition(",")
    if not separator:
        raise ValueError("data URI malformada.")
    if header.lower().endswith(";base64"):
        try:
            base64.b64decode(payload, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("data URI com base64 inválido.") from exc


def _is_fallback_buffer(buffer: Mapping[str, Any]) -> bool:
    extensions = buffer.get("extensions")
    if not isinstance(extensions, Mapping):
        return False
    meshopt = extensions.get(EXT_MESHOPT)
    return isinstance(meshopt, Mapping) and meshopt.get("fallback") is True


def _string_list(document: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = document.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"'{key}' deve ser uma lista de strings.")
    return tuple(sorted(set(value)))


def _names(document: Mapping[str, Any], key: str) -> tuple[str, ...]:
    items = document.get(key, [])
    if not isinstance(items, list):
        raise ValueError(f"'{key}' deve ser uma lista.")
    return tuple(sorted({item["name"] for item in items if isinstance(item, Mapping) and isinstance(item.get("name"), str)}))


def _check_structure(document: dict[str, Any], bin_length: int | None, *, is_glb: bool, root: Path, allow_external: bool) -> tuple[str, ...]:
    """Valida buffers/views/accessors/imagens e retorna os recursos externos confinados."""
    asset = document.get("asset")
    if not isinstance(asset, Mapping) or str(asset.get("version", "")) != "2.0":
        raise ValueError("o documento não declara asset.version = '2.0'.")
    resources: set[str] = set()
    buffers = document.get("buffers", [])
    if not isinstance(buffers, list):
        raise ValueError("'buffers' deve ser uma lista.")
    lengths: list[int] = []
    for index, buffer in enumerate(buffers):
        if not isinstance(buffer, Mapping) or not _is_int(buffer.get("byteLength")):
            raise ValueError(f"buffers[{index}] inválido (byteLength ausente ou negativo).")
        declared = int(buffer["byteLength"])
        uri = buffer.get("uri")
        if uri is None:
            if _is_fallback_buffer(buffer):
                lengths.append(declared)
            elif is_glb and index == 0 and bin_length is not None:
                if bin_length < declared:
                    raise ValueError(f"o chunk BIN tem {bin_length} bytes, menos que o buffer declarado ({declared}).")
                lengths.append(declared)
            else:
                raise ValueError(f"buffers[{index}] sem uri e sem chunk BIN/fallback correspondente.")
        elif not isinstance(uri, str):
            raise ValueError(f"buffers[{index}].uri deve ser texto.")
        elif uri.startswith("data:"):
            _check_data_uri(uri)
            lengths.append(declared)
        elif allow_external:
            resource = _external_resource(uri, root)
            if resource.stat().st_size < declared:
                raise ValueError(f"o recurso {uri!r} é menor que buffers[{index}].byteLength.")
            resources.add(str(resource))
            lengths.append(declared)
        else:
            raise ValueError(f"buffers[{index}] referencia arquivo externo ({uri!r}); a saída deve ser GLB autocontido.")
    views = document.get("bufferViews", [])
    if not isinstance(views, list):
        raise ValueError("'bufferViews' deve ser uma lista.")
    for index, view in enumerate(views):
        if not isinstance(view, Mapping):
            raise ValueError(f"bufferViews[{index}] deve ser um objeto.")
        _check_view_bounds(view, lengths, f"bufferViews[{index}]")
        extension = (view.get("extensions") or {}).get(EXT_MESHOPT) if isinstance(view.get("extensions"), Mapping) else None
        if isinstance(extension, Mapping):
            _check_view_bounds(extension, lengths, f"bufferViews[{index}].{EXT_MESHOPT}")
    accessors = document.get("accessors", []) or []
    if not isinstance(accessors, list):
        raise ValueError("'accessors' deve ser uma lista.")
    for index, accessor in enumerate(accessors):
        if not isinstance(accessor, Mapping):
            raise ValueError(f"accessors[{index}] deve ser um objeto.")
        if "bufferView" in accessor and not (_is_int(accessor["bufferView"]) and accessor["bufferView"] < len(views)):
            raise ValueError(f"accessors[{index}].bufferView fora do intervalo.")
    image_list = document.get("images", []) or []
    if not isinstance(image_list, list):
        raise ValueError("'images' deve ser uma lista.")
    for index, image in enumerate(image_list):
        if not isinstance(image, Mapping):
            raise ValueError(f"images[{index}] deve ser um objeto.")
        uri = image.get("uri")
        view = image.get("bufferView")
        if uri is None and view is None:
            raise ValueError(f"images[{index}] sem uri nem bufferView.")
        if view is not None and not (_is_int(view) and view < len(views)):
            raise ValueError(f"images[{index}].bufferView fora do intervalo.")
        if isinstance(uri, str):
            if uri.startswith("data:"):
                _check_data_uri(uri)
            elif allow_external:
                resources.add(str(_external_resource(uri, root)))
            else:
                raise ValueError(f"images[{index}] referencia arquivo externo ({uri!r}); a saída deve ser GLB autocontido.")
    used = set(_string_list(document, "extensionsUsed"))
    required = set(_string_list(document, "extensionsRequired"))
    if not required <= used:
        raise ValueError(f"extensionsRequired não está contido em extensionsUsed: {', '.join(sorted(required - used))}.")
    return tuple(sorted(resources))


def _check_view_bounds(view: Mapping[str, Any], lengths: Sequence[int], label: str) -> None:
    buffer_index = view.get("buffer")
    if not (_is_int(buffer_index) and buffer_index < len(lengths)):
        raise ValueError(f"{label}.buffer fora do intervalo.")
    offset = view.get("byteOffset", 0)
    length = view.get("byteLength")
    if not _is_int(offset) or not _is_int(length):
        raise ValueError(f"{label}: byteOffset/byteLength inválidos.")
    if offset + length > lengths[buffer_index]:
        raise ValueError(f"{label} ultrapassa o buffer de origem.")


def summarize_gltf(path: str | Path, *, allow_external: bool = True) -> GltfSummary:
    """Lê e valida estruturalmente um ``.glb``/``.gltf``.

    Args:
        path: Arquivo de entrada.
        allow_external: ``False`` exige GLB autocontido (usado para a saída do gltfpack).

    Returns:
        ``GltfSummary`` com nomes, extensões e contagens.

    Raises:
        GltfpackInputError: Arquivo ausente, extensão inválida ou estrutura corrompida.
    """
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise GltfpackInputError("GLTFPACK_INPUT_INVALID", f"Arquivo não encontrado: {source.name}.")
    suffix = source.suffix.lower()
    if suffix not in INPUT_SUFFIXES:
        raise GltfpackInputError("GLTFPACK_INPUT_INVALID", f"Extensão {suffix or '(nenhuma)'} não suportada; use .glb ou .gltf.")
    try:
        if suffix == ".glb":
            document, bin_length = _read_glb_container(source)
        else:
            size = source.stat().st_size
            if size > MAX_JSON_CHUNK_BYTES:
                raise ValueError(f"o arquivo .gltf de {size} bytes excede o limite de {MAX_JSON_CHUNK_BYTES}.")
            with source.open("rb") as stream:  # leitura limitada: o arquivo pode crescer depois do ``stat``
                raw_gltf = stream.read(MAX_JSON_CHUNK_BYTES + 1)
            if len(raw_gltf) > MAX_JSON_CHUNK_BYTES:
                raise ValueError(f"o arquivo .gltf excede o limite de {MAX_JSON_CHUNK_BYTES} bytes.")
            try:
                parsed = json.loads(raw_gltf.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # JSONDecodeError é ValueError
                raise ValueError(f"JSON inválido: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("o documento glTF deve ser um objeto JSON.")
            document, bin_length = parsed, None
        resources = _check_structure(document, bin_length, is_glb=suffix == ".glb", root=source.parent, allow_external=allow_external)
        images = document.get("images", []) or []
        asset = document["asset"]
        meshes = document.get("meshes", []) or []
        if not isinstance(meshes, list):
            raise ValueError("'meshes' deve ser uma lista.")
        return GltfSummary(
            size_bytes=source.stat().st_size,
            generator=str(asset.get("generator", "")) if isinstance(asset, Mapping) else "",
            node_names=_names(document, "nodes"),
            material_names=_names(document, "materials"),
            mesh_count=len(meshes),
            image_count=len(images),
            ktx2_image_count=sum(1 for item in images if isinstance(item, Mapping) and item.get("mimeType") == KTX2_MIME),
            extensions_used=_string_list(document, "extensionsUsed"),
            extensions_required=_string_list(document, "extensionsRequired"),
            resources=resources,
        )
    except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        # Entrada hostil/mal formada (tipos inesperados em listas, aninhamento extremo) vira erro acionável.
        raise GltfpackInputError("GLTFPACK_INPUT_INVALID", f"{source.name}: {exc}") from exc


# ---------------------------------------------------------------------------
# Resultado
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GltfpackResult:
    """Resultado verificado de uma otimização (em staging ou promovida ao destino).

    Attributes:
        source: Arquivo de entrada (inalterado, exceto pela promoção "no lugar" com backup).
        destination: Destino final; ``None`` enquanto o resultado só existe em staging.
        staged_path: Arquivo em staging (``None`` após ``commit``/``discard``).
        backup: Backup do original (substituição no lugar) ou ``None``.
        committed: ``True`` após a troca atômica.
        tool_name: Nome do executável (sem caminho).
        tool_version: Versão informada pelo ``gltfpack`` (ou ``"unknown"``).
        command: Linha de comando sem caminhos absolutos.
        options: Opções aplicadas (``GltfpackOptions.to_dict``).
        source_bytes: Tamanho da entrada (arquivo principal + recursos).
        output_bytes: Tamanho do GLB otimizado.
        size_ratio: ``output_bytes / source_bytes`` (0 quando a entrada é vazia).
        source_sha256: SHA-256 do arquivo de entrada principal.
        output_sha256: SHA-256 da saída.
        extensions_used: ``extensionsUsed`` da saída.
        extensions_required: ``extensionsRequired`` da saída.
        duration_s: Duração da execução do ``gltfpack``.
        issues: Avisos não bloqueantes da verificação.
        artifact: ``ExportArtifact`` do destino (somente após ``commit``).
    """

    source: str
    destination: str | None
    staged_path: str | None
    backup: str | None
    committed: bool
    tool_name: str
    tool_version: str
    command: tuple[str, ...]
    options: dict[str, Any]
    source_bytes: int
    output_bytes: int
    size_ratio: float
    source_sha256: str
    output_sha256: str
    extensions_used: tuple[str, ...] = ()
    extensions_required: tuple[str, ...] = ()
    duration_s: float = 0.0
    issues: tuple[Issue, ...] = ()
    artifact: ExportArtifact | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável (sem segredos nem caminhos do executável)."""
        return {
            "source": self.source,
            "destination": self.destination,
            "staged_path": self.staged_path,
            "backup": self.backup,
            "committed": self.committed,
            "tool": {"name": self.tool_name, "version": self.tool_version},
            "command": list(self.command),
            "options": self.options,
            "source_bytes": self.source_bytes,
            "output_bytes": self.output_bytes,
            "size_ratio": self.size_ratio,
            "source_sha256": self.source_sha256,
            "output_sha256": self.output_sha256,
            "extensions_used": list(self.extensions_used),
            "extensions_required": list(self.extensions_required),
            "duration_s": round(self.duration_s, 3),
            "issues": [item.to_dict() for item in self.issues],
            "artifact": self.artifact.to_dict() if self.artifact else None,
        }

    def verification(self) -> dict[str, Any]:
        """Argumentos para ``apply_external_verification`` do manifesto.

        Returns:
            Dicionário com ``kind``, ``tool``, ``version``, ``passed`` e ``details``.
        """
        return {
            "kind": "gltf_optimization",
            "tool": "gltfpack",
            "version": self.tool_version,
            "passed": True,
            "details": {
                "options": self.options,
                "output_sha256": self.output_sha256,
                "source_sha256": self.source_sha256,
                "size_ratio": self.size_ratio,
                "extensions_required": list(self.extensions_required),
                "warnings": [item.code for item in self.issues],
            },
        }


# ---------------------------------------------------------------------------
# Utilitários internos
# ---------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _same_file(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return first == second


def default_destination(source: str | Path) -> Path:
    """Destino padrão ao lado da origem: ``modelo.glb`` -> ``modelo.optimized.glb``."""
    path = Path(source).expanduser().resolve()
    return path.with_name(f"{path.stem}{OPTIMIZED_INFIX}{OUTPUT_SUFFIX}")


def _unique_backup_path(source: Path) -> Path:
    candidate = source.with_name(f"{source.stem}{BACKUP_INFIX}{source.suffix}")
    counter = 1
    while candidate.exists():
        candidate = source.with_name(f"{source.stem}{BACKUP_INFIX}-{counter}{source.suffix}")
        counter += 1
    return candidate


def _sanitize(text: str, replacements: Mapping[str, str]) -> str:
    cleaned = text or ""
    for original, placeholder in replacements.items():
        if original:
            cleaned = cleaned.replace(original, placeholder)
    cleaned = cleaned.strip()
    if len(cleaned) > MAX_DIAGNOSTIC_CHARS:
        cleaned = cleaned[:MAX_DIAGNOSTIC_CHARS] + "..."
    return cleaned


def build_command(
    executable: str | Path,
    source: str | Path,
    output: str | Path,
    options: GltfpackOptions,
) -> list[str]:
    """Monta a linha de comando (lista de argumentos, sem shell)."""
    return [str(executable), "-i", str(source), "-o", str(output), *options.to_args()]


def _loggable_command(options: GltfpackOptions) -> tuple[str, ...]:
    return ("gltfpack", "-i", "<entrada>", "-o", "<saida>", *options.to_args())


def _verify_output(
    summary: GltfSummary,
    original: GltfSummary,
    options: GltfpackOptions,
    allowed_required: frozenset[str] | None,
    source_total: int,
    require_smaller: bool,
    verify_names: bool = True,
) -> list[Issue]:
    """Confere a saída contra o original e as opções; retorna avisos e levanta em erros."""
    issues: list[Issue] = []
    name = "<saida>"
    if allowed_required is not None:
        illegal = sorted(set(summary.extensions_required) - allowed_required)
        if illegal:
            raise GltfpackValidationError(
                "GLTFPACK_EXTENSION_NOT_ALLOWED",
                f"A saída exige extensões não permitidas para este destino: {', '.join(illegal)}. "
                "Ajuste as opções (por exemplo quantize=False, compression='none') ou escolha outro perfil.",
            )
    else:
        unexpected = sorted(set(summary.extensions_required) - GLTFPACK_REQUIRED_EXTENSIONS - set(original.extensions_required))
        if unexpected:
            raise GltfpackValidationError(
                "GLTFPACK_EXTENSION_NOT_ALLOWED", f"A saída exige extensões inesperadas: {', '.join(unexpected)}."
            )
    if verify_names and options.keep_nodes:
        lost = sorted(set(original.node_names) - set(summary.node_names))
        if lost:
            raise GltfpackValidationError(
                "GLTFPACK_NAMES_LOST", f"Nós nomeados perdidos na otimização: {', '.join(lost[:10])}{'...' if len(lost) > 10 else ''}."
            )
    if verify_names and options.keep_materials:
        lost = sorted(set(original.material_names) - set(summary.material_names))
        if lost:
            raise GltfpackValidationError(
                "GLTFPACK_NAMES_LOST", f"Materiais nomeados perdidos na otimização: {', '.join(lost[:10])}{'...' if len(lost) > 10 else ''}."
            )
    if options.compression != "none" and original.mesh_count and EXT_MESHOPT not in summary.extensions_used:
        issues.append(
            Issue(IssueLevel.WARNING, "GLTFPACK_EXTENSION_ABSENT", f"{EXT_MESHOPT} esperada, mas ausente na saída.", name)
        )
    if options.texture_compression != "none" and summary.image_count and summary.ktx2_image_count < summary.image_count:
        issues.append(
            Issue(
                IssueLevel.WARNING,
                "GLTFPACK_TEXTURES_NOT_COMPRESSED",
                f"{summary.image_count - summary.ktx2_image_count} de {summary.image_count} imagem(ns) não foram convertidas para KTX2.",
                name,
            )
        )
    if original.generator.lower().startswith("gltfpack"):
        issues.append(
            Issue(IssueLevel.WARNING, "GLTFPACK_ALREADY_OPTIMIZED", "A entrada já foi processada pelo gltfpack; a otimização repetida pode degradar a qualidade.", "<entrada>")
        )
    if source_total and summary.size_bytes >= source_total:
        message = f"A saída ({summary.size_bytes} B) não é menor que a entrada ({source_total} B)."
        if require_smaller:
            raise GltfpackValidationError("GLTFPACK_NOT_SMALLER", message)
        issues.append(Issue(IssueLevel.WARNING, "GLTFPACK_NOT_SMALLER", message, name))
    return issues


# ---------------------------------------------------------------------------
# Staging, commit e restauração
# ---------------------------------------------------------------------------


class StagedOptimization:
    """Resultado de otimização em staging: o original permanece intocado.

    Use como gerenciador de contexto: sem ``commit`` explícito, a saída ``__exit__``
    descarta o staging. Atributos: ``result`` (métricas do resultado em staging) e
    ``path`` (GLB otimizado para pré-visualização).
    """

    def __init__(self, source: Path, stage_dir: Path, staged: Path, result: GltfpackResult, resources: frozenset[str]) -> None:
        self.source = source
        self.path = staged
        self.result = result
        self._stage_dir = stage_dir
        self._resources = resources
        self._closed = False

    def __enter__(self) -> StagedOptimization:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.discard()

    def discard(self) -> None:
        """Remove a pasta de staging (idempotente). O original nunca é afetado."""
        if self._closed:
            return
        self._closed = True
        try:
            shutil.rmtree(self._stage_dir)
        except FileNotFoundError:
            pass
        except OSError as exc:
            LOGGER.warning("Não foi possível remover o staging do gltfpack (%s): %s", self._stage_dir.name, exc)

    def commit(
        self,
        destination: str | Path | None = None,
        *,
        overwrite: bool = False,
        backup_original: bool = False,
    ) -> GltfpackResult:
        """Promove o resultado ao destino por troca atômica, com rollback.

        Args:
            destination: Destino ``.glb`` (padrão ``<nome>.optimized.glb`` ao lado da origem).
            overwrite: Permite substituir um destino existente diferente da origem.
            backup_original: Obrigatório quando o destino é a própria origem; o original
                é preservado em ``<nome>.original.glb`` (nunca sobrescrito).

        Returns:
            ``GltfpackResult`` promovido, com ``artifact`` e ``backup`` preenchidos.

        Raises:
            GltfpackOptionError: Destino sem extensão ``.glb`` ou staging já encerrado.
            GltfpackCommitError: Destino existente sem ``overwrite``, substituição da
                origem sem backup, divergência de hash ou falha de E/S (rollback aplicado).
        """
        if self._closed:
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", "O staging já foi promovido ou descartado.")
        target = Path(destination).expanduser().resolve() if destination is not None else default_destination(self.source)
        if target.suffix.lower() != OUTPUT_SUFFIX:
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", f"O destino deve terminar em {OUTPUT_SUFFIX}; recebido {target.suffix or '(nenhuma)'}.")
        if target.is_dir():
            raise GltfpackCommitError("GLTFPACK_COMMIT_FAILED", f"O destino é uma pasta: {target.name}.")
        in_place = target.exists() and _same_file(target, self.source)
        if str(target) in self._resources:
            raise GltfpackCommitError("GLTFPACK_WOULD_OVERWRITE_SOURCE", "O destino coincide com um recurso da entrada; escolha outro caminho.")
        if in_place and not backup_original:
            raise GltfpackCommitError(
                "GLTFPACK_WOULD_OVERWRITE_SOURCE",
                "O destino é o próprio arquivo de origem; informe backup_original=True para preservar o original.",
            )
        if target.exists() and not in_place and not overwrite:
            raise GltfpackCommitError("GLTFPACK_DESTINATION_EXISTS", f"O destino já existe: {target.name}. Use overwrite para substituí-lo.")
        target.parent.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:8]
        temp = target.with_name(f".{target.name}.{token}.tmp")
        rollback: Path | None = None
        backup: Path | None = None
        try:
            shutil.copyfile(self.path, temp)
            if _file_sha256(temp) != self.result.output_sha256:
                raise GltfpackCommitError("GLTFPACK_COMMIT_FAILED", "Divergência de SHA-256 ao copiar o resultado para o destino.")
            if target.exists():
                if in_place:
                    backup = _unique_backup_path(target)
                    os.replace(target, backup)
                    rollback = backup
                else:
                    rollback = target.with_name(f".{target.name}.{token}.rollback")
                    os.replace(target, rollback)
            try:
                os.replace(temp, target)
            except OSError:
                if rollback is not None:
                    os.replace(rollback, target)
                    backup = None
                    rollback = None
                raise
        except GltfpackCommitError:
            raise
        except OSError as exc:
            raise GltfpackCommitError("GLTFPACK_COMMIT_FAILED", f"Falha ao gravar {target.name}; o original foi preservado: {exc}") from exc
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError as exc:
                    LOGGER.warning("Não foi possível remover o temporário %s: %s", temp.name, exc)
        if rollback is not None and not in_place:
            try:
                rollback.unlink()
            except OSError as exc:
                LOGGER.warning("Não foi possível remover o arquivo substituído %s: %s", rollback.name, exc)
        artifact = ExportArtifact(
            path=str(target),
            format="glb",
            size_bytes=target.stat().st_size,
            sha256=self.result.output_sha256,
            auxiliary_files=(str(backup),) if backup else (),
            exporter=f"gltfpack {self.result.tool_version}",
        )
        committed = replace(
            self.result,
            destination=str(target),
            staged_path=None,
            backup=str(backup) if backup else None,
            committed=True,
            artifact=artifact,
        )
        self.result = committed
        self.discard()
        LOGGER.info("GLB otimizado promovido para %s (razão de tamanho %.3f)", target.name, committed.size_ratio)
        return committed


def stage_optimization(
    source: str | Path,
    *,
    options: GltfpackOptions | None = None,
    tool: GltfpackTool | None = None,
    executable: str | Path | None = None,
    allowed_required_extensions: Iterable[str] | None = None,
    require_smaller: bool = False,
    verify_names: bool = True,
    timeout: float = DEFAULT_TIMEOUT_S,
    staging_parent: str | Path | None = None,
    runner: Runner | None = None,
) -> StagedOptimization:
    """Executa o ``gltfpack`` em staging e verifica o resultado sem tocar no original.

    Args:
        source: GLB/glTF de entrada (somente leitura).
        options: Opções de otimização (padrão: quantização, sem compressão de malha/textura).
        tool: Executável já sondado (``require_gltfpack``); tem prioridade sobre ``executable``.
        executable: Caminho do executável quando ``tool`` não é informado (detecção automática
            se também omitido).
        allowed_required_extensions: Extensões que a saída pode exigir (política do perfil);
            ``None`` aceita as extensões conhecidas do gltfpack.
        require_smaller: Trata saída maior ou igual à entrada como erro.
        verify_names: Exige que nós/materiais nomeados da entrada sobrevivam quando
            ``keep_nodes``/``keep_materials`` estão ativos (protege âncoras do catálogo).
        timeout: Limite de tempo da execução (segundos).
        staging_parent: Pasta onde criar o staging (padrão: pasta temporária do sistema).
        runner: Executor injetável (testes).

    Returns:
        ``StagedOptimization`` pronto para ``commit``/``discard``.

    Raises:
        GltfpackOptionError: Opções inválidas ou ``timeout`` não positivo.
        GltfpackUnavailableError: ``gltfpack`` ausente ou sem as opções necessárias.
        GltfpackInputError: Entrada ausente, corrompida ou com Draco.
        GltfpackExecutionError: Falha, timeout ou ausência de saída do ``gltfpack``.
        GltfpackValidationError: Saída estruturalmente inválida ou fora da política.
    """
    config = options or GltfpackOptions()
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", f"timeout deve ser positivo; recebido {timeout!r}.")
    origin = Path(source).expanduser().resolve()
    original = summarize_gltf(origin)
    unsupported = sorted(set(original.extensions_required) & UNSUPPORTED_INPUT_EXTENSIONS)
    if unsupported:
        raise GltfpackInputError(
            "GLTFPACK_INPUT_UNSUPPORTED",
            f"O gltfpack não lê {', '.join(unsupported)}; reexporte sem compressão Draco antes de otimizar.",
        )
    resolved_tool = tool or require_gltfpack(executable, runner=runner)
    missing = resolved_tool.missing_flags(config.required_flags())
    if missing:
        raise GltfpackUnavailableError(
            "GLTFPACK_TOOL_MISSING_FLAG",
            f"Este gltfpack ({resolved_tool.version or 'versão desconhecida'}) não oferece as opções {', '.join(missing)}; "
            "atualize o executável ou ajuste as opções.",
        )
    allowed = frozenset(allowed_required_extensions) if allowed_required_extensions is not None else None
    run = runner or _default_runner
    parent = Path(staging_parent).expanduser().resolve() if staging_parent is not None else None
    if parent is not None:
        parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix="catalog-anchor-gltfpack-", dir=str(parent) if parent else None)).resolve()
    staged = stage_dir / f"{origin.stem}{OUTPUT_SUFFIX}"
    ready = False
    try:
        command = build_command(resolved_tool.path, origin, staged, config)
        replacements = {str(stage_dir): "<staging>", str(origin.parent): "<pasta>"}
        started = time.monotonic()
        LOGGER.info("Executando gltfpack sobre %s", origin.name)
        try:
            completed = run(command, timeout=float(timeout), cwd=str(stage_dir))
        except subprocess.TimeoutExpired as exc:
            raise GltfpackExecutionError("GLTFPACK_TIMEOUT", f"O gltfpack excedeu {timeout:g}s em {origin.name}.") from exc
        except OSError as exc:
            raise GltfpackExecutionError("GLTFPACK_TOOL_FAILED", f"Falha ao iniciar o gltfpack: {exc}") from exc
        duration = time.monotonic() - started
        if completed.returncode != 0:
            diagnostic = _sanitize(f"{completed.stderr or ''}\n{completed.stdout or ''}", replacements)
            hint = " Texturas KTX2 podem exigir um gltfpack compilado com suporte a Basis." if config.texture_compression != "none" else ""
            raise GltfpackExecutionError(
                "GLTFPACK_TOOL_FAILED",
                f"O gltfpack terminou com código {completed.returncode} em {origin.name}.{hint} Saída: {diagnostic or '(vazia)'}",
            )
        if not staged.is_file() or staged.stat().st_size == 0:
            raise GltfpackExecutionError("GLTFPACK_TOOL_FAILED", f"O gltfpack não gerou o arquivo de saída para {origin.name}.")
        try:
            summary = summarize_gltf(staged, allow_external=False)
        except GltfpackInputError as exc:
            raise GltfpackValidationError("GLTFPACK_OUTPUT_INVALID", f"Saída inválida: {exc}") from exc
        source_total = original.size_bytes + sum(Path(item).stat().st_size for item in original.resources)
        issues = _verify_output(summary, original, config, allowed, source_total, require_smaller, verify_names)
        version = resolved_tool.version
        if version is None:
            match = _VERSION_PATTERN.search(summary.generator)
            version = match.group(1) if match else "unknown"
        output_hash = _file_sha256(staged)
        result = GltfpackResult(
            source=str(origin),
            destination=None,
            staged_path=str(staged),
            backup=None,
            committed=False,
            tool_name=Path(resolved_tool.path).name,
            tool_version=version,
            command=_loggable_command(config),
            options=config.to_dict(),
            source_bytes=source_total,
            output_bytes=summary.size_bytes,
            size_ratio=round(summary.size_bytes / source_total, 6) if source_total else 0.0,
            source_sha256=_file_sha256(origin),
            output_sha256=output_hash,
            extensions_used=summary.extensions_used,
            extensions_required=summary.extensions_required,
            duration_s=duration,
            issues=tuple(issues),
        )
        ready = True
        return StagedOptimization(origin, stage_dir, staged, result, frozenset(original.resources))
    finally:
        if not ready:
            try:
                shutil.rmtree(stage_dir)
            except OSError as exc:
                LOGGER.warning("Não foi possível limpar o staging do gltfpack (%s): %s", stage_dir.name, exc)


def optimize_glb(
    source: str | Path,
    destination: str | Path | None = None,
    *,
    options: GltfpackOptions | None = None,
    tool: GltfpackTool | None = None,
    executable: str | Path | None = None,
    in_place: bool = False,
    overwrite: bool = False,
    allowed_required_extensions: Iterable[str] | None = None,
    require_smaller: bool = False,
    verify_names: bool = True,
    timeout: float = DEFAULT_TIMEOUT_S,
    runner: Runner | None = None,
) -> GltfpackResult:
    """Otimiza um GLB/glTF com o ``gltfpack`` (staging, verificação, troca atômica).

    O original nunca é destruído: sem ``in_place`` o resultado vai para um arquivo novo
    (padrão ``<nome>.optimized.glb``); com ``in_place=True`` o original é preservado em
    ``<nome>.original.glb`` e pode ser restaurado com ``restore_original``.

    Args:
        source: GLB/glTF de entrada.
        destination: Destino ``.glb``; incompatível com ``in_place``.
        options: Opções de otimização.
        tool: Executável já sondado.
        executable: Caminho do executável (detecção automática quando omitido).
        in_place: Substitui a origem (exige origem ``.glb``), mantendo backup.
        overwrite: Permite substituir um destino existente.
        allowed_required_extensions: Extensões permitidas pela política do perfil.
        require_smaller: Trata saída não menor que a entrada como erro.
        verify_names: Verifica a preservação de nós/materiais nomeados.
        timeout: Limite de tempo (segundos).
        runner: Executor injetável (testes).

    Returns:
        ``GltfpackResult`` promovido (``committed=True``).

    Raises:
        GltfpackOptionError: Combinação inválida (``in_place`` com ``destination`` ou origem ``.gltf``).
        GltfpackUnavailableError: ``gltfpack`` ausente/incompatível.
        GltfpackInputError: Entrada inválida.
        GltfpackExecutionError: Falha do ``gltfpack``.
        GltfpackValidationError: Saída reprovada na verificação.
        GltfpackCommitError: Falha ao promover (rollback aplicado).
    """
    origin = Path(source).expanduser().resolve()
    if in_place:
        if destination is not None:
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", "in_place é incompatível com destination.")
        if origin.suffix.lower() != OUTPUT_SUFFIX:
            raise GltfpackOptionError("GLTFPACK_OPTION_INVALID", "in_place exige uma origem .glb (a saída é sempre GLB).")
    with stage_optimization(
        origin,
        options=options,
        tool=tool,
        executable=executable,
        allowed_required_extensions=allowed_required_extensions,
        require_smaller=require_smaller,
        verify_names=verify_names,
        timeout=timeout,
        runner=runner,
    ) as staged:
        target = origin if in_place else (Path(destination).expanduser().resolve() if destination is not None else default_destination(origin))
        return staged.commit(target, overwrite=overwrite, backup_original=in_place)


def restore_original(backup: str | Path, target: str | Path, *, keep_backup: bool = False) -> Path:
    """Restaura o original a partir do backup gerado por ``optimize_glb(in_place=True)``.

    Args:
        backup: Arquivo de backup (GLB estruturalmente válido).
        target: Arquivo a restaurar (normalmente a origem substituída).
        keep_backup: Mantém o backup após a restauração.

    Returns:
        Caminho do arquivo restaurado.

    Raises:
        GltfpackInputError: Backup ausente ou corrompido.
        GltfpackCommitError: Falha de E/S (o alvo permanece como estava).
    """
    source = Path(backup).expanduser().resolve()
    destination = Path(target).expanduser().resolve()
    summarize_gltf(source)
    if source == destination or (destination.exists() and os.path.samefile(source, destination)):
        # Backup e alvo são o mesmo arquivo: restaurar não tem o que copiar e remover o "backup" apagaria a única cópia.
        raise GltfpackInputError("GLTFPACK_RESTORE_SAME_FILE", f"O backup e o alvo são o mesmo arquivo ({source.name}); nada a restaurar.")
    temp = destination.with_name(f".{destination.name}.{uuid.uuid4().hex[:8]}.restore")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, temp)
        os.replace(temp, destination)
    except OSError as exc:
        raise GltfpackCommitError("GLTFPACK_COMMIT_FAILED", f"Falha ao restaurar {destination.name}: {exc}") from exc
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError as exc:
                LOGGER.warning("Não foi possível remover o temporário %s: %s", temp.name, exc)
    if not keep_backup:
        try:
            source.unlink()
        except OSError as exc:
            LOGGER.warning("Não foi possível remover o backup %s: %s", source.name, exc)
    return destination


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "GLTFPACK_ENV_VARS",
    "GltfSummary",
    "GltfpackCommitError",
    "GltfpackError",
    "GltfpackExecutionError",
    "GltfpackInputError",
    "GltfpackOptionError",
    "GltfpackOptions",
    "GltfpackResult",
    "GltfpackTool",
    "GltfpackUnavailableError",
    "GltfpackValidationError",
    "OPTIMIZATION_POLICIES",
    "OptimizationPolicy",
    "StagedOptimization",
    "build_command",
    "default_destination",
    "find_gltfpack",
    "optimize_glb",
    "policy_for_target",
    "probe_gltfpack",
    "require_gltfpack",
    "restore_original",
    "stage_optimization",
    "summarize_gltf",
]
