#!/usr/bin/env python3
"""Auditoria de artefatos de release do Catalog Anchor (gate de publicação).

Propósito
    Implementa os itens P5-6 (auditoria de pacote antes de publicar), P8-8
    (política de binários: nada de ``.so``/``.dll`` opacos e verificação de
    assinatura de conteúdo × extensão) e a parte verificável localmente de
    P5-2 (SHA-256 e assinatura OpenPGP destacada) do plano de
    desenvolvimento. Inspeciona extensões Blender (``.zip``) e wheels Python
    (``.whl``) **sem extrair nada para disco** e produz um relatório JSON
    determinístico com issues de códigos estáveis em MAIÚSCULAS.

Verificações
    - estrutura ZIP: assinatura (magic bytes) do arquivo, ZIP-slip, symlinks,
      arquivos especiais, entradas duplicadas e colisões de caixa, membros
      cifrados, permissões Unix perigosas, limites de tamanho, de contagem e
      de razão de compressão (zip bomb);
    - conteúdo: caches Python, binários nativos, executáveis disfarçados,
      assinatura de conteúdo × extensão, arquivos aninhados, artefatos de
      desenvolvimento, arquivos e conteúdos com segredos;
    - extensão Blender: ``blender_manifest.toml`` na raiz validado contra as
      regras do formato 1.0.0, ``__init__.py``, LICENSE coerente com a licença
      SPDX declarada e wheels declarados presentes;
    - wheel: nome PEP 427, ``.dist-info`` com METADATA/WHEEL/RECORD, hashes e
      tamanhos do RECORD, tags e licença;
    - permissões ``[permissions]`` declaradas × uso de rede, arquivos,
      clipboard, câmera e microfone detectado por AST, além de padrões
      proibidos (mutação de ``sys.path``, shell, ``eval``/``exec``);
    - SHA256SUMS e assinatura OpenPGP destacada (``.asc``/``.sig``).

Limites
    A detecção de capacidades por AST é heurística: não resolve fluxo de
    dados, importações dinâmicas nem chamadas indiretas. A verificação OpenPGP
    depende de ``gpg`` no PATH e do chaveiro do usuário; sem eles o resultado
    é ``not_verified``. O módulo nunca executa código do pacote auditado e
    nunca reproduz segredos encontrados nas mensagens.

Códigos de saída (CLI)
    0  nenhuma issue de severidade ``error`` (e nenhum ``warning`` com
       ``--strict``);
    1  a auditoria encontrou issues bloqueantes;
    2  uso inválido da linha de comando;
    3  falha de E/S ou de configuração ao ler entradas auxiliares ou gravar
       o relatório.
"""

from __future__ import annotations

import argparse
import ast
import base64
import codecs
import contextlib
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.parser import HeaderParser
import enum
import fnmatch
import hashlib
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from typing import Any, Callable, Iterable, Mapping, Sequence
import zipfile
import zlib

LOGGER = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RELEASE_DIR = ROOT / "release"

REPORT_SCHEMA = "catalog-anchor.release-audit/v1"
TOOL_NAME = "catalog-anchor-check-release"
TOOL_VERSION = "1.0.0"

EXIT_OK = 0
EXIT_ISSUES = 1
EXIT_USAGE = 2
EXIT_IO_ERROR = 3

MANIFEST_FILENAME = "blender_manifest.toml"
SUPPORTED_MANIFEST_SCHEMA_VERSION = "1.0.0"
CHECKSUM_FILENAMES = ("SHA256SUMS.txt", "SHA256SUMS")

KIND_EXTENSION = "blender_extension"
KIND_WHEEL = "python_wheel"
KIND_UNKNOWN = "unknown"
ARTIFACT_SUFFIX_KINDS: Mapping[str, str] = {".zip": KIND_EXTENSION, ".whl": KIND_WHEEL}

MIB = 1024 * 1024
DEFAULT_MAX_ARCHIVE_BYTES = 100 * MIB
DEFAULT_MAX_MEMBER_BYTES = 64 * MIB
DEFAULT_MAX_TOTAL_UNCOMPRESSED_BYTES = 512 * MIB
DEFAULT_MAX_MEMBERS = 10_000
DEFAULT_MAX_COMPRESSION_RATIO = 200.0
COMPRESSION_RATIO_MIN_BYTES = 1 * MIB
DEFAULT_LARGE_MEMBER_WARNING_BYTES = 10 * MIB
DEFAULT_MAX_TEXT_ANALYSIS_BYTES = 2 * MIB
DEFAULT_SIGNATURE_TIMEOUT_S = 60.0
MAX_CHECKSUM_FILE_BYTES = 1 * MIB
HEAD_BYTES = 4096
READ_CHUNK_BYTES = 1 << 16
TERSE_TEXT_MAX_LENGTH = 64
MAX_EVIDENCE_PER_PERMISSION = 25
ZIP_ENCRYPTED_FLAG = 0x1
ZIP_UNIX_SYSTEM = 3

ISSUE_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
BLENDER_VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
WHEEL_FILENAME_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._]*[A-Za-z0-9])?)-(?P<version>[^-]+)"
    r"(?:-(?P<build>\d[^-]*))?-(?P<python>[^-]+)-(?P<abi>[^-]+)-(?P<platform>[^-]+)\.whl$"
)
ARCHIVE_VERSION_TOKEN_RE = re.compile(r"(?<![0-9])(\d+\.\d+\.\d+)(?![0-9])")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
CHECKSUM_GNU_LINE_RE = re.compile(r"^(?P<digest>[0-9A-Fa-f]{64}) [ *](?P<name>.+)$")
CHECKSUM_BSD_LINE_RE = re.compile(r"^SHA256 \((?P<name>.+)\) = (?P<digest>[0-9A-Fa-f]{64})$")
FINGERPRINT_RE = re.compile(r"^[0-9A-F]{16,64}$")
VERSIONED_SHARED_OBJECT_RE = re.compile(r"\.so(?:\.\d+)+$")


