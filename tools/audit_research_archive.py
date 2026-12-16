#!/usr/bin/env python3
"""Auditoria determinística de identidade de arquivos em acervos de pesquisa (.rar/.zip).

Propósito
---------
Provar, por hash e por metadados extraídos do próprio conteúdo, *o que* cada arquivo de um
acervo de pesquisa realmente é, independentemente do nome que recebeu. O caso motivador é o
``research/source_archive/Blender.rar``: onze PDFs com títulos distintos têm o mesmo SHA-1 e
contêm o relatório arXiv:2108.03028 (*Green Software Lab*); dois "Tomos ... Blender" são o
mesmo artigo de análise numérica sobre advecção em grafos; somente o artigo Cycles/Intel MIC
trata de Blender. A ferramenta:

* lista o arquivo (cabeçalhos RAR 5.0 lidos nativamente; ZIP via :mod:`zipfile`);
* lê cada membro **somente em memória** (RAR comprimido via ``UnRAR``/``unrar p`` para stdout;
  RAR armazenado e ZIP nativamente), confere tamanho e CRC32 declarados;
* calcula SHA-1/SHA-256, agrupa duplicatas, expande ZIPs aninhados com limite de profundidade;
* extrai do PDF título (Info, XMP do catálogo, primeiro marcador), carimbos arXiv, DOIs e
  contagem de páginas, sem renderizar nem executar nada do documento;
* compara o título "alegado" pelo nome do arquivo com a identidade verificada (registro curado
  por SHA-256) e emite *issues* com códigos estáveis (``PDF_MISLABELED`` = "rotulado errado");
* detecta coleções de texto geradas por modelo (impressão digital com dígitos normalizados);
* cruza o resultado com ``research/references.json`` e ``research/evidence_sources.json``
  (percentual verificado, referências sem texto integral local, ``local_file`` coerente);
* grava um JSON determinístico (chaves ordenadas, sem carimbo de data, escrita atômica).

Limites
-------
* RAR: somente o formato 5.0 (WinRAR 5+). RAR 1.5–4.x, multivolume e cabeçalhos
  criptografados são recusados com mensagem acionável. Nada é extraído para disco.
* O leitor de PDF é mínimo: entende objetos indiretos, *object streams* e ``FlateDecode``
  sem preditor. Não decodifica fontes nem reconstrói o texto da página; carimbos arXiv são
  procurados em literais dos *content streams*. PDFs criptografados não têm metadados lidos.
* "Identidade verificada" vem de um registro curado (embutido ou ``--identities``); a
  ferramenta verifica a coerência do registro com o carimbo arXiv/DOI extraído, mas não
  consulta a rede.
* RAR aninhado dentro de ZIP não é expandido (``NESTED_RAR_NOT_EXPANDED``).

Códigos de saída
----------------
* ``0`` auditoria concluída (e sem issues no nível de ``--fail-on``);
* ``1`` auditoria concluída com issues de severidade >= ``--fail-on``;
* ``2`` uso inválido (argumentos, saída fora da raiz do projeto);
* ``3`` entrada inválida: arquivo ausente, formato não suportado, limite excedido, JSON de
  registro/catálogo inválido;
* ``4`` ferramenta externa: UnRAR ausente, falhou ou excedeu o tempo limite;
* ``5`` integridade: CRC/tamanho divergente ou arquivo corrompido;
* ``6`` ``--check``: o relatório regenerado difere do arquivo existente;
* ``7`` falha ao gravar o relatório.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Protocol

LOGGER = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE = ROOT / "research" / "source_archive" / "Blender.rar"
DEFAULT_OUTPUT = ROOT / "research" / "audit" / "pdf_identity_audit.json"
DEFAULT_REFERENCES = ROOT / "research" / "references.json"
DEFAULT_EVIDENCE = ROOT / "research" / "evidence_sources.json"

SCHEMA_ID = "catalog-anchor.pdf-identity-audit/v1"
CLI_SCHEMA_ID = "catalog-anchor.pdf-identity-audit-cli/v1"
IDENTITY_SCHEMA_ID = "catalog-anchor.pdf-identities/v1"
TOOL_NAME = "tools/audit_research_archive.py"
TOOL_VERSION = "1.0.0"
UNRAR_ENV_VAR = "CATALOG_ANCHOR_UNRAR"

MIB = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 120.0

# --------------------------------------------------------------------------------------
# Códigos de saída
# --------------------------------------------------------------------------------------
EXIT_OK = 0
EXIT_ISSUES = 1
EXIT_USAGE = 2
EXIT_INPUT = 3
EXIT_TOOL = 4
EXIT_INTEGRITY = 5
EXIT_DRIFT = 6
EXIT_WRITE = 7


# --------------------------------------------------------------------------------------
# Hierarquia de erros
# --------------------------------------------------------------------------------------
class ResearchAuditError(Exception):
    """Erro base da auditoria; ``exit_code`` define o código de saída da CLI."""

    exit_code = EXIT_INPUT


class ArchiveFormatError(ResearchAuditError):
    """Arquivo ausente, formato não reconhecido/suportado ou estrutura inválida."""


class ArchiveLimitError(ResearchAuditError):
    """Um limite de segurança (tamanho, quantidade, orçamento total) foi excedido."""


class ArchiveEntryUnreadableError(ResearchAuditError):
    """O membro não pode ser lido (diretório, link, criptografado, nome não endereçável)."""


class ArchiveToolError(ResearchAuditError):
    """O executável UnRAR está ausente, falhou ou excedeu o tempo limite."""

    exit_code = EXIT_TOOL


class ArchiveIntegrityError(ResearchAuditError):
    """CRC32/tamanho divergente ou dados corrompidos."""

    exit_code = EXIT_INTEGRITY


class IdentityRegistryError(ResearchAuditError):
    """Registro de identidades (``--identities``) inválido."""


class ResearchCatalogError(ResearchAuditError):
    """``references.json``/``evidence_sources.json`` ilegível ou com estrutura inesperada."""


class OutputPathError(ResearchAuditError):
    """Caminho de saída fora da raiz confinada do projeto."""

    exit_code = EXIT_USAGE


class ReportWriteError(ResearchAuditError):
    """Falha de E/S ao gravar o relatório."""

    exit_code = EXIT_WRITE


# --------------------------------------------------------------------------------------
# Catálogo de issues (códigos estáveis)
# --------------------------------------------------------------------------------------
SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"
_SEVERITY_RANK = {SEVERITY_ERROR: 0, SEVERITY_WARNING: 1, SEVERITY_INFO: 2}

ISSUE_CATALOG: Mapping[str, tuple[str, str]] = types.MappingProxyType(
    {
        "ARCHIVE_NO_END_MARKER": (SEVERITY_WARNING, "Arquivo RAR sem cabeçalho de fim; pode estar truncado."),
        "ARCHIVE_DUPLICATE_CONTENT": (SEVERITY_INFO, "Arquivos não-PDF com conteúdo idêntico."),
        "ENTRY_ENCRYPTED": (SEVERITY_WARNING, "Membro criptografado; conteúdo não auditado."),
        "ENTRY_LINK_SKIPPED": (SEVERITY_INFO, "Membro é link simbólico/físico; ignorado."),
        "ENTRY_SKIPPED_TOO_LARGE": (SEVERITY_WARNING, "Membro maior que o limite por entrada; não lido."),
        "ENTRY_UNADDRESSABLE": (SEVERITY_WARNING, "Nome do membro não pode ser endereçado com segurança no UnRAR."),
        "ENTRY_UNREADABLE": (SEVERITY_ERROR, "Membro não pôde ser lido (modo --allow-partial)."),
        "ENTRY_UNSAFE_PATH": (SEVERITY_WARNING, "Caminho absoluto ou com '..' dentro do arquivo."),
        "NESTED_ARCHIVE_DEPTH_LIMIT": (SEVERITY_INFO, "Arquivo aninhado além da profundidade máxima; não expandido."),
        "NESTED_ARCHIVE_UNREADABLE": (SEVERITY_WARNING, "ZIP aninhado corrompido ou não suportado."),
        "NESTED_RAR_NOT_EXPANDED": (SEVERITY_INFO, "RAR aninhado não é expandido em memória."),
        "PDF_INVALID_HEADER": (SEVERITY_ERROR, "Extensão .pdf sem assinatura %PDF- nos primeiros 1024 bytes."),
        "PDF_ENCRYPTED": (SEVERITY_WARNING, "PDF criptografado; metadados não lidos."),
        "PDF_TITLE_UNAVAILABLE": (SEVERITY_INFO, "PDF sem título em Info, XMP ou marcadores."),
        "PDF_PARSE_INCOMPLETE": (SEVERITY_INFO, "Leitura parcial do PDF (limite, filtro não suportado ou fluxo corrompido)."),
        "PDF_DUPLICATE_CONTENT": (SEVERITY_WARNING, "Vários arquivos PDF com o mesmo conteúdo (mesmo SHA-256)."),
        "PDF_SAME_CONTENT_DIFFERENT_CLAIMS": (SEVERITY_ERROR, "Mesmo conteúdo publicado sob títulos alegados distintos."),
        "PDF_MISLABELED": (SEVERITY_ERROR, "Rotulado errado: o nome do arquivo não corresponde à identidade verificada."),
        "PDF_CLAIMS_BLENDER_UNRELATED": (SEVERITY_ERROR, "Nome menciona Blender, mas o conteúdo verificado não trata de Blender."),
        "PDF_IDENTITY_UNVERIFIED": (SEVERITY_WARNING, "Conteúdo PDF sem identidade verificada no registro."),
        "PDF_IDENTITY_CONFLICT": (SEVERITY_ERROR, "Registro curado contradiz o carimbo arXiv/DOI extraído do PDF."),
        "PDF_FILENAME_TITLE_MISMATCH": (SEVERITY_WARNING, "Título extraído dos metadados difere do nome do arquivo."),
        "TEXT_TEMPLATE_COLLECTION": (SEVERITY_WARNING, "Coleção de textos gerada por modelo (poucos textos distintos)."),
        "REFERENCE_LOCAL_COPY_IS_DIFFERENT_WORK": (SEVERITY_WARNING, "Referência do catálogo cujo PDF homônimo local é outra obra."),
        "RESEARCH_LOCAL_FILE_MISSING": (SEVERITY_ERROR, "local_file de evidence_sources.json não existe."),
        "RESEARCH_LOCAL_FILE_UNSAFE_PATH": (SEVERITY_ERROR, "local_file aponta para fora da raiz do projeto."),
        "RESEARCH_LOCAL_FILE_MISMATCH": (SEVERITY_ERROR, "local_file contém obra diferente da fonte declarada."),
        "RESEARCH_LOCAL_FILE_UNVERIFIED": (SEVERITY_WARNING, "local_file sem identidade verificada no registro."),
    }
)

# Estados por membro PDF.
STATUS_CONSISTENT = "consistent"
STATUS_MISLABELED = "mislabeled"
STATUS_UNVERIFIED = "unverified"
STATUS_NO_CLAIM = "no_claim"
_STATUS_LABEL_PT = {
    STATUS_CONSISTENT: "nome coerente com a identidade verificada",
    STATUS_MISLABELED: "rotulado errado",
    STATUS_UNVERIFIED: "identidade não verificada",
    STATUS_NO_CLAIM: "nome sem título alegado",
}

EVIDENCE_BLENDER = "blender_evidence"
EVIDENCE_NOT_BLENDER = "not_blender_evidence"
EVIDENCE_UNVERIFIED = "unverified"


# --------------------------------------------------------------------------------------
# Modelos
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class AuditLimits:
    """Limites de segurança e limiares de classificação.

    Attributes:
        max_entry_bytes: tamanho máximo de um membro lido em memória.
        max_total_bytes: orçamento total de bytes lidos (todos os níveis).
        max_entries: quantidade máxima de membros (todos os níveis).
        max_nested_depth: profundidade máxima de ZIPs aninhados expandidos.
        pdf_max_stream_bytes: limite de bytes decodificados por fluxo PDF.
        pdf_max_decoded_bytes: orçamento de bytes decodificados por PDF.
        pdf_max_objects: quantidade máxima de objetos indexados por PDF.
        template_min_files: mínimo de textos para avaliar geração por modelo.
        template_max_distinct_ratio: razão distintos/total a partir da qual é "modelo".
        title_match_threshold: fração mínima de tokens do nome presentes no título real.
    """

    max_entry_bytes: int = 256 * MIB
    max_total_bytes: int = 2048 * MIB
    max_entries: int = 100_000
    max_nested_depth: int = 3
    pdf_max_stream_bytes: int = 32 * MIB
    pdf_max_decoded_bytes: int = 128 * MIB
    pdf_max_objects: int = 500_000
    template_min_files: int = 20
    template_max_distinct_ratio: float = 0.5
    title_match_threshold: float = 0.6

    def __post_init__(self) -> None:
        for name in ("max_entry_bytes", "max_total_bytes", "max_entries", "pdf_max_stream_bytes",
                     "pdf_max_decoded_bytes", "pdf_max_objects", "template_min_files"):
            if getattr(self, name) <= 0:
                raise ValueError(f"Limite '{name}' deve ser positivo.")
        if self.max_nested_depth < 0:
            raise ValueError("Limite 'max_nested_depth' não pode ser negativo.")
        for name in ("template_max_distinct_ratio", "title_match_threshold"):
            value = getattr(self, name)
            if not 0.0 < value <= 1.0:
                raise ValueError(f"Limiar '{name}' deve estar em (0, 1].")


@dataclass(frozen=True)
class ArchiveEntry:
    """Membro de um arquivo compactado, como declarado nos cabeçalhos.

    Attributes:
        path: caminho normalizado com ``/``.
        size: tamanho descompactado declarado (``None`` quando desconhecido).
        is_dir: diretório.
        crc32: CRC32 declarado dos dados (``None`` quando ausente).
        method: ``"stored"`` ou ``"compressed"``.
        encrypted: dados criptografados.
        is_link: link simbólico/físico (registro de redirecionamento RAR5).
        raw_name: nome exatamente como no cabeçalho.
        data_offset: deslocamento da área de dados (RAR5).
        packed_size: tamanho da área de dados (RAR5).
        split: dados divididos entre volumes.
        index: índice do membro no ZIP.
    """

    path: str
    size: int | None
    is_dir: bool = False
    crc32: int | None = None
    method: str = "compressed"
    encrypted: bool = False
    is_link: bool = False
    raw_name: str = ""
    data_offset: int | None = None
    packed_size: int | None = None
    split: bool = False
    index: int | None = None


@dataclass(frozen=True)
class ProcessResult:
    """Resultado de um processo executado com stdout limitado."""

    returncode: int
    stdout: bytes
    stderr: bytes
    truncated: bool = False


ProcessRunner = Callable[[Sequence[str], float, int], ProcessResult]


class ArchiveReader(Protocol):
    """Interface mínima dos leitores de arquivo (somente leitura, em memória)."""

    format_name: str

    def entries(self) -> tuple[ArchiveEntry, ...]:
        """Retorna os membros declarados."""

    def read(self, entry: ArchiveEntry) -> bytes:
        """Lê o conteúdo completo e verificado de ``entry``."""


@dataclass(frozen=True)
class VerifiedIdentity:
    """Identidade de um conteúdo PDF verificada manualmente (registro curado).

    Attributes:
        sha256: hash do conteúdo (64 hex minúsculos).
        title: título real da obra.
        subject: assunto em pt-BR.
        blender_related: se o conteúdo trata de Blender.
        verification: como a identidade foi verificada.
        identifiers: identificadores ``arXiv:``, ``doi:``, ``hal:``...
        year: ano de publicação.
    """

    sha256: str
    title: str
    subject: str
    blender_related: bool
    verification: str
    identifiers: tuple[str, ...] = ()
    year: int | None = None

    def identifiers_with_prefix(self, prefix: str) -> tuple[str, ...]:
        """Retorna os valores dos identificadores com ``prefix`` (sem o prefixo)."""
        wanted = prefix.lower() + ":"
        return tuple(item.split(":", 1)[1] for item in self.identifiers if item.lower().startswith(wanted))

    def to_json(self) -> dict[str, Any]:
        """Representação JSON determinística."""
        return {
            "title": self.title,
            "subject": self.subject,
            "blender_related": self.blender_related,
            "verification": self.verification,
            "identifiers": list(self.identifiers),
            "year": self.year,
        }


@dataclass(frozen=True)
class AuditIssue:
    """Achado da auditoria com código estável."""

    code: str
    severity: str
    path: str
    message: str
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        """Representação JSON determinística."""
        return {
            "code": self.code,
            "severity": self.severity,
            "path": self.path,
            "message": self.message,
            "evidence": dict(self.evidence),
        }


# --------------------------------------------------------------------------------------
# Registro curado de identidades (verificação manual registrada no SOURCE_AUDIT.md)
# --------------------------------------------------------------------------------------
_EMBEDDED_IDENTITIES: tuple[VerifiedIdentity, ...] = (
    VerifiedIdentity(
        sha256="71254754ddc3c3c0bd58e9f0c09b02abe440e0b3e5221a0931eb85a52cd42490",
        title="Green Software Lab: Towards an Engineering Discipline for Green Software — Project's Final Report",
        subject="Engenharia de software verde: eficiência energética de software (arXiv cs.SE)",
        blender_related=False,
        verification=(
            "Carimbo arXiv:2108.03028v1 [cs.SE] e página de rosto (título, autores, Universidade do Minho) "
            "lidos no próprio PDF; o primeiro marcador do documento repete o título."
        ),
        identifiers=("arXiv:2108.03028",),
        year=2021,
    ),
    VerifiedIdentity(
        sha256="9c0ec88674d888e77aa774fe22e12904b7f3ec77bd0aa55cc3676d3d02a4502e",
        title="Modeling Advection on Directed Graphs using Matérn Gaussian Processes for Traffic Flow",
        subject="Análise numérica: advecção-difusão em grafos dirigidos com processos gaussianos de Matérn (arXiv math.NA)",
        blender_related=False,
        verification=(
            "Carimbo arXiv:2201.00001v3 [math.NA] lido no PDF; o texto descreve o modelo DGAMGP e aponta o "
            "repositório 'Modeling-Advection-on-Directed-Graphs-using-Matérn-Gaussian-Processes'."
        ),
        identifiers=("arXiv:2201.00001",),
        year=2022,
    ),
    VerifiedIdentity(
        sha256="cf051a2995275fab2e644b1413dff4f9b12b4cc958dae7dec881f397e26a5fdb",
        title="Acceleration of Blender Cycles Path-Tracing Engine Using Intel Many Integrated Core Architecture",
        subject="Renderização: paralelização do Cycles (Blender) em CPU multi-core, Intel Xeon Phi (MIC) e GPU",
        blender_related=True,
        verification=(
            "Título no dicionário Info, página de rosto e tabelas de benchmark lidos no PDF; DOI e registro HAL "
            "conferidos em research/evidence_sources.json."
        ),
        identifiers=("doi:10.1007/978-3-319-24369-6_7", "hal:hal-01444507"),
        year=2015,
    ),
    VerifiedIdentity(
        sha256="37d2e0d0f9bc432818a54b80fb30d1bb89dd0d6c41da4def3c96a29813393140",
        title="Mídia, opinião pública e política",
        subject="Ciência política: resenha sobre mídia e opinião pública (Revista de Sociologia e Política, nº 13, 1999)",
        blender_related=False,
        verification=(
            "Cabeçalho da revista e título da resenha lidos no texto da primeira página; o campo Info/Title "
            "contém apenas o nome do autor."
        ),
        identifiers=(),
        year=1999,
    ),
)


def embedded_identity_registry() -> dict[str, VerifiedIdentity]:
    """Retorna uma cópia do registro curado embutido, indexado por SHA-256."""
    return {identity.sha256: identity for identity in _EMBEDDED_IDENTITIES}


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*:\S+$")


def load_identity_registry(path: Path) -> dict[str, VerifiedIdentity]:
    """Carrega e valida um registro de identidades em JSON.

    Formato: ``{"schema": "catalog-anchor.pdf-identities/v1", "identities": [{"sha256", "title",
    "subject", "blender_related", "verification", "identifiers"?, "year"?}]}``.

    Args:
        path: arquivo JSON.

    Returns:
        Identidades indexadas por SHA-256.

    Raises:
        IdentityRegistryError: arquivo ilegível, JSON inválido ou campo inválido.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise IdentityRegistryError(f"Não foi possível ler o registro de identidades '{path}': {exc}.") from exc
    except json.JSONDecodeError as exc:
        raise IdentityRegistryError(f"Registro de identidades '{path}' não é JSON válido: {exc}.") from exc
    if not isinstance(payload, dict) or payload.get("schema") != IDENTITY_SCHEMA_ID:
        raise IdentityRegistryError(f"Registro de identidades '{path}' deve declarar \"schema\": \"{IDENTITY_SCHEMA_ID}\".")
    items = payload.get("identities")
    if not isinstance(items, list):
        raise IdentityRegistryError("Campo 'identities' deve ser uma lista.")
    registry: dict[str, VerifiedIdentity] = {}
    for position, item in enumerate(items):
        where = f"identities[{position}]"
        if not isinstance(item, dict):
            raise IdentityRegistryError(f"{where} deve ser um objeto.")
        sha256 = item.get("sha256")
        if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
            raise IdentityRegistryError(f"{where}.sha256 deve ter 64 caracteres hexadecimais minúsculos.")
        if sha256 in registry:
            raise IdentityRegistryError(f"{where}.sha256 duplicado: {sha256}.")
        for key in ("title", "subject", "verification"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                raise IdentityRegistryError(f"{where}.{key} deve ser texto não vazio.")
        if not isinstance(item.get("blender_related"), bool):
            raise IdentityRegistryError(f"{where}.blender_related deve ser booleano.")
        identifiers = item.get("identifiers", [])
        if not isinstance(identifiers, list) or not all(
            isinstance(value, str) and _IDENTIFIER_RE.match(value) for value in identifiers
        ):
            raise IdentityRegistryError(f"{where}.identifiers deve ser lista de 'prefixo:valor' (ex.: 'arXiv:2108.03028').")
        year = item.get("year")
        if year is not None and (not isinstance(year, int) or isinstance(year, bool) or not 1800 <= year <= 2200):
            raise IdentityRegistryError(f"{where}.year deve ser inteiro entre 1800 e 2200 ou null.")
        registry[sha256] = VerifiedIdentity(
            sha256=sha256,
            title=item["title"].strip(),
            subject=item["subject"].strip(),
            blender_related=item["blender_related"],
            verification=item["verification"].strip(),
            identifiers=tuple(identifiers),
            year=year,
        )
    return registry


# --------------------------------------------------------------------------------------
# Utilidades de caminho e texto
# --------------------------------------------------------------------------------------
def normalize_member_path(name: str) -> str:
    """Normaliza o nome de um membro para ``/`` sem ``./`` inicial nem barra final.

    Args:
        name: nome como declarado no arquivo.

    Returns:
        Caminho normalizado (a barra inicial é preservada para detecção de caminho absoluto).
    """
    text = name.replace("\\", "/")
    leading = "/" if text.startswith("/") else ""
    parts = [part for part in text.split("/") if part not in ("", ".")]
    return leading + "/".join(parts)


def is_unsafe_member_path(path: str) -> bool:
    """Indica caminho absoluto, com unidade Windows ou com componente ``..``."""
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return True
    return ".." in path.split("/")


def display_path(path: Path, root: Path) -> str:
    """Caminho relativo à raiz (POSIX) ou apenas o nome do arquivo quando fora dela."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def confine_path(path: Path, root: Path) -> Path:
    """Resolve ``path`` e garante que ele está dentro de ``root``.

    Raises:
        OutputPathError: o caminho resolvido escapa da raiz.
    """
    resolved_root = root.resolve()
    candidate = path if path.is_absolute() else resolved_root / path
    resolved = candidate.resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise OutputPathError(
            f"Caminho '{path}' está fora da raiz confinada '{resolved_root}'. Use um caminho dentro do projeto "
            "ou ajuste --root."
        ) from exc
    return resolved


_STOPWORDS = frozenset(
    {
        "a", "o", "as", "os", "ao", "aos", "de", "da", "do", "das", "dos", "e", "em", "no", "na", "nos", "nas",
        "para", "por", "com", "um", "uma", "que", "se", "the", "of", "and", "in", "on", "for", "to", "an", "at",
        "by", "from", "with", "using", "pdf",
    }
)


def title_tokens(text: str) -> tuple[str, ...]:
    """Tokens comparáveis de um título: sem acentos, minúsculos, sem palavras vazias."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(char for char in decomposed if not unicodedata.combining(char)).lower()
    return tuple(token for token in re.findall(r"[a-z0-9]+", ascii_text) if token not in _STOPWORDS)


def claimed_title_from_path(path: str) -> str:
    """Título "alegado" pelo nome do arquivo (sem extensão, ``_`` como espaço)."""
    stem = PurePosixPath(path).stem
    return " ".join(stem.replace("_", " ").split())


def claims_blender(path: str) -> bool:
    """Se o *nome do arquivo* (não o diretório) menciona Blender."""
    return "blender" in title_tokens(PurePosixPath(path).name)


def claim_match_score(claimed: str, actual: str) -> float | None:
    """Fração dos tokens alegados presentes no título real.

    O último token alegado pode estar truncado (nomes cortados em ~80 caracteres) e casa por
    prefixo.

    Args:
        claimed: título alegado (nome do arquivo).
        actual: título real.

    Returns:
        Valor em [0, 1] com 4 casas, ou ``None`` quando o nome não alega título.
    """
    claimed_tokens = title_tokens(claimed)
    if not claimed_tokens:
        return None
    actual_tokens = title_tokens(actual)
    if not actual_tokens:
        return 0.0
    actual_set = set(actual_tokens)
    matched = 0
    last = len(claimed_tokens) - 1
    for position, token in enumerate(claimed_tokens):
        if token in actual_set:
            matched += 1
        elif position == last and len(token) >= 2 and any(candidate.startswith(token) for candidate in actual_tokens):
            matched += 1
    return round(matched / len(claimed_tokens), 4)


def claims_equivalent(first: Sequence[str], second: Sequence[str]) -> bool:
    """Dois títulos alegados são equivalentes se um é truncamento do outro (por tokens)."""
    short, long = (first, second) if len(first) <= len(second) else (second, first)
    if not short:
        return not long
    cut = len(short) - 1
    if list(long[:cut]) != list(short[:cut]):
        return False
    a, b = short[cut], long[cut]
    return a.startswith(b) or b.startswith(a)


def cluster_claims(claims: Iterable[str]) -> list[list[str]]:
    """Agrupa títulos alegados equivalentes (determinístico: entrada ordenada)."""
    clusters: list[tuple[tuple[str, ...], list[str]]] = []
    for claim in sorted(set(claims)):
        tokens = title_tokens(claim)
        for representative, members in clusters:
            if claims_equivalent(representative, tokens):
                members.append(claim)
                break
        else:
            clusters.append((tokens, [claim]))
    return [members for _, members in clusters]


_DIGITS_RE = re.compile(r"\d+")
_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"'`]+")


