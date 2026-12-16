"""Exportador USD/USDA/USDC/USDZ real via ``bpy.ops.wm.usd_export`` com validação estrutural.

Propósito
    Executar o exportador USD oficial do Blender (Hydra/OpenUSD), exigir status
    ``FINISHED`` e validar o resultado sem OpenUSD instalado:

    * ``.usda``: cabeçalho ``#usda <versão>``, UTF-8, ao menos um prim, sintaxe léxica de
      strings/caminhos de asset e referências ``@...@`` relativas, confinadas e existentes
      (inclusive padrões ``<UDIM>``);
    * ``.usdc``: bootstrap ``PXR-USDC`` com versão e ``tocOffset`` coerentes com o tamanho
      do arquivo (a tabela de seções é verificada como aviso não bloqueante);
    * ``.usd``: detecta a codificação (ASCII ou crate) e aplica a regra correspondente;
    * ``.usdz``: ZIP sem compressão nem criptografia, primeira entrada ``.usd*`` válida,
      dados de cada entrada alinhados a 64 bytes, nomes confinados, CRC íntegro e
      referências da camada raiz ASCII resolvidas dentro do pacote.

    O retorno é o mesmo ``ExportArtifact`` dos exportadores FBX/glTF, com SHA-256 e as
    texturas gravadas pelo Blender na pasta ``textures/`` como arquivos auxiliares.

Limites
    * Não substitui ``usdchecker``/``usdview``: não avalia schemas nem composição.
    * Referências de asset dentro de camadas crate (``.usdc``) não são decodificadas
      (tokens comprimidos); por isso a exportação força ``relative_paths`` e cópia das
      texturas para ``textures/`` e detecta os arquivos efetivamente gravados.
    * As opções do operador variam entre Blender 4.2 LTS e 5.x; padrões são filtrados
      pelas propriedades RNA expostas e opções explícitas desconhecidas são rejeitadas.

Códigos adicionais (estáveis)
    ``USDA_NO_MESHES`` (W, o stage não contém nenhuma Mesh), ``USDC_TOC_UNEXPECTED`` (W, tabela de seções fora do
    esperado: não bloqueante) e ``USDZ_UNSUPPORTED_ENTRY`` (entrada que não é camada USD nem asset suportado).
"""

from __future__ import annotations

import hashlib
import io
import logging
import posixpath
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from ..core.report import Issue, IssueLevel
from ..core.results import ExportArtifact

LOGGER = logging.getLogger(__name__)

#: Identificador do operador oficial registrado no artefato.
USD_OPERATOR_IDNAME = "bpy.ops.wm.usd_export"
#: Categoria/nome do operador em ``bpy.ops``.
USD_OPERATOR_PATH = ("wm", "usd_export")
#: Extensões aceitas e o formato registrado no artefato.
USD_SUFFIX_FORMATS: Mapping[str, str] = {".usd": "usd", ".usda": "usda", ".usdc": "usdc", ".usdz": "usdz"}
#: Extensões de camadas USD nativas (primeira entrada obrigatória de um USDZ).
USD_LAYER_SUFFIXES = frozenset({".usd", ".usda", ".usdc"})
#: Assinatura de arquivos crate (binários).
USDC_MAGIC = b"PXR-USDC"
#: Prefixo do cabeçalho de camadas ASCII.
USDA_MAGIC = b"#usda"
#: Tamanho do bootstrap crate: ident[8] + version[8] + tocOffset(int64) + reservado[8 x int64].
USDC_BOOTSTRAP_BYTES = 88
#: Tamanho de cada seção da tabela de conteúdo crate: nome[16] + início(int64) + tamanho(int64).
USDC_SECTION_BYTES = 32
#: Limite defensivo de seções crate antes de considerar a tabela suspeita.
USDC_MAX_SECTIONS = 64
#: Seções presentes em todo crate produzido pelo OpenUSD.
USDC_EXPECTED_SECTIONS = frozenset({"TOKENS", "STRINGS", "FIELDS", "FIELDSETS", "PATHS", "SPECS"})
#: Alinhamento obrigatório dos dados de cada entrada de um USDZ.
USDZ_ALIGNMENT = 64
#: Assinatura do cabeçalho local de entradas ZIP.
ZIP_LOCAL_HEADER_SIGNATURE = b"PK\x03\x04"
#: Tamanho fixo do cabeçalho local ZIP (antes de nome e campo extra).
ZIP_LOCAL_HEADER_BYTES = 30
#: Tipos de arquivo permitidos em USDZ pela especificação (demais geram aviso).
USDZ_ALLOWED_SUFFIXES = frozenset({
    ".usd", ".usda", ".usdc", ".png", ".jpg", ".jpeg", ".exr", ".avif", ".m4a", ".mp3", ".wav",
})
#: Tamanho dos blocos de leitura (hash e varredura de texto).
CHUNK_BYTES = 1024 * 1024
#: Comprimento máximo do início de linha inspecionado para detectar prims.
_LINE_HEAD_CHARS = 256
#: Tamanho máximo de um caminho ``@asset@`` (um ``@`` sem fechamento não pode acumular o arquivo inteiro na memória).
MAX_ASSET_PATH_CHARS = 64 * 1024
#: Quantidade máxima de caminhos de asset coletados de uma camada ASCII.
MAX_USDA_ASSETS = 100_000
#: Nome da pasta onde o Blender grava texturas exportadas.
USD_TEXTURES_DIRNAME = "textures"

