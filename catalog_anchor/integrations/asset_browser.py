"""Asset Browser e catálogos do Catalog Anchor (P6-2): planeja as marcas de asset de uma exportação verificada.

Propósito
    Depois de uma exportação com ``export.status == "verified"``, cada mesh exportado vira um asset do
    Asset Browser do Blender e é organizado em catálogos hierárquicos ``Catalog Anchor/<destino>/<perfil>``.
    Este módulo produz o plano (quais objetos, em quais catálogos, com quais tags) e o texto do arquivo
    ``blender_assets.cats.txt``, lido pelo Blender na raiz de uma biblioteca de assets.

Limites e garantias
    * Módulo puro (somente stdlib): não importa ``bpy``. A aplicação no Blender fica em
      ``asset_browser_bpy.py``; ``catalog_anchor.core`` nunca importa este módulo.
    * Nenhum asset é planejado a partir de um manifesto que não esteja ``verified``.
    * Colisões (``collision_*``) e sockets não viram assets; aparecem em ``MarkPlan.skipped``.
    * UUIDs de catálogo são UUID5 do caminho (determinísticos): o mesmo manifesto gera o mesmo arquivo.
    * Ao gravar, catálogos existentes da biblioteca são preservados; um caminho já existente com outro
      UUID é conflito (``CATALOG_CONFLICT``), nunca sobrescrito em silêncio.
    * Nada é enviado pela rede. A escrita fica restrita ao arquivo ``blender_assets.cats.txt`` da pasta informada.
    * CLI headless: ``python -m catalog_anchor.integrations.asset_browser manifesto.catalog.json [--library DIR] [--json]``
      mostra o plano ou grava o catálogo sem Blender. Marcar os objetos como asset exige ``asset_browser_bpy``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Nome do arquivo de catálogos que o Blender procura na raiz de uma biblioteca de assets.
CATALOG_FILE_NAME = "blender_assets.cats.txt"
#: Versão do formato do arquivo de catálogos (linha ``VERSION``).
CATALOG_FILE_VERSION = 1
#: Raiz da árvore de catálogos criada pelo Catalog Anchor.
ROOT_CATALOG = "Catalog Anchor"
#: Namespace fixo para UUID5 dos catálogos (não mudar: alteraria os ``catalog_id`` já gravados).
CATALOG_NAMESPACE = uuid.UUID("3c7e9a52-6d1f-4b8e-9f0a-2d5c8b7e1a64")
#: Prefixo de ``schema`` aceito nos manifestos exportados (v3 e v3.1).
MANIFEST_SCHEMA_PREFIX = "catalog_anchor.export_manifest/"
#: Único estado de exportação que autoriza marcar assets.
REQUIRED_EXPORT_STATUS = "verified"
#: Tipos de mesh que não são assets navegáveis (colisão e socket são auxiliares de engine).
NON_ASSET_KINDS = frozenset({"collision_convex", "collision_box", "collision_sphere", "collision_capsule", "socket"})

_FORBIDDEN_SEGMENT = re.compile(r"[/:\x00-\x1f\x7f]")
_MAX_SEGMENT_LENGTH = 64
_UUID_TEXT = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class AssetBrowserError(ValueError):
    """Erro acionável do planejamento ou da gravação de catálogos.

    Args:
        message: Texto em pt-BR, sem conteúdo do manifesto além de nomes e estados.
        code: Código estável em MAIÚSCULAS para testes e relatórios.
    """

    def __init__(self, message: str, *, code: str = "ASSET_BROWSER_INVALID") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, order=True)
class CatalogEntry:
    """Um catálogo do arquivo ``blender_assets.cats.txt``.

    Attributes:
        path: Caminho com ``/`` como separador, por exemplo ``Catalog Anchor/web/web_product``.
        uuid: Identificador canônico minúsculo (UUID5 do caminho).
        simple_name: Último segmento do caminho (nome exibido na árvore).
    """

    path: str
    uuid: str
    simple_name: str


@dataclass(frozen=True)
class AssetMark:
    """Marca planejada para um objeto exportado.

    Attributes:
        object_name: Nome do objeto no Blender (``meshes[].name`` do manifesto).
        asset_id: ``meshes[].asset_id`` estável do manifesto, para rastrear o asset depois.
        catalog_path: Caminho do catálogo onde o asset aparece.
        catalog_uuid: UUID do catálogo gravado em ``asset_data.catalog_id``.
        description: Descrição do asset (nome do manifesto, destino, perfil e formato).
        tags: Tags ordenadas (``kind:``, ``target:``, ``profile:``).
    """

    object_name: str
    asset_id: str
    catalog_path: str
    catalog_uuid: str
    description: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class SkippedMesh:
    """Mesh do manifesto que não vira asset, com o motivo."""

    object_name: str
    reason: str


@dataclass(frozen=True)
class MarkPlan:
    """Plano completo: catálogos (com ancestrais), marcas e itens ignorados.

    Attributes:
        catalogs: Catálogos a existir na biblioteca, do mais geral ao mais específico.
        marks: Marcas ordenadas por ``object_name``.
        skipped: Meshes que não viram asset, com motivo.
    """

    catalogs: tuple[CatalogEntry, ...]
    marks: tuple[AssetMark, ...]
    skipped: tuple[SkippedMesh, ...] = field(default_factory=tuple)


def catalog_uuid(path: str) -> str:
    """UUID canônico (minúsculo) e determinístico do caminho de catálogo."""
    return str(uuid.uuid5(CATALOG_NAMESPACE, path))


def _segment(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise AssetBrowserError(f"{label} deve ser texto; recebido {type(value).__name__}.", code="CATALOG_SEGMENT_INVALID")
    text = value.strip()
    if not text or len(text) > _MAX_SEGMENT_LENGTH or _FORBIDDEN_SEGMENT.search(text):
        raise AssetBrowserError(
            f"{label} {value!r} inválido: use de 1 a {_MAX_SEGMENT_LENGTH} caracteres, sem '/', ':' ou controles.",
            code="CATALOG_SEGMENT_INVALID",
        )
    return text


def catalog_path_for(target: object, profile: object) -> str:
    """Caminho ``Catalog Anchor/<destino>/<perfil>`` validado para os segmentos."""
    return "/".join((ROOT_CATALOG, _segment(target, "destino (target)"), _segment(profile, "perfil (profile)")))


def ancestors_inclusive(path: str) -> tuple[str, ...]:
    """Todos os prefixos de ``path`` (inclui o próprio caminho), do mais geral ao mais específico."""
    parts = path.split("/")
    return tuple("/".join(parts[:index]) for index in range(1, len(parts) + 1))


def build_catalogs(path: str) -> tuple[CatalogEntry, ...]:
    """Entradas de catálogo para ``path`` e todos os seus ancestrais."""
    return tuple(CatalogEntry(item, catalog_uuid(item), item.rsplit("/", 1)[-1]) for item in ancestors_inclusive(path))


def _check_entry(entry: CatalogEntry) -> None:
    if not _UUID_TEXT.fullmatch(entry.uuid):
        raise AssetBrowserError(f"UUID de catálogo inválido para {entry.path!r}: {entry.uuid!r}.", code="CATALOG_UUID_INVALID")
    parts = entry.path.split("/")
    if not parts or any(not part.strip() or _FORBIDDEN_SEGMENT.search(part) for part in parts):
        raise AssetBrowserError(f"Caminho de catálogo inválido: {entry.path!r}.", code="CATALOG_SEGMENT_INVALID")
    if entry.simple_name != parts[-1]:
        raise AssetBrowserError(
            f"Nome simples {entry.simple_name!r} não corresponde ao último segmento de {entry.path!r}.",
            code="CATALOG_SEGMENT_INVALID",
        )


def render_catalog_file(catalogs: Iterable[CatalogEntry]) -> str:
    """Texto do ``blender_assets.cats.txt``: ``VERSION 1``, linha em branco, ``uuid:caminho:nome`` por catálogo.

    Raises:
        AssetBrowserError: Caminho repetido com UUID diferente, UUID malformado ou nome simples incoerente.
    """
    by_path: dict[str, CatalogEntry] = {}
    for entry in catalogs:
        _check_entry(entry)
        previous = by_path.get(entry.path)
        if previous is not None and previous.uuid != entry.uuid:
            raise AssetBrowserError(
                f"Catálogo {entry.path!r} aparece com dois UUIDs diferentes.", code="CATALOG_CONFLICT",
            )
        by_path[entry.path] = entry
    lines = [f"VERSION {CATALOG_FILE_VERSION}", ""]
    lines.extend(f"{entry.uuid}:{entry.path}:{entry.simple_name}" for entry in sorted(by_path.values(), key=lambda e: e.path))
    return "\n".join(lines) + "\n"


def parse_catalog_file(text: str) -> tuple[CatalogEntry, ...]:
    """Lê o texto de um ``blender_assets.cats.txt`` e devolve os catálogos.

    Raises:
        AssetBrowserError: Cabeçalho ausente/versão desconhecida, linha malformada ou UUID inválido.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != f"VERSION {CATALOG_FILE_VERSION}":
        raise AssetBrowserError(
            f"Cabeçalho 'VERSION {CATALOG_FILE_VERSION}' ausente em {CATALOG_FILE_NAME}; arquivo não reconhecido pelo Blender.",
            code="CATALOG_FILE_INVALID",
        )
    entries: list[CatalogEntry] = []
    for number, raw in enumerate(lines[1:], start=2):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) != 3:
            raise AssetBrowserError(f"Linha {number} de {CATALOG_FILE_NAME} deve ser 'uuid:caminho:nome'.", code="CATALOG_FILE_INVALID")
        entry = CatalogEntry(path=parts[1], uuid=parts[0], simple_name=parts[2])
        _check_entry(entry)
        entries.append(entry)
    return tuple(entries)


