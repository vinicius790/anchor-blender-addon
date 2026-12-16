#!/usr/bin/env python3
"""Gerador de SBOM CycloneDX 1.5 (JSON) para os artefatos de release do Catalog Anchor.

Propósito
    Implementa a parte de SBOM do item P5-2 do plano de desenvolvimento.
    Lê extensões Blender (``.zip``) e wheels (``.whl``) **sem extrair nada
    para disco** e produz um documento CycloneDX 1.5 com:

    - componente raiz (``metadata.component``) a partir do ``pyproject.toml``
      (ou do manifesto da extensão quando não houver projeto);
    - um componente por artefato, com SHA-256, licença SPDX, versão e
      propriedades de rastreabilidade;
    - um componente ``file`` com SHA-256 para cada membro do artefato
      (desligável com ``--no-files``);
    - wheels declarados no manifesto da extensão e dependências ``Requires-Dist``
      dos wheels como componentes ``library`` com ``purl`` PyPI;
    - grafo de dependências coerente (todas as referências existem).

    A saída é determinística: o ``serialNumber`` é um UUIDv5 do conteúdo e o
    ``timestamp`` respeita ``SOURCE_DATE_EPOCH``. Nenhum caminho absoluto da
    máquina nem segredo é gravado (somente nomes de arquivo e caminhos de
    membros).

Limites
    O SBOM descreve o que está **dentro** dos artefatos auditados e o que eles
    declaram depender; não resolve dependências transitivas nem consulta
    índices de pacotes (nenhum acesso à rede). Versões de dependências só são
    registradas quando fixadas com ``==``. O validador embutido
    (:func:`validate_sbom`) cobre as regras estruturais usadas aqui, não o
    JSON Schema completo do CycloneDX.

Códigos de saída (CLI)
    0  SBOM gerado e válido;
    1  artefato inseguro/ilegível, manifesto inválido ou SBOM inválido;
    2  uso inválido da linha de comando;
    3  falha de E/S ao ler/gravar arquivos.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from email.parser import HeaderParser
import hashlib
import importlib.util
import json
import logging
from pathlib import Path
import re
import sys
from types import ModuleType
from typing import Any, Iterable, Mapping, Sequence
import tomllib
import uuid
import zipfile

LOGGER = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
TOOL_NAME = "catalog-anchor-sbom"
TOOL_VERSION = "1.0.0"

BOM_FORMAT = "CycloneDX"
SPEC_VERSION = "1.5"
BOM_SCHEMA_URL = "http://cyclonedx.org/schema/bom-1.5.schema.json"
PROPERTY_NAMESPACE = "catalog-anchor"
HASH_ALGORITHM = "SHA-256"
SERIAL_NAMESPACE = uuid.UUID("5f0c3a1e-8d7b-4c52-9a41-0b6e7d2c9f10")

COMPONENT_TYPES = frozenset({
    "application", "framework", "library", "container", "platform", "operating-system",
    "device", "device-driver", "firmware", "file", "machine-learning-model", "data",
})
SERIAL_RE = re.compile(r"^urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
PURL_RE = re.compile(r"^pkg:[a-z][a-z0-9.+-]*/[^\s]+$")
REQUIREMENT_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*"
    r"(?:\(\s*(?P<paren>[^)]*)\)|(?P<spec>[<>=!~][^;]*))?\s*(?:;\s*(?P<marker>.*))?$"
)
PINNED_RE = re.compile(r"^==\s*(?P<version>[0-9A-Za-z][0-9A-Za-z.+!_-]*)$")
CLASSIFIER_LICENSE_PREFIX = "License ::"
METADATA_MAX_BYTES = 2 * 1024 * 1024
NESTED_WHEEL_MAX_BYTES = 32 * 1024 * 1024
FREE_TEXT_LICENSE_MAX_CHARS = 120

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_USAGE = 2
EXIT_IO_ERROR = 3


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

ReleaseToolError = cr.ReleaseToolError


class SbomError(ReleaseToolError):
    """Falha ao montar ou validar o SBOM (artefato, manifesto ou projeto inválido)."""


@dataclass(frozen=True)
class SbomOptions:
    """Opções da geração do SBOM.

    Attributes:
        include_files: Lista cada membro dos artefatos como componente ``file`` com SHA-256.
        limits: Limites defensivos aplicados à leitura dos ZIPs.
        project_root: Raiz do projeto com ``pyproject.toml`` (``None`` desativa).
        timestamp: Timestamp ISO-8601 UTC fixo (``None`` usa ``SOURCE_DATE_EPOCH``/relógio).
    """

    include_files: bool = True
    limits: Any = field(default_factory=lambda: cr.AuditLimits())
    project_root: Path | None = ROOT
    timestamp: str | None = None


@dataclass(frozen=True)
class ProjectMetadata:
    """Metadados do projeto lidos do ``pyproject.toml``."""

    name: str
    version: str
    description: str = ""
    license_name: str | None = None
    authors: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()


@dataclass(frozen=True)
class Requirement:
    """Requisito ``Requires-Dist`` simplificado."""

    name: str
    specifier: str
    version: str | None
    optional: bool


@dataclass(frozen=True)
class WheelMetadata:
    """Metadados relevantes do ``METADATA`` de um wheel."""

    name: str
    version: str
    summary: str = ""
    license_expression: str | None = None
    license_text: str | None = None
    classifiers: tuple[str, ...] = ()
    requirements: tuple[Requirement, ...] = ()


# =============================================================================
# Utilidades de identificação
# =============================================================================


def purl_pypi(name: str, version: str | None = None, *, file_name: str | None = None) -> str:
    """Monta um ``purl`` PyPI com nome normalizado.

    Args:
        name: Nome da distribuição.
        version: Versão (omitida quando desconhecida).
        file_name: Qualificador ``file_name`` para distinguir artefatos da mesma versão.

    Returns:
        Texto ``pkg:pypi/<nome>[@<versão>][?file_name=<arquivo>]``.
    """
    text = "pkg:pypi/" + _purl_quote(cr.normalize_distribution_name(name))
    if version:
        text += "@" + _purl_quote(version)
    if file_name:
        text += "?file_name=" + _purl_quote(file_name)
    return text


def purl_generic(name: str, version: str, *, file_name: str | None = None) -> str:
    """Monta um ``purl`` genérico (usado para extensões Blender)."""
    text = f"pkg:generic/{_purl_quote(name)}@{_purl_quote(version)}"
    if file_name:
        text += "?file_name=" + _purl_quote(file_name)
    return text


def _purl_quote(value: str) -> str:
    from urllib.parse import quote

    return quote(value, safe="-._~+")


def hash_entry(sha256: str) -> dict[str, str]:
    """Entrada de hash CycloneDX para um SHA-256 hexadecimal."""
    return {"alg": HASH_ALGORITHM, "content": sha256}


def _prop(name: str, value: Any) -> dict[str, str]:
    return {"name": f"{PROPERTY_NAMESPACE}:{name}", "value": str(value)}


# =============================================================================
# Licenças
# =============================================================================


def _license_entry(identifier: str) -> dict[str, Any]:
    cleaned = identifier.strip()
    if cleaned in cr.KNOWN_SPDX_LICENSES:
        return {"license": {"id": cleaned}}
    return {"license": {"name": cleaned[:FREE_TEXT_LICENSE_MAX_CHARS]}}


def licenses_from_manifest(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Converte ``license = ["SPDX:MIT"]`` do manifesto para entradas CycloneDX."""
    return [_license_entry(identifier) for identifier in cr.manifest_declared_licenses(manifest)]