_PRIM_LINE = re.compile(r"^\s*(?:def|over|class)(?:\s+([A-Za-z_][\w:]*))?\s*[\"']")
_NORMAL_SPECIAL = re.compile(r"[\"'@#\n]")
_SINGLE_STRING_END = {'"': re.compile(r'[\\\n"]'), "'": re.compile(r"[\\\n']")}
_TRIPLE_STRING_END = {'"""': re.compile(r'\\|\n|"""'), "'''": re.compile(r"\\|\n|'''")}
_SINGLE_ASSET_END = re.compile(r"[@\n]")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:")
_UDIM_TOKEN = "<UDIM>"

#: Opções padrão presentes em todas as versões suportadas (4.2 LTS a 5.x).
_CORE_DEFAULTS: Mapping[str, Any] = {
    "export_animation": False,
    "export_hair": False,
    "export_uvmaps": True,
    "export_normals": True,
    "export_materials": True,
    "use_instancing": False,
    "evaluation_mode": "RENDER",
    "generate_preview_surface": True,
    "relative_paths": True,
}
#: Opções que só são enviadas quando o operador confirma suportá-las.
_VERSIONED_DEFAULTS: Mapping[str, Any] = {
    "export_textures_mode": "NEW",  # Blender 4.4+
    "export_textures": True,  # Blender 4.2/4.3 (substituída por export_textures_mode)
    "overwrite_textures": True,
    "export_mesh_colors": True,
    "export_custom_properties": True,
    "author_blender_name": True,
    "export_cameras": False,
    "export_lights": False,
    "convert_world_material": False,
}
#: Opções controladas pelo exportador; não podem ser sobrescritas.
_RESERVED_OPTIONS = frozenset({"filepath", "selected_objects_only"})
#: Overrides que tornam texturas não portáveis (registrados como aviso de log).
_NON_PORTABLE_OVERRIDES: Mapping[str, Any] = {"relative_paths": False, "export_textures_mode": "KEEP", "export_textures": False}


class ExportError(RuntimeError):
    """Falha explícita na exportação ou validação USD."""


class ExportOptionError(ExportError, ValueError):
    """Opções de exportação USD inválidas, reservadas ou inexistentes nesta versão do Blender."""


class UsdValidationError(ExportError):
    """Violação estrutural de um arquivo USD/USDZ.

    Attributes:
        code: Código estável em MAIÚSCULAS (por exemplo ``USDZ_ENTRY_MISALIGNED``).
        file: Arquivo inspecionado.
        line: Linha (1-based) em camadas ASCII, quando aplicável.
    """

    def __init__(self, code: str, message: str, *, file: Path | str, line: int | None = None) -> None:
        self.code = code
        self.file = str(file)
        self.line = line
        location = Path(self.file).name + (f":{line}" if line is not None else "")
        super().__init__(f"[{code}] {location}: {message}")


