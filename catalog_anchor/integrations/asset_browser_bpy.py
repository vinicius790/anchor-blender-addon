"""Aplicação das marcas de asset no Blender (P6-2): ``asset_mark``, catálogo, previews e biblioteca.

Propósito
    Recebe um ``MarkPlan`` de ``asset_browser.plan_asset_marks`` e aplica no Blender real: marca cada
    objeto como asset, grava ``catalog_id``/``catalog_simple_name``/descrição/tags, tenta gerar a miniatura
    (``asset_generate_preview``), grava ``blender_assets.cats.txt`` na biblioteca e, se pedido, grava um
    ``.blend`` de biblioteca só com os assets marcados.

Limites e garantias
    * ``bpy`` entra por parâmetro (``bpy_module``), como em ``application/temp_copy_export``; o módulo
      importa ``bpy`` só quando o chamador o fornece, então pode ser testado com um falso ``bpy``.
    * Marcar é metadado de asset: não altera transformações, malhas, materiais, seleção nem o objeto ativo.
    * Objetos linkados de outras bibliotecas e overrides não podem ser marcados pelo Blender; são listados
      em ``MarkResult.linked`` em vez de falharem a operação inteira.
    * Miniaturas dependem de render/GPU: uma falha ou uma imagem vazia é registrada por objeto
      (``MarkResult.previews``), nunca aborta a marcação.
    * ``write_asset_library`` recusa gravar sobre o ``.blend`` aberto (evita sobrescrever a cena do usuário).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .asset_browser import AssetBrowserError, MarkPlan, write_catalog_file

#: Estados possíveis em ``MarkResult.previews``.
PREVIEW_GENERATED = "generated"
PREVIEW_EMPTY = "empty"
PREVIEW_SKIPPED = "skipped"


@dataclass(frozen=True)
class MarkResult:
    """Resultado da aplicação de um ``MarkPlan`` no Blender.

    Attributes:
        marked: Objetos marcados (ou já marcados e atualizados) nesta execução.
        missing: Objetos do plano que não existem na sessão.
        linked: Objetos linkados/overrides que não podem ser marcados.
        previews: Estado da miniatura por objeto marcado (``generated``, ``empty``, ``skipped`` ou ``error: ...``).
        catalog_file: Caminho do ``blender_assets.cats.txt`` gravado, ou ``None``.
        catalog_count: Quantidade de catálogos existentes no arquivo gravado.
    """

    marked: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    linked: tuple[str, ...] = ()
    previews: Mapping[str, str] = field(default_factory=dict)
    catalog_file: Path | None = None
    catalog_count: int = 0


def _is_linked(obj: Any) -> bool:
    return getattr(obj, "library", None) is not None or getattr(obj, "override_library", None) is not None


def _generate_preview(obj: Any) -> str:
    try:
        obj.asset_generate_preview()
    except Exception as exc:  # render/GPU indisponível em sessão headless: registra e segue
        return f"error: {type(exc).__name__}: {exc}"
    preview = getattr(obj, "preview", None)
    if preview is None:
        return PREVIEW_EMPTY
    width, height = (int(value) for value in preview.image_size)
    if width <= 0 or height <= 0:
        return PREVIEW_EMPTY
    pixels = preview.image_pixels_float
    return PREVIEW_GENERATED if any(value != 0.0 for value in pixels) else PREVIEW_EMPTY


def _apply_metadata(data: Any, mark: Any) -> None:
    # ``catalog_simple_name`` é somente leitura no Blender 5.3: o nome vem do arquivo de catálogos
    # pelo ``catalog_id`` gravado aqui.
    data.catalog_id = mark.catalog_uuid
    data.description = mark.description
    existing = {tag.name for tag in data.tags}
    for tag in mark.tags:
        if tag not in existing:
            data.tags.new(tag)


def mark_assets(
    bpy_module: Any,
    plan: MarkPlan,
    *,
    library_dir: str | Path | None = None,
    generate_previews: bool = True,
) -> MarkResult:
    """Marca os objetos do plano como assets e grava o catálogo na biblioteca.

    Args:
        bpy_module: Módulo ``bpy`` (ou falso equivalente nos testes).
        plan: Plano de ``asset_browser.plan_asset_marks``.
        library_dir: Raiz da biblioteca de assets; se ``None``, só as marcas são aplicadas na sessão.
        generate_previews: Tenta ``asset_generate_preview`` em cada objeto marcado.

    Returns:
        Resultado com objetos marcados, ausentes, linkados e estado das miniaturas.

    Raises:
        AssetBrowserError: Erro de escrita/conflito do catálogo (código em ``code``).
    """
    objects = bpy_module.data.objects
    marked: list[str] = []
    missing: list[str] = []
    linked: list[str] = []
    previews: dict[str, str] = {}
    for mark in plan.marks:
        obj = objects.get(mark.object_name)
        if obj is None:
            missing.append(mark.object_name)
            continue
        if _is_linked(obj):
            linked.append(mark.object_name)
            continue
        if obj.asset_data is None:
            obj.asset_mark()
        _apply_metadata(obj.asset_data, mark)
        marked.append(mark.object_name)
        previews[mark.object_name] = _generate_preview(obj) if generate_previews else PREVIEW_SKIPPED

    catalog_file: Path | None = None
    catalog_count = 0
    if library_dir is not None and marked:
        catalog_file, final = write_catalog_file(library_dir, plan.catalogs)
        catalog_count = len(final)
    return MarkResult(
        marked=tuple(marked),
        missing=tuple(missing),
        linked=tuple(linked),
        previews=previews,
        catalog_file=catalog_file,
        catalog_count=catalog_count,
    )


def write_asset_library(bpy_module: Any, object_names: Iterable[str], destination: str | Path) -> Path:
    """Grava um ``.blend`` de biblioteca só com os objetos marcados como asset.

    A cena aberta não é alterada. Os datablocks são gravados com ``fake_user`` para sobreviver a um
    salvamento posterior, já que assets sem usuário seriam descartados.

    Raises:
        AssetBrowserError: Nenhum asset marcado entre os nomes, ou destino igual ao ``.blend`` aberto.
    """
    objects = bpy_module.data.objects
    selected = set()
    for name in object_names:
        obj = objects.get(name)
        if obj is not None and obj.asset_data is not None and not _is_linked(obj):
            selected.add(obj)
    if not selected:
        raise AssetBrowserError("Nenhum objeto marcado como asset para gravar na biblioteca.", code="NOTHING_MARKED")
    target = Path(destination)
    open_path = getattr(bpy_module.data, "filepath", "") or ""
    if open_path and Path(open_path).resolve() == target.resolve():
        raise AssetBrowserError(
            "O destino da biblioteca é o próprio .blend aberto; escolha outro arquivo para não sobrescrever a cena.",
            code="LIBRARY_IS_OPEN_FILE",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    bpy_module.data.libraries.write(str(target), selected, fake_user=True)
    return target


__all__ = [
    "MarkResult", "PREVIEW_EMPTY", "PREVIEW_GENERATED", "PREVIEW_SKIPPED",
    "mark_assets", "write_asset_library",
]