def _required_text(mapping: Mapping[str, Any], key: str, where: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AssetBrowserError(f"{where}: campo '{key}' ausente ou vazio no manifesto.", code="MANIFEST_INVALID")
    return value.strip()


def plan_asset_marks(manifest: Mapping[str, Any]) -> MarkPlan:
    """Planeja as marcas de asset a partir de um manifesto de exportação (dicionário já carregado).

    Args:
        manifest: Conteúdo de ``*.catalog.json`` (schema ``catalog_anchor.export_manifest/*``).

    Returns:
        Plano com catálogos, marcas e meshes ignorados.

    Raises:
        AssetBrowserError: Schema desconhecido, exportação não ``verified``, campos ausentes ou nomes de mesh repetidos.
    """
    schema = manifest.get("schema")
    if not isinstance(schema, str) or not schema.startswith(MANIFEST_SCHEMA_PREFIX):
        raise AssetBrowserError(
            f"Schema de manifesto desconhecido ({schema!r}); esperado '{MANIFEST_SCHEMA_PREFIX}*'.",
            code="MANIFEST_SCHEMA_UNKNOWN",
        )
    export = manifest.get("export")
    if not isinstance(export, Mapping):
        raise AssetBrowserError("Manifesto sem bloco 'export'.", code="MANIFEST_INVALID")
    status = export.get("status")
    if status != REQUIRED_EXPORT_STATUS:
        raise AssetBrowserError(
            f"Assets só são marcados após exportação verificada (export.status='{REQUIRED_EXPORT_STATUS}'); "
            f"o manifesto tem status {status!r}. Exporte com validação local antes de marcar.",
            code="EXPORT_NOT_VERIFIED",
        )
    target = export.get("target")
    profile = export.get("profile")
    catalog_path = catalog_path_for(target, profile)
    fmt = export.get("format") if isinstance(export.get("format"), str) else "?"
    asset = manifest.get("asset")
    asset_name = asset.get("name") if isinstance(asset, Mapping) and isinstance(asset.get("name"), str) else "asset"
    meshes = manifest.get("meshes")
    if not isinstance(meshes, list):
        raise AssetBrowserError("Manifesto sem lista 'meshes'.", code="MANIFEST_INVALID")

    catalogs = build_catalogs(catalog_path)
    marks: list[AssetMark] = []
    skipped: list[SkippedMesh] = []
    seen: set[str] = set()
    description = f"{asset_name} · {target}/{profile} · {fmt}"
    for index, mesh in enumerate(meshes):
        where = f"meshes[{index}]"
        if not isinstance(mesh, Mapping):
            raise AssetBrowserError(f"{where} deve ser um objeto.", code="MANIFEST_INVALID")
        name = _required_text(mesh, "name", where)
        kind = _required_text(mesh, "kind", where)
        asset_id = _required_text(mesh, "asset_id", where)
        if name in seen:
            raise AssetBrowserError(f"Objeto {name!r} aparece mais de uma vez em 'meshes'.", code="MESH_NAME_DUPLICATE")
        seen.add(name)
        if kind in NON_ASSET_KINDS:
            skipped.append(SkippedMesh(name, f"tipo '{kind}' é auxiliar de engine, não asset"))
            continue
        tags = tuple(sorted({f"kind:{kind}", f"target:{target}", f"profile:{profile}"}))
        marks.append(AssetMark(
            object_name=name,
            asset_id=asset_id,
            catalog_path=catalog_path,
            catalog_uuid=catalogs[-1].uuid,
            description=description,
            tags=tags,
        ))
    marks.sort(key=lambda item: item.object_name)
    skipped.sort(key=lambda item: item.object_name)
    return MarkPlan(catalogs=catalogs, marks=tuple(marks), skipped=tuple(skipped))


def merge_catalogs(existing: Iterable[CatalogEntry], wanted: Iterable[CatalogEntry]) -> tuple[CatalogEntry, ...]:
    """União dos catálogos existentes com os desejados, sem perder os do usuário.

    Raises:
        AssetBrowserError: Mesmo caminho com UUIDs diferentes (``CATALOG_CONFLICT``).
    """
    merged: dict[str, CatalogEntry] = {entry.path: entry for entry in existing}
    for entry in wanted:
        current = merged.get(entry.path)
        if current is not None and current.uuid != entry.uuid:
            raise AssetBrowserError(
                f"A biblioteca já tem o catálogo {entry.path!r} com outro identificador. "
                "Renomeie o catálogo existente ou escolha outro perfil para não sobrescrever o seu.",
                code="CATALOG_CONFLICT",
            )
        merged[entry.path] = entry
    return tuple(sorted(merged.values(), key=lambda item: item.path))


def write_catalog_file(library_dir: str | os.PathLike[str], catalogs: Iterable[CatalogEntry]) -> tuple[Path, tuple[CatalogEntry, ...]]:
    """Grava ``blender_assets.cats.txt`` mesclando com os catálogos já existentes na pasta.

    Returns:
        Caminho do arquivo e a lista final de catálogos gravados.

    Raises:
        AssetBrowserError: Pasta inválida, arquivo existente ilegível ou conflito de UUID
            (``LIBRARY_NOT_DIRECTORY``, ``CATALOG_FILE_INVALID``, ``CATALOG_CONFLICT``, ``LIBRARY_WRITE_FAILED``).
    """
    directory = Path(library_dir)
    if directory.exists() and not directory.is_dir():
        raise AssetBrowserError(f"{directory.name!r} não é uma pasta; escolha a raiz da biblioteca de assets.", code="LIBRARY_NOT_DIRECTORY")
    target = directory / CATALOG_FILE_NAME
    existing: tuple[CatalogEntry, ...] = ()
    if target.is_file():
        try:
            existing = parse_catalog_file(target.read_text(encoding="utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise AssetBrowserError(f"{CATALOG_FILE_NAME} não está em UTF-8; corrija ou remova o arquivo antes de marcar.", code="CATALOG_FILE_INVALID") from exc
    final = merge_catalogs(existing, catalogs)
    text = render_catalog_file(final)
    temporary = target.with_name(target.name + ".tmp")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, target)
    except OSError as exc:
        raise AssetBrowserError(
            f"Não foi possível gravar {CATALOG_FILE_NAME} em {directory.name!r}: {exc.strerror or exc}. Verifique permissões.",
            code="LIBRARY_WRITE_FAILED",
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()
    return target, final


def plan_to_dict(plan: MarkPlan) -> dict[str, Any]:
    """Representação JSON do plano: catálogos, marcas e itens ignorados, na ordem do plano."""
    return {
        "catalogs": [{"path": entry.path, "uuid": entry.uuid, "simple_name": entry.simple_name} for entry in plan.catalogs],
        "marks": [
            {
                "object_name": mark.object_name,
                "asset_id": mark.asset_id,
                "catalog_path": mark.catalog_path,
                "catalog_uuid": mark.catalog_uuid,
                "description": mark.description,
                "tags": list(mark.tags),
            }
            for mark in plan.marks
        ],
        "skipped": [{"object_name": item.object_name, "reason": item.reason} for item in plan.skipped],
    }


def _load_manifest(path: Path) -> dict[str, Any]:
    """Lê um ``*.catalog.json`` como objeto JSON, com erro acionável para arquivo ilegível ou inválido.

    Aceita UTF-8 com ou sem BOM: editores e o PowerShell 5.1 gravam o BOM por padrão.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AssetBrowserError(f"{path.name!r} não está em UTF-8; exporte o manifesto de novo.", code="MANIFEST_INVALID") from exc
    except OSError as exc:
        raise AssetBrowserError(
            f"Não foi possível ler o manifesto {path.name!r}: {exc.strerror or exc}.", code="MANIFEST_UNREADABLE",
        ) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AssetBrowserError(
            f"{path.name!r} não é JSON válido (linha {exc.lineno}, coluna {exc.colno}).", code="MANIFEST_INVALID",
        ) from exc
    if not isinstance(data, dict):
        raise AssetBrowserError(f"{path.name!r} deve conter um objeto JSON na raiz.", code="MANIFEST_INVALID")
    return data


def _print_plan(plan: MarkPlan, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(plan_to_dict(plan), ensure_ascii=False, indent=2))
        return
    print(f"Catálogos ({len(plan.catalogs)}):")
    for entry in plan.catalogs:
        print(f"  {entry.path}  [{entry.uuid}]")
    print(f"Assets a marcar ({len(plan.marks)}):")
    for mark in plan.marks:
        print(f"  {mark.object_name} -> {mark.catalog_path}")
    if plan.skipped:
        print(f"Ignorados ({len(plan.skipped)}):")
        for item in plan.skipped:
            print(f"  {item.object_name}: {item.reason}")


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada headless: mostra o plano ou, com ``--library``, grava ``blender_assets.cats.txt``.

    A CLI não marca assets (isso exige ``bpy``); ela gera a árvore de catálogos que o Blender lê na biblioteca.

    Returns:
        ``0`` em sucesso, ``1`` para erro acionável (mensagem e código em stderr), ``2`` para uso inválido (argparse).
    """
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.integrations.asset_browser",
        description="Planeja marcas de asset e catálogos a partir de um manifesto verificado, sem Blender.",
    )
    parser.add_argument("manifest", type=Path, help="Manifesto *.catalog.json de uma exportação com status 'verified'.")
    parser.add_argument(
        "--library", type=Path, default=None,
        help="Raiz da biblioteca de assets: grava blender_assets.cats.txt mesclado com o existente.",
    )
    parser.add_argument("--json", action="store_true", help="Imprime o plano (ou o resultado da gravação) em JSON.")
    args = parser.parse_args(argv)
    try:
        plan = plan_asset_marks(_load_manifest(args.manifest))
        if args.library is None:
            _print_plan(plan, as_json=args.json)
            return 0
        if not plan.marks:
            raise AssetBrowserError(
                "Nenhum mesh do manifesto vira asset; nada a gravar na biblioteca.", code="NOTHING_MARKED",
            )
        target, final = write_catalog_file(args.library, plan.catalogs)
    except AssetBrowserError as exc:
        print(f"Erro [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"catalog_file": str(target), "catalog_count": len(final)}, ensure_ascii=False, indent=2))
    else:
        print(f"Catálogos gravados em {target} ({len(final)} no total). Marque os assets no Blender com asset_browser_bpy.mark_assets().")
    return 0


__all__ = [
    "AssetBrowserError", "AssetMark", "CATALOG_FILE_NAME", "CATALOG_FILE_VERSION", "CATALOG_NAMESPACE",
    "CatalogEntry", "MarkPlan", "NON_ASSET_KINDS", "ROOT_CATALOG", "SkippedMesh", "ancestors_inclusive",
    "build_catalogs", "catalog_path_for", "catalog_uuid", "main", "merge_catalogs", "parse_catalog_file",
    "plan_asset_marks", "plan_to_dict", "render_catalog_file", "write_catalog_file",
]


if __name__ == "__main__":
    raise SystemExit(main())