def licenses_from_wheel(metadata: WheelMetadata) -> list[dict[str, Any]]:
    """Licenças de um wheel: ``License-Expression``, ``License`` ou classificadores (nessa ordem)."""
    expression = (metadata.license_expression or "").strip()
    if expression:
        identifiers = cr.spdx_ids_from_expression(expression)
        if identifiers and all(item in cr.KNOWN_SPDX_LICENSES for item in identifiers):
            if len(identifiers) == 1 and expression == identifiers[0]:
                return [{"license": {"id": identifiers[0]}}]
            return [{"expression": expression}]
        return [{"license": {"name": expression[:FREE_TEXT_LICENSE_MAX_CHARS]}}]
    text = " ".join((metadata.license_text or "").split())
    if text and len(text) <= FREE_TEXT_LICENSE_MAX_CHARS and text.upper() != "UNKNOWN":
        alias = cr.FREE_TEXT_LICENSE_ALIASES.get(text.lower())
        return [_license_entry(alias or text)]
    families = [
        cr.LICENSE_CLASSIFIER_FAMILIES[item.split(CLASSIFIER_LICENSE_PREFIX, 1)[1].strip()]
        for item in metadata.classifiers
        if item.startswith(CLASSIFIER_LICENSE_PREFIX)
        and item.split(CLASSIFIER_LICENSE_PREFIX, 1)[1].strip() in cr.LICENSE_CLASSIFIER_FAMILIES
    ]
    return [_license_entry(family) for family in dict.fromkeys(families)]