class Severity(str, enum.Enum):
    """Severidade de uma issue de release (``error`` bloqueia a publicação)."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


SEVERITY_RANK: Mapping[Severity, int] = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}

# Catálogo estável: código -> (severidade padrão, descrição curta em pt-BR).
ISSUE_CATALOG: Mapping[str, tuple[Severity, str]] = {
    # Artefato.
    "ARTIFACT_NOT_FOUND": (Severity.ERROR, "Artefato informado não existe."),
    "ARTIFACT_NOT_REGULAR_FILE": (Severity.ERROR, "Artefato não é um arquivo regular (diretório, symlink ou dispositivo)."),
    "ARTIFACT_KIND_UNKNOWN": (Severity.ERROR, "Extensão do artefato não é .zip (extensão Blender) nem .whl (wheel)."),
    "ARTIFACT_EMPTY": (Severity.ERROR, "Artefato vazio."),
    "ARCHIVE_TOO_LARGE": (Severity.ERROR, "Artefato excede o tamanho máximo permitido."),
    "ARCHIVE_SIGNATURE_MISMATCH": (Severity.ERROR, "Magic bytes do artefato não correspondem a um ZIP."),
    "ARCHIVE_CORRUPT": (Severity.ERROR, "ZIP corrompido, truncado ou com CRC inválido."),
    "ARCHIVE_NAME_VERSION_MISMATCH": (Severity.WARNING, "Versão no nome do arquivo difere da versão declarada."),
    "VERSION_MISMATCH": (Severity.ERROR, "Versão do artefato difere da versão esperada do projeto."),
    # Estrutura ZIP.
    "ZIP_TOO_MANY_MEMBERS": (Severity.ERROR, "Quantidade de membros excede o limite."),
    "ZIP_SLIP": (Severity.ERROR, "Membro com caminho absoluto, letra de unidade ou componente '..'."),
    "ZIP_BACKSLASH_PATH": (Severity.ERROR, "Membro usa '\\' como separador (não portável e perigoso na extração)."),
    "ZIP_INVALID_NAME": (Severity.ERROR, "Nome de membro vazio ou com caracteres de controle."),
    "ZIP_NONPORTABLE_NAME": (Severity.WARNING, "Nome de membro reservado ou não portável no Windows."),
    "ZIP_SYMLINK": (Severity.ERROR, "Membro é um link simbólico."),
    "ZIP_SPECIAL_FILE": (Severity.ERROR, "Membro é FIFO, socket ou dispositivo."),
    "ZIP_DUPLICATE_ENTRY": (Severity.ERROR, "Nome de membro duplicado."),
    "ZIP_CASE_COLLISION": (Severity.ERROR, "Membros colidem em sistemas de arquivos sem distinção de caixa."),
    "ZIP_ENCRYPTED_MEMBER": (Severity.ERROR, "Membro cifrado não pode ser auditado nem instalado."),
    "ZIP_UNSAFE_PERMISSIONS": (Severity.ERROR, "Permissões Unix perigosas (setuid/setgid ou gravável por todos)."),
    "ZIP_COMPRESSION_RATIO": (Severity.ERROR, "Razão de compressão suspeita de zip bomb."),
    "ZIP_TOTAL_UNCOMPRESSED_TOO_LARGE": (Severity.ERROR, "Tamanho descompactado total excede o limite."),
    "ZIP_UNSUPPORTED_COMPRESSION": (Severity.ERROR, "Método de compressão não suportado pelo Python/Blender."),
    "MEMBER_TOO_LARGE": (Severity.ERROR, "Membro descompactado excede o limite."),
    "LARGE_MEMBER": (Severity.WARNING, "Membro grande: prefira Git LFS/Releases para mídia pesada."),
    # Conteúdo.
    "PYTHON_CACHE_FILE": (Severity.ERROR, "Cache Python (__pycache__/.pyc/.pyo) no pacote."),
    "BINARY_FILE": (Severity.ERROR, "Binário nativo opaco (.so/.dll/.exe/.dylib/...) no pacote."),
    "BINARY_FILE_ALLOWED": (Severity.INFO, "Binário nativo permitido explicitamente por --allow-binary."),
    "EXECUTABLE_CONTENT": (Severity.ERROR, "Conteúdo executável nativo (ELF/PE/Mach-O) disfarçado."),
    "MEMBER_SIGNATURE_MISMATCH": (Severity.ERROR, "Conteúdo do membro não corresponde à extensão do arquivo."),
    "TEXT_NOT_UTF8": (Severity.WARNING, "Arquivo de texto não está em UTF-8."),
    "NESTED_ARCHIVE": (Severity.WARNING, "Arquivo compactado aninhado não declarado."),
    "DEV_ARTIFACT": (Severity.WARNING, "Artefato de desenvolvimento/VCS no pacote."),
    "SECRET_FILE": (Severity.ERROR, "Arquivo tipicamente usado para credenciais/chaves privadas."),
    "SECRET_CONTENT": (Severity.ERROR, "Conteúdo com padrão de segredo de alta confiança."),
    "PYTHON_SYNTAX_ERROR": (Severity.ERROR, "Fonte Python inválido."),
    "PYTHON_SOURCE_TOO_LARGE": (Severity.WARNING, "Fonte Python grande demais para análise estática."),
    "SYS_PATH_MUTATION": (Severity.ERROR, "Mutação de sys.path (proibida em extensões Blender)."),
    "SHELL_COMMAND_EXECUTION": (Severity.ERROR, "Execução via shell (shell=True, os.system, os.popen)."),
    "DYNAMIC_CODE_EXECUTION": (Severity.WARNING, "Uso de eval/exec."),
    # Manifesto.
    "MANIFEST_MISSING": (Severity.ERROR, "blender_manifest.toml ausente."),
    "MANIFEST_NOT_AT_ROOT": (Severity.ERROR, "blender_manifest.toml não está na raiz do ZIP."),
    "MANIFEST_INVALID_TOML": (Severity.ERROR, "blender_manifest.toml não é TOML UTF-8 válido."),
    "MANIFEST_FIELD_MISSING": (Severity.ERROR, "Campo obrigatório ausente no manifesto."),
    "MANIFEST_FIELD_INVALID": (Severity.ERROR, "Campo do manifesto com tipo ou valor inválido."),
    "MANIFEST_UNKNOWN_FIELD": (Severity.WARNING, "Campo desconhecido no manifesto."),
    "MANIFEST_SCHEMA_UNSUPPORTED": (Severity.WARNING, "schema_version diferente da versão suportada."),
    "MANIFEST_TAG_UNKNOWN": (Severity.WARNING, "Tag fora da lista do extensions.blender.org."),
    "MANIFEST_PLATFORM_UNKNOWN": (Severity.WARNING, "Plataforma desconhecida."),
    "MANIFEST_LICENSE_UNRECOGNIZED": (Severity.WARNING, "Identificador SPDX não reconhecido."),
    "MANIFEST_WHEEL_MISSING": (Severity.ERROR, "Wheel declarado no manifesto ausente do ZIP."),
    "INIT_MISSING": (Severity.ERROR, "__init__.py ausente na raiz do add-on."),
    # Licenças.
    "LICENSE_MISSING": (Severity.ERROR, "Arquivo de licença ausente."),
    "LICENSE_MISMATCH": (Severity.ERROR, "Texto da licença não corresponde à licença declarada."),
    "LICENSE_UNRECOGNIZED": (Severity.WARNING, "Texto da licença não reconhecido."),
    "LICENSE_NOT_GPL_COMPATIBLE": (Severity.WARNING, "Licença declarada não é compatível com a GPL."),
    # Permissões.
    "PERMISSION_UNDECLARED": (Severity.ERROR, "Capacidade detectada sem permissão declarada."),
    "PERMISSION_UNUSED": (Severity.WARNING, "Permissão declarada sem uso detectado (heurística)."),
    # Wheel.
    "WHEEL_FILENAME_INVALID": (Severity.ERROR, "Nome do wheel fora da PEP 427."),
    "WHEEL_DIST_INFO_MISSING": (Severity.ERROR, "Diretório .dist-info ausente, ambíguo ou com nome incorreto."),
    "WHEEL_METADATA_MISSING": (Severity.ERROR, "METADATA, WHEEL ou RECORD ausente."),
    "WHEEL_METADATA_INVALID": (Severity.ERROR, "Metadados do wheel inválidos."),
    "WHEEL_NAME_MISMATCH": (Severity.ERROR, "Nome da distribuição difere entre arquivo e METADATA."),
    "WHEEL_VERSION_MISMATCH": (Severity.ERROR, "Versão difere entre nome do arquivo e METADATA."),
    "WHEEL_RECORD_MISMATCH": (Severity.ERROR, "Entrada do RECORD não confere com o conteúdo."),
    "WHEEL_RECORD_INCOMPLETE": (Severity.ERROR, "Membro do wheel não listado no RECORD."),
    # Checksums e assinatura.
    "CHECKSUM_FILE_INVALID": (Severity.ERROR, "Arquivo SHA256SUMS malformado."),
    "CHECKSUM_MISMATCH": (Severity.ERROR, "SHA-256 do artefato difere do SHA256SUMS."),
    "CHECKSUM_MISSING": (Severity.WARNING, "Artefato não listado no SHA256SUMS."),
    "SIGNATURE_MISSING": (Severity.INFO, "Nenhuma assinatura destacada (.asc/.sig) encontrada."),
    "SIGNATURE_INVALID": (Severity.ERROR, "Assinatura OpenPGP inválida."),
    "SIGNATURE_UNTRUSTED_KEY": (Severity.ERROR, "Assinatura válida, mas de chave fora da lista confiável."),
    "SIGNATURE_NOT_VERIFIED": (Severity.WARNING, "Assinatura presente, mas não verificável neste ambiente."),
}

# --- Regras do manifesto de extensão Blender (formato 1.0.0) -----------------

EXTENSION_TYPES = frozenset({"add-on", "theme", "asset-library"})
PERMISSIONS_BY_TYPE: Mapping[str, frozenset[str]] = {
    "add-on": frozenset({"files", "network", "clipboard", "camera", "microphone"}),
    "asset-library": frozenset({"scripts"}),
    "theme": frozenset(),
}
MANIFEST_REQUIRED_FIELDS: tuple[tuple[str, type], ...] = (
    ("schema_version", str),
    ("id", str),
    ("name", str),
    ("tagline", str),
    ("version", str),
    ("type", str),
    ("maintainer", str),
    ("license", list),
    ("blender_version_min", str),
)
MANIFEST_OPTIONAL_FIELDS: tuple[tuple[str, type], ...] = (
    ("blender_version_max", str),
    ("website", str),
    ("copyright", list),
    ("permissions", dict),
    ("tags", list),
    ("platforms", list),
    ("wheels", list),
    ("build", dict),
    ("asset_library", dict),
)
KNOWN_MANIFEST_FIELDS = frozenset(name for name, _ in (*MANIFEST_REQUIRED_FIELDS, *MANIFEST_OPTIONAL_FIELDS))
KNOWN_PLATFORMS = frozenset(
    {"windows-x64", "windows-arm64", "macos-x64", "macos-arm64", "linux-x64", "linux-arm64"}
)
KNOWN_TAGS_BY_TYPE: Mapping[str, frozenset[str]] = {
    "add-on": frozenset({
        "3D View", "Add Curve", "Add Mesh", "Animation", "Bake", "Camera", "Compositing", "Development",
        "Game Engine", "Geometry Nodes", "Grease Pencil", "Import-Export", "Lighting", "Material", "Mesh",
        "Modeling", "Node", "Object", "Paint", "Physics", "Pipeline", "Render", "Rigging", "Scene", "Sculpt",
        "Sequencer", "System", "Text Editor", "Tracking", "User Interface", "UV",
    }),
    "asset-library": frozenset({
        "Brush", "Compositor", "Geometry Nodes", "Hair", "Material", "Model", "Shading", "World",
    }),
    "theme": frozenset({
        "Accessibility", "Colorful", "Dark", "High Contrast", "Inspired By", "Light", "Print",
    }),
}

# Subconjunto de identificadores SPDX reconhecidos (todos válidos na lista SPDX).
GPL_COMPATIBLE_SPDX = frozenset({
    "MIT", "MIT-0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Zlib", "Unlicense", "CC0-1.0", "BSL-1.0",
    "Apache-2.0", "MPL-2.0", "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later",
    "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later", "AGPL-3.0-only",
    "AGPL-3.0-or-later", "Python-2.0", "PSF-2.0", "CC-BY-4.0", "CC-BY-SA-4.0", "0BSD", "WTFPL",
})
GPL_INCOMPATIBLE_SPDX = frozenset({
    "CC-BY-NC-4.0", "CC-BY-NC-SA-4.0", "CC-BY-ND-4.0", "CC-BY-NC-ND-4.0", "CC-BY-NC-3.0",
    "CC-BY-ND-3.0", "CC-BY-NC-ND-3.0", "CC-BY-NC-SA-3.0", "SSPL-1.0", "BUSL-1.1", "JSON",
})
KNOWN_SPDX_LICENSES = GPL_COMPATIBLE_SPDX | GPL_INCOMPATIBLE_SPDX

# Impressões digitais textuais de licenças. Padrões de título são buscados
# apenas no cabeçalho para não confundir referências cruzadas (a GPLv3 cita a
# AGPL na seção 13, por exemplo).
LICENSE_HEADER_CHARS = 1200
LICENSE_TITLE_FINGERPRINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AGPL-3.0", re.compile(r"gnu affero general public license,? version 3")),
    ("LGPL-3.0", re.compile(r"gnu lesser general public license,? version 3")),
    ("LGPL-2.1", re.compile(r"gnu lesser general public license,? version 2\.1")),
    ("GPL-3.0", re.compile(r"gnu general public license,? version 3")),
    ("GPL-2.0", re.compile(r"gnu general public license,? version 2")),
    ("Apache-2.0", re.compile(r"apache license,? version 2\.0")),
    ("MPL-2.0", re.compile(r"mozilla public license,? (?:version|v\.?) ?2\.0")),
    ("CC0-1.0", re.compile(r"cc0 1\.0 universal")),
)
LICENSE_BODY_FINGERPRINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("MIT", re.compile(r"permission is hereby granted, free of charge, to any person obtaining a copy")),
    ("ISC", re.compile(r"permission to use, copy, modify, and(?:/or)? distribute this software for any purpose")),
    ("BSD-3-Clause", re.compile(r"redistribution and use in source and binary forms.*neither the name")),
    ("BSD-2-Clause", re.compile(r"redistribution and use in source and binary forms")),
    ("Unlicense", re.compile(r"this is free and unencumbered software released into the public domain")),
    ("Zlib", re.compile(r"this software is provided ['\"]as-is['\"].*altered source versions must be plainly marked")),
)
LICENSE_FILE_PREFIXES = ("LICENSE", "LICENCE", "COPYING")
FREE_TEXT_LICENSE_ALIASES: Mapping[str, str] = {
    "mit": "MIT", "mit license": "MIT", "the mit license": "MIT",
    "apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0", "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0", "bsd-3-clause": "BSD-3-Clause", "bsd-2-clause": "BSD-2-Clause",
    "isc": "ISC", "mpl-2.0": "MPL-2.0", "unlicense": "Unlicense", "zlib": "Zlib",
    "gplv3": "GPL-3.0", "gplv3+": "GPL-3.0", "gpl-3.0": "GPL-3.0", "gplv2": "GPL-2.0", "gplv2+": "GPL-2.0",
    "gpl-2.0": "GPL-2.0", "lgplv3": "LGPL-3.0", "lgplv2.1": "LGPL-2.1",
}
LICENSE_CLASSIFIER_FAMILIES: Mapping[str, str] = {
    "MIT License": "MIT",
    "Apache Software License": "Apache-2.0",
    "ISC License (ISCL)": "ISC",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "The Unlicense (Unlicense)": "Unlicense",
    "zlib/libpng License": "Zlib",
    "GNU General Public License v3 (GPLv3)": "GPL-3.0",
    "GNU General Public License v3 or later (GPLv3+)": "GPL-3.0",
    "GNU General Public License v2 (GPLv2)": "GPL-2.0",
    "GNU General Public License v2 or later (GPLv2+)": "GPL-2.0",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0",
    "GNU Lesser General Public License v3 or later (LGPLv3+)": "LGPL-3.0",
    "GNU Affero General Public License v3": "AGPL-3.0",
    "GNU Affero General Public License v3 or later (AGPLv3+)": "AGPL-3.0",
}
SPDX_EXPRESSION_TOKEN_RE = re.compile(r"[A-Za-z0-9.+-]+")
SPDX_EXPRESSION_OPERATORS = frozenset({"AND", "OR", "WITH"})

# --- Assinaturas de conteúdo (magic bytes) ------------------------------------

_MAGIC_TABLE: tuple[tuple[str, bytes], ...] = (
    ("zip", b"PK\x03\x04"), ("zip", b"PK\x05\x06"), ("zip", b"PK\x07\x08"),
    ("rar", b"Rar!\x1a\x07"), ("7z", b"7z\xbc\xaf\x27\x1c"), ("xz", b"\xfd7zXZ\x00"),
    ("zstd", b"\x28\xb5\x2f\xfd"), ("gzip", b"\x1f\x8b"), ("bzip2", b"BZh"),
    ("elf", b"\x7fELF"), ("macho", b"\xfe\xed\xfa\xce"), ("macho", b"\xfe\xed\xfa\xcf"),
    ("macho", b"\xce\xfa\xed\xfe"), ("macho", b"\xcf\xfa\xed\xfe"), ("macho_universal", b"\xca\xfe\xba\xbe"),
    ("png", b"\x89PNG\r\n\x1a\n"), ("jpeg", b"\xff\xd8\xff"), ("gif", b"GIF87a"), ("gif", b"GIF89a"),
    ("pdf", b"%PDF-"), ("blend", b"BLENDER"), ("glb", b"glTF"), ("exr", b"\x76\x2f\x31\x01"),
    ("tiff", b"II*\x00"), ("tiff", b"MM\x00*"), ("ktx2", b"\xabKTX 20\xbb\r\n\x1a\n"), ("dds", b"DDS "),
    ("ogg", b"OggS"), ("flac", b"fLaC"), ("woff", b"wOFF"), ("woff2", b"wOF2"), ("psd", b"8BPS"),
    ("hdr", b"#?RADIANCE"), ("hdr", b"#?RGBE"), ("ico", b"\x00\x00\x01\x00"), ("bmp", b"BM"),
)
EXPECTED_SIGNATURES_BY_SUFFIX: Mapping[str, frozenset[str]] = {
    ".zip": frozenset({"zip"}), ".whl": frozenset({"zip"}), ".rar": frozenset({"rar"}),
    ".7z": frozenset({"7z"}), ".gz": frozenset({"gzip"}), ".tgz": frozenset({"gzip"}),
    ".bz2": frozenset({"bzip2"}), ".xz": frozenset({"xz"}), ".zst": frozenset({"zstd"}),
    ".tar": frozenset({"tar"}), ".png": frozenset({"png"}), ".jpg": frozenset({"jpeg"}),
    ".jpeg": frozenset({"jpeg"}), ".gif": frozenset({"gif"}), ".webp": frozenset({"webp"}),
    ".pdf": frozenset({"pdf"}), ".blend": frozenset({"blend", "gzip", "zstd"}), ".glb": frozenset({"glb"}),
    ".exr": frozenset({"exr"}), ".tif": frozenset({"tiff"}), ".tiff": frozenset({"tiff"}),
    ".bmp": frozenset({"bmp"}), ".ktx2": frozenset({"ktx2"}), ".dds": frozenset({"dds"}),
    ".ogg": frozenset({"ogg"}), ".flac": frozenset({"flac"}), ".wav": frozenset({"wav"}),
    ".woff": frozenset({"woff"}), ".woff2": frozenset({"woff2"}), ".psd": frozenset({"psd"}),
    ".hdr": frozenset({"hdr"}), ".ico": frozenset({"ico"}),
}
ARCHIVE_SIGNATURES = frozenset({"zip", "rar", "7z", "gzip", "bzip2", "xz", "zstd", "tar"})
ARCHIVE_SUFFIXES = frozenset({".zip", ".whl", ".rar", ".7z", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".tar"})
EXECUTABLE_SIGNATURES = frozenset({"elf", "pe", "macho", "macho_universal"})
BINARY_SUFFIXES = frozenset(
    {".so", ".dll", ".exe", ".dylib", ".pyd", ".lib", ".a", ".o", ".msi", ".sys", ".node", ".bundle"}
)
PYTHON_CACHE_SUFFIXES = frozenset({".pyc", ".pyo"})
TEXT_SUFFIXES = frozenset({
    ".py", ".pyi", ".toml", ".json", ".md", ".txt", ".rst", ".cfg", ".ini", ".yml", ".yaml", ".xml",
    ".svg", ".html", ".htm", ".css", ".js", ".csv", ".tsv", ".po", ".pot", ".mtl", ".obj", ".gltf",
    ".osl", ".glsl", ".sh", ".bat", ".ps1", ".typed",
})
TEXTUAL_BASENAME_PREFIXES = (
    "LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS", "README", "CHANGELOG",
    "METADATA", "WHEEL", "RECORD", "INSTALLER", "REQUESTED",
)
DEV_ARTIFACT_DIRS = frozenset({
    ".git", ".svn", ".hg", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
    ".nox", "node_modules", ".venv", "venv", ".ipynb_checkpoints", "__MACOSX",
})
DEV_ARTIFACT_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini", ".coverage"})
DEV_ARTIFACT_SUFFIXES = frozenset({".orig", ".rej", ".swp", ".swo", ".bak", ".tmp"})
SECRET_FILE_NAMES = frozenset({
    ".env", ".pypirc", ".netrc", "_netrc", ".npmrc", ".git-credentials", "id_rsa", "id_dsa",
    "id_ecdsa", "id_ed25519", "credentials.json", "client_secret.json",
})
SECRET_FILE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".ppk", ".kdbx"})
SAFE_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")
SECRET_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("chave privada", re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----")),
    ("AWS access key id", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("token GitHub", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b")),
    ("token Slack", re.compile(rb"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("chave de API Google", re.compile(rb"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("token PyPI", re.compile(rb"\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_\-]{50,}\b")),
)

# --- Detecção de capacidades por AST ------------------------------------------

PERMISSION_NETWORK = "network"
PERMISSION_FILES = "files"
PERMISSION_CLIPBOARD = "clipboard"
PERMISSION_CAMERA = "camera"
PERMISSION_MICROPHONE = "microphone"
MODULE_PERMISSIONS: Mapping[str, frozenset[str]] = {
    PERMISSION_NETWORK: frozenset({
        "socket", "ssl", "socketserver", "http.client", "http.server", "urllib.request", "urllib3",
        "requests", "httpx", "aiohttp", "ftplib", "smtplib", "poplib", "imaplib", "telnetlib",
        "xmlrpc.client", "xmlrpc.server", "websocket", "websockets", "paramiko", "grpc",
    }),
    PERMISSION_CLIPBOARD: frozenset({"pyperclip"}),
    PERMISSION_CAMERA: frozenset({"picamera", "picamera2"}),
    PERMISSION_MICROPHONE: frozenset({"pyaudio", "sounddevice", "speech_recognition"}),
}
FILE_CALLS = frozenset({
    "open", "io.open", "codecs.open", "os.open", "os.remove", "os.unlink", "os.rename", "os.renames",
    "os.replace", "os.mkdir", "os.makedirs", "os.rmdir", "os.removedirs", "os.listdir", "os.scandir",
    "os.walk", "os.chmod", "os.link", "os.symlink", "os.truncate", "os.utime", "os.startfile",
    "shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree", "shutil.move", "shutil.rmtree",
    "shutil.make_archive", "shutil.unpack_archive", "tempfile.mkstemp", "tempfile.mkdtemp",
    "tempfile.NamedTemporaryFile", "tempfile.TemporaryFile", "tempfile.TemporaryDirectory",
    "tempfile.SpooledTemporaryFile", "zipfile.ZipFile", "tarfile.open", "glob.glob", "glob.iglob",
})
PATH_IO_METHODS = frozenset({
    "write_text", "write_bytes", "read_text", "read_bytes", "mkdir", "unlink", "rmdir", "touch",
    "iterdir", "rglob", "symlink_to", "hardlink_to",
})
BLENDER_FILE_OPERATOR_RE = re.compile(
    r"(?:^|\.)ops\.(?:export_[a-z0-9_]+\.[a-z0-9_]+|wm\.(?:save_as_mainfile|save_mainfile|[a-z0-9_]+_export))$"
)
CLIPBOARD_METHODS = frozenset({"clipboard_get", "clipboard_append", "clipboard_clear"})
SYS_PATH_CALLS = frozenset({
    "sys.path.append", "sys.path.insert", "sys.path.extend", "sys.path.remove", "sys.path.pop",
    "sys.path.clear", "site.addsitedir",
})
SHELL_ALWAYS_CALLS = frozenset({"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput"})
SUBPROCESS_CALLS = frozenset({
    "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output", "subprocess.Popen",
})
DYNAMIC_CODE_CALLS = frozenset({"eval", "exec"})


# =============================================================================
# Erros
# =============================================================================


class ReleaseToolError(Exception):
    """Base dos erros das ferramentas de release (auditoria, repositório e SBOM)."""


class AuditConfigurationError(ReleaseToolError, ValueError):
    """Opções, limites ou códigos de issue inválidos (erro de uso/programação)."""


class ArtifactError(ReleaseToolError):
    """Artefato ausente, ilegível ou estruturalmente inseguro para leitura."""


class ManifestError(ReleaseToolError):
    """``blender_manifest.toml`` ausente ou não interpretável."""


class ChecksumFileError(ReleaseToolError):
    """Arquivo SHA256SUMS ilegível ou malformado."""


# =============================================================================
# Modelos
# =============================================================================


@dataclass(frozen=True)
class ReleaseIssue:
    """Achado da auditoria com código estável.

    Attributes:
        code: Código em MAIÚSCULAS (ver :data:`ISSUE_CATALOG`).
        severity: Severidade efetiva.
        message: Mensagem acionável em pt-BR (nunca contém segredos).
        member: Membro do arquivo relacionado, se houver.
        line: Linha do fonte relacionada, se houver.
    """

    code: str
    severity: Severity
    message: str
    member: str | None = None
    line: int | None = None

    def __post_init__(self) -> None:
        if not ISSUE_CODE_RE.fullmatch(self.code):
            raise AuditConfigurationError(f"Código de issue inválido (use MAIÚSCULAS e '_'): {self.code!r}")
        if not isinstance(self.severity, Severity):
            raise AuditConfigurationError(f"Severidade inválida para {self.code}: {self.severity!r}")

    def sort_key(self) -> tuple[int, str, str, int, str]:
        """Chave de ordenação determinística (severidade, código, membro, linha, mensagem)."""
        return (SEVERITY_RANK[self.severity], self.code, self.member or "", self.line or 0, self.message)

    def to_dict(self) -> dict[str, Any]:
        """Serializa a issue com chaves estáveis (``member``/``line`` podem ser ``null``)."""
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "member": self.member,
            "line": self.line,
        }


def make_issue(
    code: str,
    message: str,
    *,
    member: str | None = None,
    line: int | None = None,
    severity: Severity | None = None,
) -> ReleaseIssue:
    """Cria uma issue usando a severidade padrão do catálogo.

    Args:
        code: Código presente em :data:`ISSUE_CATALOG`.
        message: Mensagem acionável.
        member: Membro relacionado.
        line: Linha relacionada.
        severity: Sobrescreve a severidade padrão (ex.: ``--require-signature``).

    Returns:
        A issue criada.

    Raises:
        AuditConfigurationError: Se o código não estiver no catálogo.
    """
    try:
        default = ISSUE_CATALOG[code][0]
    except KeyError as exc:
        raise AuditConfigurationError(f"Código de issue fora do catálogo: {code}") from exc
    return ReleaseIssue(code, severity or default, message, member, line)


def sort_issues(issues: Iterable[ReleaseIssue]) -> tuple[ReleaseIssue, ...]:
    """Remove duplicatas exatas e ordena as issues de forma determinística."""
    return tuple(sorted(set(issues), key=ReleaseIssue.sort_key))


def status_from_issues(issues: Iterable[ReleaseIssue]) -> str:
    """Retorna ``failed``, ``passed_with_warnings`` ou ``passed`` conforme as severidades."""
    severities = {issue.severity for issue in issues}
    if Severity.ERROR in severities:
        return "failed"
    if Severity.WARNING in severities:
        return "passed_with_warnings"
    return "passed"


@dataclass(frozen=True)
class AuditLimits:
    """Limites defensivos aplicados antes de ler qualquer conteúdo.

    Raises:
        AuditConfigurationError: Se algum limite não for positivo.
    """

    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES
    max_total_uncompressed_bytes: int = DEFAULT_MAX_TOTAL_UNCOMPRESSED_BYTES
    max_members: int = DEFAULT_MAX_MEMBERS
    max_compression_ratio: float = DEFAULT_MAX_COMPRESSION_RATIO
    large_member_warning_bytes: int = DEFAULT_LARGE_MEMBER_WARNING_BYTES
    max_text_analysis_bytes: int = DEFAULT_MAX_TEXT_ANALYSIS_BYTES

    def __post_init__(self) -> None:
        for name in (
            "max_archive_bytes", "max_member_bytes", "max_total_uncompressed_bytes", "max_members",
            "max_compression_ratio", "large_member_warning_bytes", "max_text_analysis_bytes",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise AuditConfigurationError(f"Limite {name} deve ser positivo; recebido {value!r}.")

    def to_dict(self) -> dict[str, Any]:
        """Serializa os limites para o relatório."""
        return {
            "max_archive_bytes": self.max_archive_bytes,
            "max_member_bytes": self.max_member_bytes,
            "max_total_uncompressed_bytes": self.max_total_uncompressed_bytes,
            "max_members": self.max_members,
            "max_compression_ratio": self.max_compression_ratio,
            "large_member_warning_bytes": self.large_member_warning_bytes,
            "max_text_analysis_bytes": self.max_text_analysis_bytes,
        }


SignatureRunner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class AuditOptions:
    """Opções da auditoria.

    Attributes:
        limits: Limites de tamanho/contagem.
        allow_binary_patterns: Globs (fnmatch) de membros binários aceitos.
        expected_version: Versão esperada do projeto (``None`` desativa).
        verify_signatures: Procura e verifica ``.asc``/``.sig`` ao lado do artefato.
        require_signature: Torna assinatura ausente/não verificada um erro.
        trusted_fingerprints: Impressões digitais OpenPGP aceitas (vazio aceita qualquer chave válida).
        gpg_binary: Caminho do ``gpg``; ``None`` procura ``gpg``/``gpg2`` no PATH.
        signature_timeout_s: Timeout do subprocesso ``gpg``.
        signature_runner: Executor injetável (testes); assinatura ``(argv, timeout) -> CompletedProcess``.
    """

    limits: AuditLimits = field(default_factory=AuditLimits)
    allow_binary_patterns: tuple[str, ...] = ()
    expected_version: str | None = None
    verify_signatures: bool = True
    require_signature: bool = False
    trusted_fingerprints: tuple[str, ...] = ()
    gpg_binary: str | None = None
    signature_timeout_s: float = DEFAULT_SIGNATURE_TIMEOUT_S
    signature_runner: SignatureRunner | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.signature_timeout_s <= 0:
            raise AuditConfigurationError("signature_timeout_s deve ser positivo.")
        normalized = tuple(_normalize_fingerprint(value) for value in self.trusted_fingerprints)
        for value in normalized:
            if not FINGERPRINT_RE.fullmatch(value):
                raise AuditConfigurationError(
                    f"Impressão digital OpenPGP inválida: {value!r} (use 16 a 64 dígitos hexadecimais)."
                )
        object.__setattr__(self, "trusted_fingerprints", normalized)


@dataclass(frozen=True)
class PermissionEvidence:
    """Evidência estática do uso de uma capacidade sujeita a ``[permissions]``."""

    permission: str
    member: str
    line: int | None
    symbol: str

    def to_dict(self) -> dict[str, Any]:
        """Serializa a evidência."""
        return {"member": self.member, "line": self.line, "symbol": self.symbol}


@dataclass(frozen=True)
class MemberDigest:
    """Resumo de um membro lido do ZIP (sem o conteúdo)."""

    name: str
    size: int
    compressed_size: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resumo."""
        return {"name": self.name, "size": self.size, "compressed_size": self.compressed_size, "sha256": self.sha256}