def template_fingerprint(text: str) -> str:
    """SHA-256 do texto com quebras de linha normalizadas e sequências de dígitos trocadas por ``#``.

    Textos que diferem apenas em numeração (``#0001`` vs ``#0002``) têm a mesma impressão
    digital; é a medida usada para reconhecer fichas geradas por modelo.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = "\n".join(line.rstrip() for line in normalized.split("\n"))
    return hashlib.sha256(_DIGITS_RE.sub("#", normalized).encode("utf-8")).hexdigest()


def extract_urls(text: str) -> set[str]:
    """URLs http(s) do texto, sem pontuação final."""
    return {match.rstrip(".,;:*_)") for match in _URL_RE.findall(text)}


_EXTENSION_KINDS = {
    ".md": "markdown", ".markdown": "markdown", ".json": "json", ".csv": "csv", ".tex": "tex",
    ".bib": "bibtex", ".ris": "ris", ".xml": "xml", ".txt": "text", ".pdf": "pdf",
}


def detect_kind(path: str, data: bytes) -> str:
    """Classifica o conteúdo pela assinatura (prioritária) e pela extensão.

    Returns:
        ``pdf``, ``zip``, ``rar``, ``markdown``, ``json``, ``csv``, ``tex``, ``bibtex``, ``ris``,
        ``xml``, ``text``, ``empty`` ou ``other``. Arquivo ``.pdf`` sem assinatura vira ``other``.
    """
    suffix = PurePosixPath(path).suffix.lower()
    if not data:
        return "empty"
    if data.startswith(b"%PDF-") or (suffix == ".pdf" and b"%PDF-" in data[:1024]):
        return "pdf"
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if data.startswith(b"Rar!\x1a\x07"):
        return "rar"
    kind = _EXTENSION_KINDS.get(suffix, "other")
    return "other" if kind == "pdf" else kind


# --------------------------------------------------------------------------------------
# Execução limitada de processos e UnRAR
# --------------------------------------------------------------------------------------
_PIPE_CHUNK = 64 * 1024
_MAX_STDERR_BYTES = 64 * 1024


def _terminate(process: subprocess.Popen[bytes]) -> None:
    try:
        process.kill()
    except OSError:
        LOGGER.debug("Processo %s já havia terminado.", process.pid)


def run_bounded_process(command: Sequence[str], timeout: float, max_stdout_bytes: int) -> ProcessResult:
    """Executa ``command`` sem shell, com tempo limite e stdout limitado.

    Args:
        command: argv (o primeiro item é o executável).
        timeout: segundos até encerrar o processo.
        max_stdout_bytes: bytes máximos aceitos em stdout; excedido, o processo é encerrado e
            ``truncated`` é ``True``.

    Returns:
        :class:`ProcessResult`.

    Raises:
        ArchiveToolError: falha ao iniciar ou tempo limite excedido.
    """
    argv = [str(item) for item in command]
    if not argv:
        raise ArchiveToolError("Comando vazio.")
    try:
        process = subprocess.Popen(  # noqa: S603 - argv fixo, sem shell
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False
        )
    except (OSError, ValueError) as exc:
        raise ArchiveToolError(f"Não foi possível executar '{argv[0]}': {exc}.") from exc
    stdout_buffer = bytearray()
    stderr_buffer = bytearray()
    state = {"truncated": False}

    def pump_stdout() -> None:
        assert process.stdout is not None
        while True:
            chunk = process.stdout.read(_PIPE_CHUNK)
            if not chunk:
                return
            room = max_stdout_bytes - len(stdout_buffer)
            if len(chunk) > room:
                stdout_buffer.extend(chunk[: max(room, 0)])
                state["truncated"] = True
                _terminate(process)
                return
            stdout_buffer.extend(chunk)

    def pump_stderr() -> None:
        assert process.stderr is not None
        while True:
            chunk = process.stderr.read(_PIPE_CHUNK)
            if not chunk:
                return
            room = _MAX_STDERR_BYTES - len(stderr_buffer)
            if room > 0:
                stderr_buffer.extend(chunk[:room])

    workers = [threading.Thread(target=pump_stdout, daemon=True), threading.Thread(target=pump_stderr, daemon=True)]
    for worker in workers:
        worker.start()
    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate(process)
        process.wait()
        for worker in workers:
            worker.join(5.0)
        raise ArchiveToolError(
            f"'{Path(argv[0]).name}' excedeu o tempo limite de {timeout:g} s; aumente --timeout."
        ) from exc
    for worker in workers:
        worker.join(30.0)
    for pipe in (process.stdout, process.stderr):
        if pipe is not None:
            pipe.close()
    return ProcessResult(returncode, bytes(stdout_buffer), bytes(stderr_buffer), state["truncated"])


_UNRAR_EXIT_MEANINGS = types.MappingProxyType(
    {
        1: "aviso não fatal",
        2: "erro fatal",
        3: "CRC inválido (dados danificados)",
        4: "arquivo bloqueado",
        5: "erro de escrita",
        6: "erro ao abrir arquivo",
        7: "opção de linha de comando inválida",
        8: "memória insuficiente",
        9: "erro ao criar arquivo",
        10: "nenhum arquivo corresponde ao nome",
        11: "senha incorreta",
        12: "erro de leitura",
        255: "interrompido pelo usuário",
    }
)
_UNRAR_CRC_ERROR = 3
_UNRAR_BAD_PASSWORD = 11


def _which_outside_cwd(name: str, which: Callable[[str], str | None] | None = None) -> str | None:
    """``which`` que rejeita um executável plantado no diretório atual.

    No Windows ``shutil.which`` procura primeiro no diretório atual; um ``gpg.exe``/``unrar.exe`` colocado numa
    pasta de trabalho seria executado no lugar da ferramenta instalada. O resultado só vale quando o diretório
    atual consta explicitamente no ``PATH``. (Cópia mínima de ``catalog_anchor.core.paths.find_executable``: esta
    ferramenta é autônoma e não importa o pacote.)
    """
    found = (which or shutil.which)(name)
    if not found:
        return None
    try:
        folder = Path(found).resolve().parent
        cwd = Path.cwd().resolve()
        if folder != cwd:
            return found
        for entry in os.environ.get("PATH", "").split(os.pathsep):
            if entry and Path(entry).resolve() == cwd:
                return found
    except (OSError, RuntimeError):
        return found
    return None


def find_unrar(
    explicit: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path | None:
    """Localiza o executável UnRAR/unrar.

    Ordem: ``explicit``; variável ``CATALOG_ANCHOR_UNRAR``; ``UnRAR``/``unrar`` no PATH;
    ``WinRAR\\UnRAR.exe`` em ``ProgramFiles``/``ProgramFiles(x86)``/``ProgramW6432``.

    Args:
        explicit: caminho informado pelo usuário (``--unrar``).
        environ: ambiente (padrão ``os.environ``).
        which: função de busca no PATH (injetável para testes).

    Returns:
        Caminho do executável ou ``None`` quando não encontrado.

    Raises:
        ArchiveToolError: caminho explícito (ou da variável) inexistente.
    """
    env = os.environ if environ is None else environ
    for label, value in (("--unrar", explicit), (UNRAR_ENV_VAR, env.get(UNRAR_ENV_VAR))):
        if value:
            candidate = Path(value)
            if not candidate.is_file():
                raise ArchiveToolError(f"Executável UnRAR indicado em {label} não existe: '{candidate}'.")
            return candidate
    for name in ("UnRAR", "unrar"):
        found = _which_outside_cwd(name, which)
        if found:
            return Path(found)
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = env.get(variable)
        if base:
            candidate = Path(base) / "WinRAR" / "UnRAR.exe"
            if candidate.is_file():
                return candidate
    return None


def build_unrar_print_command(executable: Path, archive: Path, member: str, separator: str) -> list[str]:
    """argv de ``UnRAR p`` que imprime um único membro em stdout, sem mensagens nem senha."""
    return [str(executable), "p", "-inul", "-p-", "-c-", "--", str(archive), member.replace("/", separator)]


def is_unrar_addressable(raw_name: str) -> bool:
    """Se o nome pode ser passado ao UnRAR sem ser interpretado como curinga/lista."""
    return bool(raw_name) and not any(char in raw_name for char in "*?") and not raw_name.startswith("@")


def _verify_member_data(entry: ArchiveEntry, data: bytes, label: str) -> None:
    if entry.size is not None and len(data) != entry.size:
        raise ArchiveIntegrityError(
            f"Tamanho lido de '{label}' ({len(data)} bytes) difere do declarado ({entry.size} bytes)."
        )
    if entry.crc32 is not None and (zlib.crc32(data) & 0xFFFFFFFF) != entry.crc32:
        raise ArchiveIntegrityError(f"CRC32 de '{label}' não confere com o cabeçalho; o arquivo está danificado.")


# --------------------------------------------------------------------------------------
# RAR 5.0: leitura nativa de cabeçalhos
# --------------------------------------------------------------------------------------
RAR5_SIGNATURE = b"Rar!\x1a\x07\x01\x00"
RAR4_SIGNATURE = b"Rar!\x1a\x07\x00"
_SFX_SEARCH_BYTES = 1 * MIB
_RAR5_MAX_HEADER_BYTES = 2 * MIB
_VINT_MAX_BYTES = 10

_RAR5_HEADER_MAIN = 1
_RAR5_HEADER_FILE = 2
_RAR5_HEADER_ENCRYPTION = 4
_RAR5_HEADER_END = 5
_RAR5_HFLAG_EXTRA = 0x0001
_RAR5_HFLAG_DATA = 0x0002
_RAR5_HFLAG_SPLIT_BEFORE = 0x0008
_RAR5_HFLAG_SPLIT_AFTER = 0x0010
_RAR5_ARCHIVE_VOLUME = 0x0001
_RAR5_ARCHIVE_SOLID = 0x0004
_RAR5_FILE_DIRECTORY = 0x0001
_RAR5_FILE_MTIME = 0x0002
_RAR5_FILE_CRC32 = 0x0004
_RAR5_FILE_UNKNOWN_SIZE = 0x0008
_RAR5_EXTRA_ENCRYPTION = 0x01
_RAR5_EXTRA_REDIRECTION = 0x05


def read_vint(buffer: bytes, position: int) -> tuple[int, int]:
    """Lê um inteiro variável RAR5 (7 bits por byte, bit 7 = continuação).

    Returns:
        ``(valor, nova_posição)``.

    Raises:
        ArchiveFormatError: truncado ou maior que 10 bytes.
    """
    value = 0
    shift = 0
    for _ in range(_VINT_MAX_BYTES):
        if position >= len(buffer):
            raise ArchiveFormatError("Inteiro variável (vint) truncado em cabeçalho RAR5.")
        byte = buffer[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, position
        shift += 7
    raise ArchiveFormatError("Inteiro variável (vint) com mais de 10 bytes em cabeçalho RAR5.")


@dataclass(frozen=True)
class Rar5Listing:
    """Resultado da leitura dos cabeçalhos RAR5."""

    entries: tuple[ArchiveEntry, ...]
    signature_offset: int
    solid: bool
    end_marker_found: bool


def locate_rar_signature(prefix: bytes) -> tuple[str, int]:
    """Procura a assinatura RAR (permitindo módulo SFX antes dela).

    Returns:
        ``("rar5" | "rar4", deslocamento)``.

    Raises:
        ArchiveFormatError: nenhuma assinatura RAR encontrada.
    """
    rar5 = prefix.find(RAR5_SIGNATURE)
    rar4 = prefix.find(RAR4_SIGNATURE)
    candidates = [(offset, kind) for offset, kind in ((rar5, "rar5"), (rar4, "rar4")) if offset >= 0]
    if not candidates:
        raise ArchiveFormatError("Assinatura RAR não encontrada no primeiro 1 MiB do arquivo.")
    offset, kind = min(candidates)
    return kind, offset


def _scan_rar5_extra(extra: bytes) -> tuple[bool, bool]:
    encrypted = False
    is_link = False
    position = 0
    while position < len(extra):
        record_size, after_size = read_vint(extra, position)
        if record_size == 0 or after_size + record_size > len(extra):
            raise ArchiveFormatError("Registro extra RAR5 com tamanho inválido.")
        record_type, _ = read_vint(extra, after_size)
        if record_type == _RAR5_EXTRA_ENCRYPTION:
            encrypted = True
        elif record_type == _RAR5_EXTRA_REDIRECTION:
            is_link = True
        position = after_size + record_size
    return encrypted, is_link


def _parse_rar5_file_header(
    header: bytes,
    position: int,
    fields_end: int,
    extra: bytes,
    header_flags: int,
    data_offset: int,
    data_size: int,
) -> ArchiveEntry:
    file_flags, position = read_vint(header, position)
    unpacked_size, position = read_vint(header, position)
    _attributes, position = read_vint(header, position)
    if file_flags & _RAR5_FILE_MTIME:
        position += 4
    crc32: int | None = None
    if file_flags & _RAR5_FILE_CRC32:
        if position + 4 > fields_end:
            raise ArchiveFormatError("Cabeçalho de arquivo RAR5 truncado no CRC32.")
        crc32 = struct.unpack_from("<I", header, position)[0]
        position += 4
    compression_info, position = read_vint(header, position)
    _host_os, position = read_vint(header, position)
    name_length, position = read_vint(header, position)
    if name_length == 0 or position + name_length > fields_end:
        raise ArchiveFormatError("Nome de arquivo RAR5 vazio ou além do cabeçalho.")
    raw_name = header[position : position + name_length].decode("utf-8", errors="replace")
    encrypted, is_link = _scan_rar5_extra(extra)
    is_dir = bool(file_flags & _RAR5_FILE_DIRECTORY)
    method_code = (compression_info >> 7) & 0x7
    size: int | None = None if file_flags & _RAR5_FILE_UNKNOWN_SIZE else unpacked_size
    return ArchiveEntry(
        path=normalize_member_path(raw_name),
        size=0 if is_dir else size,
        is_dir=is_dir,
        crc32=crc32,
        method="stored" if method_code == 0 else "compressed",
        encrypted=encrypted,
        is_link=is_link,
        raw_name=raw_name,
        data_offset=data_offset,
        packed_size=data_size,
        split=bool(header_flags & (_RAR5_HFLAG_SPLIT_BEFORE | _RAR5_HFLAG_SPLIT_AFTER)),
    )


def parse_rar5_listing(stream: BinaryIO, *, max_entries: int = AuditLimits.max_entries) -> Rar5Listing:
    """Lê os cabeçalhos de um RAR 5.0 sem descompactar nada.

    Cada cabeçalho tem o CRC32 verificado; a área de dados é saltada por ``seek``.

    Args:
        stream: arquivo binário posicionável.
        max_entries: limite de membros.

    Returns:
        :class:`Rar5Listing`.

    Raises:
        ArchiveFormatError: RAR 1.5–4.x, multivolume, cabeçalhos criptografados, truncado.
        ArchiveIntegrityError: CRC de cabeçalho divergente.
        ArchiveLimitError: membros demais.
    """
    stream.seek(0, os.SEEK_END)
    total = stream.tell()
    stream.seek(0)
    kind, offset = locate_rar_signature(stream.read(_SFX_SEARCH_BYTES))
    if kind == "rar4":
        raise ArchiveFormatError(
            "Formato RAR 1.5–4.x não é suportado; converta para RAR 5 (ex.: 'rar a -ma5 novo.rar ...') "
            "ou forneça um .zip."
        )
    position = offset + len(RAR5_SIGNATURE)
    entries: list[ArchiveEntry] = []
    solid = False
    end_found = False
    while position < total:
        stream.seek(position)
        head = stream.read(4 + _VINT_MAX_BYTES)
        if len(head) < 5:
            raise ArchiveFormatError(f"Cabeçalho RAR5 truncado no deslocamento {position}.")
        expected_crc = struct.unpack_from("<I", head, 0)[0]
        header_size, after_size = read_vint(head, 4)
        if header_size == 0 or header_size > _RAR5_MAX_HEADER_BYTES:
            raise ArchiveFormatError(f"Tamanho de cabeçalho RAR5 inválido ({header_size}) em {position}.")
        size_field_length = after_size - 4
        header_start = position + 4 + size_field_length
        if header_start + header_size > total:
            raise ArchiveFormatError(f"Cabeçalho RAR5 em {position} ultrapassa o fim do arquivo (truncado?).")
        stream.seek(position + 4)
        raw = stream.read(size_field_length + header_size)
        if zlib.crc32(raw) & 0xFFFFFFFF != expected_crc:
            raise ArchiveIntegrityError(f"CRC do cabeçalho RAR5 no deslocamento {position} não confere; arquivo danificado.")
        header = raw[size_field_length:]
        cursor = 0
        header_type, cursor = read_vint(header, cursor)
        header_flags, cursor = read_vint(header, cursor)
        extra_size = 0
        data_size = 0
        if header_flags & _RAR5_HFLAG_EXTRA:
            extra_size, cursor = read_vint(header, cursor)
        if header_flags & _RAR5_HFLAG_DATA:
            data_size, cursor = read_vint(header, cursor)
        if extra_size > header_size - cursor:
            raise ArchiveFormatError(f"Área extra RAR5 maior que o cabeçalho em {position}.")
        fields_end = header_size - extra_size
        data_offset = header_start + header_size
        if data_offset + data_size > total:
            raise ArchiveFormatError(f"Área de dados em {position} ultrapassa o fim do arquivo (truncado?).")
        if header_type == _RAR5_HEADER_MAIN:
            archive_flags, cursor = read_vint(header, cursor)
            if archive_flags & _RAR5_ARCHIVE_VOLUME:
                raise ArchiveFormatError("Arquivos RAR multivolume não são suportados; junte os volumes antes.")
            solid = bool(archive_flags & _RAR5_ARCHIVE_SOLID)
        elif header_type == _RAR5_HEADER_FILE:
            entries.append(
                _parse_rar5_file_header(
                    header, cursor, fields_end, header[fields_end:], header_flags, data_offset, data_size
                )
            )
            if len(entries) > max_entries:
                raise ArchiveLimitError(f"O arquivo declara mais de {max_entries} membros; aumente o limite se legítimo.")
        elif header_type == _RAR5_HEADER_ENCRYPTION:
            raise ArchiveFormatError("Cabeçalhos RAR5 criptografados; forneça uma cópia sem senha.")
        elif header_type == _RAR5_HEADER_END:
            end_found = True
            break
        position = data_offset + data_size
    return Rar5Listing(tuple(entries), offset, solid, end_found)


class Rar5ArchiveReader:
    """Leitor RAR 5.0: cabeçalhos nativos; dados armazenados lidos diretamente; comprimidos via UnRAR.

    Args:
        path: arquivo ``.rar``.
        unrar: executável UnRAR/unrar (obrigatório apenas para membros comprimidos).
        runner: executor de processos (injetável para testes).
        timeout: tempo limite por chamada ao UnRAR.
        max_entry_bytes: limite de bytes por membro.
        max_entries: limite de membros.
        name_separator: separador de caminho esperado pelo UnRAR (``\\`` no Windows).

    Raises:
        ArchiveFormatError: arquivo ausente ou não suportado.
    """

    format_name = "rar5"

    def __init__(
        self,
        path: Path,
        *,
        unrar: Path | None,
        runner: ProcessRunner = run_bounded_process,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_entry_bytes: int = AuditLimits.max_entry_bytes,
        max_entries: int = AuditLimits.max_entries,
        name_separator: str = os.sep,
    ) -> None:
        self._path = path.resolve()
        self._unrar = unrar
        self._runner = runner
        self._timeout = timeout
        self._max_entry_bytes = max_entry_bytes
        self._separator = name_separator
        try:
            with self._path.open("rb") as handle:
                self.listing = parse_rar5_listing(handle, max_entries=max_entries)
        except OSError as exc:
            raise ArchiveFormatError(f"Não foi possível ler '{path}': {exc}.") from exc

    def entries(self) -> tuple[ArchiveEntry, ...]:
        """Membros declarados nos cabeçalhos."""
        return self.listing.entries

    def needs_unrar(self) -> bool:
        """Se algum membro legível exige descompactação externa."""
        return any(
            not entry.is_dir and not entry.is_link and not entry.encrypted and not self._can_read_natively(entry)
            for entry in self.listing.entries
        )

    @staticmethod
    def _can_read_natively(entry: ArchiveEntry) -> bool:
        return (
            entry.method == "stored"
            and not entry.encrypted
            and not entry.split
            and entry.size is not None
            and entry.packed_size == entry.size
            and entry.data_offset is not None
        )

    def read(self, entry: ArchiveEntry) -> bytes:
        """Lê e verifica (tamanho e CRC32) um membro.

        Raises:
            ArchiveEntryUnreadableError: diretório, link, criptografado, nome não endereçável.
            ArchiveLimitError: maior que o limite por membro.
            ArchiveToolError: UnRAR ausente ou falhou.
            ArchiveIntegrityError: CRC/tamanho divergente.
        """
        if entry.is_dir or entry.is_link:
            raise ArchiveEntryUnreadableError(f"'{entry.path}' não é um arquivo regular.")
        if entry.encrypted:
            raise ArchiveEntryUnreadableError(f"'{entry.path}' está criptografado.")
        if entry.size is not None and entry.size > self._max_entry_bytes:
            raise ArchiveLimitError(f"'{entry.path}' tem {entry.size} bytes, acima do limite de {self._max_entry_bytes}.")
        if self._can_read_natively(entry):
            assert entry.data_offset is not None and entry.size is not None
            with self._path.open("rb") as handle:
                handle.seek(entry.data_offset)
                data = handle.read(entry.size)
        else:
            data = self._read_with_unrar(entry)
        _verify_member_data(entry, data, entry.path)
        return data

    def _read_with_unrar(self, entry: ArchiveEntry) -> bytes:
        if self._unrar is None:
            raise ArchiveToolError(
                f"'{entry.path}' está comprimido e nenhum UnRAR foi encontrado; instale o UnRAR/WinRAR, use --unrar "
                f"ou defina {UNRAR_ENV_VAR}."
            )
        if not is_unrar_addressable(entry.raw_name):
            raise ArchiveEntryUnreadableError(f"Nome '{entry.raw_name}' contém curinga ou prefixo de lista do UnRAR.")
        command = build_unrar_print_command(self._unrar, self._path, entry.raw_name, self._separator)
        LOGGER.debug("Lendo '%s' via UnRAR.", entry.path)
        result = self._runner(command, self._timeout, self._max_entry_bytes)
        if result.truncated:
            raise ArchiveLimitError(f"'{entry.path}' excedeu {self._max_entry_bytes} bytes ao ser descompactado.")
        if result.returncode == _UNRAR_CRC_ERROR:
            raise ArchiveIntegrityError(f"UnRAR relatou CRC inválido em '{entry.path}'; arquivo danificado.")
        if result.returncode == _UNRAR_BAD_PASSWORD:
            raise ArchiveToolError(f"'{entry.path}' exige senha; forneça uma cópia sem criptografia.")
        if result.returncode != 0:
            meaning = _UNRAR_EXIT_MEANINGS.get(result.returncode, "erro desconhecido")
            raise ArchiveToolError(
                f"UnRAR terminou com código {result.returncode} ({meaning}) ao ler '{entry.path}'."
            )
        return result.stdout


class ZipArchiveReader:
    """Leitor ZIP somente em memória, com limite por membro e verificação de CRC.

    Args:
        source: caminho do ``.zip`` ou seus bytes.
        max_entry_bytes: limite de bytes por membro.
        max_entries: limite de membros.

    Raises:
        ArchiveFormatError: ZIP inválido.
        ArchiveLimitError: membros demais.
    """

    format_name = "zip"

    def __init__(
        self,
        source: Path | bytes,
        *,
        max_entry_bytes: int = AuditLimits.max_entry_bytes,
        max_entries: int = AuditLimits.max_entries,
    ) -> None:
        self._max_entry_bytes = max_entry_bytes
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
        except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
            raise ArchiveFormatError(f"ZIP inválido: {exc}.") from exc
        except OSError as exc:
            raise ArchiveFormatError(f"Não foi possível abrir o ZIP: {exc}.") from exc
        infos = self._zip.infolist()
        if len(infos) > max_entries:
            raise ArchiveLimitError(f"O ZIP declara {len(infos)} membros, acima do limite de {max_entries}.")
        self._infos = dict(enumerate(infos))
        self._entries = tuple(
            ArchiveEntry(
                path=normalize_member_path(info.filename),
                size=0 if info.is_dir() else info.file_size,
                is_dir=info.is_dir(),
                crc32=None if info.is_dir() else info.CRC,
                method="stored" if info.compress_type == zipfile.ZIP_STORED else "compressed",
                encrypted=bool(info.flag_bits & 0x1),
                raw_name=info.filename,
                index=index,
            )
            for index, info in self._infos.items()
        )

    def entries(self) -> tuple[ArchiveEntry, ...]:
        """Membros declarados no diretório central."""
        return self._entries

    def read(self, entry: ArchiveEntry) -> bytes:
        """Lê e verifica um membro.

        Raises:
            ArchiveEntryUnreadableError: diretório, criptografado ou índice desconhecido.
            ArchiveLimitError: excede o limite por membro.
            ArchiveFormatError: método de compressão não suportado.
            ArchiveIntegrityError: CRC/tamanho divergente ou dados corrompidos.
        """
        info = self._infos.get(entry.index) if entry.index is not None else None
        if info is None or entry.is_dir:
            raise ArchiveEntryUnreadableError(f"'{entry.path}' não é um membro regular deste ZIP.")
        if entry.encrypted:
            raise ArchiveEntryUnreadableError(f"'{entry.path}' está criptografado.")
        if entry.size is not None and entry.size > self._max_entry_bytes:
            raise ArchiveLimitError(f"'{entry.path}' tem {entry.size} bytes, acima do limite de {self._max_entry_bytes}.")
        try:
            with self._zip.open(info) as handle:
                data = handle.read(self._max_entry_bytes + 1)
        except NotImplementedError as exc:
            raise ArchiveFormatError(f"Método de compressão de '{entry.path}' não suportado: {exc}.") from exc
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
            raise ArchiveIntegrityError(f"Dados de '{entry.path}' corrompidos: {exc}.") from exc
        if len(data) > self._max_entry_bytes:
            raise ArchiveLimitError(f"'{entry.path}' excede {self._max_entry_bytes} bytes ao ser descompactado.")
        _verify_member_data(entry, data, entry.path)
        return data

    def close(self) -> None:
        """Fecha o ZIP."""
        self._zip.close()


def open_archive(
    path: Path,
    *,
    unrar: Path | None,
    runner: ProcessRunner = run_bounded_process,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    limits: AuditLimits | None = None,
    name_separator: str = os.sep,
) -> Rar5ArchiveReader | ZipArchiveReader:
    """Abre ``path`` pelo conteúdo (assinatura), não pela extensão.

    Raises:
        ArchiveFormatError: ausente, ilegível ou formato não reconhecido.
    """
    active = limits or AuditLimits()
    if not path.is_file():
        raise ArchiveFormatError(f"Arquivo de entrada não encontrado: '{path}'.")
    try:
        with path.open("rb") as handle:
            prefix = handle.read(_SFX_SEARCH_BYTES)
    except OSError as exc:
        raise ArchiveFormatError(f"Não foi possível ler '{path}': {exc}.") from exc
    if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return ZipArchiveReader(path, max_entry_bytes=active.max_entry_bytes, max_entries=active.max_entries)
    if RAR5_SIGNATURE in prefix or RAR4_SIGNATURE in prefix:
        return Rar5ArchiveReader(
            path,
            unrar=unrar,
            runner=runner,
            timeout=timeout,
            max_entry_bytes=active.max_entry_bytes,
            max_entries=active.max_entries,
            name_separator=name_separator,
        )
    raise ArchiveFormatError(f"'{path.name}' não é um arquivo RAR 5 nem ZIP reconhecido.")


# --------------------------------------------------------------------------------------
# PDF: leitor mínimo de metadados
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class PdfName:
    """Nome PDF (``/Nome``)."""

    value: str


@dataclass(frozen=True)
class PdfRef:
    """Referência indireta ``N G R``."""

    number: int
    generation: int


@dataclass(frozen=True)
class PdfString:
    """String PDF (literal ou hexadecimal) com os bytes decodificados de escapes."""

    raw: bytes

    def text(self) -> str:
        """Texto decodificado (UTF-16BE/UTF-8 com BOM ou PDFDocEncoding)."""
        return decode_pdf_text(self.raw)


@dataclass(frozen=True)
class ArxivStamp:
    """Carimbo lateral do arXiv (``arXiv:2108.03028v1 [cs.SE] 6 Aug 2021``)."""

    identifier: str
    version: str | None
    category: str
    date: str | None

    def to_json(self) -> dict[str, Any]:
        """Representação JSON determinística."""
        return {"identifier": self.identifier, "version": self.version, "category": self.category, "date": self.date}


@dataclass(frozen=True)
class PdfFacts:
    """Metadados extraídos de um PDF sem renderização."""

    pdf_version: str | None
    encrypted: bool
    page_count: int | None
    object_count: int
    info_title: str | None
    xmp_title: str | None
    outline_first_title: str | None
    arxiv_stamps: tuple[ArxivStamp, ...]
    dois: tuple[str, ...]
    incomplete_reasons: tuple[str, ...]

    @property
    def best_title(self) -> tuple[str | None, str | None]:
        """Primeiro título não vazio entre Info, XMP e primeiro marcador: ``(título, origem)``."""
        for source, value in (("info", self.info_title), ("xmp", self.xmp_title), ("outline", self.outline_first_title)):
            if value:
                return value, source
        return None, None

    def to_json(self) -> dict[str, Any]:
        """Representação JSON determinística."""
        title, source = self.best_title
        return {
            "version": self.pdf_version,
            "encrypted": self.encrypted,
            "page_count": self.page_count,
            "object_count": self.object_count,
            "info_title": self.info_title,
            "xmp_title": self.xmp_title,
            "outline_first_title": self.outline_first_title,
            "best_title": title,
            "best_title_source": source,
            "arxiv_stamps": [stamp.to_json() for stamp in self.arxiv_stamps],
            "dois": list(self.dois),
            "incomplete_reasons": list(self.incomplete_reasons),
        }


class _PdfSyntaxError(ValueError):
    """Erro interno de sintaxe PDF (nunca escapa de :func:`inspect_pdf`)."""


_PDF_WHITESPACE = frozenset(b" \t\r\n\f\x00")
_PDF_DELIMITERS = frozenset(b"()<>[]{}/%")
_PDF_MAX_NESTING = 64
_PDF_NUMBER_START = frozenset(b"+-.0123456789")
_PDF_ESCAPES = {ord("n"): 0x0A, ord("r"): 0x0D, ord("t"): 0x09, ord("b"): 0x08, ord("f"): 0x0C,
                ord("("): 0x28, ord(")"): 0x29, ord("\\"): 0x5C}

_PDFDOC_OVERRIDES = {
    0x18: "˘", 0x19: "ˇ", 0x1A: "ˆ", 0x1B: "˙", 0x1C: "˝", 0x1D: "˛", 0x1E: "˚",
    0x1F: "˜", 0x80: "•", 0x81: "†", 0x82: "‡", 0x83: "…", 0x84: "—", 0x85: "–",
    0x86: "ƒ", 0x87: "⁄", 0x88: "‹", 0x89: "›", 0x8A: "−", 0x8B: "‰", 0x8C: "„",
    0x8D: "“", 0x8E: "”", 0x8F: "‘", 0x90: "’", 0x91: "‚", 0x92: "™", 0x93: "ﬁ",
    0x94: "ﬂ", 0x95: "Ł", 0x96: "Œ", 0x97: "Š", 0x98: "Ÿ", 0x99: "Ž", 0x9A: "ı",
    0x9B: "ł", 0x9C: "œ", 0x9D: "š", 0x9E: "ž", 0xA0: "€",
}


def decode_pdf_text(raw: bytes) -> str:
    """Decodifica texto PDF: BOM UTF-16BE/LE ou UTF-8; caso contrário PDFDocEncoding.

    O resultado é normalizado (NFC), sem caracteres de controle e com espaços colapsados.
    """
    if raw.startswith(b"\xfe\xff"):
        text = raw[2:].decode("utf-16-be", errors="replace")
    elif raw.startswith(b"\xff\xfe"):
        text = raw[2:].decode("utf-16-le", errors="replace")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw[3:].decode("utf-8", errors="replace")
    else:
        text = "".join(_PDFDOC_OVERRIDES.get(byte, chr(byte)) for byte in raw)
    cleaned = "".join(" " if unicodedata.category(char) in ("Cc", "Cf") else char for char in text)
    return " ".join(unicodedata.normalize("NFC", cleaned).split())


class _PdfLexer:
    """Analisador recursivo de objetos PDF (sem streams)."""

    def __init__(self, data: bytes, position: int = 0) -> None:
        self.data = data
        self.pos = position

    def skip_whitespace(self) -> None:
        data = self.data
        size = len(data)
        position = self.pos
        while position < size:
            byte = data[position]
            if byte in _PDF_WHITESPACE:
                position += 1
            elif byte == 0x25:  # comentário
                while position < size and data[position] not in (0x0A, 0x0D):
                    position += 1
            else:
                break
        self.pos = position

    def parse(self, depth: int = 0) -> Any:
        if depth > _PDF_MAX_NESTING:
            raise _PdfSyntaxError("aninhamento excessivo")
        self.skip_whitespace()
        if self.pos >= len(self.data):
            raise _PdfSyntaxError("fim inesperado")
        byte = self.data[self.pos]
        if byte == 0x3C:  # <
            return self._dictionary(depth) if self.data.startswith(b"<<", self.pos) else self._hex_string()
        if byte == 0x28:
            return self._literal_string()
        if byte == 0x5B:
            return self._array(depth)
        if byte == 0x2F:
            return self._name()
        if byte in _PDF_NUMBER_START:
            return self._number_or_reference()
        word = self._regular_token()
        if word == b"true":
            return True
        if word == b"false":
            return False
        if word == b"null":
            return None
        raise _PdfSyntaxError(f"palavra-chave inesperada {word[:20]!r}")

    def _regular_token(self) -> bytes:
        start = self.pos
        data = self.data
        while self.pos < len(data) and data[self.pos] not in _PDF_WHITESPACE and data[self.pos] not in _PDF_DELIMITERS:
            self.pos += 1
        if self.pos == start:
            raise _PdfSyntaxError("token vazio")
        return data[start : self.pos]

    def _dictionary(self, depth: int) -> dict[str, Any]:
        self.pos += 2
        result: dict[str, Any] = {}
        while True:
            self.skip_whitespace()
            if self.pos >= len(self.data):
                raise _PdfSyntaxError("dicionário não terminado")
            if self.data.startswith(b">>", self.pos):
                self.pos += 2
                return result
            if self.data[self.pos] != 0x2F:
                raise _PdfSyntaxError("chave de dicionário inválida")
            key = self._name().value
            result[key] = self.parse(depth + 1)

    def _array(self, depth: int) -> list[Any]:
        self.pos += 1
        items: list[Any] = []
        while True:
            self.skip_whitespace()
            if self.pos >= len(self.data):
                raise _PdfSyntaxError("array não terminado")
            if self.data[self.pos] == 0x5D:
                self.pos += 1
                return items
            items.append(self.parse(depth + 1))

    def _name(self) -> PdfName:
        self.pos += 1
        start = self.pos
        data = self.data
        while self.pos < len(data) and data[self.pos] not in _PDF_WHITESPACE and data[self.pos] not in _PDF_DELIMITERS:
            self.pos += 1
        raw = data[start : self.pos]
        decoded = re.sub(rb"#([0-9A-Fa-f]{2})", lambda match: bytes([int(match.group(1), 16)]), raw)
        return PdfName(decoded.decode("utf-8", errors="replace"))

    def _number_or_reference(self) -> int | float | PdfRef:
        token = self._regular_token()
        try:
            number: int | float = int(token)
        except ValueError:
            try:
                number = float(token)
            except ValueError as exc:
                raise _PdfSyntaxError(f"número inválido {token[:20]!r}") from exc
            return number
        if number < 0:
            return number
        checkpoint = self.pos
        self.skip_whitespace()
        start = self.pos
        while self.pos < len(self.data) and 0x30 <= self.data[self.pos] <= 0x39:
            self.pos += 1
        if self.pos > start:
            generation = int(self.data[start : self.pos])
            self.skip_whitespace()
            if (
                self.pos < len(self.data)
                and self.data[self.pos] == 0x52  # R
                and (
                    self.pos + 1 >= len(self.data)
                    or self.data[self.pos + 1] in _PDF_WHITESPACE
                    or self.data[self.pos + 1] in _PDF_DELIMITERS
                )
            ):
                self.pos += 1
                return PdfRef(number, generation)
        self.pos = checkpoint
        return number

    def _literal_string(self) -> PdfString:
        data = self.data
        self.pos += 1
        depth = 1
        output = bytearray()
        while self.pos < len(data):
            byte = data[self.pos]
            self.pos += 1
            if byte == 0x5C:  # barra invertida
                if self.pos >= len(data):
                    break
                escaped = data[self.pos]
                self.pos += 1
                if escaped in _PDF_ESCAPES:
                    output.append(_PDF_ESCAPES[escaped])
                elif 0x30 <= escaped <= 0x37:
                    digits = bytes([escaped])
                    while len(digits) < 3 and self.pos < len(data) and 0x30 <= data[self.pos] <= 0x37:
                        digits += data[self.pos : self.pos + 1]
                        self.pos += 1
                    output.append(int(digits, 8) & 0xFF)
                elif escaped == 0x0D:
                    if self.pos < len(data) and data[self.pos] == 0x0A:
                        self.pos += 1
                elif escaped != 0x0A:
                    output.append(escaped)
            elif byte == 0x28:
                depth += 1
                output.append(byte)
            elif byte == 0x29:
                depth -= 1
                if depth == 0:
                    return PdfString(bytes(output))
                output.append(byte)
            else:
                output.append(byte)
        raise _PdfSyntaxError("string literal não terminada")

    def _hex_string(self) -> PdfString:
        end = self.data.find(b">", self.pos + 1)
        if end < 0:
            raise _PdfSyntaxError("string hexadecimal não terminada")
        digits = bytes(byte for byte in self.data[self.pos + 1 : end] if byte not in _PDF_WHITESPACE)
        self.pos = end + 1
        if not re.fullmatch(rb"[0-9A-Fa-f]*", digits):
            raise _PdfSyntaxError("string hexadecimal inválida")
        if len(digits) % 2:
            digits += b"0"
        return PdfString(bytes.fromhex(digits.decode("ascii")))


def parse_pdf_object(data: bytes, position: int = 0) -> tuple[Any, int]:
    """Analisa um objeto PDF a partir de ``position``.

    Returns:
        ``(objeto, posição_final)``; dicionários viram ``dict[str, Any]``, nomes :class:`PdfName`,
        strings :class:`PdfString`, referências :class:`PdfRef`.

    Raises:
        ValueError: sintaxe inválida.
    """
    lexer = _PdfLexer(data, position)
    return lexer.parse(), lexer.pos


_OBJ_HEADER_RE = re.compile(rb"(?<![0-9])(\d{1,10})[ \t\r\n\f\x00]+(\d{1,5})[ \t\r\n\f\x00]+obj(?![A-Za-z0-9])")
_TRAILER_RE = re.compile(rb"(?<![A-Za-z])trailer[ \t\r\n\f\x00]*<<")
_PDF_VERSION_RE = re.compile(rb"%PDF-(\d\.\d)")
_ARXIV_STAMP_RE = re.compile(
    rb"arXiv:\s?(\d{4}\.\d{4,5}|[a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7})(v\d+)?\s+"
    rb"\[([A-Za-z][A-Za-z\-]*(?:\.[A-Za-z\-]+)?)\](?:\s+(\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4}))?"
)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\[\]{}]+)", re.IGNORECASE)
_XMP_TITLE_RE = re.compile(r"<dc:title\b[^>]*>(.*?)</dc:title>", re.DOTALL)
_XMP_LI_RE = re.compile(r"<rdf:li\b[^>]*>(.*?)</rdf:li>", re.DOTALL)
_XML_TAG_RE = re.compile(r"<[^>]+>")
_NON_CONTENT_SUBTYPES = frozenset({"Image", "Type1C", "CIDFontType0C", "OpenType", "XML"})
_NON_CONTENT_TYPES = frozenset({"ObjStm", "XRef", "Metadata", "EmbeddedFile"})


@dataclass
class _PdfObject:
    value: Any
    stream: bytes | None


class _PdfDocument:
    """Índice de objetos de um PDF com decodificação limitada de fluxos."""

    def __init__(self, data: bytes, *, max_stream_bytes: int, max_decoded_bytes: int, max_objects: int) -> None:
        self.data = data
        self.max_stream_bytes = max_stream_bytes
        self.remaining_budget = max_decoded_bytes
        self.max_objects = max_objects
        self.reasons: set[str] = set()
        self.objects: dict[int, _PdfObject] = {}
        self._index_top_level()
        self._expand_object_streams()

    # -- indexação ---------------------------------------------------------------------
    def _index_top_level(self) -> None:
        data = self.data
        position = 0
        while True:
            match = _OBJ_HEADER_RE.search(data, position)
            if match is None:
                return
            if len(self.objects) >= self.max_objects:
                self.reasons.add("object_limit")
                return
            number = int(match.group(1))
            lexer = _PdfLexer(data, match.end())
            try:
                value = lexer.parse()
                after = lexer.pos
            except _PdfSyntaxError:
                value = None
                after = match.end()
            stream: bytes | None = None
            if value is not None:
                lexer.skip_whitespace()
                if data.startswith(b"stream", lexer.pos):
                    stream, after = self._read_stream_bytes(value, lexer.pos + len(b"stream"))
            end = data.find(b"endobj", after)
            position = end + len(b"endobj") if end >= 0 else max(after, match.end())
            self.objects[number] = _PdfObject(value, stream)

    def _read_stream_bytes(self, value: Any, keyword_end: int) -> tuple[bytes, int]:
        data = self.data
        start = keyword_end
        if data.startswith(b"\r\n", start):
            start += 2
        elif start < len(data) and data[start] in (0x0A, 0x0D):
            start += 1
        length = value.get("Length") if isinstance(value, dict) else None
        if isinstance(length, int) and not isinstance(length, bool) and 0 <= length <= len(data) - start:
            probe = _PdfLexer(data, start + length)
            probe.skip_whitespace()
            if data.startswith(b"endstream", probe.pos):
                return data[start : start + length], probe.pos + len(b"endstream")
        end = data.find(b"endstream", start)
        if end < 0:
            return data[start:], len(data)
        stop = end
        if data[stop - 2 : stop] == b"\r\n":
            stop -= 2
        elif stop > start and data[stop - 1] in (0x0A, 0x0D):
            stop -= 1
        return data[start:stop], end + len(b"endstream")

    def _expand_object_streams(self) -> None:
        for number in sorted(self.objects):
            obj = self.objects[number]
            if not (isinstance(obj.value, dict) and _name_of(obj.value.get("Type")) == "ObjStm" and obj.stream):
                continue
            count = obj.value.get("N")
            first = obj.value.get("First")
            if not (isinstance(count, int) and isinstance(first, int) and 0 <= count <= self.max_objects and first >= 0):
                self.reasons.add("invalid_object_stream")
                continue
            decoded = self.decode_stream(obj)
            if decoded is None:
                continue
            numbers = re.findall(rb"\d+", decoded[:first])
            if len(numbers) < 2 * count:
                self.reasons.add("invalid_object_stream")
                continue
            for pair in range(count):
                inner_number = int(numbers[2 * pair])
                offset = int(numbers[2 * pair + 1])
                if inner_number in self.objects:
                    continue
                if len(self.objects) >= self.max_objects:
                    self.reasons.add("object_limit")
                    return
                try:
                    inner, _ = parse_pdf_object(decoded, first + offset)
                except ValueError:
                    continue
                self.objects[inner_number] = _PdfObject(inner, None)

    # -- acesso ------------------------------------------------------------------------
    def decode_stream(self, obj: _PdfObject) -> bytes | None:
        if obj.stream is None or not isinstance(obj.value, dict):
            return None
        if self.remaining_budget <= 0:
            self.reasons.add("decode_budget_exhausted")
            return None
        limit = min(self.max_stream_bytes, self.remaining_budget)
        filters = _filter_names(obj.value.get("Filter"))
        if not filters:
            output = obj.stream[:limit]
            if len(obj.stream) > limit:
                self.reasons.add("stream_truncated")
        elif filters in (["FlateDecode"], ["Fl"]):
            parameters = self.resolve(obj.value.get("DecodeParms"))
            if isinstance(parameters, list):
                parameters = parameters[0] if parameters else None
            predictor = parameters.get("Predictor") if isinstance(parameters, dict) else None
            if isinstance(predictor, int) and predictor > 1:
                self.reasons.add("unsupported_predictor")
                return None
            inflater = zlib.decompressobj()
            try:
                output = inflater.decompress(obj.stream, limit)
            except zlib.error:
                self.reasons.add("corrupt_stream")
                return None
            if inflater.unconsumed_tail:
                self.reasons.add("stream_truncated")
        else:
            self.reasons.add("unsupported_filter")
            return None
        self.remaining_budget -= len(output)
        return output

    def resolve(self, value: Any, hops: int = 0) -> Any:
        while isinstance(value, PdfRef) and hops < 16:
            target = self.objects.get(value.number)
            value = target.value if target is not None else None
            hops += 1
        return None if isinstance(value, PdfRef) else value

    def trailers(self) -> list[dict[str, Any]]:
        """Dicionários de trailer clássicos e de *xref streams*, do primeiro ao último."""
        found: list[tuple[int, dict[str, Any]]] = []
        for match in _TRAILER_RE.finditer(self.data):
            try:
                value, _ = parse_pdf_object(self.data, match.end() - 2)
            except ValueError:
                continue
            if isinstance(value, dict):
                found.append((match.start(), value))
        for match in _OBJ_HEADER_RE.finditer(self.data):
            obj = self.objects.get(int(match.group(1)))
            if obj is not None and isinstance(obj.value, dict) and _name_of(obj.value.get("Type")) == "XRef":
                found.append((match.start(), obj.value))
        found.sort(key=lambda item: item[0])
        return [value for _, value in found]

    def trailer_value(self, key: str) -> Any:
        for trailer in reversed(self.trailers()):
            if key in trailer:
                return trailer[key]
        return None


def _name_of(value: Any) -> str | None:
    return value.value if isinstance(value, PdfName) else None


def _filter_names(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, PdfName):
        return [value.value]
    if isinstance(value, list):
        return [item.value if isinstance(item, PdfName) else "?" for item in value]
    return ["?"]


def _string_text(value: Any) -> str | None:
    if isinstance(value, PdfString):
        text = value.text()
        return text or None
    return None


def _is_content_stream(value: dict[str, Any]) -> bool:
    if any(key in value for key in ("Length1", "Length2", "Length3")):
        return False
    if _name_of(value.get("Subtype")) in _NON_CONTENT_SUBTYPES:
        return False
    return _name_of(value.get("Type")) not in _NON_CONTENT_TYPES


def _normalize_doi(raw: str) -> str:
    return raw.rstrip(".,;:)").lower()


def _xmp_title(xmp: str) -> str | None:
    block = _XMP_TITLE_RE.search(xmp)
    if block is None:
        return None
    for item in _XMP_LI_RE.findall(block.group(1)):
        text = " ".join(html.unescape(_XML_TAG_RE.sub("", item)).split())
        if text:
            return text
    return None


def inspect_pdf(
    data: bytes,
    *,
    max_stream_bytes: int = AuditLimits.pdf_max_stream_bytes,
    max_decoded_bytes: int = AuditLimits.pdf_max_decoded_bytes,
    max_objects: int = AuditLimits.pdf_max_objects,
) -> PdfFacts:
    """Extrai metadados de identidade de um PDF, com orçamento de decodificação.

    Lê: versão do cabeçalho; criptografia (``/Encrypt`` no trailer); ``/Info /Title``;
    título XMP do ``/Metadata`` do catálogo; título do primeiro marcador; ``/Pages /Count``;
    carimbos arXiv nos *content streams* (primeiro os das páginas); DOIs em Info/XMP.

    Args:
        data: bytes do PDF.
        max_stream_bytes: limite decodificado por fluxo.
        max_decoded_bytes: orçamento decodificado total.
        max_objects: objetos indexados no máximo.

    Returns:
        :class:`PdfFacts` (nunca levanta por PDF malformado; registra ``incomplete_reasons``).
    """
    version_match = _PDF_VERSION_RE.search(data[:1024])
    document = _PdfDocument(
        data, max_stream_bytes=max_stream_bytes, max_decoded_bytes=max_decoded_bytes, max_objects=max_objects
    )
    encrypted = document.trailer_value("Encrypt") is not None
    info = document.resolve(document.trailer_value("Info"))
    catalog = document.resolve(document.trailer_value("Root"))
    info_title: str | None = None
    xmp_title: str | None = None
    outline_title: str | None = None
    page_count: int | None = None
    doi_candidates: set[str] = set()
    stamps: set[ArxivStamp] = set()
    if not encrypted:
        if isinstance(info, dict):
            info_title = _string_text(document.resolve(info.get("Title")))
            for value in info.values():
                text = _string_text(document.resolve(value))
                if text:
                    doi_candidates.update(_normalize_doi(match) for match in _DOI_RE.findall(text))
        if isinstance(catalog, dict):
            pages = document.resolve(catalog.get("Pages"))
            if isinstance(pages, dict):
                count = document.resolve(pages.get("Count"))
                if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                    page_count = count
            outlines = document.resolve(catalog.get("Outlines"))
            if isinstance(outlines, dict):
                first = document.resolve(outlines.get("First"))
                if isinstance(first, dict):
                    outline_title = _string_text(document.resolve(first.get("Title")))
            metadata_ref = catalog.get("Metadata")
            metadata = document.objects.get(metadata_ref.number) if isinstance(metadata_ref, PdfRef) else None
            if metadata is not None:
                xmp_bytes = document.decode_stream(metadata)
                if xmp_bytes:
                    xmp = xmp_bytes.decode("utf-8", errors="replace")
                    xmp_title = _xmp_title(xmp)
                    doi_candidates.update(_normalize_doi(match) for match in _DOI_RE.findall(xmp))
        stamps = _collect_arxiv_stamps(document)
    if page_count is None:
        typed_pages = sum(
            1 for obj in document.objects.values() if isinstance(obj.value, dict) and _name_of(obj.value.get("Type")) == "Page"
        )
        page_count = typed_pages or None
    return PdfFacts(
        pdf_version=version_match.group(1).decode("ascii") if version_match else None,
        encrypted=encrypted,
        page_count=page_count,
        object_count=len(document.objects),
        info_title=info_title,
        xmp_title=xmp_title,
        outline_first_title=outline_title,
        arxiv_stamps=tuple(sorted(stamps, key=lambda stamp: (stamp.identifier, stamp.version or "", stamp.category))),
        dois=tuple(sorted(doi_candidates)),
        incomplete_reasons=tuple(sorted(document.reasons)),
    )


def _collect_arxiv_stamps(document: _PdfDocument) -> set[ArxivStamp]:
    page_streams: list[int] = []
    for number in sorted(document.objects):
        value = document.objects[number].value
        if isinstance(value, dict) and _name_of(value.get("Type")) == "Page":
            contents = value.get("Contents")
            references = contents if isinstance(contents, list) else [contents]
            page_streams.extend(item.number for item in references if isinstance(item, PdfRef))
    others = [
        number
        for number in sorted(document.objects)
        if number not in set(page_streams)
        and document.objects[number].stream is not None
        and isinstance(document.objects[number].value, dict)
        and _is_content_stream(document.objects[number].value)
    ]
    stamps: set[ArxivStamp] = set()
    seen: set[int] = set()
    for phase in (page_streams, others):
        for number in phase:
            if number in seen:
                continue
            seen.add(number)
            obj = document.objects.get(number)
            if obj is None or obj.stream is None:
                continue
            decoded = document.decode_stream(obj)
            if not decoded:
                continue
            for match in _ARXIV_STAMP_RE.finditer(decoded):
                stamps.add(
                    ArxivStamp(
                        identifier=match.group(1).decode("ascii"),
                        version=match.group(2).decode("ascii") if match.group(2) else None,
                        category=match.group(3).decode("ascii"),
                        date=" ".join(match.group(4).decode("ascii").split()) if match.group(4) else None,
                    )
                )
        if stamps:
            break
    return stamps


# --------------------------------------------------------------------------------------
# Motor de auditoria
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class AuditOptions:
    """Opções da auditoria.

    Attributes:
        limits: limites de segurança/classificação.
        unrar: executável UnRAR (``None`` = somente membros armazenados/ZIP).
        runner: executor de processos.
        timeout_seconds: tempo limite por chamada ao UnRAR.
        identities: registro de identidades verificadas por SHA-256.
        references_path: ``references.json`` para cruzamento (``None`` desativa).
        evidence_path: ``evidence_sources.json`` para checagem de ``local_file`` (``None`` desativa).
        root: raiz confinada para caminhos exibidos e ``local_file``.
        detail: ``"summary"`` omite membros de coleções-modelo da lista ``files``; ``"full"`` lista tudo.
        allow_partial: membros ilegíveis viram ``ENTRY_UNREADABLE`` em vez de abortar.
        name_separator: separador de caminho para o UnRAR.
    """

    limits: AuditLimits = field(default_factory=AuditLimits)
    unrar: Path | None = None
    runner: ProcessRunner = run_bounded_process
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    identities: Mapping[str, VerifiedIdentity] = field(default_factory=embedded_identity_registry)
    references_path: Path | None = None
    evidence_path: Path | None = None
    root: Path = ROOT
    detail: str = "summary"
    allow_partial: bool = False
    name_separator: str = os.sep

    def __post_init__(self) -> None:
        if self.detail not in ("summary", "full"):
            raise ValueError("detail deve ser 'summary' ou 'full'.")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds deve ser positivo.")


@dataclass(frozen=True)
class FileRecord:
    """Arquivo auditado (membro regular, em qualquer nível)."""

    path: str
    container: str | None
    depth: int
    size: int | None
    sha1: str | None
    sha256: str | None
    kind: str


@dataclass
class _TextCollection:
    paths: list[str] = field(default_factory=list)
    exact: set[str] = field(default_factory=set)
    template: set[str] = field(default_factory=set)
    urls: set[str] = field(default_factory=set)


@dataclass
class _AuditContext:
    options: AuditOptions
    source_label: str
    files: list[FileRecord] = field(default_factory=list)
    issues: list[AuditIssue] = field(default_factory=list)
    pdf_facts: dict[str, PdfFacts] = field(default_factory=dict)
    collections: dict[str, _TextCollection] = field(default_factory=lambda: defaultdict(_TextCollection))
    nested: list[dict[str, Any]] = field(default_factory=list)
    bytes_read: int = 0
    entries_seen: int = 0
    top_level_files: int = 0
    top_level_directories: int = 0
    directories: int = 0

    def add_issue(self, code: str, path: str, message: str, **evidence: Any) -> None:
        severity = ISSUE_CATALOG[code][0]
        self.issues.append(AuditIssue(code, severity, path, message, evidence))


def _join_display(container: str | None, member: str) -> str:
    return f"{container}!/{member}" if container else member


def _read_entry(reader: ArchiveReader, entry: ArchiveEntry, display: str, ctx: _AuditContext) -> bytes | None:
    limits = ctx.options.limits
    if entry.encrypted:
        ctx.add_issue("ENTRY_ENCRYPTED", display, f"'{display}' está criptografado; conteúdo não auditado.")
        return None
    if entry.size is not None and entry.size > limits.max_entry_bytes:
        ctx.add_issue(
            "ENTRY_SKIPPED_TOO_LARGE",
            display,
            f"'{display}' tem {entry.size} bytes (limite {limits.max_entry_bytes}); aumente --max-entry-mib para auditá-lo.",
            size_bytes=entry.size,
        )
        return None
    if (
        isinstance(reader, Rar5ArchiveReader)
        and not Rar5ArchiveReader._can_read_natively(entry)
        and not is_unrar_addressable(entry.raw_name)
    ):
        ctx.add_issue("ENTRY_UNADDRESSABLE", display, f"Nome '{entry.raw_name}' não pode ser endereçado com segurança no UnRAR.")
        return None
    expected = entry.size or 0
    if ctx.bytes_read + expected > limits.max_total_bytes:
        raise ArchiveLimitError(
            f"Orçamento total de leitura ({limits.max_total_bytes} bytes) excedido em '{display}'; aumente --max-total-mib."
        )
    try:
        data = reader.read(entry)
    except (ArchiveToolError, ArchiveIntegrityError, ArchiveEntryUnreadableError, ArchiveFormatError) as exc:
        if not ctx.options.allow_partial:
            raise
        ctx.add_issue("ENTRY_UNREADABLE", display, f"'{display}' não pôde ser lido: {exc}", error_type=type(exc).__name__)
        return None
    ctx.bytes_read += len(data)
    if ctx.bytes_read > limits.max_total_bytes:
        raise ArchiveLimitError(
            f"Orçamento total de leitura ({limits.max_total_bytes} bytes) excedido em '{display}'; aumente --max-total-mib."
        )
    return data


def _walk_reader(reader: ArchiveReader, container: str | None, depth: int, ctx: _AuditContext) -> None:
    limits = ctx.options.limits
    entries = sorted(reader.entries(), key=lambda item: (item.path, item.index or 0, item.data_offset or 0))
    for entry in entries:
        ctx.entries_seen += 1
        if ctx.entries_seen > limits.max_entries:
            raise ArchiveLimitError(f"Mais de {limits.max_entries} membros no total; aumente o limite se legítimo.")
        display = _join_display(container, entry.path)
        if entry.is_dir:
            ctx.directories += 1
            if depth == 0:
                ctx.top_level_directories += 1
            continue
        if depth == 0:
            ctx.top_level_files += 1
        if is_unsafe_member_path(entry.path):
            ctx.add_issue("ENTRY_UNSAFE_PATH", display, f"Membro com caminho inseguro '{entry.raw_name}' (somente leitura, nada é gravado).")
        if entry.is_link:
            ctx.add_issue("ENTRY_LINK_SKIPPED", display, f"'{display}' é um link; ignorado.")
            continue
        data = _read_entry(reader, entry, display, ctx)
        if data is None:
            ctx.files.append(FileRecord(display, container, depth, entry.size, None, None, "unread"))
            continue
        kind = detect_kind(entry.path, data)
        record = FileRecord(
            path=display,
            container=container,
            depth=depth,
            size=len(data),
            sha1=hashlib.sha1(data).hexdigest(),
            sha256=hashlib.sha256(data).hexdigest(),
            kind=kind,
        )
        ctx.files.append(record)
        if PurePosixPath(entry.path).suffix.lower() == ".pdf" and kind != "pdf":
            ctx.add_issue("PDF_INVALID_HEADER", display, f"'{display}' tem extensão .pdf, mas não é PDF (sem assinatura %PDF-).")
        if kind == "pdf" and record.sha256 not in ctx.pdf_facts:
            ctx.pdf_facts[record.sha256] = inspect_pdf(
                data,
                max_stream_bytes=limits.pdf_max_stream_bytes,
                max_decoded_bytes=limits.pdf_max_decoded_bytes,
                max_objects=limits.pdf_max_objects,
            )
        elif kind == "markdown":
            text = data.decode("utf-8", errors="replace")
            collection = ctx.collections[container or ctx.source_label]
            collection.paths.append(display)
            collection.exact.add(record.sha256)
            collection.template.add(template_fingerprint(text))
            collection.urls.update(extract_urls(text))
        elif kind == "zip":
            _expand_nested_zip(data, record, depth, ctx)
        elif kind == "rar":
            ctx.add_issue("NESTED_RAR_NOT_EXPANDED", display, f"RAR aninhado '{display}' não é expandido; audite-o separadamente.")


def _expand_nested_zip(data: bytes, record: FileRecord, depth: int, ctx: _AuditContext) -> None:
    limits = ctx.options.limits
    if depth + 1 > limits.max_nested_depth:
        ctx.add_issue(
            "NESTED_ARCHIVE_DEPTH_LIMIT",
            record.path,
            f"ZIP aninhado '{record.path}' além da profundidade {limits.max_nested_depth}; aumente --max-depth.",
        )
        return
    try:
        nested = ZipArchiveReader(data, max_entry_bytes=limits.max_entry_bytes, max_entries=limits.max_entries)
    except ArchiveFormatError as exc:
        ctx.add_issue("NESTED_ARCHIVE_UNREADABLE", record.path, f"ZIP aninhado '{record.path}' ilegível: {exc}")
        return
    try:
        members = nested.entries()
        ctx.nested.append(
            {
                "path": record.path,
                "format": nested.format_name,
                "sha1": record.sha1,
                "sha256": record.sha256,
                "entry_count": len(members),
                "file_count": sum(1 for member in members if not member.is_dir),
                "directory_count": sum(1 for member in members if member.is_dir),
            }
        )
        try:
            _walk_reader(nested, record.path, depth + 1, ctx)
        except (ArchiveIntegrityError, ArchiveFormatError) as exc:
            if not ctx.options.allow_partial:
                raise
            ctx.add_issue("NESTED_ARCHIVE_UNREADABLE", record.path, f"ZIP aninhado '{record.path}' corrompido: {exc}")
    finally:
        nested.close()


# -- classificação ---------------------------------------------------------------------
def _identity_checks(facts: PdfFacts, identity: VerifiedIdentity | None) -> dict[str, str]:
    if identity is None:
        return {"arxiv": "not_applicable", "doi": "not_applicable"}
    checks: dict[str, str] = {}
    expected_arxiv = set(identity.identifiers_with_prefix("arXiv"))
    stamped = {stamp.identifier for stamp in facts.arxiv_stamps}
    if not expected_arxiv:
        checks["arxiv"] = "conflict" if stamped else "not_applicable"
    elif not stamped:
        checks["arxiv"] = "not_stamped"
    else:
        checks["arxiv"] = "match" if expected_arxiv & stamped else "conflict"
    expected_doi = {value.lower() for value in identity.identifiers_with_prefix("doi")}
    if not expected_doi or not facts.dois:
        checks["doi"] = "not_applicable" if not expected_doi else "not_in_metadata"
    else:
        checks["doi"] = "match" if expected_doi & set(facts.dois) else "conflict"
    return checks


def _load_json_records(path: Path, key: str, label: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ResearchCatalogError(f"Não foi possível ler {label} '{path}': {exc}.") from exc
    except json.JSONDecodeError as exc:
        raise ResearchCatalogError(f"{label} '{path}' não é JSON válido: {exc}.") from exc
    records = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
        raise ResearchCatalogError(f"{label} '{path}' deve conter a lista de objetos '{key}'.")
    return records


def _pdf_contents(ctx: _AuditContext, references: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    threshold = ctx.options.limits.title_match_threshold
    by_hash: dict[str, list[FileRecord]] = defaultdict(list)
    for record in ctx.files:
        if record.kind == "pdf" and record.sha256:
            by_hash[record.sha256].append(record)
    contents: list[dict[str, Any]] = []
    for sha256, members in by_hash.items():
        members.sort(key=lambda item: item.path)
        facts = ctx.pdf_facts[sha256]
        identity = ctx.options.identities.get(sha256)
        best_title, _source = facts.best_title
        reference_title = identity.title if identity else best_title
        member_rows: list[dict[str, Any]] = []
        for member in members:
            claimed = claimed_title_from_path(member.path)
            score = claim_match_score(claimed, reference_title) if reference_title else None
            mentions_blender = claims_blender(member.path)
            if identity is None:
                status = STATUS_NO_CLAIM if not title_tokens(claimed) else STATUS_UNVERIFIED
                if best_title and score is not None and score < threshold:
                    ctx.add_issue(
                        "PDF_FILENAME_TITLE_MISMATCH",
                        member.path,
                        f"Título dos metadados ('{best_title}') não corresponde ao nome '{claimed}'.",
                        score=score,
                    )
            elif score is None:
                status = STATUS_NO_CLAIM
            elif score >= threshold:
                status = STATUS_CONSISTENT
            else:
                status = STATUS_MISLABELED
                ctx.add_issue(
                    "PDF_MISLABELED",
                    member.path,
                    f"Rotulado errado: o nome alega '{claimed}', mas o conteúdo é '{identity.title}'.",
                    sha1=member.sha1,
                    actual_title=identity.title,
                    identifiers=list(identity.identifiers),
                    score=score,
                )
            if identity is not None and mentions_blender and not identity.blender_related:
                ctx.add_issue(
                    "PDF_CLAIMS_BLENDER_UNRELATED",
                    member.path,
                    f"O nome menciona Blender, mas o conteúdo verificado trata de: {identity.subject}.",
                    sha1=member.sha1,
                )
            catalog_ids: list[str] = []
            if references is not None and title_tokens(claimed):
                for reference in references:
                    title = reference.get("title_as_supplied")
                    if isinstance(title, str) and (claim_match_score(claimed, title) or 0.0) >= threshold:
                        catalog_ids.append(str(reference.get("id")))
                catalog_ids.sort()
                if status == STATUS_MISLABELED and catalog_ids and identity is not None:
                    ctx.add_issue(
                        "REFERENCE_LOCAL_COPY_IS_DIFFERENT_WORK",
                        member.path,
                        f"Referência(s) {', '.join(catalog_ids)} não têm texto integral local: o PDF homônimo contém "
                        f"'{identity.title}'.",
                        reference_ids=catalog_ids,
                    )
            member_rows.append(
                {
                    "path": member.path,
                    "claimed_title": claimed,
                    "claims_blender": mentions_blender,
                    "match_score": score,
                    "status": status,
                    "status_pt": _STATUS_LABEL_PT[status],
                    "catalog_reference_ids": catalog_ids,
                }
            )
        first_path = members[0].path
        clusters = cluster_claims(row["claimed_title"] for row in member_rows if title_tokens(row["claimed_title"]))
        if len(members) > 1:
            ctx.add_issue(
                "PDF_DUPLICATE_CONTENT",
                first_path,
                f"{len(members)} arquivos PDF têm o mesmo conteúdo (SHA-1 {members[0].sha1}).",
                sha1=members[0].sha1,
                paths=[member.path for member in members],
            )
        if len(clusters) > 1:
            ctx.add_issue(
                "PDF_SAME_CONTENT_DIFFERENT_CLAIMS",
                first_path,
                f"O mesmo conteúdo aparece sob {len(clusters)} títulos alegados distintos; no máximo um poderia estar correto.",
                sha1=members[0].sha1,
                distinct_claims=[cluster[0] for cluster in clusters],
            )
        if identity is None:
            ctx.add_issue(
                "PDF_IDENTITY_UNVERIFIED",
                first_path,
                f"Conteúdo SHA-256 {sha256} sem identidade verificada; inspecione e registre-o via --identities.",
                sha256=sha256,
            )
        checks = _identity_checks(facts, identity)
        if "conflict" in checks.values():
            ctx.add_issue(
                "PDF_IDENTITY_CONFLICT",
                first_path,
                "O registro curado contradiz o carimbo arXiv/DOI extraído do PDF; revise o registro.",
                checks=checks,
                arxiv_stamps=[stamp.identifier for stamp in facts.arxiv_stamps],
                dois=list(facts.dois),
            )
        if facts.encrypted:
            ctx.add_issue("PDF_ENCRYPTED", first_path, "PDF criptografado; metadados não lidos.")
        elif best_title is None:
            ctx.add_issue("PDF_TITLE_UNAVAILABLE", first_path, "Sem título em Info, XMP ou marcadores; identidade depende de inspeção do conteúdo.")
        if facts.incomplete_reasons:
            ctx.add_issue(
                "PDF_PARSE_INCOMPLETE",
                first_path,
                f"Leitura parcial do PDF: {', '.join(facts.incomplete_reasons)}.",
                reasons=list(facts.incomplete_reasons),
            )
        if identity is None:
            role = EVIDENCE_UNVERIFIED
        else:
            role = EVIDENCE_BLENDER if identity.blender_related else EVIDENCE_NOT_BLENDER
        contents.append(
            {
                "sha1": members[0].sha1,
                "sha256": sha256,
                "size_bytes": members[0].size,
                "member_count": len(members),
                "pdf": facts.to_json(),
                "verified_identity": identity.to_json() if identity else None,
                "identity_checks": checks,
                "evidence_role": role,
                "distinct_claim_count": len(clusters),
                "members": member_rows,
            }
        )
    contents.sort(key=lambda item: (-item["member_count"], item["sha1"]))
    return contents


def _duplicate_groups(ctx: _AuditContext) -> tuple[list[dict[str, Any]], dict[str, str]]:
    by_hash: dict[str, list[FileRecord]] = defaultdict(list)
    for record in ctx.files:
        if record.sha256:
            by_hash[record.sha256].append(record)
    groups: list[dict[str, Any]] = []
    group_of: dict[str, str] = {}
    for sha256, members in by_hash.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda item: item.path)
        group_id = f"dup-{members[0].sha1[:10]}" if members[0].sha1 else f"dup-{sha256[:10]}"
        group_of[sha256] = group_id
        groups.append(
            {
                "id": group_id,
                "sha1": members[0].sha1,
                "sha256": sha256,
                "size_bytes": members[0].size,
                "kind": members[0].kind,
                "member_count": len(members),
                "members": [member.path for member in members],
            }
        )
        if members[0].kind != "pdf":
            ctx.add_issue(
                "ARCHIVE_DUPLICATE_CONTENT",
                members[0].path,
                f"{len(members)} arquivos ({members[0].kind}) têm conteúdo idêntico.",
                paths=[member.path for member in members],
            )
    groups.sort(key=lambda item: (-item["member_count"], item["sha256"]))
    return groups, group_of


def _text_collections(ctx: _AuditContext) -> tuple[list[dict[str, Any]], set[str]]:
    limits = ctx.options.limits
    rows: list[dict[str, Any]] = []
    template_paths: set[str] = set()
    for container in sorted(ctx.collections):
        collection = ctx.collections[container]
        total = len(collection.paths)
        distinct = len(collection.template)
        ratio = round(distinct / total, 4) if total else 0.0
        generated = total >= limits.template_min_files and ratio <= limits.template_max_distinct_ratio
        rows.append(
            {
                "container": container,
                "markdown_file_count": total,
                "exact_distinct_count": len(collection.exact),
                "template_distinct_count": distinct,
                "template_distinct_ratio": ratio,
                "distinct_url_count": len(collection.urls),
                "template_generated": generated,
            }
        )
        if generated:
            template_paths.update(collection.paths)
            ctx.add_issue(
                "TEXT_TEMPLATE_COLLECTION",
                container,
                f"{total} textos Markdown, mas só {distinct} distintos após normalizar a numeração e "
                f"{len(collection.urls)} URLs distintas: material gerado por modelo, não {total} estudos independentes.",
                markdown_file_count=total,
                template_distinct_count=distinct,
                distinct_url_count=len(collection.urls),
            )
    return rows, template_paths


def _reference_verification(references: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = Counter(str(item.get("metadata_status", "unknown")) for item in references)
    verified = sum(count for status, count in statuses.items() if status not in ("unverified", "unknown"))
    total = len(references)
    return {
        "total": total,
        "by_status": dict(sorted(statuses.items())),
        "verified": verified,
        "verified_percent": round(100.0 * verified / total, 2) if total else 0.0,
    }


def _evidence_local_files(ctx: _AuditContext, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    root = ctx.options.root.resolve()
    threshold = ctx.options.limits.title_match_threshold
    rows: list[dict[str, Any]] = []
    for source in sorted(sources, key=lambda item: str(item.get("id"))):
        local = source.get("local_file")
        if not isinstance(local, str) or not local.strip():
            continue
        source_id = str(source.get("id"))
        row: dict[str, Any] = {"source_id": source_id, "local_file": local, "sha256": None, "identity_title": None}
        candidate = (root / local).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            row["status"] = "unsafe_path"
            ctx.add_issue("RESEARCH_LOCAL_FILE_UNSAFE_PATH", local, f"local_file de '{source_id}' aponta para fora da raiz.")
            rows.append(row)
            continue
        if not candidate.is_file():
            row["status"] = "missing"
            ctx.add_issue("RESEARCH_LOCAL_FILE_MISSING", local, f"local_file de '{source_id}' não existe.")
            rows.append(row)
            continue
        digest = hashlib.sha256()
        with candidate.open("rb") as handle:
            for chunk in iter(lambda: handle.read(MIB), b""):
                digest.update(chunk)
        row["sha256"] = digest.hexdigest()
        identity = ctx.options.identities.get(row["sha256"])
        if identity is None:
            row["status"] = "unverified"
            ctx.add_issue("RESEARCH_LOCAL_FILE_UNVERIFIED", local, f"local_file de '{source_id}' sem identidade verificada.")
        else:
            row["identity_title"] = identity.title
            declared = str(source.get("title", ""))
            score = claim_match_score(declared, identity.title)
            row["match_score"] = score
            if score is None or score < threshold:
                row["status"] = "mismatch"
                ctx.add_issue(
                    "RESEARCH_LOCAL_FILE_MISMATCH",
                    local,
                    f"A fonte '{source_id}' declara '{declared}', mas o arquivo contém '{identity.title}'.",
                )
            else:
                row["status"] = "consistent"
        rows.append(row)
    return rows


def audit_archive(archive: Path, options: AuditOptions | None = None) -> dict[str, Any]:
    """Audita ``archive`` e retorna o relatório JSON-serializável (determinístico).

    Args:
        archive: ``.rar`` (RAR 5) ou ``.zip``.
        options: :class:`AuditOptions`.

    Returns:
        Relatório com ``schema`` ``catalog-anchor.pdf-identity-audit/v1``.

    Raises:
        ArchiveFormatError, ArchiveLimitError, ArchiveToolError, ArchiveIntegrityError,
        ResearchCatalogError: conforme a falha (ver hierarquia).
    """
    active = options or AuditOptions()
    root = active.root
    source_label = display_path(archive, root)
    reader = open_archive(
        archive,
        unrar=active.unrar,
        runner=active.runner,
        timeout=active.timeout_seconds,
        limits=active.limits,
        name_separator=active.name_separator,
    )
    if isinstance(reader, Rar5ArchiveReader) and active.unrar is None and reader.needs_unrar() and not active.allow_partial:
        raise ArchiveToolError(
            f"'{source_label}' tem membros comprimidos e nenhum UnRAR foi encontrado; instale o UnRAR/WinRAR, use "
            f"--unrar, defina {UNRAR_ENV_VAR} ou rode com --allow-partial."
        )
    ctx = _AuditContext(options=active, source_label=source_label)
    archive_bytes = archive.stat().st_size
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    with archive.open("rb") as handle:
        for chunk in iter(lambda: handle.read(MIB), b""):
            sha1.update(chunk)
            sha256.update(chunk)
    try:
        if isinstance(reader, Rar5ArchiveReader) and not reader.listing.end_marker_found:
            ctx.add_issue("ARCHIVE_NO_END_MARKER", source_label, "RAR sem cabeçalho de fim; o arquivo pode estar truncado.")
        top_entries = reader.entries()
        _walk_reader(reader, None, 0, ctx)
    finally:
        if isinstance(reader, ZipArchiveReader):
            reader.close()

    references = _load_json_records(active.references_path, "records", "Catálogo de referências") if active.references_path else None
    evidence = _load_json_records(active.evidence_path, "sources", "Fontes de evidência") if active.evidence_path else None
    duplicate_groups, group_of = _duplicate_groups(ctx)
    pdf_contents = _pdf_contents(ctx, references)
    collections, template_paths = _text_collections(ctx)
    evidence_rows = _evidence_local_files(ctx, evidence) if evidence is not None else None

    files_payload = []
    omitted = 0
    for record in sorted(ctx.files, key=lambda item: item.path):
        if active.detail == "summary" and record.path in template_paths:
            omitted += 1
            continue
        files_payload.append(
            {
                "path": record.path,
                "container": record.container,
                "size_bytes": record.size,
                "sha1": record.sha1,
                "sha256": record.sha256,
                "kind": record.kind,
                "duplicate_group": group_of.get(record.sha256) if record.sha256 else None,
            }
        )
    issues = sorted(ctx.issues, key=lambda item: (_SEVERITY_RANK[item.severity], item.code, item.path, item.message))
    pdf_members = [member for content in pdf_contents for member in content["members"]]
    status_counts = Counter(member["status"] for member in pdf_members)
    summary = {
        "top_level_entry_count": len(top_entries),
        "top_level_file_count": ctx.top_level_files,
        "top_level_directory_count": ctx.top_level_directories,
        "file_count": len(ctx.files),
        "directory_count": ctx.directories,
        "nested_archive_count": len(ctx.nested),
        "unread_file_count": sum(1 for record in ctx.files if record.sha256 is None),
        "pdf_file_count": len(pdf_members),
        "distinct_pdf_contents": len(pdf_contents),
        "duplicate_pdf_copies": sum(content["member_count"] - 1 for content in pdf_contents),
        "mislabeled_pdf_files": status_counts.get(STATUS_MISLABELED, 0),
        "consistent_pdf_files": status_counts.get(STATUS_CONSISTENT, 0),
        "unverified_pdf_files": status_counts.get(STATUS_UNVERIFIED, 0),
        "blender_evidence": [
            {
                "sha1": content["sha1"],
                "title": content["verified_identity"]["title"],
                "identifiers": content["verified_identity"]["identifiers"],
                "paths": [member["path"] for member in content["members"]],
            }
            for content in pdf_contents
            if content["evidence_role"] == EVIDENCE_BLENDER
        ],
        "template_collections": [
            {
                "container": row["container"],
                "markdown_file_count": row["markdown_file_count"],
                "template_distinct_count": row["template_distinct_count"],
            }
            for row in collections
            if row["template_generated"]
        ],
        "issue_counts": {severity: sum(1 for issue in issues if issue.severity == severity) for severity in _SEVERITY_RANK},
        "issue_codes": dict(sorted(Counter(issue.code for issue in issues).items())),
        "reference_verification": _reference_verification(references) if references is not None else None,
    }
    return {
        "schema": SCHEMA_ID,
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION},
        "source": {
            "file": source_label,
            "format": reader.format_name,
            "size_bytes": archive_bytes,
            "sha1": sha1.hexdigest(),
            "sha256": sha256.hexdigest(),
            "solid": reader.listing.solid if isinstance(reader, Rar5ArchiveReader) else None,
        },
        "policy": (
            "Identidade = SHA-256 do conteúdo + metadados extraídos do próprio PDF + registro curado. "
            "O nome do arquivo é apenas uma alegação; 'mislabeled' significa rotulado errado. Somente conteúdos "
            "com evidence_role 'blender_evidence' podem ser citados como evidência sobre Blender."
        ),
        "limits": asdict(active.limits),
        "summary": summary,
        "pdf_contents": pdf_contents,
        "duplicate_groups": duplicate_groups,
        "nested_archives": sorted(ctx.nested, key=lambda item: item["path"]),
        "text_collections": collections,
        "files": files_payload,
        "files_omitted_as_template_members": omitted,
        "research_crosscheck": {
            "references_file": display_path(active.references_path, root) if active.references_path else None,
            "evidence_file": display_path(active.evidence_path, root) if active.evidence_path else None,
            "evidence_local_files": evidence_rows,
        },
        "issues": [issue.to_json() for issue in issues],
    }


def render_report_json(report: Mapping[str, Any]) -> str:
    """Serializa o relatório de forma determinística (chaves ordenadas, UTF-8, LF final)."""
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def atomic_write_text(path: Path, text: str) -> None:
    """Grava ``text`` em ``path`` atomicamente (arquivo temporário no mesmo diretório + ``os.replace``).

    Raises:
        ReportWriteError: falha de E/S.
    """
    temporary: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as handle:
            temporary = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    except OSError as exc:
        raise ReportWriteError(f"Falha ao gravar '{path}': {exc}.") from exc
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                LOGGER.warning("Arquivo temporário '%s' não pôde ser removido.", temporary)


def exceeds_fail_threshold(report: Mapping[str, Any], fail_on: str) -> bool:
    """Se há issues com severidade igual ou mais grave que ``fail_on`` (``never`` nunca falha)."""
    if fail_on == "never":
        return False
    limit = _SEVERITY_RANK[fail_on]
    return any(_SEVERITY_RANK[issue["severity"]] <= limit for issue in report["issues"])


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"'{value}' não é número.") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("deve ser positivo.")
    return number


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"'{value}' não é inteiro.") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("deve ser positivo.")
    return number


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"'{value}' não é inteiro.") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("não pode ser negativo.")
    return number


def build_parser() -> argparse.ArgumentParser:
    """Parser da CLI (``--help`` documenta códigos de saída)."""
    parser = argparse.ArgumentParser(
        prog="audit_research_archive.py",
        description=(
            "Audita a identidade dos arquivos de um acervo .rar (RAR 5) ou .zip por hash e metadados do PDF, "
            "marcando PDFs rotulados errado, duplicatas e coleções geradas por modelo. Nada é extraído para disco."
        ),
        epilog=(
            "Códigos de saída: 0 ok; 1 issues >= --fail-on; 2 uso inválido; 3 entrada inválida/limite; "
            "4 UnRAR ausente/falhou; 5 integridade (CRC); 6 --check divergente; 7 falha de gravação."
        ),
    )
    parser.add_argument("archive", nargs="?", type=Path, default=DEFAULT_ARCHIVE, help="Arquivo .rar/.zip (padrão: %(default)s).")
    parser.add_argument("--root", type=Path, default=ROOT, help="Raiz confinada para saída e caminhos exibidos.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Relatório JSON (padrão: %(default)s).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stdout", action="store_true", help="Imprime o relatório em stdout em vez de gravar.")
    mode.add_argument("--check", action="store_true", help="Compara com --output sem gravar (código 6 se divergir).")
    parser.add_argument("--json", action="store_true", help="Resumo da execução em JSON (stdout; com --stdout vai para stderr).")
    parser.add_argument("--unrar", help=f"Executável UnRAR/unrar (ou variável {UNRAR_ENV_VAR}).")
    parser.add_argument("--timeout", type=_positive_float, default=DEFAULT_TIMEOUT_SECONDS, help="Segundos por chamada ao UnRAR.")
    parser.add_argument("--max-entry-mib", type=_positive_int, default=AuditLimits.max_entry_bytes // MIB, help="Limite por membro (MiB).")
    parser.add_argument("--max-total-mib", type=_positive_int, default=AuditLimits.max_total_bytes // MIB, help="Orçamento total lido (MiB).")
    parser.add_argument("--max-depth", type=_non_negative_int, default=AuditLimits.max_nested_depth, help="Profundidade de ZIPs aninhados.")
    parser.add_argument("--identities", type=Path, help=f"Registro extra de identidades ({IDENTITY_SCHEMA_ID}).")
    parser.add_argument("--references", type=Path, default=None, help="references.json para cruzamento (padrão: research/references.json da raiz).")
    parser.add_argument("--no-references", action="store_true", help="Não cruza com references.json.")
    parser.add_argument("--evidence", type=Path, default=None, help="evidence_sources.json (padrão: research/evidence_sources.json da raiz).")
    parser.add_argument("--no-evidence", action="store_true", help="Não verifica local_file de evidence_sources.json.")
    parser.add_argument("--detail", choices=("summary", "full"), default="summary", help="'full' lista membros de coleções-modelo.")
    parser.add_argument("--fail-on", choices=("never", "warning", "error"), default="never", help="Severidade que gera código 1.")
    parser.add_argument("--allow-partial", action="store_true", help="Membros ilegíveis viram ENTRY_UNREADABLE em vez de abortar.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Log de depuração em stderr.")
    return parser


def _optional_catalog(explicit: Path | None, disabled: bool, default_name: str, root: Path) -> Path | None:
    if disabled:
        return None
    if explicit is not None:
        if not explicit.is_file():
            raise ResearchCatalogError(f"Arquivo '{explicit}' não encontrado.")
        return explicit
    candidate = root / "research" / default_name
    return candidate if candidate.is_file() else None


def _emit(payload: Mapping[str, Any], human: Sequence[str], *, as_json: bool, stream: Any) -> None:
    if as_json:
        stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        for line in human:
            stream.write(line + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI; retorna o código de saída documentado."""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s: %(message)s")
    out_stream = sys.stderr if args.stdout else sys.stdout
    root = args.root.resolve()
    output_label: str | None = None
    try:
        output = None if args.stdout else confine_path(args.output, root)
        output_label = display_path(output, root) if output else None
        identities = embedded_identity_registry()
        if args.identities is not None:
            identities.update(load_identity_registry(args.identities))
        limits = AuditLimits(
            max_entry_bytes=args.max_entry_mib * MIB,
            max_total_bytes=args.max_total_mib * MIB,
            max_nested_depth=args.max_depth,
        )
        archive = args.archive if args.archive.is_absolute() else Path.cwd() / args.archive
        options = AuditOptions(
            limits=limits,
            unrar=find_unrar(args.unrar),
            timeout_seconds=args.timeout,
            identities=types.MappingProxyType(identities),
            references_path=_optional_catalog(args.references, args.no_references, "references.json", root),
            evidence_path=_optional_catalog(args.evidence, args.no_evidence, "evidence_sources.json", root),
            root=root,
            detail=args.detail,
            allow_partial=args.allow_partial,
        )
        report = audit_archive(archive, options)
        text = render_report_json(report)
        exit_code = EXIT_ISSUES if exceeds_fail_threshold(report, args.fail_on) else EXIT_OK
        status = "issues" if exit_code == EXIT_ISSUES else "ok"
        if args.check:
            assert output is not None
            current = output.read_text(encoding="utf-8") if output.is_file() else None
            if current != text:
                exit_code = EXIT_DRIFT
                status = "drift"
        elif args.stdout:
            sys.stdout.write(text)
        else:
            assert output is not None
            atomic_write_text(output, text)
    except ResearchAuditError as exc:
        _emit(
            {"schema": CLI_SCHEMA_ID, "status": "error", "exit_code": exc.exit_code, "error_type": type(exc).__name__,
             "message": str(exc), "output": output_label},
            [f"ERRO ({type(exc).__name__}): {exc}"],
            as_json=args.json,
            stream=sys.stdout if args.json and not args.stdout else sys.stderr,
        )
        return exc.exit_code
    summary = report["summary"]
    evidence_titles = ", ".join(item["title"] for item in summary["blender_evidence"]) or "nenhuma"
    counts = summary["issue_counts"]
    human = [
        f"Auditoria de '{report['source']['file']}' ({report['source']['format']}, SHA-256 {report['source']['sha256'][:12]}…):",
        f"  {summary['file_count']} arquivo(s), {summary['directory_count']} diretório(s), "
        f"{summary['nested_archive_count']} arquivo(s) aninhado(s).",
        f"  {summary['pdf_file_count']} PDF(s) em {summary['distinct_pdf_contents']} conteúdo(s) distinto(s); "
        f"rotulados errado: {summary['mislabeled_pdf_files']}.",
        f"  Evidência sobre Blender: {evidence_titles}.",
        f"  Issues: {counts['error']} erro(s), {counts['warning']} aviso(s), {counts['info']} informativo(s).",
    ]
    if args.check:
        human.append("  --check: relatório atualizado." if status != "drift" else f"  --check: '{output_label}' está desatualizado; regenere-o.")
    elif output_label:
        human.append(f"  Relatório gravado em {output_label}.")
    _emit(
        {"schema": CLI_SCHEMA_ID, "status": status, "exit_code": exit_code, "output": output_label, "summary": summary},
        human,
        as_json=args.json,
        stream=out_stream,
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