# =============================================================================
# Leitura de metadados
# =============================================================================


def read_project_metadata(root: Path) -> ProjectMetadata | None:
    """Lê ``[project]`` do ``pyproject.toml``.

    Args:
        root: Diretório do projeto.

    Returns:
        Os metadados, ou ``None`` se o arquivo não existir.

    Raises:
        SbomError: Se o arquivo existir mas for ilegível ou sem ``name``/``version``.
    """
    path = Path(root) / "pyproject.toml"
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SbomError(f"pyproject.toml ilegível ({type(exc).__name__}): corrija o arquivo antes de gerar o SBOM.") from exc
    project = data.get("project")
    if not isinstance(project, dict):
        raise SbomError("pyproject.toml sem tabela [project].")
    name, version = project.get("name"), project.get("version")
    if not isinstance(name, str) or not name.strip() or not isinstance(version, str) or not version.strip():
        raise SbomError("pyproject.toml: [project] precisa de 'name' e 'version' (estáticos).")
    license_field = project.get("license")
    license_name: str | None = None
    if isinstance(license_field, str):
        license_name = license_field
    elif isinstance(license_field, dict) and isinstance(license_field.get("text"), str):
        license_name = license_field["text"]
    authors = tuple(
        item["name"] for item in project.get("authors", ())
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    )
    dependencies = tuple(item for item in project.get("dependencies", ()) if isinstance(item, str))
    description = project.get("description")
    return ProjectMetadata(name.strip(), version.strip(), description if isinstance(description, str) else "",
                           license_name, authors, dependencies)


def parse_requirement(text: str) -> Requirement | None:
    """Interpreta uma linha ``Requires-Dist`` (PEP 508 simplificado).

    Args:
        text: Linha como ``numpy (==1.26.4) ; extra == "gpu"``.

    Returns:
        O requisito, ou ``None`` se a linha não puder ser interpretada.
    """
    match = REQUIREMENT_RE.match(text or "")
    if match is None:
        return None
    specifier = (match.group("paren") or match.group("spec") or "").strip().replace(" ", "")
    marker = match.group("marker") or ""
    pinned = PINNED_RE.match(specifier)
    version = pinned.group("version") if pinned and not pinned.group("version").endswith(".*") else None
    return Requirement(match.group("name"), specifier, version, "extra" in marker)


def parse_wheel_metadata(text: str) -> WheelMetadata:
    """Interpreta o conteúdo de um ``METADATA`` de wheel.

    Raises:
        SbomError: Se ``Name`` ou ``Version`` estiverem ausentes.
    """
    message = HeaderParser().parsestr(text)
    name, version = message.get("Name"), message.get("Version")
    if not name or not version:
        raise SbomError("METADATA do wheel sem 'Name' ou 'Version'.")
    requirements = tuple(
        requirement for requirement in (parse_requirement(line) for line in message.get_all("Requires-Dist") or ())
        if requirement is not None
    )
    return WheelMetadata(
        name=name.strip(),
        version=version.strip(),
        summary=(message.get("Summary") or "").strip(),
        license_expression=message.get("License-Expression"),
        license_text=message.get("License"),
        classifiers=tuple(message.get_all("Classifier") or ()),
        requirements=requirements,
    )


