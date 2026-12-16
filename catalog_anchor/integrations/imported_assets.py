"""Validação local de assets importados de ferramentas de IA e geração (P6-5). Nada é enviado.

Propósito
    Assets que chegam de geradores (texto para 3D, fotogrametria, exportadores de IA) passam pelo mesmo
    critério de entrada antes de virar parte do projeto: formato permitido, tamanho limitado, assinatura
    do arquivo coerente com a extensão, estrutura glTF/GLB legível, referências externas verificadas
    localmente e entradas de ZIP seguras (USDZ). A validação só lê bytes do disco; não importa nada no Blender.

Política de privacidade (``PRIVACY_POLICY``, verificada por testes)
    1. Somente local: nenhum arquivo, conteúdo, nome ou hash sai da máquina. Não há rede.
    2. O módulo não importa ``socket``, ``ssl``, ``http``, ``urllib``, ``requests``, ``subprocess`` nem
       bibliotecas de geração; um teste percorre o AST para garantir isso.
    3. URIs remotas (``http://``, ``https://``, ``ftp://``, ``file://``) em glTF são reprovadas: resolver
       exigiria download, e o módulo nunca busca nada.
    4. Caminhos absolutos e arquivos que resolvem fora da pasta-raiz (inclusive por link simbólico) são
       recusados sem serem lidos.
    5. O relatório traz caminho relativo à raiz, tamanho, SHA-256 e achados; nunca conteúdo nem caminho absoluto.
    6. O asset não é importado, executado nem alterado.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import struct
import sys
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Declaração da política (copiada para cada relatório). Mudar aqui exige revisar os testes de privacidade.
PRIVACY_POLICY: Mapping[str, Any] = {
    "network": "none",
    "uploads": 0,
    "imports_into_blender": False,
    "stores_content": False,
    "remote_references": "rejected",
}
#: Extensão (minúscula) -> nome do formato.
FORMATS: Mapping[str, str] = {
    ".glb": "GLB", ".gltf": "GLTF", ".fbx": "FBX", ".obj": "OBJ",
    ".usd": "USD", ".usda": "USDA", ".usdc": "USDC", ".usdz": "USDZ",
}
#: Limite padrão de tamanho por arquivo (256 MiB).
DEFAULT_MAX_BYTES = 256 * 1024 * 1024
_GLB_MAGIC = b"glTF"
_GLB_HEADER_LENGTH = 12
_GLB_CHUNK_HEADER = 8
_GLB_JSON_CHUNK = 0x4E4F534A
_GLB_BIN_CHUNK = 0x004E4942
_FBX_BINARY = b"Kaydara FBX Binary  \x00"
_FBX_ASCII = b"; FBX"
_USDC_MAGIC = b"PXR-USDC"
_USDA_HEAD = b"#usda"
_ZIP_MAGIC = b"PK\x03\x04"
_REMOTE_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]+://")
_WINDOWS_DRIVE = re.compile(r"^[a-zA-Z]:[\\/]")
#: Chaves do glTF cujas entradas podem apontar para arquivos externos (``uri``).
_GLTF_URI_CONTAINERS = ("buffers", "images")


class ImportValidationError(ValueError):
    """Entrada inválida da própria validação (pasta-raiz ausente, política incoerente).

    Args:
        message: Texto acionável em pt-BR.
        code: Código estável em MAIÚSCULAS.
    """

    def __init__(self, message: str, *, code: str = "IMPORT_VALIDATION_INVALID") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Finding:
    """Achado de validação; ``severity`` é ``error`` (reprova) ou ``warning`` (informa)."""

    severity: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"severity": self.severity, "code": self.code, "message": self.message}


@dataclass(frozen=True)
class ImportPolicy:
    """Critérios de aceitação de um asset importado.

    Attributes:
        max_bytes: Tamanho máximo por arquivo, em bytes (positivo).
        allowed_formats: Nomes de formato aceitos (subconjunto de ``FORMATS.values()``).
    """

    max_bytes: int = DEFAULT_MAX_BYTES
    allowed_formats: frozenset[str] = frozenset(FORMATS.values())

    def __post_init__(self) -> None:
        if isinstance(self.max_bytes, bool) or not isinstance(self.max_bytes, int) or self.max_bytes <= 0:
            raise ImportValidationError("max_bytes deve ser um inteiro positivo.", code="POLICY_INVALID")
        unknown = set(self.allowed_formats) - set(FORMATS.values())
        if unknown:
            raise ImportValidationError(
                f"Formatos desconhecidos na política: {', '.join(sorted(unknown))}. Use: {', '.join(sorted(set(FORMATS.values())))}.",
                code="POLICY_INVALID",
            )


@dataclass(frozen=True)
class ImportedAssetReport:
    """Resultado de um arquivo: formato, tamanho, hash, estatísticas e achados."""

    path: str
    format: str | None
    size_bytes: int
    sha256: str | None
    findings: tuple[Finding, ...] = ()
    stats: Mapping[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(finding.severity == "error" for finding in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "format": self.format,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "ok": self.ok,
            "stats": dict(self.stats),
            "findings": [finding.to_dict() for finding in self.findings],
        }


@dataclass(frozen=True)
class ImportReport:
    """Relatório de um lote de assets importados."""

    assets: tuple[ImportedAssetReport, ...]

    @property
    def ok(self) -> bool:
        return all(asset.ok for asset in self.assets)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "privacy": dict(PRIVACY_POLICY), "assets": [asset.to_dict() for asset in self.assets]}


class _Collector:
    """Acumula achados e estatísticas de um único arquivo."""

    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self.stats: dict[str, int] = {}

    def error(self, code: str, message: str) -> None:
        self.findings.append(Finding("error", code, message))

    def warning(self, code: str, message: str) -> None:
        self.findings.append(Finding("warning", code, message))


_REF_FOUND = "found"
_REF_MISSING = "missing"
_REF_REJECTED = "rejected"


def _resolve_reference(uri: str, base_dir: Path, root: Path, collector: _Collector, label: str) -> str:
    """Verifica uma referência relativa (buffer, imagem, MTL) sem seguir nada remoto.

    Registra os erros de recusa (remota, absoluta, fora da raiz). Um arquivo ausente não é erro aqui:
    devolve ``_REF_MISSING`` para o chamador decidir a severidade.
    """
    if _REMOTE_SCHEME.match(uri):
        collector.error("REMOTE_URI", f"{label}: referência remota recusada (exigiria download): {uri.split(':', 1)[0]}://...")
        return _REF_REJECTED
    if _WINDOWS_DRIVE.match(uri) or uri.startswith(("/", "\\")):
        collector.error("ABSOLUTE_PATH", f"{label}: caminho absoluto não é portátil nem verificável; use caminho relativo à pasta do asset.")
        return _REF_REJECTED
    relative = uri.replace("%20", " ")
    target = (base_dir / relative).resolve()
    if not target.is_relative_to(root):
        collector.error("PATH_OUTSIDE_ROOT", f"{label}: referência aponta para fora da pasta-raiz ({Path(relative).name}).")
        return _REF_REJECTED
    if not target.is_file():
        return _REF_MISSING
    collector.stats["external_files_found"] = collector.stats.get("external_files_found", 0) + 1
    return _REF_FOUND


def _check_gltf_document(doc: Any, base_dir: Path, root: Path, collector: _Collector, *, in_glb: bool) -> None:
    if not isinstance(doc, dict):
        collector.error("GLTF_NOT_OBJECT", "O JSON do glTF deve ser um objeto na raiz.")
        return
    asset = doc.get("asset")
    version = asset.get("version") if isinstance(asset, dict) else None
    if not isinstance(version, str) or not version.startswith("2."):
        collector.error("GLTF_VERSION_UNSUPPORTED", f"asset.version={version!r}; o validador aceita glTF 2.x.")
    for key in ("meshes", "materials", "nodes", "textures", "images", "buffers", "animations", "skins"):
        value = doc.get(key, [])
        collector.stats[key] = len(value) if isinstance(value, list) else 0
    required = doc.get("extensionsRequired", [])
    if isinstance(required, list) and required:
        names = ", ".join(sorted(str(item) for item in required))
        collector.warning("GLTF_EXTENSION_REQUIRED", f"Extensões obrigatórias ({names}) podem não ser suportadas pelo importador.")
    for key in _GLTF_URI_CONTAINERS:
        entries = doc.get(key, [])
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            uri = entry.get("uri") if isinstance(entry, dict) else None
            if not isinstance(uri, str) or uri.startswith("data:"):
                continue
            label = f"{key}[{index}]"
            if in_glb:
                collector.error("GLB_EXTERNAL_URI", f"{label}: GLB deve ser autocontido; buffers e imagens vão no próprio arquivo.")
                continue
            if _resolve_reference(uri, base_dir, root, collector, label) == _REF_MISSING:
                collector.error("EXTERNAL_FILE_MISSING", f"{label}: arquivo referenciado não existe ao lado do asset ({uri}).")


def _inspect_glb(data: bytes, base_dir: Path, root: Path, collector: _Collector) -> None:
    if len(data) < _GLB_HEADER_LENGTH + _GLB_CHUNK_HEADER:
        collector.error("GLB_TRUNCATED", "Arquivo menor que o cabeçalho GLB.")
        return
    magic, version, declared = struct.unpack_from("<4sII", data, 0)
    if magic != _GLB_MAGIC:
        collector.error("GLB_MAGIC", "Assinatura 'glTF' ausente; o arquivo não é GLB.")
        return
    if version != 2:
        collector.error("GLB_VERSION_UNSUPPORTED", f"Versão GLB {version}; o validador aceita a versão 2.")
    if declared != len(data):
        collector.error("GLB_LENGTH_MISMATCH", f"Cabeçalho declara {declared} bytes, arquivo tem {len(data)} (truncado ou corrompido).")
        return
    chunk_length, chunk_type = struct.unpack_from("<II", data, _GLB_HEADER_LENGTH)
    json_start = _GLB_HEADER_LENGTH + _GLB_CHUNK_HEADER
    if chunk_type != _GLB_JSON_CHUNK or json_start + chunk_length > len(data):
        collector.error("GLB_JSON_CHUNK_MISSING", "O primeiro chunk do GLB deve ser JSON e caber no arquivo.")
        return
    try:
        doc = json.loads(data[json_start:json_start + chunk_length].rstrip(b" \x00").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        collector.error("GLTF_JSON_INVALID", f"JSON do chunk GLB inválido: {exc.__class__.__name__}.")
        return
    offset = json_start + chunk_length
    bin_chunks = 0
    while offset + _GLB_CHUNK_HEADER <= len(data):
        length, kind = struct.unpack_from("<II", data, offset)
        if kind == _GLB_BIN_CHUNK:
            bin_chunks += 1
        offset += _GLB_CHUNK_HEADER + length
    collector.stats["bin_chunks"] = bin_chunks
    _check_gltf_document(doc, base_dir, root, collector, in_glb=True)


def _inspect_gltf(data: bytes, base_dir: Path, root: Path, collector: _Collector) -> None:
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        collector.error("GLTF_JSON_INVALID", f"JSON do glTF inválido: {exc.__class__.__name__}.")
        return
    _check_gltf_document(doc, base_dir, root, collector, in_glb=False)


def _inspect_obj(data: bytes, base_dir: Path, root: Path, collector: _Collector) -> None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        collector.error("OBJ_NOT_TEXT", "OBJ deve ser texto UTF-8; o arquivo tem bytes inválidos.")
        return
    vertices = faces = 0
    for line in text.splitlines():
        if line.startswith("v "):
            vertices += 1
        elif line.startswith("f "):
            faces += 1
        elif line.startswith("mtllib "):
            for name in line.split()[1:]:
                if _resolve_reference(name, base_dir, root, collector, "mtllib") == _REF_MISSING:
                    # Sem o .mtl o Blender importa a geometria com material padrão: aviso, não erro.
                    collector.warning("MTL_MISSING", f"mtllib: material {name!r} não encontrado ao lado do OBJ.")
    collector.stats["vertices"] = vertices
    collector.stats["faces"] = faces
    if vertices == 0:
        collector.error("OBJ_NO_VERTICES", "Nenhuma linha 'v' encontrada; o arquivo não contém geometria.")


def _inspect_zip(data: bytes, collector: _Collector) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
    except zipfile.BadZipFile:
        collector.error("ZIP_INVALID", "Container ZIP (USDZ) inválido.")
        return
    collector.stats["zip_entries"] = len(names)
    for name in names:
        parts = name.replace("\\", "/").split("/")
        if name.startswith(("/", "\\")) or _WINDOWS_DRIVE.match(name) or ".." in parts:
            collector.error("ZIP_UNSAFE_ENTRY", f"Entrada ZIP insegura recusada ({Path(name).name}): caminho absoluto ou '..'.")
            return


def _inspect_format(fmt: str, data: bytes, base_dir: Path, root: Path, collector: _Collector) -> None:
    if fmt == "GLB":
        _inspect_glb(data, base_dir, root, collector)
    elif fmt == "GLTF":
        _inspect_gltf(data, base_dir, root, collector)
    elif fmt == "OBJ":
        _inspect_obj(data, base_dir, root, collector)
    elif fmt == "FBX":
        if not (data.startswith(_FBX_BINARY) or data.lstrip().startswith(_FBX_ASCII)):
            collector.error("FBX_SIGNATURE", "Cabeçalho FBX (binário ou ASCII) ausente.")
    elif fmt == "USDC":
        if not data.startswith(_USDC_MAGIC):
            collector.error("USD_SIGNATURE", "Cabeçalho 'PXR-USDC' ausente.")
    elif fmt == "USDA":
        if not data.lstrip().startswith(_USDA_HEAD):
            collector.error("USD_SIGNATURE", "Cabeçalho '#usda' ausente.")
    elif fmt == "USD":
        if not (data.startswith(_USDC_MAGIC) or data.lstrip().startswith(_USDA_HEAD)):
            collector.error("USD_SIGNATURE", "Cabeçalho USD ('PXR-USDC' ou '#usda') ausente.")
    elif fmt == "USDZ":
        if not data.startswith(_ZIP_MAGIC):
            collector.error("USD_SIGNATURE", "USDZ deve ser um container ZIP.")
        else:
            _inspect_zip(data, collector)


def _display_path(candidate: Path, resolved: Path | None, root: Path) -> str:
    if resolved is not None and resolved.is_relative_to(root):
        return resolved.relative_to(root).as_posix()
    return candidate.name


def validate_imported_asset(path: str | Path, *, root: str | Path, policy: ImportPolicy | None = None) -> ImportedAssetReport:
    """Valida um arquivo de asset dentro da pasta-raiz, somente leitura.

    Args:
        path: Caminho relativo à ``root`` (ou absoluto, desde que esteja dentro dela).
        root: Pasta que delimita os assets aceitos.
        policy: Critérios; ``None`` usa ``ImportPolicy()``.

    Returns:
        Relatório com achados; ``ok`` é ``False`` quando há algum erro.

    Raises:
        ImportValidationError: A pasta-raiz não existe ou não é diretório.
    """
    policy = policy or ImportPolicy()
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise ImportValidationError(f"Pasta-raiz {Path(root).name!r} não existe ou não é diretório.", code="ROOT_INVALID")
    candidate = Path(path)
    collector = _Collector()
    resolved = (candidate if candidate.is_absolute() else root_path / candidate).resolve()
    if not resolved.is_relative_to(root_path):
        collector.error("PATH_OUTSIDE_ROOT", f"{candidate.name!r} está fora da pasta-raiz; nada foi lido.")
        return ImportedAssetReport(candidate.name, None, 0, None, tuple(collector.findings))
    display = _display_path(candidate, resolved, root_path)
    if not resolved.is_file():
        collector.error("FILE_NOT_FOUND", f"Arquivo {display!r} não encontrado.")
        return ImportedAssetReport(display, None, 0, None, tuple(collector.findings))
    fmt = FORMATS.get(resolved.suffix.lower())
    if fmt is None:
        collector.error("FORMAT_UNSUPPORTED", f"Extensão {resolved.suffix or '(sem extensão)'!r} não é um formato de asset suportado.")
        return ImportedAssetReport(display, None, 0, None, tuple(collector.findings))
    if fmt not in policy.allowed_formats:
        collector.error("FORMAT_NOT_ALLOWED", f"Formato {fmt} não está na política de importação.")
        return ImportedAssetReport(display, fmt, 0, None, tuple(collector.findings))
    size = resolved.stat().st_size
    if size == 0:
        collector.error("FILE_EMPTY", "Arquivo vazio.")
        return ImportedAssetReport(display, fmt, 0, None, tuple(collector.findings))
    if size > policy.max_bytes:
        collector.error("FILE_TOO_LARGE", f"{size} bytes excede o limite de {policy.max_bytes} bytes; nada foi lido.")
        return ImportedAssetReport(display, fmt, size, None, tuple(collector.findings))
    data = resolved.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    _inspect_format(fmt, data, resolved.parent, root_path, collector)
    return ImportedAssetReport(display, fmt, size, digest, tuple(collector.findings), dict(collector.stats))


def validate_imported_assets(
    paths: Iterable[str | Path], *, root: str | Path, policy: ImportPolicy | None = None,
) -> ImportReport:
    """Valida um lote de arquivos (ver :func:`validate_imported_asset`), na ordem recebida."""
    policy = policy or ImportPolicy()
    return ImportReport(tuple(validate_imported_asset(item, root=root, policy=policy) for item in paths))


def _format_text(report: ImportReport) -> str:
    lines = []
    for asset in report.assets:
        status = "OK" if asset.ok else "REPROVADO"
        lines.append(f"[{status}] {asset.path} ({asset.format or '?'}, {asset.size_bytes} bytes)")
        for finding in asset.findings:
            lines.append(f"    {finding.severity.upper()} {finding.code}: {finding.message}")
    lines.append("Resultado: " + ("aprovado" if report.ok else "reprovado") + " · nada foi enviado (política local).")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI: ``python -m catalog_anchor.integrations.imported_assets --root PASTA arquivo...``.

    Exit codes: ``0`` tudo aprovado, ``1`` algum asset reprovado, ``2`` uso inválido.
    """
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.integrations.imported_assets",
        description="Valida assets importados (glb/gltf/fbx/obj/usd*) localmente. Nunca envia nada.",
    )
    parser.add_argument("files", nargs="+", help="Arquivos a validar (relativos a --root ou absolutos dentro dele).")
    parser.add_argument("--root", required=True, help="Pasta-raiz que delimita os assets aceitos.")
    parser.add_argument("--max-mb", type=float, default=DEFAULT_MAX_BYTES / (1024 * 1024), help="Limite por arquivo em MiB.")
    parser.add_argument("--formats", default=",".join(sorted(set(FORMATS.values()))), help="Formatos aceitos, separados por vírgula.")
    parser.add_argument("--json", action="store_true", help="Saída JSON (sem conteúdo dos arquivos).")
    args = parser.parse_args(argv)
    try:
        policy = ImportPolicy(
            max_bytes=int(args.max_mb * 1024 * 1024),
            allowed_formats=frozenset(item.strip().upper() for item in args.formats.split(",") if item.strip()),
        )
        report = validate_imported_assets(args.files, root=args.root, policy=policy)
    except ImportValidationError as exc:
        print(f"erro ({exc.code}): {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) if args.json else _format_text(report))
    return 0 if report.ok else 1


__all__ = [
    "DEFAULT_MAX_BYTES", "FORMATS", "Finding", "ImportPolicy", "ImportReport", "ImportValidationError",
    "ImportedAssetReport", "PRIVACY_POLICY", "main", "validate_imported_asset", "validate_imported_assets",
]


if __name__ == "__main__":
    raise SystemExit(main())