@dataclass(frozen=True)
class SignatureResult:
    """Resultado da verificação de assinatura destacada.

    ``status`` ∈ {``verified``, ``missing``, ``invalid``, ``untrusted``,
    ``not_verified``, ``disabled``}.
    """

    status: str
    signature_file: str | None = None
    fingerprint: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resultado."""
        return {
            "status": self.status,
            "signature_file": self.signature_file,
            "fingerprint": self.fingerprint,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ArtifactAudit:
    """Resultado da auditoria de um artefato."""

    path: str
    kind: str
    size_bytes: int | None = None
    sha256: str | None = None
    member_count: int = 0
    manifest: Mapping[str, Any] | None = None
    wheel: Mapping[str, Any] | None = None
    declared_permissions: tuple[str, ...] = ()
    detected_permissions: Mapping[str, tuple[PermissionEvidence, ...]] = field(default_factory=dict)
    signature: SignatureResult | None = None
    issues: tuple[ReleaseIssue, ...] = ()

    @property
    def status(self) -> str:
        """Status agregado do artefato."""
        return status_from_issues(self.issues)

    def count(self, severity: Severity) -> int:
        """Quantidade de issues da severidade informada."""
        return sum(issue.severity is severity for issue in self.issues)

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resultado do artefato."""
        return {
            "path": self.path,
            "kind": self.kind,
            "status": self.status,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "member_count": self.member_count,
            "manifest": dict(self.manifest) if self.manifest is not None else None,
            "wheel": dict(self.wheel) if self.wheel is not None else None,
            "permissions": {
                "declared": list(self.declared_permissions),
                "detected": {
                    name: [evidence.to_dict() for evidence in items[:MAX_EVIDENCE_PER_PERMISSION]]
                    for name, items in sorted(self.detected_permissions.items())
                },
                "detected_counts": {name: len(items) for name, items in sorted(self.detected_permissions.items())},
            },
            "signature": self.signature.to_dict() if self.signature else None,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class ReleaseAuditReport:
    """Relatório agregado de uma auditoria de release."""

    artifacts: tuple[ArtifactAudit, ...]
    issues: tuple[ReleaseIssue, ...] = ()
    limits: AuditLimits = field(default_factory=AuditLimits)
    checksum_file: str | None = None
    generated_at_utc: str = ""

    @property
    def all_issues(self) -> tuple[ReleaseIssue, ...]:
        """Issues globais seguidas das issues de cada artefato."""
        return (*self.issues, *(issue for artifact in self.artifacts for issue in artifact.issues))

    @property
    def status(self) -> str:
        """Status agregado (``failed`` se não houver artefatos)."""
        if not self.artifacts:
            return "failed"
        return status_from_issues(self.all_issues)

    def exit_code(self, *, strict: bool = False) -> int:
        """Código de saída da CLI para este relatório.

        Args:
            strict: Trata ``warning`` como bloqueante.

        Returns:
            :data:`EXIT_OK` ou :data:`EXIT_ISSUES`.
        """
        status = self.status
        if status == "failed" or (strict and status == "passed_with_warnings"):
            return EXIT_ISSUES
        return EXIT_OK

    def to_dict(self) -> dict[str, Any]:
        """Serializa o relatório no formato ``catalog-anchor.release-audit/v1``."""
        everything = self.all_issues
        return {
            "schema": REPORT_SCHEMA,
            "tool": {"name": TOOL_NAME, "version": TOOL_VERSION},
            "generated_at_utc": self.generated_at_utc,
            "status": self.status,
            "summary": {
                "artifacts": len(self.artifacts),
                "errors": sum(issue.severity is Severity.ERROR for issue in everything),
                "warnings": sum(issue.severity is Severity.WARNING for issue in everything),
                "infos": sum(issue.severity is Severity.INFO for issue in everything),
            },
            "limits": self.limits.to_dict(),
            "checksum_file": self.checksum_file,
            "issues": [issue.to_dict() for issue in self.issues],
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
        }


# =============================================================================
# Utilidades públicas (reutilizadas por build_extension_repo.py e sbom.py)
# =============================================================================


@dataclass(frozen=True)
class SemanticVersion:
    """Versão SemVer 2.0.0 com precedência correta (pré-release < release)."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()
    build: str = ""

    @classmethod
    def parse(cls, text: str) -> SemanticVersion:
        """Interpreta ``text`` como SemVer.

        Args:
            text: Versão como ``1.2.3-rc.1+build.5``.

        Returns:
            A versão interpretada.

        Raises:
            ValueError: Se ``text`` não for SemVer válido.
        """
        if not isinstance(text, str):
            raise ValueError(f"Versão deve ser texto; recebido {type(text).__name__}.")
        match = SEMVER_RE.fullmatch(text)
        if match is None:
            raise ValueError(f"Versão SemVer inválida: {text!r} (esperado MAJOR.MINOR.PATCH).")
        prerelease = tuple(match.group("prerelease").split(".")) if match.group("prerelease") else ()
        return cls(int(match.group("major")), int(match.group("minor")), int(match.group("patch")),
                   prerelease, match.group("build") or "")

    def precedence_key(self) -> tuple[Any, ...]:
        """Chave de ordenação conforme a precedência SemVer (ignora metadados de build)."""
        identifiers = tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in self.prerelease)
        return (self.major, self.minor, self.patch, 0 if self.prerelease else 1, identifiers)

    def core(self) -> str:
        """Retorna ``MAJOR.MINOR.PATCH``."""
        return f"{self.major}.{self.minor}.{self.patch}"

    def __str__(self) -> str:
        text = self.core()
        if self.prerelease:
            text += "-" + ".".join(self.prerelease)
        if self.build:
            text += "+" + self.build
        return text


def utc_timestamp(now: datetime | None = None) -> str:
    """Retorna timestamp ISO-8601 UTC (``...Z``), respeitando ``SOURCE_DATE_EPOCH``.

    Args:
        now: Instante explícito; quando ``None`` usa ``SOURCE_DATE_EPOCH`` ou o relógio.

    Returns:
        Texto ``YYYY-MM-DDTHH:MM:SSZ``.
    """
    if now is None:
        epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
        if epoch:
            try:
                now = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
            except (ValueError, OverflowError, OSError):
                LOGGER.warning("SOURCE_DATE_EPOCH inválido (%r); usando o relógio do sistema.", epoch)
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    """Calcula o SHA-256 hexadecimal de um arquivo em blocos.

    Raises:
        OSError: Se o arquivo não puder ser lido.
    """
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(READ_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> Path:
    """Grava ``data`` atomicamente (arquivo temporário no mesmo diretório + ``os.replace``).

    Args:
        path: Destino.
        data: Conteúdo binário.

    Returns:
        O caminho gravado.

    Raises:
        OSError: Falha de E/S; o temporário é removido e o destino preservado.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    return target


def atomic_write_text(path: Path, text: str) -> Path:
    """Grava texto UTF-8 com quebras ``\\n`` de forma atômica (ver :func:`atomic_write_bytes`)."""
    return atomic_write_bytes(path, text.encode("utf-8"))


def display_path(path: Path, root: Path | None = ROOT) -> str:
    """Caminho seguro para relatórios: relativo a ``root`` ou apenas o nome do arquivo.

    Evita vazar caminhos absolutos da máquina (nome de usuário etc.) em
    relatórios e SBOMs versionados.
    """
    candidate = Path(path)
    resolved = candidate.resolve(strict=False)
    if root is not None:
        try:
            return resolved.relative_to(Path(root).resolve(strict=False)).as_posix()
        except ValueError:
            pass
    return resolved.name or candidate.as_posix()


def detect_content_signature(head: bytes) -> str | None:
    """Identifica o formato pelo início do conteúdo (magic bytes).

    Args:
        head: Primeiros bytes (idealmente :data:`HEAD_BYTES`).

    Returns:
        Rótulo como ``zip``, ``rar``, ``png``, ``elf``, ``pe`` ou ``None``.
    """
    if len(head) >= 12 and head[:4] == b"RIFF":
        riff = {b"WEBP": "webp", b"WAVE": "wav", b"AVI ": "avi"}.get(head[8:12])
        if riff:
            return riff
    if head[:2] == b"MZ" and len(head) >= 0x40:
        offset = int.from_bytes(head[0x3C:0x40], "little")
        if 0 < offset <= len(head) - 4 and head[offset:offset + 4] == b"PE\x00\x00":
            return "pe"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"
    for label, magic in _MAGIC_TABLE:
        if head.startswith(magic):
            return label
    return None


def normalize_distribution_name(name: str) -> str:
    """Normaliza nome de distribuição Python (PEP 503, separador ``-``)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def license_family(spdx_id: str) -> str:
    """Reduz um identificador SPDX à família (``GPL-3.0-or-later`` → ``GPL-3.0``)."""
    base = spdx_id.strip()
    for suffix in ("-or-later", "-only", "+"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return base


def spdx_ids_from_expression(expression: str) -> tuple[str, ...]:
    """Extrai identificadores de uma expressão SPDX (``MIT OR Apache-2.0``)."""
    tokens = SPDX_EXPRESSION_TOKEN_RE.findall(expression or "")
    return tuple(token for token in tokens if token.upper() not in SPDX_EXPRESSION_OPERATORS)


def detect_license_text(text: str) -> str | None:
    """Detecta a família de licença a partir do texto do arquivo LICENSE.

    Returns:
        Família SPDX (``MIT``, ``GPL-3.0``...) ou ``None`` se não reconhecida.
    """
    normalized = re.sub(r"\s+", " ", text.lower()).strip()
    header = normalized[:LICENSE_HEADER_CHARS]
    for family, pattern in LICENSE_TITLE_FINGERPRINTS:
        if pattern.search(header):
            return family
    for family, pattern in LICENSE_BODY_FINGERPRINTS:
        if pattern.search(normalized):
            return family
    return None


def manifest_declared_licenses(manifest: Mapping[str, Any]) -> tuple[str, ...]:
    """Identificadores SPDX (sem o prefixo ``SPDX:``) declarados no manifesto."""
    values = manifest.get("license")
    if not isinstance(values, list):
        return ()
    result: list[str] = []
    for value in values:
        if isinstance(value, str) and value.startswith("SPDX:") and value[5:].strip():
            result.append(value[5:].strip())
    return tuple(result)


def parse_manifest_bytes(raw: bytes, *, member: str = MANIFEST_FILENAME) -> dict[str, Any]:
    """Interpreta o conteúdo de ``blender_manifest.toml``.

    Args:
        raw: Bytes do arquivo.
        member: Nome usado nas mensagens.

    Returns:
        Dicionário TOML.

    Raises:
        ManifestError: Se não for UTF-8 ou TOML válido.
    """
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ManifestError(f"{member}: o manifesto deve estar em UTF-8 ({exc}).") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{member}: TOML inválido ({exc}). Corrija a sintaxe antes de empacotar.") from exc
    return data


def read_extension_manifest(archive: Path) -> dict[str, Any]:
    """Lê e interpreta o ``blender_manifest.toml`` da raiz de uma extensão ``.zip``.

    Args:
        archive: Caminho do ZIP.

    Returns:
        Manifesto interpretado (não validado; use :func:`validate_extension_manifest`).

    Raises:
        ArtifactError: Se o arquivo não existir ou não for ZIP legível.
        ManifestError: Se o manifesto estiver ausente da raiz ou inválido.
    """
    path = Path(archive)
    if not path.is_file():
        raise ArtifactError(f"Arquivo de extensão não encontrado: {path.name}.")
    try:
        with zipfile.ZipFile(path) as package:
            try:
                info = package.getinfo(MANIFEST_FILENAME)
            except KeyError as exc:
                raise ManifestError(
                    f"{path.name}: {MANIFEST_FILENAME} ausente da raiz do ZIP. Reempacote com "
                    "tools/pack_extension.py ou 'blender --command extension build'."
                ) from exc
            if info.file_size > DEFAULT_MAX_TEXT_ANALYSIS_BYTES:
                raise ManifestError(f"{path.name}: {MANIFEST_FILENAME} excede {DEFAULT_MAX_TEXT_ANALYSIS_BYTES} bytes.")
            raw = package.read(info)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise ArtifactError(f"{path.name}: ZIP ilegível ({type(exc).__name__}: {exc}).") from exc
    return parse_manifest_bytes(raw, member=f"{path.name}:{MANIFEST_FILENAME}")


# =============================================================================
# Validação do manifesto
# =============================================================================


def _check_clean_text(value: str) -> str | None:
    stripped = value.strip()
    if not stripped:
        return "texto vazio"
    if value != stripped:
        return "remova espaços no início/fim"
    if CONTROL_CHARS_RE.search(value):
        return "remova caracteres de controle"
    return None


def check_terse_text(value: str) -> str | None:
    """Valida textos curtos de UI (tagline e motivos de permissão).

    Regras: não vazio, sem espaços nas pontas, sem caracteres de controle,
    no máximo :data:`TERSE_TEXT_MAX_LENGTH` caracteres e sem pontuação final
    (exceto ``)``, ``]`` ou ``}``).

    Returns:
        Mensagem do problema ou ``None`` se válido.
    """
    if len(value) > TERSE_TEXT_MAX_LENGTH:
        return f"no máximo {TERSE_TEXT_MAX_LENGTH} caracteres (atual: {len(value)})"
    problem = _check_clean_text(value)
    if problem:
        return problem
    if not (value[-1].isalnum() or value[-1] in ")]}"):
        return "não termine com pontuação"
    return None


def check_extension_identifier(value: str) -> str | None:
    """Valida ``id`` de extensão (identificador Python sem ``__`` nem ``_`` nas pontas)."""
    if not value.isidentifier() or not value.isascii():
        return "use um identificador Python ASCII (letras, dígitos e '_')"
    if "__" in value:
        return "não use '__'"
    if value.startswith("_") or value.endswith("_"):
        return "não comece nem termine com '_'"
    return None


def _blender_version_tuple(value: str) -> tuple[int, int, int] | None:
    match = BLENDER_VERSION_RE.fullmatch(value)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _validate_wheel_paths(values: list[Any], member: str) -> list[ReleaseIssue]:
    issues: list[ReleaseIssue] = []
    seen: set[str] = set()
    for index, value in enumerate(values):
        prefix = f"wheels[{index}]"
        if not isinstance(value, str) or not value.strip():
            issues.append(make_issue("MANIFEST_FIELD_INVALID", f"{prefix} deve ser texto não vazio.", member=member))
            continue
        problems: list[str] = []
        if "\\" in value:
            problems.append("use '/' como separador")
        if '"' in value or CONTROL_CHARS_RE.search(value):
            problems.append("remova aspas e caracteres de controle")
        normalized = value[2:] if value.startswith("./") else value
        parts = normalized.split("/")
        if normalized.startswith("/") or WINDOWS_DRIVE_RE.match(normalized) or ".." in parts:
            problems.append("use caminho relativo dentro do pacote")
        filename = parts[-1]
        if not filename.lower().endswith(".whl") or not WHEEL_FILENAME_RE.fullmatch(filename):
            problems.append("nome deve seguir '{dist}-{versão}(-{build})?-{python}-{abi}-{plataforma}.whl'")
        if normalized.lower() in seen:
            problems.append("caminho duplicado")
        seen.add(normalized.lower())
        if problems:
            issues.append(make_issue("MANIFEST_FIELD_INVALID", f"{prefix} ({value!r}): " + "; ".join(problems) + ".",
                                     member=member))
    return issues


def validate_extension_manifest(
    manifest: Mapping[str, Any],
    *,
    member: str = MANIFEST_FILENAME,
) -> tuple[ReleaseIssue, ...]:
    """Valida um manifesto de extensão Blender (formato ``schema_version = "1.0.0"``).

    As regras seguem o comportamento estrito de ``blender --command extension
    validate`` (Blender 4.2+), com mensagens acionáveis em pt-BR. A validação
    é pura: não acessa disco nem rede.

    Args:
        manifest: Dicionário TOML do manifesto.
        member: Nome do membro usado nas issues.

    Returns:
        Issues ordenadas (vazio quando o manifesto é válido).
    """
    issues: list[ReleaseIssue] = []
    if not isinstance(manifest, Mapping):
        return (make_issue("MANIFEST_FIELD_INVALID", "O manifesto deve ser uma tabela TOML.", member=member),)

    def invalid(field_name: str, problem: str) -> None:
        issues.append(make_issue("MANIFEST_FIELD_INVALID", f"Campo '{field_name}': {problem}.", member=member))

    for name, expected_type in (*MANIFEST_REQUIRED_FIELDS, *MANIFEST_OPTIONAL_FIELDS):
        if name not in manifest:
            if (name, expected_type) in MANIFEST_REQUIRED_FIELDS:
                issues.append(make_issue("MANIFEST_FIELD_MISSING", f"Campo obrigatório '{name}' ausente.", member=member))
            continue
        value = manifest[name]
        if name == "permissions" and isinstance(value, list):
            invalid(name, "use a tabela [permissions] com motivo por permissão (lista é formato legado)")
            continue
        if not isinstance(value, expected_type) or isinstance(value, bool):
            invalid(name, f"tipo {type(value).__name__}; esperado {expected_type.__name__}")
    for name in sorted(set(manifest) - KNOWN_MANIFEST_FIELDS):
        issues.append(make_issue("MANIFEST_UNKNOWN_FIELD", f"Campo desconhecido '{name}' será ignorado pelo Blender.",
                                 member=member))

    def text_field(name: str) -> str | None:
        value = manifest.get(name)
        return value if isinstance(value, str) else None

    schema_version = text_field("schema_version")
    if schema_version is not None:
        if not SEMVER_RE.fullmatch(schema_version):
            invalid("schema_version", f"versão SemVer esperada, recebido {schema_version!r}")
        elif schema_version != SUPPORTED_MANIFEST_SCHEMA_VERSION:
            issues.append(make_issue(
                "MANIFEST_SCHEMA_UNSUPPORTED",
                f"schema_version {schema_version!r}; esta ferramenta valida {SUPPORTED_MANIFEST_SCHEMA_VERSION!r}.",
                member=member,
            ))
    identifier = text_field("id")
    if identifier is not None and (problem := check_extension_identifier(identifier)):
        invalid("id", problem)
    for name in ("name", "maintainer"):
        value = text_field(name)
        if value is not None and (problem := _check_clean_text(value)):
            invalid(name, problem)
    tagline = text_field("tagline")
    if tagline is not None and (problem := check_terse_text(tagline)):
        invalid("tagline", problem)
    version = text_field("version")
    if version is not None and not SEMVER_RE.fullmatch(version):
        invalid("version", f"versão SemVer esperada (ex.: 1.2.0), recebido {version!r}")
    extension_type = text_field("type")
    if extension_type is not None and extension_type not in EXTENSION_TYPES:
        invalid("type", f"use um de {sorted(EXTENSION_TYPES)}, recebido {extension_type!r}")

    minimum = text_field("blender_version_min")
    minimum_tuple = _blender_version_tuple(minimum) if minimum is not None else None
    if minimum is not None and minimum_tuple is None:
        invalid("blender_version_min", f"use três números 'X.Y.Z', recebido {minimum!r}")
    maximum = text_field("blender_version_max")
    if maximum is not None:
        maximum_tuple = _blender_version_tuple(maximum)
        if maximum_tuple is None:
            invalid("blender_version_max", f"use três números 'X.Y.Z', recebido {maximum!r}")
        elif minimum_tuple is not None and maximum_tuple <= minimum_tuple:
            invalid("blender_version_max", f"deve ser maior que blender_version_min ({minimum})")

    licenses = manifest.get("license")
    if isinstance(licenses, list):
        if not licenses:
            invalid("license", "lista vazia; declare ao menos 'SPDX:<identificador>'")
        for index, value in enumerate(licenses):
            if not isinstance(value, str) or not value.startswith("SPDX:") or not value[5:].strip():
                invalid(f"license[{index}]", f"use o formato 'SPDX:<identificador>', recebido {value!r}")
                continue
            spdx = value[5:].strip()
            if spdx in GPL_INCOMPATIBLE_SPDX:
                issues.append(make_issue(
                    "LICENSE_NOT_GPL_COMPATIBLE",
                    f"Licença {spdx} não é compatível com a GPL; o extensions.blender.org exige compatibilidade.",
                    member=member,
                ))
            elif spdx not in KNOWN_SPDX_LICENSES:
                issues.append(make_issue(
                    "MANIFEST_LICENSE_UNRECOGNIZED",
                    f"Identificador SPDX {spdx!r} não reconhecido; confira em https://spdx.org/licenses/.",
                    member=member,
                ))

    website = text_field("website")
    if website is not None:
        from urllib.parse import urlsplit

        parts = urlsplit(website)
        if parts.scheme not in ("http", "https") or not parts.netloc or (problem := _check_clean_text(website)):
            invalid("website", "use uma URL http(s) absoluta sem espaços")

    copyright_values = manifest.get("copyright")
    if isinstance(copyright_values, list):
        for index, value in enumerate(copyright_values):
            if not isinstance(value, str):
                invalid(f"copyright[{index}]", "deve ser texto")
                continue
            year, _, holder = value.partition(" ")
            first, dash, last = year.partition("-")
            year_ok = first.isdigit() and len(first) == 4 and (not dash or (last.isdigit() and len(last) == 4))
            if not year_ok or not holder.strip():
                invalid(f"copyright[{index}]", f"use 'AAAA Nome' ou 'AAAA-AAAA Nome', recebido {value!r}")

    permissions = manifest.get("permissions")
    if isinstance(permissions, dict):
        allowed = PERMISSIONS_BY_TYPE.get(extension_type or "", frozenset())
        for key, reason in permissions.items():
            if extension_type in PERMISSIONS_BY_TYPE and key not in allowed:
                if allowed:
                    expected = ", ".join(sorted(allowed))
                    invalid(f"permissions.{key}", f"permissão inválida para type={extension_type!r}; use {expected}")
                else:
                    invalid(f"permissions.{key}", f"type={extension_type!r} não aceita permissões")
            if not isinstance(reason, str):
                invalid(f"permissions.{key}", "o motivo deve ser texto")
            elif problem := check_terse_text(reason):
                invalid(f"permissions.{key}", f"motivo: {problem}")

    for list_field in ("tags", "platforms"):
        values = manifest.get(list_field)
        if not isinstance(values, list):
            continue
        if not values:
            invalid(list_field, "lista vazia; remova o campo ou preencha-o")
        if len({value for value in values if isinstance(value, str)}) != len(values):
            invalid(list_field, "valores duplicados")
        for index, value in enumerate(values):
            if not isinstance(value, str) or not value.strip():
                invalid(f"{list_field}[{index}]", "deve ser texto não vazio")
                continue
            if list_field == "tags":
                known = KNOWN_TAGS_BY_TYPE.get(extension_type or "")
                if known is not None and value not in known:
                    issues.append(make_issue(
                        "MANIFEST_TAG_UNKNOWN",
                        f"Tag {value!r} fora da lista oficial para {extension_type}; o extensions.blender.org a rejeitará.",
                        member=member,
                    ))
            elif value not in KNOWN_PLATFORMS:
                issues.append(make_issue(
                    "MANIFEST_PLATFORM_UNKNOWN",
                    f"Plataforma {value!r} desconhecida; use {', '.join(sorted(KNOWN_PLATFORMS))}.",
                    member=member,
                ))

    wheels = manifest.get("wheels")
    if isinstance(wheels, list):
        issues.extend(_validate_wheel_paths(wheels, member))

    build = manifest.get("build")
    if isinstance(build, dict):
        for key in ("paths", "paths_exclude_pattern"):
            values = build.get(key)
            if values is None:
                continue
            if not isinstance(values, list) or not all(isinstance(item, str) and item for item in values):
                invalid(f"build.{key}", "deve ser lista de textos não vazios")
            elif key == "paths" and any(item.startswith("/") or ".." in item.split("/") or "\\" in item
                                        for item in values):
                invalid("build.paths", "use caminhos relativos com '/' e sem '..'")
    return sort_issues(issues)


# =============================================================================
# Análise estática de Python
# =============================================================================


def _module_matches(module: str, candidates: frozenset[str]) -> bool:
    return any(module == candidate or module.startswith(candidate + ".") for candidate in candidates)


class _PythonCapabilityVisitor(ast.NodeVisitor):
    """Coleta evidências de capacidades e padrões proibidos em um módulo."""

    def __init__(self, member: str) -> None:
        self.member = member
        self.aliases: dict[str, str] = {}
        self.evidence: list[PermissionEvidence] = []
        self.issues: list[ReleaseIssue] = []

    # -- utilidades -----------------------------------------------------------
    def _add(self, permission: str, node: ast.AST, symbol: str) -> None:
        self.evidence.append(PermissionEvidence(permission, self.member, getattr(node, "lineno", None), symbol))

    def _issue(self, code: str, node: ast.AST, message: str) -> None:
        self.issues.append(make_issue(code, message, member=self.member, line=getattr(node, "lineno", None)))

    def _qualified_name(self, node: ast.AST) -> str | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        parts.append(node.id)
        parts.reverse()
        head = self.aliases.get(parts[0], parts[0])
        return ".".join([head, *parts[1:]])

    def _classify_module(self, module: str, node: ast.AST) -> None:
        for permission, modules in MODULE_PERMISSIONS.items():
            if _module_matches(module, modules):
                self._add(permission, node, f"import {module}")

    # -- importações ----------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                self.aliases[alias.asname] = alias.name
            else:
                head = alias.name.split(".")[0]
                self.aliases.setdefault(head, head)
            self._classify_module(alias.name, node)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            self._classify_module(node.module, node)
            for alias in node.names:
                if alias.name == "*":
                    continue
                qualified = f"{node.module}.{alias.name}"
                self.aliases[alias.asname or alias.name] = qualified
                if not _module_matches(node.module, frozenset().union(*MODULE_PERMISSIONS.values())):
                    self._classify_module(qualified, node)
        self.generic_visit(node)

    # -- chamadas ---------------------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        qualified = self._qualified_name(node.func)
        attribute = node.func.attr if isinstance(node.func, ast.Attribute) else None
        if qualified is not None:
            self._classify_call(qualified, node)
        if attribute is not None:
            if attribute in PATH_IO_METHODS:
                self._add(PERMISSION_FILES, node, f".{attribute}()")
            if attribute in CLIPBOARD_METHODS:
                self._add(PERMISSION_CLIPBOARD, node, f".{attribute}()")
        self.generic_visit(node)

    def _classify_call(self, qualified: str, node: ast.Call) -> None:
        if qualified in FILE_CALLS:
            self._add(PERMISSION_FILES, node, f"{qualified}()")
        elif BLENDER_FILE_OPERATOR_RE.search(qualified):
            self._add(PERMISSION_FILES, node, f"{qualified}()")
        network_modules = MODULE_PERMISSIONS[PERMISSION_NETWORK]
        if any(qualified.startswith(module + ".") for module in network_modules):
            self._add(PERMISSION_NETWORK, node, f"{qualified}()")
        if qualified.startswith("cv2.") and qualified.endswith(".VideoCapture"):
            self._add(PERMISSION_CAMERA, node, f"{qualified}()")
        if qualified in SYS_PATH_CALLS:
            self._issue("SYS_PATH_MUTATION", node,
                        f"{qualified}() altera o caminho de importação; empacote dependências como wheels.")
        if qualified in SHELL_ALWAYS_CALLS:
            self._issue("SHELL_COMMAND_EXECUTION", node,
                        f"{qualified}() executa via shell; use subprocess.run([...], shell=False, timeout=...).")
        elif qualified in SUBPROCESS_CALLS:
            for keyword in node.keywords:
                if keyword.arg == "shell" and not (
                    isinstance(keyword.value, ast.Constant) and not keyword.value.value
                ):
                    self._issue("SHELL_COMMAND_EXECUTION", node,
                                f"{qualified}(shell=...) pode executar via shell; passe argv em lista e shell=False.")
        if qualified in DYNAMIC_CODE_CALLS:
            self._issue("DYNAMIC_CODE_EXECUTION", node,
                        f"{qualified}() executa código dinâmico; substitua por lógica explícita.")

    # -- atributos e atribuições ----------------------------------------------
    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "clipboard":
            self._add(PERMISSION_CLIPBOARD, node, ".clipboard")
        self.generic_visit(node)

    def _check_sys_path_target(self, target: ast.AST, node: ast.AST) -> None:
        candidate = target.value if isinstance(target, ast.Subscript) else target
        if self._qualified_name(candidate) == "sys.path":
            self._issue("SYS_PATH_MUTATION", node, "Atribuição a sys.path; empacote dependências como wheels.")

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._check_sys_path_target(target, node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._check_sys_path_target(node.target, node)
        self.generic_visit(node)


def analyze_python_source(
    source: bytes,
    member: str,
) -> tuple[tuple[PermissionEvidence, ...], tuple[ReleaseIssue, ...]]:
    """Analisa um fonte Python sem executá-lo.

    Args:
        source: Bytes do fonte (o cookie de codificação PEP 263 é respeitado).
        member: Nome do membro (para evidências e issues).

    Returns:
        ``(evidências de capacidades, issues)``. Fonte inválido gera
        ``PYTHON_SYNTAX_ERROR`` e nenhuma evidência.
    """
    try:
        tree = ast.parse(source, filename=member)
    except (SyntaxError, ValueError) as exc:
        line = getattr(exc, "lineno", None)
        message = getattr(exc, "msg", None) or str(exc)
        return (), (make_issue("PYTHON_SYNTAX_ERROR", f"Fonte Python inválido: {message}.", member=member, line=line),)
    visitor = _PythonCapabilityVisitor(member)
    visitor.visit(tree)
    unique = sorted(set(visitor.evidence), key=lambda item: (item.permission, item.member, item.line or 0, item.symbol))
    return tuple(unique), sort_issues(visitor.issues)


def compare_permissions(
    declared: Iterable[str],
    detected: Mapping[str, Sequence[PermissionEvidence]],
    *,
    member: str = MANIFEST_FILENAME,
) -> tuple[ReleaseIssue, ...]:
    """Compara ``[permissions]`` declaradas com capacidades detectadas.

    Returns:
        ``PERMISSION_UNDECLARED`` (erro) para capacidades sem declaração e
        ``PERMISSION_UNUSED`` (aviso) para declarações sem evidência.
    """
    declared_set = set(declared)
    issues: list[ReleaseIssue] = []
    for permission in sorted(set(detected) - declared_set):
        evidence = detected[permission]
        if not evidence:
            continue
        first = evidence[0]
        location = f"{first.member}:{first.line}" if first.line else first.member
        issues.append(make_issue(
            "PERMISSION_UNDECLARED",
            f"Uso de '{permission}' detectado ({first.symbol} em {location}; {len(evidence)} ocorrência(s)) "
            f"sem declaração; adicione '{permission} = \"<motivo>\"' em [permissions] ou remova o uso.",
            member=member,
        ))
    for permission in sorted(declared_set - set(detected)):
        issues.append(make_issue(
            "PERMISSION_UNUSED",
            f"Permissão '{permission}' declarada sem uso detectado pela análise estática; confirme se é necessária.",
            member=member,
        ))
    return sort_issues(issues)


# =============================================================================
# Checksums e assinatura
# =============================================================================


def parse_checksum_file(path: Path) -> dict[str, str]:
    """Lê um arquivo SHA256SUMS (formatos GNU ``<hex>  <nome>`` e BSD ``SHA256 (nome) = hex``).

    Linhas vazias e comentários (``#``) são ignorados.

    Returns:
        Mapa ``nome -> hex minúsculo``.

    Raises:
        ChecksumFileError: Arquivo ausente, grande demais, não UTF-8 ou com linhas malformadas.
    """
    checksum_path = Path(path)
    try:
        if checksum_path.stat().st_size > MAX_CHECKSUM_FILE_BYTES:
            raise ChecksumFileError(f"{checksum_path.name} excede {MAX_CHECKSUM_FILE_BYTES} bytes.")
        text = checksum_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ChecksumFileError(f"Arquivo de checksums não encontrado: {checksum_path.name}.") from exc
    except UnicodeDecodeError as exc:
        raise ChecksumFileError(f"{checksum_path.name} não está em UTF-8.") from exc
    except OSError as exc:
        raise ChecksumFileError(f"Falha ao ler {checksum_path.name}: {exc.strerror or exc}.") from exc
    entries: dict[str, str] = {}
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = CHECKSUM_GNU_LINE_RE.fullmatch(line.strip()) or CHECKSUM_BSD_LINE_RE.fullmatch(line.strip())
        if match is None:
            raise ChecksumFileError(
                f"{checksum_path.name}:{number}: linha malformada; use '<sha256 hex>  <arquivo>'."
            )
        name = match.group("name").strip()
        digest = match.group("digest").lower()
        if name in entries and entries[name] != digest:
            raise ChecksumFileError(f"{checksum_path.name}:{number}: '{name}' listado com hashes diferentes.")
        entries[name] = digest
    return entries


def _checksum_candidates(artifact: Path, checksum_dir: Path, root: Path | None) -> list[str]:
    resolved = artifact.resolve(strict=False)
    candidates: list[str] = []
    for base in (checksum_dir, root):
        if base is None:
            continue
        try:
            candidates.append(resolved.relative_to(base.resolve(strict=False)).as_posix())
        except ValueError:
            continue
    candidates.append(resolved.name)
    return list(dict.fromkeys(candidates))


def verify_artifact_checksum(
    artifact: Path,
    digest: str,
    entries: Mapping[str, str],
    *,
    checksum_file: Path,
    root: Path | None = ROOT,
) -> tuple[ReleaseIssue, ...]:
    """Confere o SHA-256 de um artefato contra as entradas de um SHA256SUMS.

    A busca tenta, em ordem: caminho relativo ao diretório do SHA256SUMS,
    caminho relativo à raiz do projeto e, por fim, o nome do arquivo (apenas
    se for inequívoco).

    Returns:
        Issues ``CHECKSUM_MISMATCH`` ou ``CHECKSUM_MISSING`` (vazio quando confere).
    """
    member = Path(checksum_file).name
    for candidate in _checksum_candidates(artifact, Path(checksum_file).parent, root):
        expected = entries.get(candidate)
        if expected is None and candidate == Path(artifact).name:
            matches = [value for name, value in entries.items() if PurePosixPath(name).name == candidate]
            expected = matches[0] if len(set(matches)) == 1 else None
        if expected is None:
            continue
        if expected != digest:
            return (make_issue(
                "CHECKSUM_MISMATCH",
                f"{Path(artifact).name}: SHA-256 {digest[:16]}… difere do registrado {expected[:16]}…; "
                "regenere o artefato ou atualize o SHA256SUMS com --write-checksums.",
                member=member,
            ),)
        return ()
    return (make_issue(
        "CHECKSUM_MISSING",
        f"{Path(artifact).name} não está listado em {member}; atualize-o com --write-checksums.",
        member=member,
    ),)


def render_checksum_file(artifacts: Sequence[Path], destination: Path) -> str:
    """Gera o texto de um SHA256SUMS (formato GNU) para ``artifacts``.

    Os nomes são relativos ao diretório de ``destination`` (compatível com
    ``sha256sum -c`` executado nesse diretório); artefatos fora dele usam o
    nome do arquivo.

    Raises:
        OSError: Se algum artefato não puder ser lido.
    """
    base = Path(destination).parent.resolve(strict=False)
    lines: list[str] = []
    for artifact in artifacts:
        resolved = Path(artifact).resolve(strict=False)
        try:
            name = resolved.relative_to(base).as_posix()
        except ValueError:
            name = resolved.name
        lines.append(f"{sha256_file(resolved)}  {name}")
    return "\n".join(sorted(lines, key=lambda line: line.split("  ", 1)[1])) + "\n"


def write_checksum_file(artifacts: Sequence[Path], destination: Path) -> Path:
    """Grava atomicamente um SHA256SUMS para ``artifacts`` (ver :func:`render_checksum_file`)."""
    return atomic_write_text(destination, render_checksum_file(artifacts, destination))


def _normalize_fingerprint(value: str) -> str:
    return re.sub(r"\s+", "", str(value)).upper()


def find_detached_signature(artifact: Path) -> Path | None:
    """Retorna ``<artefato>.asc`` ou ``<artefato>.sig`` se existir."""
    for suffix in (".asc", ".sig"):
        candidate = Path(str(artifact) + suffix)
        if candidate.is_file():
            return candidate
    return None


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


def _default_signature_runner(command: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ, LC_ALL="C", LANG="C")
    return subprocess.run(
        list(command), capture_output=True, text=True, timeout=timeout, check=False, env=environment,
        encoding="utf-8", errors="replace",
    )


def verify_detached_signature(
    artifact: Path,
    *,
    gpg_binary: str | None = None,
    trusted_fingerprints: Sequence[str] = (),
    timeout_s: float = DEFAULT_SIGNATURE_TIMEOUT_S,
    runner: SignatureRunner | None = None,
) -> SignatureResult:
    """Verifica a assinatura OpenPGP destacada de um artefato com ``gpg``.

    Executa ``gpg --batch --no-tty --status-fd 1 --verify <sig> <artefato>``
    sem shell e com timeout, interpretando apenas as linhas ``[GNUPG:]``
    (a saída humana, que pode conter e-mails, nunca é registrada).

    Args:
        artifact: Arquivo assinado.
        gpg_binary: Executável; ``None`` procura ``gpg``/``gpg2`` no PATH.
        trusted_fingerprints: Impressões digitais aceitas (vazio = qualquer chave válida no chaveiro).
        timeout_s: Timeout do subprocesso.
        runner: Executor injetável para testes.

    Returns:
        :class:`SignatureResult` com status ``verified``, ``missing``,
        ``invalid``, ``untrusted`` ou ``not_verified``.
    """
    signature = find_detached_signature(Path(artifact))
    if signature is None:
        return SignatureResult("missing", detail="Nenhum .asc/.sig ao lado do artefato.")
    executable = gpg_binary or _which_outside_cwd("gpg") or _which_outside_cwd("gpg2")
    if not executable:
        return SignatureResult("not_verified", signature.name, detail="gpg não encontrado no PATH.")
    command = [executable, "--batch", "--no-tty", "--status-fd", "1", "--verify", str(signature), str(artifact)]
    try:
        completed = (runner or _default_signature_runner)(command, timeout_s)
    except subprocess.TimeoutExpired:
        return SignatureResult("not_verified", signature.name, detail=f"gpg excedeu {timeout_s:.0f}s.")
    except OSError as exc:
        return SignatureResult("not_verified", signature.name, detail=f"Falha ao executar gpg: {exc.strerror or exc}.")
    status_lines = [line.split()[1:] for line in (completed.stdout or "").splitlines() if line.startswith("[GNUPG:] ")]
    keywords = {parts[0]: parts[1:] for parts in status_lines if parts}
    if "BADSIG" in keywords:
        return SignatureResult("invalid", signature.name, detail="gpg reportou BADSIG (conteúdo alterado ou assinatura errada).")
    if "NO_PUBKEY" in keywords:
        return SignatureResult("not_verified", signature.name, detail="Chave pública ausente do chaveiro; importe-a.")
    if "VALIDSIG" in keywords and completed.returncode == 0:
        fingerprint = _normalize_fingerprint(keywords["VALIDSIG"][0]) if keywords["VALIDSIG"] else None
        primary = _normalize_fingerprint(keywords["VALIDSIG"][-1]) if len(keywords["VALIDSIG"]) >= 10 else None
        if "EXPKEYSIG" in keywords or "REVKEYSIG" in keywords:
            return SignatureResult("untrusted", signature.name, fingerprint, "Assinatura de chave expirada ou revogada.")
        trusted = {_normalize_fingerprint(value) for value in trusted_fingerprints}
        if trusted and not ({fingerprint, primary} & trusted):
            return SignatureResult("untrusted", signature.name, fingerprint,
                                   "Assinatura válida de chave fora da lista --trusted-fingerprint.")
        return SignatureResult("verified", signature.name, fingerprint, "Assinatura OpenPGP válida.")
    if "ERRSIG" in keywords or completed.returncode != 0:
        return SignatureResult("invalid", signature.name, detail=f"gpg retornou código {completed.returncode}.")
    return SignatureResult("not_verified", signature.name, detail="gpg não emitiu VALIDSIG.")


def _signature_issues(result: SignatureResult, *, require: bool, member: str) -> list[ReleaseIssue]:
    if result.status == "verified" or result.status == "disabled":
        return []
    if result.status == "missing":
        return [make_issue(
            "SIGNATURE_MISSING",
            f"{member}: sem assinatura destacada; gere com 'gpg --armor --detach-sign {member}'.",
            member=member, severity=Severity.ERROR if require else None,
        )]
    if result.status == "invalid":
        return [make_issue("SIGNATURE_INVALID", f"{member}: {result.detail}", member=member)]
    if result.status == "untrusted":
        return [make_issue("SIGNATURE_UNTRUSTED_KEY", f"{member}: {result.detail}", member=member)]
    return [make_issue("SIGNATURE_NOT_VERIFIED", f"{member}: {result.detail}", member=member,
                       severity=Severity.ERROR if require else None)]


# =============================================================================
# Auditoria de ZIP
# =============================================================================


@dataclass
class _MemberContent:
    info: zipfile.ZipInfo
    digest: MemberDigest
    head: bytes
    content: bytes | None


def _unix_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF


def _member_name_issues(name: str) -> list[ReleaseIssue]:
    issues: list[ReleaseIssue] = []
    if not name or CONTROL_CHARS_RE.search(name):
        issues.append(make_issue("ZIP_INVALID_NAME", f"Nome de membro inválido: {name!r}.", member=name or None))
        return issues
    components = re.split(r"[\\/]", name)
    if name.startswith(("/", "\\")) or WINDOWS_DRIVE_RE.match(name) or ".." in components:
        issues.append(make_issue(
            "ZIP_SLIP", "Caminho escapa do diretório de instalação (absoluto, unidade ou '..').", member=name,
        ))
    elif "\\" in name:
        issues.append(make_issue("ZIP_BACKSLASH_PATH", "Use '/' como separador no ZIP.", member=name))
    for component in (part for part in components if part):
        stem = component.split(".")[0].upper()
        if stem in WINDOWS_RESERVED_NAMES or component.endswith((" ", ".")) or re.search(r'[<>:"|?*]', component):
            issues.append(make_issue(
                "ZIP_NONPORTABLE_NAME", f"Componente {component!r} não é válido no Windows.", member=name,
            ))
            break
    return issues


def _structure_issues(infos: Sequence[zipfile.ZipInfo], limits: AuditLimits) -> tuple[list[ReleaseIssue], set[str]]:
    """Valida nomes, tipos e limites; retorna issues e nomes inseguros para leitura."""
    issues: list[ReleaseIssue] = []
    unreadable: set[str] = set()
    if len(infos) > limits.max_members:
        issues.append(make_issue(
            "ZIP_TOO_MANY_MEMBERS", f"{len(infos)} membros; limite {limits.max_members}.",
        ))
    seen: set[str] = set()
    folded: dict[str, str] = {}
    total = 0
    for info in infos:
        name = info.filename
        name_issues = _member_name_issues(name)
        issues.extend(name_issues)
        if any(issue.severity is Severity.ERROR for issue in name_issues):
            unreadable.add(name)
        if name in seen:
            issues.append(make_issue("ZIP_DUPLICATE_ENTRY", "Nome repetido no diretório central.", member=name))
            unreadable.add(name)
        seen.add(name)
        key = name.rstrip("/").casefold()
        if key in folded and folded[key] != name:
            issues.append(make_issue(
                "ZIP_CASE_COLLISION", f"Colide com {folded[key]!r} em sistemas sem distinção de caixa.", member=name,
            ))
        folded.setdefault(key, name)
        mode = _unix_mode(info)
        file_type = stat.S_IFMT(mode)
        if mode and stat.S_ISLNK(mode):
            issues.append(make_issue("ZIP_SYMLINK", "Links simbólicos não são permitidos no pacote.", member=name))
            unreadable.add(name)
        elif mode and file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
            issues.append(make_issue("ZIP_SPECIAL_FILE", f"Tipo de arquivo Unix {oct(file_type)} não permitido.",
                                     member=name))
            unreadable.add(name)
        if mode & (stat.S_ISUID | stat.S_ISGID):
            issues.append(make_issue("ZIP_UNSAFE_PERMISSIONS", f"Bits setuid/setgid ({oct(mode & 0o7777)}).",
                                     member=name))
        elif mode & stat.S_IWOTH and not info.is_dir():
            issues.append(make_issue("ZIP_UNSAFE_PERMISSIONS", f"Gravável por todos ({oct(mode & 0o7777)}).",
                                     member=name, severity=Severity.WARNING))
        if info.flag_bits & ZIP_ENCRYPTED_FLAG:
            issues.append(make_issue("ZIP_ENCRYPTED_MEMBER", "Membro cifrado.", member=name))
            unreadable.add(name)
        if info.is_dir():
            continue
        total += info.file_size
        if info.file_size > limits.max_member_bytes:
            issues.append(make_issue(
                "MEMBER_TOO_LARGE", f"{info.file_size} bytes descompactados; limite {limits.max_member_bytes}.",
                member=name,
            ))
            unreadable.add(name)
        elif info.file_size > limits.large_member_warning_bytes:
            issues.append(make_issue(
                "LARGE_MEMBER",
                f"{info.file_size} bytes; mova mídia pesada para Git LFS/Releases e baixe sob demanda.",
                member=name,
            ))
        if info.file_size >= COMPRESSION_RATIO_MIN_BYTES:
            ratio = info.file_size / info.compress_size if info.compress_size else float("inf")
            if ratio > limits.max_compression_ratio:
                issues.append(make_issue(
                    "ZIP_COMPRESSION_RATIO",
                    f"Razão {ratio:.0f}:1 acima de {limits.max_compression_ratio:.0f}:1 (suspeita de zip bomb).",
                    member=name,
                ))
                unreadable.add(name)
    if total > limits.max_total_uncompressed_bytes:
        issues.append(make_issue(
            "ZIP_TOTAL_UNCOMPRESSED_TOO_LARGE",
            f"{total} bytes descompactados no total; limite {limits.max_total_uncompressed_bytes}.",
        ))
    return issues, unreadable


def _is_text_member(name: str) -> bool:
    path = PurePosixPath(name)
    return path.suffix.lower() in TEXT_SUFFIXES or path.name.upper().startswith(TEXTUAL_BASENAME_PREFIXES)


def _needs_content(name: str, size: int, limits: AuditLimits) -> bool:
    return size <= limits.max_text_analysis_bytes and (
        _is_text_member(name) or ".dist-info/" in name or PurePosixPath(name).name == MANIFEST_FILENAME
    )


def _read_member(package: zipfile.ZipFile, info: zipfile.ZipInfo, *, keep: bool, limit: int) -> _MemberContent:
    digest = hashlib.sha256()
    head = bytearray()
    content = bytearray() if keep else None
    total = 0
    with package.open(info, "r") as stream:
        while chunk := stream.read(READ_CHUNK_BYTES):
            total += len(chunk)
            if total > limit:
                raise ArtifactError(f"{info.filename}: leitura excedeu {limit} bytes.")
            digest.update(chunk)
            if len(head) < HEAD_BYTES:
                head += chunk[: HEAD_BYTES - len(head)]
            if content is not None:
                content += chunk
    summary = MemberDigest(info.filename, total, info.compress_size, digest.hexdigest())
    return _MemberContent(info, summary, bytes(head), bytes(content) if content is not None else None)


_ZIP_READ_ERRORS: tuple[type[BaseException], ...] = (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError)
try:  # pragma: no branch - lzma existe nas builds oficiais do CPython.
    import lzma

    _ZIP_READ_ERRORS = (*_ZIP_READ_ERRORS, lzma.LZMAError)
except ImportError:  # pragma: no cover
    LOGGER.debug("Módulo lzma indisponível; membros LZMA serão reportados como não suportados.")


def _read_members(
    package: zipfile.ZipFile,
    infos: Sequence[zipfile.ZipInfo],
    unreadable: set[str],
    limits: AuditLimits,
) -> tuple[dict[str, _MemberContent], list[ReleaseIssue]]:
    contents: dict[str, _MemberContent] = {}
    issues: list[ReleaseIssue] = []
    for info in infos:
        if info.is_dir() or info.filename in unreadable or info.filename in contents:
            continue
        keep = _needs_content(info.filename, info.file_size, limits)
        limit = min(info.file_size, limits.max_member_bytes)
        try:
            contents[info.filename] = _read_member(package, info, keep=keep, limit=limit)
        except NotImplementedError as exc:
            issues.append(make_issue("ZIP_UNSUPPORTED_COMPRESSION", f"Método {info.compress_type}: {exc}.",
                                     member=info.filename))
        except ArtifactError as exc:
            issues.append(make_issue("ARCHIVE_CORRUPT", str(exc), member=info.filename))
        except _ZIP_READ_ERRORS as exc:
            issues.append(make_issue("ARCHIVE_CORRUPT", f"Falha ao ler o membro ({type(exc).__name__}: {exc}).",
                                     member=info.filename))
    return contents, issues


def _allowed_binary(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _content_issues(
    item: _MemberContent,
    *,
    options: AuditOptions,
    declared_wheels: frozenset[str],
) -> list[ReleaseIssue]:
    name = item.info.filename
    path = PurePosixPath(name)
    suffix = path.suffix.lower()
    issues: list[ReleaseIssue] = []
    parts = path.parts
    if "__pycache__" in parts or suffix in PYTHON_CACHE_SUFFIXES:
        issues.append(make_issue("PYTHON_CACHE_FILE", "Remova caches Python do pacote (gere com python -B).",
                                 member=name))
    binary_by_name = suffix in BINARY_SUFFIXES or bool(VERSIONED_SHARED_OBJECT_RE.search(path.name))
    if binary_by_name:
        if _allowed_binary(name, options.allow_binary_patterns):
            issues.append(make_issue("BINARY_FILE_ALLOWED", "Binário aceito por --allow-binary.", member=name))
        else:
            issues.append(make_issue(
                "BINARY_FILE",
                "Binário nativo opaco; distribua dependências compiladas como wheels declarados ou remova-o.",
                member=name,
            ))
    if any(part in DEV_ARTIFACT_DIRS for part in parts[:-1]) or path.name in DEV_ARTIFACT_NAMES or (
        suffix in DEV_ARTIFACT_SUFFIXES or path.name.endswith("~")
    ):
        issues.append(make_issue("DEV_ARTIFACT", "Artefato de desenvolvimento; exclua-o do empacotamento.",
                                 member=name))
    lowered = path.name.lower()
    if lowered in SECRET_FILE_NAMES or suffix in SECRET_FILE_SUFFIXES or (
        lowered.startswith(".env.") and not lowered.endswith(SAFE_ENV_TEMPLATE_SUFFIXES)
    ):
        issues.append(make_issue("SECRET_FILE", "Arquivo típico de credenciais; remova-o e revogue o segredo.",
                                 member=name))
    if item.digest.size == 0:
        return issues
    label = detect_content_signature(item.head)
    if label in EXECUTABLE_SIGNATURES and not binary_by_name:
        issues.append(make_issue(
            "EXECUTABLE_CONTENT", f"Conteúdo {label.upper()} com extensão {suffix or '(nenhuma)'}.", member=name,
        ))
    expected = EXPECTED_SIGNATURES_BY_SUFFIX.get(suffix)
    if expected is not None and label not in expected:
        issues.append(make_issue(
            "MEMBER_SIGNATURE_MISMATCH",
            f"Extensão {suffix} espera {'/'.join(sorted(expected))}, conteúdo detectado: {label or 'desconhecido'}.",
            member=name,
        ))
    elif _is_text_member(name):
        if b"\x00" in item.head or label in ARCHIVE_SIGNATURES or label in EXECUTABLE_SIGNATURES:
            issues.append(make_issue(
                "MEMBER_SIGNATURE_MISMATCH",
                f"Arquivo de texto ({suffix or path.name}) contém dados binários ({label or 'bytes NUL'}).",
                member=name,
            ))
        else:
            sample = item.content if item.content is not None else item.head
            try:
                codecs.getincrementaldecoder("utf-8")().decode(sample, final=item.content is not None)
            except UnicodeDecodeError:
                issues.append(make_issue("TEXT_NOT_UTF8", "Converta o arquivo para UTF-8.", member=name))
    if (label in ARCHIVE_SIGNATURES or suffix in ARCHIVE_SUFFIXES) and name not in declared_wheels:
        issues.append(make_issue(
            "NESTED_ARCHIVE",
            "Arquivo compactado aninhado; declare wheels em 'wheels' do manifesto ou remova-o.",
            member=name,
        ))
    if item.content is not None and _is_text_member(name):
        for label_text, pattern in SECRET_CONTENT_PATTERNS:
            match = pattern.search(item.content)
            if match:
                line = item.content.count(b"\n", 0, match.start()) + 1
                issues.append(make_issue(
                    "SECRET_CONTENT",
                    f"Possível {label_text} (valor omitido); remova-o e revogue a credencial.",
                    member=name, line=line,
                ))
    return issues


def _license_members(names: Iterable[str], directory: str) -> list[str]:
    prefix = directory
    result: list[str] = []
    for name in names:
        if not name.startswith(prefix) or name.endswith("/"):
            continue
        relative = name[len(prefix):]
        if "/" in relative:
            continue
        if relative.upper().startswith(LICENSE_FILE_PREFIXES):
            result.append(name)
    return sorted(result)


def _license_text_issues(
    license_members: Sequence[str],
    contents: Mapping[str, _MemberContent],
    declared_families: set[str],
) -> list[ReleaseIssue]:
    issues: list[ReleaseIssue] = []
    for member in license_members:
        item = contents.get(member)
        if item is None or item.content is None:
            continue
        text = item.content.decode("utf-8", errors="replace")
        detected = detect_license_text(text)
        if detected is None:
            issues.append(make_issue(
                "LICENSE_UNRECOGNIZED", "Texto de licença não reconhecido; confira se corresponde ao declarado.",
                member=member,
            ))
        elif declared_families and detected not in declared_families:
            issues.append(make_issue(
                "LICENSE_MISMATCH",
                f"Texto corresponde a {detected}, mas o pacote declara {', '.join(sorted(declared_families))}.",
                member=member,
            ))
    return issues


def _manifest_summary(manifest: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("id", "name", "version", "type", "tagline", "maintainer", "license", "blender_version_min",
            "blender_version_max", "platforms", "tags", "wheels")
    summary = {key: manifest[key] for key in keys if key in manifest}
    permissions = manifest.get("permissions")
    if isinstance(permissions, dict):
        summary["permissions"] = sorted(str(key) for key in permissions)
    return summary


def _declared_permissions(manifest: Mapping[str, Any] | None) -> tuple[str, ...]:
    if not manifest:
        return ()
    permissions = manifest.get("permissions")
    if isinstance(permissions, dict):
        return tuple(sorted(str(key) for key in permissions))
    if isinstance(permissions, list):
        return tuple(sorted(str(item) for item in permissions if isinstance(item, str)))
    return ()


def _normalize_wheel_member(path: str) -> str:
    return path[2:] if path.startswith("./") else path


def _versions_equivalent(left: str, right: str) -> bool:
    def canonical(value: str) -> str:
        text = value.strip().lower().lstrip("v")
        text = re.sub(r"[-_.]?(alpha|a)[-_.]?(\d+)", r"a\2", text)
        text = re.sub(r"[-_.]?(beta|b)[-_.]?(\d+)", r"b\2", text)
        text = re.sub(r"[-_.]?(rc|c)[-_.]?(\d+)", r"rc\2", text)
        text = re.sub(r"[-_.]?(post)[-_.]?(\d+)", r".post\2", text)
        text = re.sub(r"[-_.]?(dev)[-_.]?(\d+)", r".dev\2", text)
        return text.split("+", 1)[0]

    return left == right or canonical(left) == canonical(right)


class _ArtifactAuditor:
    """Executa a auditoria de um único artefato acumulando resultados."""

    def __init__(self, path: Path, options: AuditOptions, display_root: Path | None) -> None:
        self.path = Path(path)
        self.options = options
        self.display = display_path(self.path, display_root)
        self.issues: list[ReleaseIssue] = []
        self.kind = ARTIFACT_SUFFIX_KINDS.get(self.path.suffix.lower(), KIND_UNKNOWN)
        self.size: int | None = None
        self.sha256: str | None = None
        self.member_count = 0
        self.manifest: dict[str, Any] | None = None
        self.manifest_summary: dict[str, Any] | None = None
        self.wheel: dict[str, Any] | None = None
        self.declared: tuple[str, ...] = ()
        self.detected: dict[str, tuple[PermissionEvidence, ...]] = {}
        self.signature: SignatureResult | None = None

    def add(self, issue: ReleaseIssue) -> None:
        self.issues.append(issue)

    def result(self) -> ArtifactAudit:
        return ArtifactAudit(
            path=self.display, kind=self.kind, size_bytes=self.size, sha256=self.sha256,
            member_count=self.member_count, manifest=self.manifest_summary, wheel=self.wheel,
            declared_permissions=self.declared, detected_permissions=dict(self.detected),
            signature=self.signature, issues=sort_issues(self.issues),
        )

    # -- etapas -----------------------------------------------------------------
    def run(self) -> ArtifactAudit:
        if not self._check_file():
            return self.result()
        try:
            with zipfile.ZipFile(self.path) as package:
                self._audit_zip(package)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
            self.add(make_issue("ARCHIVE_CORRUPT", f"ZIP ilegível ({type(exc).__name__}: {exc}).", member=None))
        except OSError as exc:
            self.add(make_issue("ARCHIVE_CORRUPT", f"Falha de E/S ao ler o ZIP: {exc.strerror or exc}."))
        if self.options.verify_signatures:
            self.signature = verify_detached_signature(
                self.path, gpg_binary=self.options.gpg_binary,
                trusted_fingerprints=self.options.trusted_fingerprints,
                timeout_s=self.options.signature_timeout_s, runner=self.options.signature_runner,
            )
            self.issues.extend(_signature_issues(self.signature, require=self.options.require_signature,
                                                 member=self.path.name))
        else:
            self.signature = SignatureResult("disabled", detail="Verificação de assinatura desativada.")
        return self.result()

    def _check_file(self) -> bool:
        if not self.path.exists() and not self.path.is_symlink():
            self.add(make_issue("ARTIFACT_NOT_FOUND", f"{self.path.name} não existe; gere o artefato antes da auditoria."))
            return False
        if self.path.is_symlink() or not self.path.is_file():
            self.add(make_issue("ARTIFACT_NOT_REGULAR_FILE", f"{self.path.name} não é arquivo regular."))
            return False
        if self.kind == KIND_UNKNOWN:
            self.add(make_issue(
                "ARTIFACT_KIND_UNKNOWN",
                f"{self.path.name}: extensão {self.path.suffix or '(nenhuma)'} não suportada; use .zip ou .whl.",
            ))
        self.size = self.path.stat().st_size
        if self.size == 0:
            self.add(make_issue("ARTIFACT_EMPTY", f"{self.path.name} está vazio."))
            return False
        if self.size > self.options.limits.max_archive_bytes:
            self.add(make_issue(
                "ARCHIVE_TOO_LARGE",
                f"{self.size} bytes; limite {self.options.limits.max_archive_bytes}. Publique mídia pesada à parte.",
            ))
            return False
        self.sha256 = sha256_file(self.path)
        with self.path.open("rb") as handle:
            head = handle.read(HEAD_BYTES)
        label = detect_content_signature(head)
        if label != "zip":
            self.add(make_issue(
                "ARCHIVE_SIGNATURE_MISMATCH",
                f"{self.path.name}: extensão {self.path.suffix} exige ZIP, conteúdo detectado: {label or 'desconhecido'}.",
            ))
            return False
        return True

    def _audit_zip(self, package: zipfile.ZipFile) -> None:
        infos = package.infolist()
        self.member_count = len(infos)
        structure, unreadable = _structure_issues(infos, self.options.limits)
        self.issues.extend(structure)
        if any(issue.code in ("ZIP_TOO_MANY_MEMBERS", "ZIP_TOTAL_UNCOMPRESSED_TOO_LARGE") for issue in structure):
            return
        contents, read_issues = _read_members(package, infos, unreadable, self.options.limits)
        self.issues.extend(read_issues)
        names = [info.filename for info in infos]
        if self.kind == KIND_WHEEL:
            roots = self._wheel_checks(package, names, contents)
        else:
            roots = self._extension_checks(names, contents)
        declared_wheels = self._declared_wheel_members()
        for item in contents.values():
            self.issues.extend(_content_issues(item, options=self.options, declared_wheels=declared_wheels))
        evidence_by_member = self._python_checks(contents)
        self._permission_checks(roots, evidence_by_member)
        self._version_checks()

    # -- extensão Blender --------------------------------------------------------
    def _locate_manifest(self, names: Sequence[str]) -> str | None:
        if MANIFEST_FILENAME in names:
            return ""
        nested = sorted(
            name[: -len(MANIFEST_FILENAME)] for name in names
            if name.endswith("/" + MANIFEST_FILENAME) and name.count("/") == 1
        )
        if nested:
            self.add(make_issue(
                "MANIFEST_NOT_AT_ROOT",
                f"Manifesto em {nested[0]!r}; a política do projeto exige {MANIFEST_FILENAME} e __init__.py na raiz.",
                member=nested[0] + MANIFEST_FILENAME,
            ))
            return nested[0]
        self.add(make_issue(
            "MANIFEST_MISSING",
            f"{MANIFEST_FILENAME} ausente; empacote com tools/pack_extension.py ou 'blender --command extension build'.",
        ))
        return None

    def _load_manifest(self, member: str, contents: Mapping[str, _MemberContent]) -> dict[str, Any] | None:
        item = contents.get(member)
        if item is None or item.content is None:
            return None
        try:
            manifest = parse_manifest_bytes(item.content, member=member)
        except ManifestError as exc:
            self.add(make_issue("MANIFEST_INVALID_TOML", str(exc), member=member))
            return None
        self.issues.extend(validate_extension_manifest(manifest, member=member))
        return manifest

    def _extension_checks(self, names: Sequence[str], contents: Mapping[str, _MemberContent]) -> dict[str, str]:
        root = self._locate_manifest(names)
        if root is None:
            return {"": MANIFEST_FILENAME}
        member = root + MANIFEST_FILENAME
        manifest = self._load_manifest(member, contents)
        if manifest is not None:
            self.manifest = manifest
            self.manifest_summary = _manifest_summary(manifest)
            self.declared = _declared_permissions(manifest)
            if manifest.get("type", "add-on") == "add-on" and root + "__init__.py" not in names:
                self.add(make_issue("INIT_MISSING", "Add-on sem __init__.py junto ao manifesto.", member=root or None))
            wheels = manifest.get("wheels")
            if isinstance(wheels, list):
                for wheel in wheels:
                    if isinstance(wheel, str) and root + _normalize_wheel_member(wheel) not in names:
                        self.add(make_issue("MANIFEST_WHEEL_MISSING", f"Wheel {wheel!r} declarado e ausente do ZIP.",
                                            member=member))
        licenses = _license_members(names, root)
        if not licenses:
            self.add(make_issue("LICENSE_MISSING",
                                "Inclua LICENSE na raiz do pacote (o texto integral da licença declarada).",
                                member=root or None))
        declared = {license_family(value) for value in manifest_declared_licenses(manifest or {})}
        self.issues.extend(_license_text_issues(licenses, contents, declared))
        return {root: member}

    def _declared_wheel_members(self) -> frozenset[str]:
        if not self.manifest or not isinstance(self.manifest.get("wheels"), list):
            return frozenset()
        return frozenset(_normalize_wheel_member(value) for value in self.manifest["wheels"] if isinstance(value, str))

    # -- wheel ------------------------------------------------------------------
    def _wheel_checks(
        self,
        package: zipfile.ZipFile,
        names: Sequence[str],
        contents: Mapping[str, _MemberContent],
    ) -> dict[str, str]:
        match = WHEEL_FILENAME_RE.fullmatch(self.path.name)
        if match is None:
            self.add(make_issue(
                "WHEEL_FILENAME_INVALID",
                f"{self.path.name} não segue '{{dist}}-{{versão}}(-{{build}})?-{{python}}-{{abi}}-{{plataforma}}.whl'.",
            ))
        dist_infos = sorted({name.split("/", 1)[0] for name in names if name.split("/", 1)[0].endswith(".dist-info")})
        roots: dict[str, str] = {}
        for name in names:
            if name.endswith("/" + MANIFEST_FILENAME) and name.count("/") == 1:
                directory = name[: -len(MANIFEST_FILENAME)]
                manifest = self._load_manifest(name, contents)
                if manifest is not None and self.manifest is None:
                    self.manifest = manifest
                    self.manifest_summary = _manifest_summary(manifest)
                    self.declared = _declared_permissions(manifest)
                roots[directory] = name
        if len(dist_infos) != 1:
            self.add(make_issue(
                "WHEEL_DIST_INFO_MISSING",
                f"Esperado exatamente um diretório .dist-info; encontrado(s): {dist_infos or 'nenhum'}.",
            ))
            return roots
        dist_info = dist_infos[0] + "/"
        if match is not None:
            expected = f"{match.group('name')}-{match.group('version')}.dist-info"
            if normalize_distribution_name(dist_infos[0]) != normalize_distribution_name(expected):
                self.add(make_issue("WHEEL_DIST_INFO_MISSING",
                                    f"{dist_infos[0]!r} não corresponde ao nome do arquivo ({expected!r}).",
                                    member=dist_info))
        required = {key: dist_info + key for key in ("METADATA", "WHEEL", "RECORD")}
        missing = [key for key, member in required.items() if member not in contents]
        if missing:
            self.add(make_issue("WHEEL_METADATA_MISSING", f"Ausente(s) em {dist_info}: {', '.join(missing)}.",
                                member=dist_info))
        metadata = self._wheel_metadata(contents.get(required["METADATA"]), required["METADATA"], match)
        self._wheel_tags(contents.get(required["WHEEL"]), required["WHEEL"], match)
        if required["RECORD"] in contents:
            self._wheel_record(package, names, contents, contents[required["RECORD"]], dist_info)
        self._wheel_license(names, contents, dist_info, metadata)
        return roots

    def _wheel_metadata(
        self,
        item: _MemberContent | None,
        member: str,
        match: re.Match[str] | None,
    ) -> dict[str, Any]:
        if item is None or item.content is None:
            return {}
        message = HeaderParser().parsestr(item.content.decode("utf-8", errors="replace"))
        name = (message.get("Name") or "").strip()
        version = (message.get("Version") or "").strip()
        metadata = {
            "name": name,
            "version": version,
            "metadata_version": (message.get("Metadata-Version") or "").strip(),
            "license": (message.get("License") or "").strip(),
            "license_expression": (message.get("License-Expression") or "").strip(),
            "license_files": [value.strip() for value in message.get_all("License-File") or []],
            "classifiers": [value.strip() for value in message.get_all("Classifier") or []],
            "requires_dist": [value.strip() for value in message.get_all("Requires-Dist") or []],
        }
        if not name or not version:
            self.add(make_issue("WHEEL_METADATA_INVALID", "METADATA sem Name ou Version.", member=member))
        if match is not None and name and normalize_distribution_name(name) != normalize_distribution_name(match.group("name")):
            self.add(make_issue("WHEEL_NAME_MISMATCH",
                                f"METADATA Name={name!r}, arquivo={match.group('name')!r}.", member=member))
        if match is not None and version and not _versions_equivalent(version, match.group("version").replace("_", "-")):
            self.add(make_issue("WHEEL_VERSION_MISMATCH",
                                f"METADATA Version={version!r}, arquivo={match.group('version')!r}.", member=member))
        self.wheel = {
            "name": name, "version": version,
            "metadata_version": metadata["metadata_version"],
            "license": metadata["license_expression"] or metadata["license"],
        }
        return metadata

    def _wheel_tags(self, item: _MemberContent | None, member: str, match: re.Match[str] | None) -> None:
        if item is None or item.content is None:
            return
        message = HeaderParser().parsestr(item.content.decode("utf-8", errors="replace"))
        wheel_version = (message.get("Wheel-Version") or "").strip()
        if not re.fullmatch(r"1\.\d+", wheel_version):
            self.add(make_issue("WHEEL_METADATA_INVALID", f"Wheel-Version {wheel_version!r} não suportado (esperado 1.x).",
                                member=member))
        purelib = (message.get("Root-Is-Purelib") or "").strip().lower()
        if purelib not in ("true", "false"):
            self.add(make_issue("WHEEL_METADATA_INVALID", "Root-Is-Purelib deve ser 'true' ou 'false'.", member=member))
        tags = {value.strip() for value in message.get_all("Tag") or []}
        if self.wheel is not None:
            self.wheel = {**self.wheel, "tags": sorted(tags), "root_is_purelib": purelib == "true"}
        if match is None:
            return
        expected = {
            f"{python}-{abi}-{platform}"
            for python in match.group("python").split(".")
            for abi in match.group("abi").split(".")
            for platform in match.group("platform").split(".")
        }
        if tags != expected:
            self.add(make_issue(
                "WHEEL_METADATA_INVALID",
                f"Tags do WHEEL {sorted(tags)} diferem das tags do nome do arquivo {sorted(expected)}.",
                member=member,
            ))

    def _wheel_record(
        self,
        package: zipfile.ZipFile,
        names: Sequence[str],
        contents: Mapping[str, _MemberContent],
        record: _MemberContent,
        dist_info: str,
    ) -> None:
        member = record.info.filename
        if record.content is None:
            self.add(make_issue("WHEEL_RECORD_MISMATCH", "RECORD grande demais para verificação.", member=member))
            return
        try:
            rows = list(csv.reader(io.StringIO(record.content.decode("utf-8"))))
        except (UnicodeDecodeError, csv.Error) as exc:
            self.add(make_issue("WHEEL_RECORD_MISMATCH", f"RECORD ilegível: {exc}.", member=member))
            return
        listed: set[str] = set()
        unsigned = {member, dist_info + "RECORD.jws", dist_info + "RECORD.p7s"}
        for number, row in enumerate(rows, start=1):
            if not row:
                continue
            if len(row) != 3:
                self.add(make_issue("WHEEL_RECORD_MISMATCH", f"Linha {number}: esperado 'caminho,hash,tamanho'.",
                                    member=member, line=number))
                continue
            path, hash_value, size_text = row
            if path in listed:
                self.add(make_issue("WHEEL_RECORD_MISMATCH", f"Linha {number}: {path!r} repetido.", member=member,
                                    line=number))
            listed.add(path)
            if path in unsigned:
                continue
            if path.startswith("/") or ".." in path.split("/") or WINDOWS_DRIVE_RE.match(path):
                self.add(make_issue("WHEEL_RECORD_MISMATCH", f"Linha {number}: caminho inseguro {path!r}.",
                                    member=member, line=number))
                continue
            item = contents.get(path)
            if item is None:
                reason = "ausente do wheel" if path not in names else "não pôde ser lido"
                self.add(make_issue("WHEEL_RECORD_MISMATCH", f"Linha {number}: {path!r} {reason}.", member=member,
                                    line=number))
                continue
            algorithm, _, encoded = hash_value.partition("=")
            if algorithm not in ("sha256", "sha384", "sha512") or not encoded:
                self.add(make_issue("WHEEL_RECORD_MISMATCH",
                                    f"Linha {number}: hash {algorithm or '(vazio)'} não aceito (use sha256).",
                                    member=member, line=number))
                continue
            actual = self._record_digest(package, item, algorithm)
            if actual != encoded:
                self.add(make_issue("WHEEL_RECORD_MISMATCH", f"Linha {number}: hash de {path!r} não confere.",
                                    member=member, line=number))
            if size_text and (not size_text.isdigit() or int(size_text) != item.digest.size):
                self.add(make_issue("WHEEL_RECORD_MISMATCH", f"Linha {number}: tamanho de {path!r} não confere.",
                                    member=member, line=number))
        for name in names:
            if name.endswith("/") or name in listed or name in unsigned:
                continue
            self.add(make_issue("WHEEL_RECORD_INCOMPLETE", "Membro ausente do RECORD (instalação não verificável).",
                                member=name))

    def _record_digest(self, package: zipfile.ZipFile, item: _MemberContent, algorithm: str) -> str:
        if algorithm == "sha256":
            raw = bytes.fromhex(item.digest.sha256)
        else:
            hasher = hashlib.new(algorithm)
            try:
                with package.open(item.info, "r") as stream:
                    while chunk := stream.read(READ_CHUNK_BYTES):
                        hasher.update(chunk)
            except _ZIP_READ_ERRORS as exc:
                LOGGER.debug("Falha ao recalcular %s de %s: %s", algorithm, item.info.filename, exc)
                return ""
            raw = hasher.digest()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    def _wheel_license(
        self,
        names: Sequence[str],
        contents: Mapping[str, _MemberContent],
        dist_info: str,
        metadata: Mapping[str, Any],
    ) -> None:
        candidates = set(_license_members(names, dist_info))
        candidates.update(name for name in names if name.startswith(dist_info + "licenses/") and not name.endswith("/"))
        for license_file in metadata.get("license_files", []):
            for prefix in (dist_info + "licenses/", dist_info):
                if prefix + license_file in contents:
                    candidates.add(prefix + license_file)
        if not candidates:
            self.add(make_issue("LICENSE_MISSING",
                                "Wheel sem arquivo de licença no .dist-info (configure license-files no pyproject).",
                                member=dist_info))
            return
        families: set[str] = set()
        expression = metadata.get("license_expression") or ""
        families.update(license_family(value) for value in spdx_ids_from_expression(expression))
        free_text = (metadata.get("license") or "").strip().lower()
        if not families and free_text in FREE_TEXT_LICENSE_ALIASES:
            families.add(license_family(FREE_TEXT_LICENSE_ALIASES[free_text]))
        for classifier in metadata.get("classifiers", []):
            label = classifier.rsplit("::", 1)[-1].strip()
            if classifier.startswith("License ::") and label in LICENSE_CLASSIFIER_FAMILIES:
                families.add(LICENSE_CLASSIFIER_FAMILIES[label])
        texts = [name for name in sorted(candidates) if PurePosixPath(name).name.upper().startswith(LICENSE_FILE_PREFIXES)]
        self.issues.extend(_license_text_issues(texts, contents, families))

    # -- Python e permissões ---------------------------------------------------------
    def _python_checks(self, contents: Mapping[str, _MemberContent]) -> dict[str, tuple[PermissionEvidence, ...]]:
        evidence_by_member: dict[str, tuple[PermissionEvidence, ...]] = {}
        for name, item in sorted(contents.items()):
            if PurePosixPath(name).suffix.lower() != ".py":
                continue
            if item.content is None:
                self.add(make_issue(
                    "PYTHON_SOURCE_TOO_LARGE",
                    f"{item.digest.size} bytes; limite de análise {self.options.limits.max_text_analysis_bytes}.",
                    member=name,
                ))
                continue
            evidence, issues = analyze_python_source(item.content, name)
            evidence_by_member[name] = evidence
            self.issues.extend(issues)
        return evidence_by_member

    def _permission_checks(
        self,
        roots: Mapping[str, str],
        evidence_by_member: Mapping[str, tuple[PermissionEvidence, ...]],
    ) -> None:
        collected: dict[str, list[PermissionEvidence]] = {}
        for root, manifest_member in sorted(roots.items()):
            scoped: dict[str, list[PermissionEvidence]] = {}
            for member, evidence in evidence_by_member.items():
                if not member.startswith(root):
                    continue
                for item in evidence:
                    scoped.setdefault(item.permission, []).append(item)
            for permission, items in scoped.items():
                collected.setdefault(permission, []).extend(items)
            if self.manifest is not None:
                self.issues.extend(compare_permissions(self.declared, scoped, member=manifest_member))
        self.detected = {
            permission: tuple(sorted(set(items), key=lambda item: (item.member, item.line or 0, item.symbol)))
            for permission, items in sorted(collected.items())
        }

    def _version_checks(self) -> None:
        version = None
        if self.kind == KIND_EXTENSION and self.manifest and isinstance(self.manifest.get("version"), str):
            version = self.manifest["version"]
        elif self.kind == KIND_WHEEL and self.wheel and self.wheel.get("version"):
            version = str(self.wheel["version"])
        if version is None:
            return
        expected = self.options.expected_version
        if expected and not _versions_equivalent(version, expected):
            self.add(make_issue(
                "VERSION_MISMATCH",
                f"Artefato na versão {version}, projeto em {expected}; regenere o artefato ou alinhe as versões.",
            ))
        tokens = ARCHIVE_VERSION_TOKEN_RE.findall(self.path.name)
        core = version.split("-", 1)[0].split("+", 1)[0]
        if self.kind == KIND_EXTENSION and tokens and core not in tokens:
            self.add(make_issue(
                "ARCHIVE_NAME_VERSION_MISMATCH",
                f"Nome {self.path.name!r} sugere {', '.join(tokens)}, manifesto declara {version}.",
            ))


# =============================================================================
# API pública de auditoria
# =============================================================================


def audit_artifact(
    path: Path,
    options: AuditOptions | None = None,
    *,
    display_root: Path | None = ROOT,
) -> ArtifactAudit:
    """Audita um artefato ``.zip`` (extensão Blender) ou ``.whl`` (wheel).

    Nada é extraído para disco nem executado. Erros de leitura do artefato
    viram issues (``ARCHIVE_CORRUPT`` etc.), não exceções.

    Args:
        path: Caminho do artefato.
        options: Opções da auditoria (padrões seguros quando ``None``).
        display_root: Raiz usada para exibir caminhos relativos no relatório.

    Returns:
        O resultado com issues ordenadas.
    """
    return _ArtifactAuditor(Path(path), options or AuditOptions(), display_root).run()


def discover_artifacts(inputs: Sequence[Path]) -> list[Path]:
    """Expande diretórios em ``*.zip``/``*.whl`` (não recursivo) e preserva arquivos explícitos.

    Caminhos inexistentes são preservados para serem reportados como
    ``ARTIFACT_NOT_FOUND`` pela auditoria.
    """
    found: list[Path] = []
    for raw in inputs:
        candidate = Path(raw)
        if candidate.is_dir():
            found.extend(sorted(
                path for path in candidate.iterdir()
                if path.suffix.lower() in ARTIFACT_SUFFIX_KINDS and path.is_file() and not path.name.startswith(".")
            ))
        else:
            found.append(candidate)
    return list(dict.fromkeys(found))


def find_checksum_file(inputs: Sequence[Path]) -> Path | None:
    """Procura ``SHA256SUMS.txt``/``SHA256SUMS`` nos diretórios informados (ou no diretório dos arquivos)."""
    directories: list[Path] = []
    for raw in inputs:
        candidate = Path(raw)
        directories.append(candidate if candidate.is_dir() else candidate.parent)
    for directory in dict.fromkeys(directories):
        for name in CHECKSUM_FILENAMES:
            checksum = directory / name
            if checksum.is_file():
                return checksum
    return None


def audit_release(
    artifacts: Sequence[Path],
    options: AuditOptions | None = None,
    *,
    checksum_file: Path | None = None,
    display_root: Path | None = ROOT,
) -> ReleaseAuditReport:
    """Audita um conjunto de artefatos e, opcionalmente, um SHA256SUMS.

    Args:
        artifacts: Arquivos a auditar (use :func:`discover_artifacts` para diretórios).
        options: Opções da auditoria.
        checksum_file: SHA256SUMS a conferir (``None`` não confere).
        display_root: Raiz para caminhos relativos no relatório.

    Returns:
        Relatório agregado e determinístico (exceto ``generated_at_utc``,
        controlável via ``SOURCE_DATE_EPOCH``).
    """
    effective = options or AuditOptions()
    global_issues: list[ReleaseIssue] = []
    entries: dict[str, str] | None = None
    if checksum_file is not None:
        try:
            entries = parse_checksum_file(checksum_file)
        except ChecksumFileError as exc:
            global_issues.append(make_issue("CHECKSUM_FILE_INVALID", str(exc), member=Path(checksum_file).name))
    results: list[ArtifactAudit] = []
    for artifact in artifacts:
        result = audit_artifact(artifact, effective, display_root=display_root)
        if entries is not None and result.sha256 is not None and checksum_file is not None:
            extra = verify_artifact_checksum(Path(artifact), result.sha256, entries, checksum_file=checksum_file,
                                             root=display_root)
            if extra:
                result = ArtifactAudit(**{**result.__dict__, "issues": sort_issues((*result.issues, *extra))})
        results.append(result)
    if not artifacts:
        global_issues.append(make_issue("ARTIFACT_NOT_FOUND", "Nenhum artefato .zip/.whl encontrado para auditar."))
    return ReleaseAuditReport(
        artifacts=tuple(results),
        issues=sort_issues(global_issues),
        limits=effective.limits,
        checksum_file=display_path(checksum_file, display_root) if checksum_file is not None else None,
        generated_at_utc=utc_timestamp(),
    )


def hash_archive_members(path: Path, limits: AuditLimits | None = None) -> tuple[MemberDigest, ...]:
    """Calcula SHA-256 de cada membro de um ZIP após checar a estrutura.

    Usado pelo gerador de SBOM para listar arquivos com hash.

    Args:
        path: Arquivo ZIP/wheel.
        limits: Limites aplicados antes da leitura.

    Returns:
        Resumos ordenados por nome (diretórios omitidos).

    Raises:
        ArtifactError: Se o ZIP for ilegível ou tiver problemas estruturais bloqueantes.
    """
    effective = limits or AuditLimits()
    archive = Path(path)
    if not archive.is_file():
        raise ArtifactError(f"Artefato não encontrado: {archive.name}.")
    if archive.stat().st_size > effective.max_archive_bytes:
        raise ArtifactError(f"{archive.name} excede {effective.max_archive_bytes} bytes.")
    try:
        with zipfile.ZipFile(archive) as package:
            infos = package.infolist()
            structure, unreadable = _structure_issues(infos, effective)
            blocking = [issue for issue in structure if issue.severity is Severity.ERROR]
            if blocking:
                codes = ", ".join(sorted({issue.code for issue in blocking}))
                raise ArtifactError(f"{archive.name}: estrutura insegura ({codes}); rode check_release.py.")
            contents, read_issues = _read_members(package, infos, unreadable, dataclass_replace_limits(effective))
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise ArtifactError(f"{archive.name}: ZIP ilegível ({type(exc).__name__}: {exc}).") from exc
    if read_issues:
        raise ArtifactError(f"{archive.name}: {read_issues[0].message}")
    return tuple(contents[name].digest for name in sorted(contents))


def dataclass_replace_limits(limits: AuditLimits) -> AuditLimits:
    """Cópia dos limites sem retenção de conteúdo textual (apenas hashes)."""
    return AuditLimits(
        max_archive_bytes=limits.max_archive_bytes,
        max_member_bytes=limits.max_member_bytes,
        max_total_uncompressed_bytes=limits.max_total_uncompressed_bytes,
        max_members=limits.max_members,
        max_compression_ratio=limits.max_compression_ratio,
        large_member_warning_bytes=limits.large_member_warning_bytes,
        max_text_analysis_bytes=1,
    )


def read_project_version(root: Path = ROOT) -> str | None:
    """Lê ``[project].version`` do ``pyproject.toml`` (``None`` se ausente/ilegível)."""
    pyproject = Path(root) / "pyproject.toml"
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        LOGGER.warning("Não foi possível ler a versão de %s: %s", pyproject.name, exc)
        return None
    version = data.get("project", {}).get("version")
    return version if isinstance(version, str) and version.strip() else None


# =============================================================================
# CLI
# =============================================================================


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"inteiro esperado: {text!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"valor deve ser positivo: {text!r}")
    return value


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"número esperado: {text!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"valor deve ser positivo: {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser da CLI."""
    parser = argparse.ArgumentParser(
        prog="check_release.py",
        description="Audita extensões Blender (.zip) e wheels (.whl) antes da publicação.",
        epilog="Códigos de saída: 0 aprovado; 1 issues bloqueantes; 2 uso inválido; 3 erro de E/S/configuração.",
    )
    parser.add_argument("paths", nargs="*", type=Path,
                        help="Artefatos ou diretórios (padrão: release/ do projeto).")
    checksum = parser.add_mutually_exclusive_group()
    checksum.add_argument("--checksums", type=Path, help="SHA256SUMS a conferir (padrão: detectado nos diretórios).")
    checksum.add_argument("--no-checksums", action="store_true", help="Não confere SHA256SUMS.")
    parser.add_argument("--write-checksums", type=Path, metavar="FILE",
                        help="Grava SHA256SUMS dos artefatos aprovados (somente se não houver erros).")
    version = parser.add_mutually_exclusive_group()
    version.add_argument("--expected-version", help="Versão esperada (padrão: [project].version do pyproject).")
    version.add_argument("--no-version-check", action="store_true", help="Não compara versões.")
    parser.add_argument("--allow-binary", action="append", default=[], metavar="GLOB",
                        help="Glob de membro binário aceito (repetível).")
    parser.add_argument("--max-archive-mib", type=_positive_int, default=DEFAULT_MAX_ARCHIVE_BYTES // MIB)
    parser.add_argument("--max-member-mib", type=_positive_int, default=DEFAULT_MAX_MEMBER_BYTES // MIB)
    parser.add_argument("--max-members", type=_positive_int, default=DEFAULT_MAX_MEMBERS)
    parser.add_argument("--max-compression-ratio", type=_positive_float, default=DEFAULT_MAX_COMPRESSION_RATIO)
    signature = parser.add_mutually_exclusive_group()
    signature.add_argument("--require-signature", action="store_true",
                           help="Assinatura ausente ou não verificada vira erro.")
    signature.add_argument("--no-signature-check", action="store_true", help="Não procura .asc/.sig.")
    parser.add_argument("--trusted-fingerprint", action="append", default=[], metavar="FPR",
                        help="Impressão digital OpenPGP aceita (repetível).")
    parser.add_argument("--gpg", help="Executável gpg (padrão: gpg/gpg2 no PATH).")
    parser.add_argument("--signature-timeout", type=_positive_float, default=DEFAULT_SIGNATURE_TIMEOUT_S)
    parser.add_argument("--strict", action="store_true", help="Warnings também reprovam (exit 1).")
    parser.add_argument("--json", action="store_true", help="Imprime o relatório JSON no stdout.")
    parser.add_argument("--output", type=Path, help="Grava o relatório JSON atomicamente neste arquivo.")
    parser.add_argument("--list-codes", action="store_true", help="Lista os códigos de issue e sai.")
    parser.add_argument("--verbose", action="store_true", help="Logs de diagnóstico no stderr.")
    return parser


def _print_human(report: ReleaseAuditReport) -> None:
    payload = report.to_dict()
    summary = payload["summary"]
    print(f"Auditoria de release: {payload['status']} — {summary['artifacts']} artefato(s), "
          f"{summary['errors']} erro(s), {summary['warnings']} aviso(s).")
    for issue in report.issues:
        print(f"  [{issue.severity.value.upper()}] {issue.code}: {issue.message}")
    for artifact in report.artifacts:
        print(f"- {artifact.path} ({artifact.kind}) → {artifact.status}; sha256={artifact.sha256 or 'n/d'}")
        for issue in artifact.issues:
            location = issue.member or ""
            if issue.line:
                location += f":{issue.line}"
            suffix = f" [{location}]" if location else ""
            print(f"  [{issue.severity.value.upper()}] {issue.code}{suffix}: {issue.message}")


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI (ver códigos de saída no docstring do módulo)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s: %(message)s")
    if args.list_codes:
        catalog = {code: {"severity": severity.value, "description": text}
                   for code, (severity, text) in sorted(ISSUE_CATALOG.items())}
        if args.json:
            print(json.dumps(catalog, indent=2, ensure_ascii=False))
        else:
            for code, data in catalog.items():
                print(f"{code:34} {data['severity']:8} {data['description']}")
        return EXIT_OK
    inputs = list(args.paths) or [DEFAULT_RELEASE_DIR]
    try:
        limits = AuditLimits(
            max_archive_bytes=args.max_archive_mib * MIB,
            max_member_bytes=args.max_member_mib * MIB,
            max_members=args.max_members,
            max_compression_ratio=args.max_compression_ratio,
        )
        expected = None if args.no_version_check else (args.expected_version or read_project_version(ROOT))
        options = AuditOptions(
            limits=limits,
            allow_binary_patterns=tuple(args.allow_binary),
            expected_version=expected,
            verify_signatures=not args.no_signature_check,
            require_signature=args.require_signature,
            trusted_fingerprints=tuple(args.trusted_fingerprint),
            gpg_binary=args.gpg,
            signature_timeout_s=args.signature_timeout,
        )
    except AuditConfigurationError as exc:
        print(f"Erro de configuração: {exc}", file=sys.stderr)
        return EXIT_USAGE
    artifacts = discover_artifacts(inputs)
    # ``--write-checksums`` regenera o arquivo: compará-lo antes com os artefatos novos reprovaria sempre
    # (o SHA256SUMS antigo descreve os artefatos antigos), então a conferência só vale com ``--checksums`` explícito.
    skip_checksums = args.no_checksums or (args.write_checksums is not None and args.checksums is None)
    checksum_file = None if skip_checksums else (args.checksums or find_checksum_file(inputs))
    report = audit_release(artifacts, options, checksum_file=checksum_file)
    exit_code = report.exit_code(strict=args.strict)
    try:
        if args.output:
            atomic_write_text(args.output, json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n")
        if args.write_checksums:
            if report.status == "failed":
                print("SHA256SUMS não gravado: a auditoria encontrou erros.", file=sys.stderr)
            else:
                written = write_checksum_file([Path(item) for item in artifacts], args.write_checksums)
                print(f"SHA256SUMS gravado em {display_path(written)}.", file=sys.stderr)
    except OSError as exc:
        print(f"Falha de E/S ao gravar saída: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _print_human(report)
    return exit_code


__all__ = [
    "ARCHIVE_SIGNATURES", "ArtifactAudit", "ArtifactError", "AuditConfigurationError", "AuditLimits",
    "AuditOptions", "ChecksumFileError", "EXIT_IO_ERROR", "EXIT_ISSUES", "EXIT_OK", "EXIT_USAGE",
    "ISSUE_CATALOG", "KIND_EXTENSION", "KIND_UNKNOWN", "KIND_WHEEL", "MANIFEST_FILENAME", "ManifestError",
    "MemberDigest", "PermissionEvidence", "ReleaseAuditReport", "ReleaseIssue", "ReleaseToolError",
    "SemanticVersion", "Severity", "SignatureResult", "analyze_python_source", "atomic_write_bytes",
    "atomic_write_text", "audit_artifact", "audit_release", "check_extension_identifier", "check_terse_text",
    "compare_permissions", "detect_content_signature", "detect_license_text", "discover_artifacts",
    "display_path", "find_checksum_file", "find_detached_signature", "hash_archive_members", "license_family",
    "make_issue", "manifest_declared_licenses", "normalize_distribution_name", "parse_checksum_file",
    "parse_manifest_bytes", "read_extension_manifest", "read_project_version", "render_checksum_file",
    "sha256_file", "sort_issues", "spdx_ids_from_expression", "status_from_issues", "utc_timestamp",
    "validate_extension_manifest", "verify_artifact_checksum", "verify_detached_signature",
    "write_checksum_file",
]


if __name__ == "__main__":
    raise SystemExit(main())