def _read_bounded(package: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    if info.file_size > limit:
        raise SbomError(f"Membro {info.filename} excede {limit} bytes; não será lido para o SBOM.")
    with package.open(info) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise SbomError(f"Membro {info.filename} excede {limit} bytes ao descompactar.")
    return data


def read_wheel_metadata(package: zipfile.ZipFile) -> WheelMetadata:
    """Lê ``*.dist-info/METADATA`` de um wheel aberto.

    Raises:
        SbomError: Se o METADATA estiver ausente, ambíguo ou inválido.
    """
    candidates = [
        info for info in package.infolist()
        if info.filename.count("/") == 1 and info.filename.endswith(".dist-info/METADATA")
    ]
    if len(candidates) != 1:
        raise SbomError("Wheel precisa de exatamente um '<pacote>.dist-info/METADATA'.")
    return parse_wheel_metadata(_read_bounded(package, candidates[0], METADATA_MAX_BYTES).decode("utf-8", "replace"))


def _nested_wheel_metadata(package: zipfile.ZipFile, info: zipfile.ZipInfo) -> WheelMetadata | None:
    """Metadados de um wheel aninhado em uma extensão (``None`` quando não for possível ler)."""
    import io

    try:
        data = _read_bounded(package, info, NESTED_WHEEL_MAX_BYTES)
        with zipfile.ZipFile(io.BytesIO(data)) as nested:
            return read_wheel_metadata(nested)
    except (SbomError, zipfile.BadZipFile, OSError, NotImplementedError, RuntimeError) as exc:
        LOGGER.warning("Metadados do wheel aninhado %s indisponíveis: %s", info.filename, exc)
        return None


# =============================================================================
# Montagem dos componentes
# =============================================================================


def _file_components(artifact_ref: str, digests: Sequence[Any]) -> list[dict[str, Any]]:
    return [
        {
            "type": "file",
            "bom-ref": f"file:{artifact_ref}!/{digest.name}",
            "name": digest.name,
            "hashes": [hash_entry(digest.sha256)],
            "properties": [_prop("size", digest.size)],
        }
        for digest in sorted(digests, key=lambda item: item.name)
    ]


def _requirement_component(requirement: Requirement) -> dict[str, Any]:
    purl = purl_pypi(requirement.name, requirement.version)
    component: dict[str, Any] = {
        "type": "library",
        "bom-ref": purl,
        "name": cr.normalize_distribution_name(requirement.name),
        "scope": "optional" if requirement.optional else "required",
        "purl": purl,
    }
    if requirement.version:
        component["version"] = requirement.version
    if requirement.specifier:
        component["properties"] = [_prop("version-constraint", requirement.specifier)]
    return component


def _extension_component(path: Path, manifest: Mapping[str, Any], sha256: str, size: int,
                         digests: Sequence[Any], options: SbomOptions,
                         extras: list[dict[str, Any]], depends: list[str]) -> dict[str, Any]:
    for key in ("id", "version", "name"):
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            raise SbomError(f"{path.name}: manifesto sem '{key}' válido; rode check_release.py.")
    purl = purl_generic(manifest["id"], manifest["version"], file_name=path.name)
    component: dict[str, Any] = {
        "type": "application",
        "bom-ref": purl,
        "name": manifest["id"],
        "version": manifest["version"],
        "description": str(manifest.get("tagline", "")),
        "purl": purl_generic(manifest["id"], manifest["version"]),
        "hashes": [hash_entry(sha256)],
        "licenses": licenses_from_manifest(manifest),
        "properties": [
            _prop("artifact-kind", cr.KIND_EXTENSION), _prop("file-name", path.name), _prop("size-bytes", size),
            _prop("blender-version-min", manifest.get("blender_version_min", "")),
            *(_prop("permission", name) for name in sorted(manifest.get("permissions", {}) or {})),
        ],
    }
    maintainer = manifest.get("maintainer")
    if isinstance(maintainer, str) and maintainer.strip():
        component["authors"] = [{"name": maintainer.strip()}]
    copyright_lines = manifest.get("copyright")
    if isinstance(copyright_lines, list) and copyright_lines:
        component["copyright"] = "; ".join(str(item) for item in copyright_lines)
    if not component["licenses"]:
        del component["licenses"]
    by_name = {digest.name: digest for digest in digests}
    wheels = manifest.get("wheels")
    if isinstance(wheels, list) and wheels:
        with zipfile.ZipFile(path) as package:
            for raw in wheels:
                member = raw[2:] if isinstance(raw, str) and raw.startswith("./") else raw
                digest = by_name.get(member) if isinstance(member, str) else None
                match = cr.WHEEL_FILENAME_RE.match(Path(str(member)).name) if digest else None
                if digest is None or match is None:
                    LOGGER.warning("Wheel declarado %r ausente ou com nome inválido; ignorado no SBOM.", raw)
                    continue
                wheel_purl = purl_pypi(match.group("name"), match.group("version"))
                nested = _nested_wheel_metadata(package, package.getinfo(member))
                wheel_component: dict[str, Any] = {
                    "type": "library",
                    "bom-ref": wheel_purl,
                    "name": cr.normalize_distribution_name(match.group("name")),
                    "version": match.group("version"),
                    "scope": "required",
                    "purl": wheel_purl,
                    "hashes": [hash_entry(digest.sha256)],
                    "properties": [_prop("file-name", Path(member).name), _prop("embedded-in", path.name)],
                }
                if nested is not None:
                    licenses = licenses_from_wheel(nested)
                    if licenses:
                        wheel_component["licenses"] = licenses
                extras.append(wheel_component)
                depends.append(wheel_purl)
    if options.include_files:
        component["components"] = _file_components(purl, digests)
    return component


def _wheel_component(path: Path, metadata: WheelMetadata, sha256: str, size: int, digests: Sequence[Any],
                     options: SbomOptions, extras: list[dict[str, Any]], depends: list[str]) -> dict[str, Any]:
    purl = purl_pypi(metadata.name, metadata.version, file_name=path.name)
    component: dict[str, Any] = {
        "type": "library",
        "bom-ref": purl,
        "name": cr.normalize_distribution_name(metadata.name),
        "version": metadata.version,
        "description": metadata.summary,
        "purl": purl_pypi(metadata.name, metadata.version),
        "hashes": [hash_entry(sha256)],
        "licenses": licenses_from_wheel(metadata),
        "properties": [_prop("artifact-kind", cr.KIND_WHEEL), _prop("file-name", path.name),
                       _prop("size-bytes", size)],
    }
    if not component["licenses"]:
        del component["licenses"]
    if not component["description"]:
        del component["description"]
    for requirement in metadata.requirements:
        if requirement.optional:
            continue
        dependency = _requirement_component(requirement)
        extras.append(dependency)
        depends.append(dependency["bom-ref"])
    if options.include_files:
        component["components"] = _file_components(purl, digests)
    return component


def _root_component(project: ProjectMetadata | None, first_manifest: Mapping[str, Any] | None) -> dict[str, Any]:
    if project is not None:
        purl = purl_pypi(project.name, project.version)
        component: dict[str, Any] = {
            "type": "application", "bom-ref": purl, "name": cr.normalize_distribution_name(project.name),
            "version": project.version, "purl": purl,
        }
        if project.description:
            component["description"] = project.description
        if project.license_name:
            component["licenses"] = [_license_entry(project.license_name)]
        if project.authors:
            component["authors"] = [{"name": author} for author in project.authors]
        return component
    if first_manifest is not None and isinstance(first_manifest.get("id"), str):
        purl = purl_generic(first_manifest["id"], str(first_manifest.get("version", "0")))
        return {"type": "application", "bom-ref": purl, "name": first_manifest["id"],
                "version": str(first_manifest.get("version", "")), "purl": purl}
    raise SbomError("Sem pyproject.toml nem extensão para identificar o componente raiz do SBOM.")


def _unique_components(components: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for component in components:
        unique.setdefault(component["bom-ref"], component)
    return sorted(unique.values(), key=lambda item: (item["type"], item["name"], item.get("version", ""),
                                                      item["bom-ref"]))


def build_sbom(artifacts: Sequence[Path], options: SbomOptions | None = None) -> dict[str, Any]:
    """Gera o documento CycloneDX 1.5 para os artefatos informados.

    Args:
        artifacts: Arquivos ``.zip`` (extensão Blender) ou ``.whl``.
        options: Opções (padrões seguros quando ``None``).

    Returns:
        Documento JSON-serializável, já validado por :func:`validate_sbom`.

    Raises:
        SbomError: Sem artefatos, tipo desconhecido, artefato inseguro/ilegível,
            manifesto/metadados inválidos ou SBOM resultante inválido.
    """
    effective = options or SbomOptions()
    paths = [Path(item) for item in artifacts]
    if not paths:
        raise SbomError("Nenhum artefato informado para o SBOM.")
    if len({path.name for path in paths}) != len(paths):
        raise SbomError("Dois artefatos com o mesmo nome de arquivo; o SBOM exige nomes únicos.")
    project = read_project_metadata(effective.project_root) if effective.project_root is not None else None
    artifact_components: list[dict[str, Any]] = []
    extras: list[dict[str, Any]] = []
    dependency_map: dict[str, list[str]] = {}
    first_manifest: Mapping[str, Any] | None = None
    for path in sorted(paths, key=lambda item: item.name):
        suffix = path.suffix.lower()
        kind = cr.ARTIFACT_SUFFIX_KINDS.get(suffix)
        if kind is None:
            raise SbomError(f"{path.name}: extensão não suportada (use .zip ou .whl).")
        try:
            digests = cr.hash_archive_members(path, effective.limits)
            sha256, size = cr.sha256_file(path), path.stat().st_size
            depends: list[str] = []
            if kind == cr.KIND_EXTENSION:
                manifest = cr.read_extension_manifest(path)
                first_manifest = first_manifest or manifest
                component = _extension_component(path, manifest, sha256, size, digests, effective, extras, depends)
            else:
                with zipfile.ZipFile(path) as package:
                    metadata = read_wheel_metadata(package)
                component = _wheel_component(path, metadata, sha256, size, digests, effective, extras, depends)
        except ReleaseToolError as exc:
            if isinstance(exc, SbomError):
                raise
            raise SbomError(str(exc)) from exc
        except (OSError, zipfile.BadZipFile) as exc:
            raise SbomError(f"{path.name}: falha ao ler o artefato ({type(exc).__name__}).") from exc
        artifact_components.append(component)
        dependency_map[component["bom-ref"]] = sorted(dict.fromkeys(depends))
    root = _root_component(project, first_manifest)
    components = _unique_components([*artifact_components, *extras])
    project_dependencies: list[str] = []
    if project is not None:
        for line in project.dependencies:
            requirement = parse_requirement(line)
            if requirement is not None:
                dependency = _requirement_component(requirement)
                components = _unique_components([*components, dependency])
                project_dependencies.append(dependency["bom-ref"])
    present = {component["bom-ref"] for component in components}
    dependencies = [{"ref": root["bom-ref"],
                     "dependsOn": sorted({*dependency_map, *project_dependencies} - {root["bom-ref"]})}]
    for ref in sorted(present):
        if ref in dependency_map:
            dependencies.append({"ref": ref, "dependsOn": [item for item in dependency_map[ref] if item in present]})
        else:
            dependencies.append({"ref": ref, "dependsOn": []})
    document: dict[str, Any] = {
        "$schema": BOM_SCHEMA_URL,
        "bomFormat": BOM_FORMAT,
        "specVersion": SPEC_VERSION,
        "version": 1,
        "metadata": {
            "timestamp": effective.timestamp or cr.utc_timestamp(),
            "tools": {"components": [{"type": "application", "name": TOOL_NAME, "version": TOOL_VERSION}]},
            "component": root,
        },
        "components": components,
        "dependencies": dependencies,
    }
    document["serialNumber"] = _serial_number(document)
    problems = validate_sbom(document)
    if problems:
        raise SbomError("SBOM gerado é inválido: " + "; ".join(problems[:5]))
    return document


def _serial_number(document: Mapping[str, Any]) -> str:
    stable = {key: value for key, value in document.items() if key != "serialNumber"}
    stable["metadata"] = {key: value for key, value in document["metadata"].items() if key != "timestamp"}
    canonical = json.dumps(stable, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "urn:uuid:" + str(uuid.uuid5(SERIAL_NAMESPACE, hashlib.sha256(canonical.encode("utf-8")).hexdigest()))


# =============================================================================
# Validação
# =============================================================================


def _walk_components(components: Any, path: str, problems: list[str], refs: dict[str, str]) -> None:
    if not isinstance(components, list):
        problems.append(f"{path}: deve ser lista")
        return
    for index, component in enumerate(components):
        where = f"{path}[{index}]"
        if not isinstance(component, dict):
            problems.append(f"{where}: deve ser objeto")
            continue
        ctype, name = component.get("type"), component.get("name")
        if ctype not in COMPONENT_TYPES:
            problems.append(f"{where}: tipo inválido {ctype!r}")
        if not isinstance(name, str) or not name:
            problems.append(f"{where}: 'name' obrigatório")
        ref = component.get("bom-ref")
        if ref is not None:
            if not isinstance(ref, str) or not ref:
                problems.append(f"{where}: 'bom-ref' inválido")
            elif ref in refs:
                problems.append(f"{where}: bom-ref duplicado {ref!r}")
            else:
                refs[ref] = where
        purl = component.get("purl")
        if purl is not None and (not isinstance(purl, str) or not PURL_RE.match(purl)):
            problems.append(f"{where}: purl inválido")
        for hash_item in component.get("hashes", ()):
            if (not isinstance(hash_item, dict) or hash_item.get("alg") != HASH_ALGORITHM
                    or not isinstance(hash_item.get("content"), str)
                    or not SHA256_HEX_RE.match(hash_item["content"])):
                problems.append(f"{where}: hash SHA-256 inválido")
        for license_item in component.get("licenses", ()):
            if not isinstance(license_item, dict) or not (
                "expression" in license_item
                or (isinstance(license_item.get("license"), dict)
                    and ("id" in license_item["license"]) != ("name" in license_item["license"]))
            ):
                problems.append(f"{where}: licença inválida")
        if "components" in component:
            _walk_components(component["components"], f"{where}.components", problems, refs)


def validate_sbom(document: Any) -> tuple[str, ...]:
    """Valida as regras estruturais de um SBOM CycloneDX 1.5 usadas por esta ferramenta.

    Verifica formato/versão, ``serialNumber``, ``metadata.component``, tipos
    de componente, ``bom-ref`` únicos, ``purl``, hashes SHA-256, licenças e
    referências do grafo de dependências.

    Args:
        document: Documento já carregado do JSON.

    Returns:
        Problemas encontrados (tupla vazia quando válido).
    """
    if not isinstance(document, dict):
        return ("documento deve ser um objeto JSON",)
    problems: list[str] = []
    if document.get("bomFormat") != BOM_FORMAT:
        problems.append(f"bomFormat deve ser {BOM_FORMAT!r}")
    if document.get("specVersion") != SPEC_VERSION:
        problems.append(f"specVersion deve ser {SPEC_VERSION!r}")
    serial = document.get("serialNumber")
    if not isinstance(serial, str) or not SERIAL_RE.match(serial):
        problems.append("serialNumber deve ser 'urn:uuid:<uuid>' em minúsculas")
    version = document.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        problems.append("version deve ser inteiro >= 1")
    refs: dict[str, str] = {}
    metadata = document.get("metadata")
    if not isinstance(metadata, dict):
        problems.append("metadata ausente")
    else:
        timestamp = metadata.get("timestamp")
        if not isinstance(timestamp, str) or not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", timestamp):
            problems.append("metadata.timestamp deve ser ISO-8601 UTC")
        _walk_components([metadata.get("component")], "metadata.component", problems, refs)
    _walk_components(document.get("components", []), "components", problems, refs)
    dependencies = document.get("dependencies", [])
    if not isinstance(dependencies, list):
        problems.append("dependencies deve ser lista")
    else:
        seen: set[str] = set()
        for index, item in enumerate(dependencies):
            ref = item.get("ref") if isinstance(item, dict) else None
            if ref not in refs:
                problems.append(f"dependencies[{index}]: ref desconhecida {ref!r}")
                continue
            if ref in seen:
                problems.append(f"dependencies[{index}]: ref repetida {ref!r}")
            seen.add(ref)
            depends_on = item.get("dependsOn", [])
            if not isinstance(depends_on, list) or any(target not in refs for target in depends_on):
                problems.append(f"dependencies[{index}]: dependsOn com referência desconhecida")
    return tuple(problems)


def render_sbom(document: Mapping[str, Any]) -> str:
    """Serializa o SBOM em JSON UTF-8 legível, com quebra de linha final."""
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def write_sbom(document: Mapping[str, Any], destination: Path) -> Path:
    """Grava o SBOM atomicamente.

    Raises:
        OSError: Falha de E/S (o destino anterior é preservado).
    """
    return cr.atomic_write_text(Path(destination), render_sbom(document))


def license_table(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Tabela de licenças do SBOM: uma linha por componente (arquivos internos de cada artefato ficam de fora).

    Cada linha traz ``name``, ``version``, ``type``, ``licenses`` (identificadores SPDX ou nomes livres; lista
    ``["não declarada"]`` quando o componente não informa licença), ``sha256`` e ``purl``. A ordenação é
    estável (tipo, nome, versão), para que o relatório seja reproduzível.

    Raises:
        SbomError: ``document`` não tem a estrutura de componentes esperada.
    """
    components = document.get("components")
    if not isinstance(components, list):
        raise SbomError("SBOM sem a lista 'components'; não é possível montar a tabela de licenças.")
    rows: list[dict[str, Any]] = []
    for component in components:
        if not isinstance(component, dict) or component.get("type") == "file":
            continue
        licenses: list[str] = []
        for entry in component.get("licenses", []) or []:
            license_data = entry.get("license", {}) if isinstance(entry, dict) else {}
            label = license_data.get("id") or license_data.get("name")
            if label:
                licenses.append(str(label))
        digests = [item.get("content", "") for item in component.get("hashes", []) or []
                   if isinstance(item, dict) and item.get("alg") == HASH_ALGORITHM]
        rows.append({
            "name": str(component.get("name", "")),
            "version": str(component.get("version", "")),
            "type": str(component.get("type", "")),
            "licenses": licenses or ["não declarada"],
            "sha256": digests[0] if digests else "",
            "purl": str(component.get("purl", "")),
        })
    return sorted(rows, key=lambda row: (row["type"], row["name"], row["version"]))


def render_license_markdown(document: Mapping[str, Any]) -> str:
    """Renderiza :func:`license_table` como tabela Markdown (células com ``|`` escapadas)."""

    def cell(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    lines = [
        "| Componente | Versão | Tipo | Licença (SPDX ou declarada) | SHA-256 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in license_table(document):
        digest = row["sha256"][:16] + "…" if row["sha256"] else "—"
        lines.append(
            f"| {cell(row['name'])} | {cell(row['version']) or '—'} | {cell(row['type'])} | "
            f"{cell(', '.join(row['licenses']))} | `{digest}` |"
        )
    return "\n".join(lines) + "\n"


# =============================================================================
# CLI
# =============================================================================


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser da CLI."""
    parser = argparse.ArgumentParser(
        prog="sbom.py",
        description="Gera SBOM CycloneDX 1.5 (JSON) de extensões Blender (.zip) e wheels (.whl).",
        epilog="Códigos de saída: 0 ok; 1 SBOM/artefato inválido; 2 uso inválido; 3 erro de E/S.",
    )
    parser.add_argument("paths", nargs="*", type=Path, help="Artefatos ou diretórios (padrão: release/ do projeto).")
    parser.add_argument("--output", "-o", type=Path, help="Grava o SBOM neste arquivo (padrão: stdout).")
    parser.add_argument("--project-root", type=Path, default=ROOT, help="Diretório com pyproject.toml.")
    parser.add_argument("--no-project", action="store_true", help="Não lê pyproject.toml (raiz vem da extensão).")
    parser.add_argument("--no-files", action="store_true", help="Não lista cada membro como componente 'file'.")
    parser.add_argument("--validate", type=Path, metavar="SBOM.json",
                        help="Apenas valida um SBOM existente e sai (0 válido, 1 inválido).")
    parser.add_argument("--json", action="store_true", help="Com --validate/--output, imprime um resumo JSON no stdout.")
    parser.add_argument("--license-table", type=Path, metavar="TABELA.md",
                        help="Além do SBOM, grava a tabela Markdown de licenças dos componentes neste arquivo.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI (códigos de saída no docstring do módulo)."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    if args.validate is not None:
        try:
            document = json.loads(Path(args.validate).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Falha de E/S ao ler o SBOM: {getattr(exc, 'strerror', None) or exc}", file=sys.stderr)
            return EXIT_IO_ERROR
        except json.JSONDecodeError as exc:
            print(f"SBOM inválido: JSON malformado ({exc}).", file=sys.stderr)
            return EXIT_INVALID
        problems = validate_sbom(document)
        if args.json:
            print(json.dumps({"valid": not problems, "problems": list(problems)}, indent=2, ensure_ascii=False))
        else:
            for problem in problems:
                print(f"- {problem}", file=sys.stderr)
            print("SBOM válido." if not problems else f"SBOM inválido ({len(problems)} problema(s)).")
        return EXIT_INVALID if problems else EXIT_OK
    inputs = list(args.paths) or [cr.DEFAULT_RELEASE_DIR]
    artifacts = cr.discover_artifacts(inputs)
    missing = [path for path in artifacts if not path.is_file()]
    if missing or not artifacts:
        names = ", ".join(path.name for path in missing) or "nenhum .zip/.whl"
        print(f"Artefato(s) não encontrado(s): {names}.", file=sys.stderr)
        return EXIT_INVALID
    options = SbomOptions(include_files=not args.no_files,
                          project_root=None if args.no_project else args.project_root)
    try:
        document = build_sbom(artifacts, options)
    except SbomError as exc:
        print(f"Falha ao gerar o SBOM: {exc}", file=sys.stderr)
        return EXIT_INVALID
    except OSError as exc:
        print(f"Falha de E/S: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    try:
        if args.output:
            write_sbom(document, args.output)
        if args.license_table:
            cr.atomic_write_text(Path(args.license_table), render_license_markdown(document))
    except OSError as exc:
        print(f"Falha de E/S ao gravar o SBOM: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    except SbomError as exc:
        print(f"Falha ao montar a tabela de licenças: {exc}", file=sys.stderr)
        return EXIT_INVALID
    if args.output and args.json:
        print(json.dumps({"output": cr.display_path(args.output), "serialNumber": document["serialNumber"],
                          "components": len(document["components"])}, indent=2, ensure_ascii=False))
    elif args.output:
        print(f"SBOM gravado em {cr.display_path(args.output)} ({len(document['components'])} componente(s)).",
              file=sys.stderr)
    else:
        sys.stdout.write(render_sbom(document))
    return EXIT_OK


__all__ = [
    "BOM_FORMAT", "EXIT_INVALID", "EXIT_IO_ERROR", "EXIT_OK", "EXIT_USAGE", "ProjectMetadata", "Requirement",
    "SPEC_VERSION", "SbomError", "SbomOptions", "WheelMetadata", "build_parser", "build_sbom", "hash_entry",
    "license_table", "licenses_from_manifest", "licenses_from_wheel", "main", "parse_requirement",
    "parse_wheel_metadata", "purl_generic", "purl_pypi", "read_project_metadata", "read_wheel_metadata",
    "render_license_markdown", "render_sbom", "validate_sbom", "write_sbom",
]


if __name__ == "__main__":
    raise SystemExit(main())