@dataclass(frozen=True)
class UsdValidationReport:
    """Resumo estrutural de um arquivo USD validado.

    Attributes:
        path: Caminho absoluto do arquivo.
        encoding: ``"usda"``, ``"usdc"`` ou ``"usdz"``.
        version: Versão declarada (``"1.0"`` em ASCII, ``"0.8.0"`` em crate) ou ``None``.
        prim_count: Prims declarados (camadas ASCII); ``None`` quando não inspecionável.
        mesh_count: Prims ``Mesh`` declarados (camadas ASCII); ``None`` quando não inspecionável.
        asset_paths: Caminhos de asset referenciados (texto original, ordenados).
        auxiliary_files: Arquivos externos referenciados e confinados (ordenados).
        root_layer: Primeira entrada de um USDZ.
        package_entries: Entradas de um USDZ na ordem do arquivo.
        warnings: Avisos não bloqueantes.
    """

    path: str
    encoding: str
    version: str | None = None
    prim_count: int | None = None
    mesh_count: int | None = None
    asset_paths: tuple[str, ...] = ()
    auxiliary_files: tuple[str, ...] = ()
    root_layer: str | None = None
    package_entries: tuple[str, ...] = ()
    warnings: tuple[Issue, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável."""
        return {
            "path": self.path,
            "encoding": self.encoding,
            "version": self.version,
            "prim_count": self.prim_count,
            "mesh_count": self.mesh_count,
            "asset_paths": list(self.asset_paths),
            "auxiliary_files": list(self.auxiliary_files),
            "root_layer": self.root_layer,
            "package_entries": list(self.package_entries),
            "warnings": [item.to_dict() for item in self.warnings],
        }


# ---------------------------------------------------------------------------
# Varredura léxica de camadas ASCII
# ---------------------------------------------------------------------------


@dataclass
class _UsdaScan:
    """Resultado bruto da varredura de uma camada ASCII (interno)."""

    prims: int = 0
    meshes: int = 0
    assets: list[tuple[str, int]] = field(default_factory=list)


class _UsdaScanner:
    """Analisador léxico incremental: ignora strings/comentários e coleta ``@asset@``.

    Processa o texto em blocos (memória constante para arrays gigantes em uma linha) e
    conta prims inspecionando apenas o início de cada linha.
    """

    def __init__(self, file: Path) -> None:
        self.file = file
        self.state = "normal"
        self.quote = ""
        self.asset_triple = False
        self.asset_parts: list[str] = []
        self.asset_chars = 0
        self.asset_line = 0
        self.line = 1
        self.head: list[str] = []
        self.head_len = 0
        self.pending = ""
        self.result = _UsdaScan()

    def _append_head(self, text: str) -> None:
        if text and self.head_len < _LINE_HEAD_CHARS:
            piece = text[: _LINE_HEAD_CHARS - self.head_len]
            self.head.append(piece)
            self.head_len += len(piece)

    def _end_line(self) -> None:
        match = _PRIM_LINE.match("".join(self.head))
        if match is not None:
            self.result.prims += 1
            if match.group(1) == "Mesh":
                self.result.meshes += 1
        self.head = []
        self.head_len = 0
        self.line += 1

    def _add_asset_part(self, chunk: str) -> None:
        self.asset_chars += len(chunk)
        if self.asset_chars > MAX_ASSET_PATH_CHARS:
            raise UsdValidationError(
                "USDA_ASSET_PATH_INVALID",
                f"caminho de asset '@' com mais de {MAX_ASSET_PATH_CHARS} caracteres; o arquivo parece corrompido.",
                file=self.file,
                line=self.asset_line,
            )
        self.asset_parts.append(chunk)

    def _error(self, message: str, line: int | None = None) -> UsdValidationError:
        return UsdValidationError("USDA_SYNTAX_INVALID", message, file=self.file, line=line or self.line)

    def feed(self, text: str, *, final: bool = False) -> None:
        """Consome um bloco de texto; ``final=True`` encerra a varredura."""
        data = self.pending + text
        self.pending = ""
        size = len(data)
        limit = size if final else max(0, size - 2)
        pos = 0
        while pos < limit:
            if self.state == "normal":
                match = _NORMAL_SPECIAL.search(data, pos, limit)
                if match is None:
                    self._append_head(data[pos:limit])
                    pos = limit
                    break
                self._append_head(data[pos:match.start()])
                pos = match.start()
                char = match.group(0)
                if char == "\n":
                    self._end_line()
                    pos += 1
                elif char == "#":
                    self.state = "comment"
                    pos += 1
                elif char in "\"'":
                    self.quote = char * 3 if data.startswith(char * 3, pos) else char
                    self._append_head(char)
                    pos += len(self.quote)
                    self.state = "string"
                else:
                    self.asset_triple = data.startswith("@@@", pos)
                    pos += 3 if self.asset_triple else 1
                    self.asset_parts = []
                    self.asset_chars = 0
                    self.asset_line = self.line
                    self._append_head("@")
                    self.state = "asset"
            elif self.state == "comment":
                index = data.find("\n", pos, limit)
                if index < 0:
                    pos = limit
                    break
                pos = index
                self.state = "normal"
            elif self.state == "string":
                pattern = _SINGLE_STRING_END.get(self.quote) or _TRIPLE_STRING_END[self.quote]
                # Busca até o fim do bloco: um terminador de três aspas que começa em
                # ``limit - 1`` cruza o limite e só é visível com a margem de leitura.
                match = pattern.search(data, pos, size)
                if match is None or (match.start() >= limit and not final):
                    pos = max(pos, limit)
                    break
                token = match.group(0)
                pos = match.start()
                if token == "\\":
                    if pos + 1 < size and data[pos + 1] == "\n":
                        self.line += 1
                    pos += 2
                elif token == "\n":
                    if len(self.quote) == 1:
                        raise self._error("string sem fechamento na mesma linha.")
                    self.line += 1
                    pos += 1
                else:
                    pos += len(token)
                    self.state = "normal"
            else:  # asset
                if self.asset_triple:
                    index = data.find("@@@", pos)
                    if index < 0:
                        chunk = data[pos:limit]
                        self.line += chunk.count("\n")
                        self._add_asset_part(chunk)
                        pos = limit
                        break
                    chunk = data[pos:index]
                    self.line += chunk.count("\n")
                    self._add_asset_part(chunk)
                    pos = index + 3
                    self._finish_asset()
                else:
                    match = _SINGLE_ASSET_END.search(data, pos, limit)
                    if match is None:
                        self._add_asset_part(data[pos:limit])
                        pos = limit
                        break
                    if match.group(0) == "\n":
                        raise UsdValidationError(
                            "USDA_ASSET_PATH_INVALID", "caminho de asset '@' sem fechamento.", file=self.file, line=self.asset_line
                        )
                    self._add_asset_part(data[pos:match.start()])
                    pos = match.start() + 1
                    self._finish_asset()
        if final:
            if self.state in {"string", "asset"}:
                raise self._error("string ou caminho de asset sem fechamento no fim do arquivo.", self.asset_line or self.line)
            self._end_line()
            self.line -= 1
        else:
            self.pending = data[pos:]

    def _finish_asset(self) -> None:
        if len(self.result.assets) >= MAX_USDA_ASSETS:
            raise UsdValidationError(
                "USDA_TOO_MANY_ASSETS",
                f"a camada referencia mais de {MAX_USDA_ASSETS} assets; o arquivo parece corrompido.",
                file=self.file,
                line=self.asset_line,
            )
        self.result.assets.append(("".join(self.asset_parts), self.asset_line))
        self.asset_parts = []
        self.asset_chars = 0
        self.state = "normal"


def _scan_usda_stream(stream: BinaryIO, file: Path) -> _UsdaScan:
    """Decodifica UTF-8 em blocos e executa a varredura léxica."""
    scanner = _UsdaScanner(file)
    reader = io.TextIOWrapper(stream, encoding="utf-8", errors="strict", newline=None)
    try:
        while True:
            try:
                chunk = reader.read(CHUNK_BYTES)
            except UnicodeDecodeError as exc:
                raise UsdValidationError(
                    "USDA_ENCODING_INVALID", "camada ASCII não é UTF-8 válido.", file=file, line=scanner.line
                ) from exc
            if not chunk:
                break
            scanner.feed(chunk)
        scanner.feed("", final=True)
    finally:
        reader.detach()
    return scanner.result


def _parse_usda_header(head: bytes, file: Path) -> str:
    match = re.match(rb"#usda[ \t]+(\d+\.\d+)", head.lstrip(b"\xef\xbb\xbf"))
    if match is None:
        raise UsdValidationError("USD_HEADER_INVALID", "cabeçalho '#usda <versão>' ausente ou malformado.", file=file, line=1)
    return match.group(1).decode("ascii")


# ---------------------------------------------------------------------------
# Crate (.usdc)
# ---------------------------------------------------------------------------


def _validate_crate_bytes(read: Any, size: int, file: Path, warnings: list[Issue], label: str) -> str:
    """Valida o bootstrap crate e inspeciona a tabela de seções.

    Args:
        read: Função ``(offset, length) -> bytes``.
        size: Tamanho total da camada.
        file: Arquivo (ou pacote) para mensagens.
        warnings: Lista que recebe avisos não bloqueantes.
        label: Rótulo da camada nas mensagens/avisos.

    Returns:
        Versão ``"maior.menor.patch"``.

    Raises:
        UsdValidationError: Assinatura, tamanho ou ``tocOffset`` incoerentes.
    """
    if size < USDC_BOOTSTRAP_BYTES:
        raise UsdValidationError("USDC_BOOTSTRAP_INVALID", f"{label}: crate menor que o bootstrap de {USDC_BOOTSTRAP_BYTES} bytes.", file=file)
    bootstrap = read(0, USDC_BOOTSTRAP_BYTES)
    if bootstrap[:8] != USDC_MAGIC:
        raise UsdValidationError("USD_HEADER_INVALID", f"{label}: assinatura 'PXR-USDC' ausente.", file=file)
    major, minor, patch = bootstrap[8], bootstrap[9], bootstrap[10]
    version = f"{major}.{minor}.{patch}"
    toc_offset = int.from_bytes(bootstrap[16:24], "little", signed=True)
    if toc_offset < USDC_BOOTSTRAP_BYTES or toc_offset + 8 > size:
        raise UsdValidationError(
            "USDC_BOOTSTRAP_INVALID",
            f"{label}: tocOffset={toc_offset} fora do arquivo (tamanho={size}); o crate está truncado ou corrompido.",
            file=file,
        )
    count = int.from_bytes(read(toc_offset, 8), "little")
    location = f"{file.name}:{label}" if label != file.name else file.name
    if count == 0 or count > USDC_MAX_SECTIONS or toc_offset + 8 + count * USDC_SECTION_BYTES > size:
        warnings.append(Issue(IssueLevel.WARNING, "USDC_TOC_UNEXPECTED", f"Tabela de seções crate inesperada (seções={count}).", location))
        return version
    table = read(toc_offset + 8, count * USDC_SECTION_BYTES)
    names: set[str] = set()
    for index in range(count):
        record = table[index * USDC_SECTION_BYTES:(index + 1) * USDC_SECTION_BYTES]
        name = record[:16].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        start = int.from_bytes(record[16:24], "little", signed=True)
        length = int.from_bytes(record[24:32], "little", signed=True)
        if start < 0 or length < 0 or start + length > size:
            warnings.append(
                Issue(IssueLevel.WARNING, "USDC_TOC_UNEXPECTED", f"Seção crate {name!r} fora dos limites do arquivo.", location)
            )
        names.add(name)
    missing = sorted(USDC_EXPECTED_SECTIONS - names)
    if missing:
        warnings.append(
            Issue(IssueLevel.WARNING, "USDC_TOC_UNEXPECTED", f"Seções crate esperadas ausentes: {', '.join(missing)}.", location)
        )
    return version


# ---------------------------------------------------------------------------
# Referências de asset
# ---------------------------------------------------------------------------


def _classify_asset(raw: str, file: Path, line: int) -> str | None:
    """Normaliza um caminho de asset relativo; ``None`` para assets vazios.

    Raises:
        UsdValidationError: Caminho absoluto, URL ou NUL (não portáveis).
    """
    value = raw.strip()
    if not value:
        return None
    if "\x00" in value:
        raise UsdValidationError("USD_ASSET_NOT_PORTABLE", "caminho de asset contém NUL.", file=file, line=line)
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PATH.match(normalized) or _URL_SCHEME.match(normalized):
        raise UsdValidationError(
            "USD_ASSET_NOT_PORTABLE",
            f"asset {value!r} usa caminho absoluto/URL; exporte com relative_paths=True e texturas copiadas (modo NEW).",
            file=file,
            line=line,
        )
    return normalized


def _udim_regex(name: str) -> re.Pattern[str]:
    return re.compile("^" + re.escape(name).replace(re.escape(_UDIM_TOKEN), r"\d{4}") + "$")


def _resolve_disk_asset(normalized: str, base: Path, root: Path, file: Path, line: int) -> list[Path]:
    """Resolve asset relativo em disco; padrões ``<UDIM>`` exigem ao menos um tile."""
    if _UDIM_TOKEN in normalized:
        directory_part, _, name = normalized.rpartition("/")
        directory = (base / directory_part).resolve() if directory_part else base
        _ensure_confined(directory, root, normalized, file, line)
        pattern = _udim_regex(name)
        tiles = sorted(item.resolve() for item in directory.glob("*") if item.is_file() and pattern.match(item.name)) if directory.is_dir() else []
        if not tiles:
            raise UsdValidationError("USD_ASSET_MISSING", f"nenhum tile UDIM encontrado para {normalized!r}.", file=file, line=line)
        for tile in tiles:
            _ensure_confined(tile, root, normalized, file, line)
        return tiles
    candidate = (base / normalized).resolve()
    _ensure_confined(candidate, root, normalized, file, line)
    if not candidate.is_file():
        raise UsdValidationError(
            "USD_ASSET_MISSING", f"asset referenciado não encontrado: {normalized!r}.", file=file, line=line
        )
    return [candidate]


def _ensure_confined(candidate: Path, root: Path, raw: str, file: Path, line: int) -> None:
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise UsdValidationError(
            "USD_ASSET_NOT_CONFINED", f"asset {raw!r} escapa da pasta de exportação.", file=file, line=line
        ) from exc


def _scan_disk_layer(layer: Path, root: Path, visited: set[Path], auxiliary: set[Path], assets: set[str]) -> _UsdaScan:
    """Varre uma camada ASCII em disco e, recursivamente, camadas ASCII referenciadas."""
    visited.add(layer)
    with layer.open("rb") as stream:
        scan = _scan_usda_stream(stream, layer)
    for raw, line in scan.assets:
        normalized = _classify_asset(raw, layer, line)
        if normalized is None:
            continue
        assets.add(raw)
        for resolved in _resolve_disk_asset(normalized, layer.parent, root, layer, line):
            auxiliary.add(resolved)
            if resolved not in visited and resolved.suffix.lower() in USD_LAYER_SUFFIXES and _sniff_disk_encoding(resolved) == "usda":
                _scan_disk_layer(resolved, root, visited, auxiliary, assets)
    return scan


def _sniff_disk_encoding(path: Path) -> str | None:
    with path.open("rb") as stream:
        head = stream.read(16)
    if head.startswith(USDC_MAGIC):
        return "usdc"
    if head.lstrip(b"\xef\xbb\xbf").startswith(USDA_MAGIC):
        return "usda"
    return None


# ---------------------------------------------------------------------------
# Validação por codificação
# ---------------------------------------------------------------------------


def _validate_usda(path: Path) -> UsdValidationReport:
    with path.open("rb") as stream:
        version = _parse_usda_header(stream.read(64), path)
    auxiliary: set[Path] = set()
    assets: set[str] = set()
    root = path.parent
    scan = _scan_disk_layer(path, root, set(), auxiliary, assets)
    if scan.prims == 0:
        raise UsdValidationError(
            "USDA_NO_PRIMS", "camada sem prims (def/over/class); verifique escopo/seleção da exportação.", file=path
        )
    warnings: list[Issue] = []
    if scan.meshes == 0:
        warnings.append(Issue(IssueLevel.WARNING, "USDA_NO_MESHES", "Camada não declara prims Mesh.", path.name))
    auxiliary.discard(path)
    return UsdValidationReport(
        path=str(path),
        encoding="usda",
        version=version,
        prim_count=scan.prims,
        mesh_count=scan.meshes,
        asset_paths=tuple(sorted(assets)),
        auxiliary_files=tuple(sorted(str(item) for item in auxiliary)),
        warnings=tuple(warnings),
    )


def _validate_usdc(path: Path) -> UsdValidationReport:
    size = path.stat().st_size
    warnings: list[Issue] = []
    with path.open("rb") as stream:

        def read(offset: int, length: int) -> bytes:
            stream.seek(offset)
            return stream.read(length)

        version = _validate_crate_bytes(read, size, path, warnings, path.name)
    return UsdValidationReport(path=str(path), encoding="usdc", version=version, warnings=tuple(warnings))


def _safe_entry_name(name: str, file: Path) -> str:
    if not name or "\x00" in name or "\\" in name or name.startswith("/") or _DRIVE_PATH.match(name):
        raise UsdValidationError("USDZ_ENTRY_NAME_INVALID", f"entrada com nome não portável: {name!r}.", file=file)
    normalized = posixpath.normpath(name)
    if normalized == ".." or normalized.startswith("../") or normalized != name.rstrip("/"):
        raise UsdValidationError("USDZ_ENTRY_NAME_INVALID", f"entrada com nome não canônico ou fora do pacote: {name!r}.", file=file)
    return name


def _check_usdz_alignment(stream: BinaryIO, info: zipfile.ZipInfo, file: Path) -> int:
    """Confere o cabeçalho local da entrada e retorna o deslocamento alinhado dos dados."""
    stream.seek(info.header_offset)
    header = stream.read(ZIP_LOCAL_HEADER_BYTES)
    if len(header) != ZIP_LOCAL_HEADER_BYTES or header[:4] != ZIP_LOCAL_HEADER_SIGNATURE:
        raise UsdValidationError("USDZ_NOT_ZIP", f"cabeçalho local ZIP inválido para {info.filename!r}.", file=file)
    name_length = int.from_bytes(header[26:28], "little")
    extra_length = int.from_bytes(header[28:30], "little")
    data_offset = info.header_offset + ZIP_LOCAL_HEADER_BYTES + name_length + extra_length
    if data_offset % USDZ_ALIGNMENT:
        raise UsdValidationError(
            "USDZ_ENTRY_MISALIGNED",
            f"dados de {info.filename!r} começam no byte {data_offset}, não alinhado a {USDZ_ALIGNMENT}; "
            "reempacote com o exportador do Blender ou usdzip.",
            file=file,
        )
    return data_offset


def _resolve_package_assets(
    archive: zipfile.ZipFile, layer_name: str, entries: set[str], file: Path, assets: set[str], visited: set[str]
) -> None:
    """Confere referências de camadas ASCII empacotadas contra as entradas do USDZ."""
    visited.add(layer_name)
    with archive.open(layer_name) as stream:
        scan = _scan_usda_stream(stream, file)  # type: ignore[arg-type]
    base = posixpath.dirname(layer_name)
    for raw, line in scan.assets:
        normalized = _classify_asset(raw, file, line)
        if normalized is None:
            continue
        assets.add(raw)
        target = posixpath.normpath(posixpath.join(base, normalized))
        if target == ".." or target.startswith("../"):
            raise UsdValidationError("USD_ASSET_NOT_CONFINED", f"asset {raw!r} escapa do pacote USDZ.", file=file, line=line)
        if _UDIM_TOKEN in target:
            pattern = _udim_regex(posixpath.basename(target))
            directory = posixpath.dirname(target)
            matches = [entry for entry in entries if posixpath.dirname(entry) == directory and pattern.match(posixpath.basename(entry))]
            if not matches:
                raise UsdValidationError("USD_ASSET_MISSING", f"nenhum tile UDIM empacotado para {raw!r}.", file=file, line=line)
            continue
        if target not in entries:
            raise UsdValidationError("USD_ASSET_MISSING", f"asset {raw!r} não está dentro do pacote USDZ.", file=file, line=line)
        if target not in visited and posixpath.splitext(target)[1].lower() in USD_LAYER_SUFFIXES:
            with archive.open(target) as nested:
                if nested.read(len(USDA_MAGIC)) == USDA_MAGIC:
                    _resolve_package_assets(archive, target, entries, file, assets, visited)


def _validate_usdz(path: Path) -> UsdValidationReport:
    if not zipfile.is_zipfile(path):
        raise UsdValidationError("USDZ_NOT_ZIP", "USDZ não é um arquivo ZIP válido.", file=path)
    warnings: list[Issue] = []
    assets: set[str] = set()
    try:
        with zipfile.ZipFile(path) as archive, path.open("rb") as raw_stream:
            infos = sorted((info for info in archive.infolist() if not info.is_dir()), key=lambda item: item.header_offset)
            if not infos:
                raise UsdValidationError("USDZ_EMPTY", "pacote USDZ sem arquivos.", file=path)
            names: list[str] = []
            data_offsets: dict[str, int] = {}
            seen: set[str] = set()
            for info in infos:
                name = _safe_entry_name(info.filename, path)
                if name in seen:
                    raise UsdValidationError("USDZ_DUPLICATE_ENTRY", f"entrada duplicada: {name!r}.", file=path)
                seen.add(name)
                names.append(name)
                if info.flag_bits & 0x1:
                    raise UsdValidationError("USDZ_ENCRYPTED_ENTRY", f"entrada criptografada: {name!r}.", file=path)
                if info.compress_type != zipfile.ZIP_STORED:
                    raise UsdValidationError(
                        "USDZ_COMPRESSED_ENTRY", f"entrada comprimida: {name!r}; USDZ exige armazenamento sem compressão.", file=path
                    )
                data_offsets[name] = _check_usdz_alignment(raw_stream, info, path)
                if posixpath.splitext(name)[1].lower() not in USDZ_ALLOWED_SUFFIXES:
                    warnings.append(
                        Issue(IssueLevel.WARNING, "USDZ_UNSUPPORTED_ENTRY", f"Tipo de arquivo fora da especificação USDZ: {name!r}.", path.name)
                    )
            root_layer = names[0]
            if posixpath.splitext(root_layer)[1].lower() not in USD_LAYER_SUFFIXES:
                raise UsdValidationError(
                    "USDZ_ROOT_LAYER_INVALID", f"a primeira entrada ({root_layer!r}) deve ser uma camada .usd/.usda/.usdc.", file=path
                )
            corrupted = archive.testzip()
            if corrupted is not None:
                raise UsdValidationError("USDZ_CRC_MISMATCH", f"CRC divergente na entrada {corrupted!r}.", file=path)
            root_info = infos[0]
            with archive.open(root_layer) as stream:
                head = stream.read(64)
            prim_count: int | None = None
            mesh_count: int | None = None
            if head.startswith(USDC_MAGIC):
                # Entradas USDZ são armazenadas sem compressão: o crate é lido direto do pacote.
                base_offset = data_offsets[root_layer]

                def read(offset: int, length: int) -> bytes:
                    raw_stream.seek(base_offset + offset)
                    return raw_stream.read(max(0, min(length, root_info.file_size - offset)))

                version = _validate_crate_bytes(read, root_info.file_size, path, warnings, root_layer)
                encoding_note = "usdc"
            else:
                version = _parse_usda_header(head, path)
                entries = set(names)
                with archive.open(root_layer) as stream:
                    scan = _scan_usda_stream(stream, path)  # type: ignore[arg-type]
                if scan.prims == 0:
                    raise UsdValidationError("USDA_NO_PRIMS", "camada raiz do USDZ sem prims.", file=path)
                prim_count, mesh_count = scan.prims, scan.meshes
                _resolve_package_assets(archive, root_layer, entries, path, assets, set())
                encoding_note = "usda"
            LOGGER.debug("USDZ %s: camada raiz %s (%s)", path.name, root_layer, encoding_note)
    except zipfile.BadZipFile as exc:
        raise UsdValidationError("USDZ_NOT_ZIP", f"ZIP corrompido: {exc}", file=path) from exc
    return UsdValidationReport(
        path=str(path),
        encoding="usdz",
        version=version,
        prim_count=prim_count,
        mesh_count=mesh_count,
        asset_paths=tuple(sorted(assets)),
        root_layer=root_layer,
        package_entries=tuple(names),
        warnings=tuple(warnings),
    )


def validate_usd_file(path: str | Path) -> UsdValidationReport:
    """Valida estruturalmente um arquivo ``.usd``/``.usda``/``.usdc``/``.usdz``.

    Args:
        path: Arquivo exportado.

    Returns:
        ``UsdValidationReport`` com codificação, versão, contagens e auxiliares.

    Raises:
        UsdValidationError: Arquivo ausente, extensão não suportada, cabeçalho inválido,
            crate truncado, pacote USDZ fora da especificação ou asset inválido.
    """
    output = Path(path).expanduser().resolve()
    suffix = output.suffix.lower()
    if suffix not in USD_SUFFIX_FORMATS:
        raise UsdValidationError("USD_EXTENSION_INVALID", f"extensão não suportada: {output.suffix or '(nenhuma)'}.", file=output)
    if not output.is_file():
        raise UsdValidationError("USD_FILE_MISSING", "arquivo USD ausente.", file=output)
    if output.stat().st_size < len(USDC_MAGIC):
        raise UsdValidationError("USD_FILE_TOO_SMALL", "arquivo USD pequeno demais para conter cabeçalho.", file=output)
    if suffix == ".usdz":
        return _validate_usdz(output)
    encoding = _sniff_disk_encoding(output)
    if suffix == ".usda" and encoding != "usda":
        raise UsdValidationError("USD_HEADER_INVALID", "arquivo .usda sem cabeçalho '#usda'.", file=output, line=1)
    if suffix == ".usdc" and encoding != "usdc":
        raise UsdValidationError("USD_HEADER_INVALID", "arquivo .usdc sem assinatura 'PXR-USDC'.", file=output)
    if encoding == "usda":
        return _validate_usda(output)
    if encoding == "usdc":
        return _validate_usdc(output)
    raise UsdValidationError("USD_HEADER_INVALID", "conteúdo não começa com '#usda' nem 'PXR-USDC'.", file=output)


# ---------------------------------------------------------------------------
# Exportação via Blender
# ---------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_bpy(bpy_module: Any | None) -> Any:
    if bpy_module is not None:
        return bpy_module
    try:
        import bpy  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ExportError("Exportação USD real exige execução dentro do Blender (bpy indisponível).") from exc
    return bpy


def _resolve_operator(bpy_module: Any) -> Any:
    category, name = USD_OPERATOR_PATH
    submodule = getattr(getattr(bpy_module, "ops", None), category, None)
    operator = getattr(submodule, name, None) if submodule is not None and name in dir(submodule) else None
    if operator is None or not callable(operator):
        raise ExportError(
            "Exportador USD (bpy.ops.wm.usd_export) indisponível neste build do Blender; "
            "use um build oficial 4.2 LTS ou superior compilado com suporte a USD."
        )
    return operator


def operator_property_names(operator: Any) -> frozenset[str] | None:
    """Lista as propriedades RNA expostas pelo operador USD.

    Args:
        operator: Objeto chamável de ``bpy.ops`` (ou dublê de teste).

    Returns:
        Identificadores suportados, ou ``None`` quando a introspecção não é possível.
    """
    getter = getattr(operator, "get_rna_type", None)
    if not callable(getter):
        return None
    try:
        rna_type = getter()
    except (KeyError, RuntimeError, AttributeError, TypeError) as exc:
        LOGGER.debug("Introspecção RNA indisponível para o operador USD: %s", exc)
        return None
    properties = getattr(rna_type, "properties", None)
    if properties is None:
        return None
    names = {identifier for identifier in (getattr(item, "identifier", None) for item in properties) if isinstance(identifier, str)}
    names.discard("rna_type")
    return frozenset(names) or None


def default_usd_operator_options(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    supported: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Monta as opções padrão do operador USD compatíveis com a versão em execução.

    Args:
        filepath: Caminho absoluto de saída.
        selected_only: Exporta apenas a seleção.
        supported: Propriedades suportadas (``operator_property_names``) ou ``None``.

    Returns:
        Dicionário para ``bpy.ops.wm.usd_export``. Quando ambos existem, prefere
        ``export_textures_mode`` (4.4+) ao legado ``export_textures``.
    """
    options: dict[str, Any] = {"filepath": str(filepath), "selected_objects_only": bool(selected_only)}
    for name, value in _CORE_DEFAULTS.items():
        if supported is None or name in supported:
            options[name] = value
    if supported is not None:
        for name, value in _VERSIONED_DEFAULTS.items():
            if name in supported:
                options[name] = value
        if "export_textures_mode" in options:
            options.pop("export_textures", None)
    return options


def _merge_user_options(options: dict[str, Any], user: Mapping[str, Any] | None, supported: frozenset[str] | None) -> dict[str, Any]:
    if user is None:
        return options
    if not isinstance(user, Mapping):
        raise ExportOptionError(f"operator_options deve ser um dicionário; recebido: {type(user).__name__}.")
    for key in user:
        if not isinstance(key, str) or not key:
            raise ExportOptionError(f"Nome de opção USD inválido: {key!r}.")
        if key in _RESERVED_OPTIONS:
            raise ExportOptionError(f"A opção {key!r} é controlada pelo exportador (use os parâmetros filepath/selected_only).")
        if supported is not None and key not in supported:
            raise ExportOptionError(
                f"A opção {key!r} não existe em bpy.ops.wm.usd_export nesta versão do Blender; remova-a ou atualize o Blender."
            )
    for key, value in _NON_PORTABLE_OVERRIDES.items():
        if key in user and user[key] == value:
            LOGGER.warning("Opção USD %s=%r pode gerar referências de textura não portáveis.", key, value)
    merged = dict(options)
    merged.update(user)
    return merged


def _snapshot(directory: Path) -> dict[Path, tuple[int, int]]:
    if not directory.is_dir():
        return {}
    snapshot: dict[Path, tuple[int, int]] = {}
    for item in directory.rglob("*"):
        if item.is_file():
            stat = item.stat()
            snapshot[item.resolve()] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


def _written_since(directory: Path, before: Mapping[Path, tuple[int, int]]) -> set[Path]:
    after = _snapshot(directory)
    return {item for item, signature in after.items() if before.get(item) != signature}


def _usd_format(path: Path) -> str:
    fmt = USD_SUFFIX_FORMATS.get(path.suffix.lower())
    if fmt is None:
        expected = ", ".join(sorted(USD_SUFFIX_FORMATS))
        raise ValueError(f"A extensão do caminho ({path.suffix or 'sem extensão'}) não corresponde a USD ({expected}).")
    return fmt


def export_usd(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    bpy_module: Any | None = None,
    operator_options: dict[str, Any] | None = None,
) -> ExportArtifact:
    """Exporta USD/USDA/USDC/USDZ pelo operador oficial e valida o resultado.

    Args:
        filepath: Caminho de saída; a extensão define a codificação (``.usd``, ``.usda``,
            ``.usdc`` ou ``.usdz``).
        selected_only: Exporta apenas os objetos selecionados.
        bpy_module: Módulo ``bpy`` injetável (testes); padrão importa ``bpy``.
        operator_options: Opções extras/overrides do operador (``filepath`` e
            ``selected_objects_only`` são reservadas).

    Returns:
        ``ExportArtifact`` com ``format`` igual à extensão, SHA-256 e texturas gravadas
        em ``textures/`` (ou referenciadas pela camada ASCII) como auxiliares.

    Raises:
        ValueError: Extensão não suportada.
        ExportOptionError: Opção reservada, desconhecida ou de tipo inválido.
        ExportError: ``bpy``/operador indisponível, exceção ou status diferente de FINISHED.
        UsdValidationError: Arquivo gerado estruturalmente inválido.
    """
    path = Path(filepath).expanduser().resolve()
    fmt = _usd_format(path)
    module = _load_bpy(bpy_module)
    operator = _resolve_operator(module)
    supported = operator_property_names(operator)
    options = _merge_user_options(default_usd_operator_options(path, selected_only=selected_only, supported=supported), operator_options, supported)
    path.parent.mkdir(parents=True, exist_ok=True)
    textures_dir = path.parent / USD_TEXTURES_DIRNAME
    before = _snapshot(textures_dir)
    LOGGER.info("Exportando USD (%s) para %s", fmt, path.name)
    try:
        status = operator(**options)
    except (RuntimeError, TypeError, ValueError, OSError) as exc:
        raise ExportError(f"Operador USD lançou exceção: {exc}") from exc
    if not isinstance(status, (set, frozenset, list, tuple)) or "FINISHED" not in status:
        raise ExportError(f"Operador USD não concluiu a exportação; status={status!r}.")
    report = validate_usd_file(path)
    for warning in report.warnings:
        LOGGER.warning("%s %s: %s", warning.code, warning.path, warning.message)
    auxiliary: set[Path] = {Path(item) for item in report.auxiliary_files}
    if fmt != "usdz":
        auxiliary.update(_written_since(textures_dir, before))
    auxiliary.discard(path)
    return ExportArtifact(
        path=str(path),
        format=fmt,
        size_bytes=path.stat().st_size,
        sha256=_file_sha256(path),
        auxiliary_files=tuple(sorted(str(item) for item in auxiliary)),
        exporter=USD_OPERATOR_IDNAME,
    )


__all__ = [
    "ExportError",
    "ExportOptionError",
    "USD_OPERATOR_IDNAME",
    "USD_SUFFIX_FORMATS",
    "UsdValidationError",
    "UsdValidationReport",
    "default_usd_operator_options",
    "export_usd",
    "operator_property_names",
    "validate_usd_file",
]
