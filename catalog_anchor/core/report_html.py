"""Relatório documental HTML autônomo gerado a partir do manifesto Catalog Anchor (P4-8).

Propósito
    Converte um manifesto de exportação (v3 ou v3.x; v1/v2 são migrados em memória) e,
    opcionalmente, um relatório de validação em **um único documento HTML** legível por
    pessoas: resumo do asset, issues agrupadas por severidade, BOM (lista de materiais e
    texturas), inventário de malhas, arquivos publicados com SHA-256 e nível de verificação.
    ``build_report_model`` expõe os mesmos dados como dataclasses imutáveis para outros
    consumidores (visualizador de relatório, exportações futuras).

Garantias
    * **Autônomo:** nenhum recurso externo (fontes, imagens, scripts ou CSS remotos). Uma
      Content-Security-Policy por hash libera somente o ``<style>`` embutido e bloqueia rede,
      scripts, formulários e ``<base>``.
    * **Seguro:** todo texto vindo do manifesto/relatório é escapado; caracteres de controle e
      surrogates isolados são neutralizados; caminhos absolutos de texturas são reduzidos ao
      nome do arquivo por padrão (``redact_paths``) para não expor a estrutura de diretórios.
    * **Determinístico:** a mesma entrada produz os mesmos bytes; nenhuma data é inserida
      salvo ``HtmlReportOptions.generated_at``.
    * **Acessível:** ``lang`` correto, link de salto, sumário navegável, tabelas com
      ``caption`` e ``scope``, severidade sempre escrita (nunca só cor), foco visível,
      suporte a ``forced-colors`` e contraste adequado nos temas claro e escuro.
    * **Imprimível:** CSS de impressão (tema claro forçado, cabeçalhos de tabela repetidos,
      linhas sem quebra); "Imprimir → Salvar como PDF" produz a versão PDF documental.

Limites
    * Não importa ``bpy`` e não lê arquivos além dos indicados explicitamente na CLI.
    * Mensagens das issues são exibidas como produzidas pelas regras (pt-BR); apenas os
      rótulos do documento são localizados (``pt_BR``/``en_US``).
    * Tabelas com mais de ``max_rows`` linhas são truncadas com aviso explícito.

CLI::

    python -B -m catalog_anchor.core.report_html asset.godot.catalog.json -o asset.html \
        [--validation CatalogAnchor_LastExport.json] [--locale en_US] [--theme dark] [--json]

Códigos de saída: ``0`` sucesso; ``1`` relatório gerado, mas a validação contém erros e
``--fail-on-errors`` foi pedido; ``2`` uso incorreto; ``3`` entrada ilegível ou inválida;
``4`` falha ao gravar a saída.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import logging
import math
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .paths import confined_output_path
from .report import InvalidIssueError, Issue, IssueLevel, ReportFormatError, ValidationReport

LOGGER = logging.getLogger(__name__)

#: Locais com rótulos completos no documento.
SUPPORTED_LOCALES: Final[tuple[str, ...]] = ("pt_BR", "en_US")
#: Local padrão do documento (idioma do projeto).
DEFAULT_LOCALE: Final[str] = "pt_BR"
#: Temas aceitos: ``auto`` segue ``prefers-color-scheme``.
THEMES: Final[tuple[str, ...]] = ("auto", "light", "dark")
#: Limite padrão de linhas por tabela antes de truncar.
DEFAULT_MAX_ROWS: Final[int] = 5000
#: Tamanho máximo aceito para título e ``generated_at``.
MAX_TITLE_LENGTH: Final[int] = 300
MAX_GENERATED_AT_LENGTH: Final[int] = 64
#: Tamanho máximo de um arquivo JSON lido pela CLI.
MAX_INPUT_BYTES: Final[int] = 64 * 1024 * 1024
#: Extensões aceitas para o arquivo de saída.
HTML_SUFFIXES: Final[frozenset[str]] = frozenset({".html", ".htm"})

EXIT_OK: Final[int] = 0
EXIT_VALIDATION_ERRORS: Final[int] = 1
EXIT_USAGE: Final[int] = 2
EXIT_INPUT_ERROR: Final[int] = 3
EXIT_OUTPUT_ERROR: Final[int] = 4

_SCHEMA_RE: Final = re.compile(r"catalog_anchor\.export_manifest/v(?P<major>\d+)(?:\.(?P<minor>\d+))?")
_SHA256_RE: Final = re.compile(r"[0-9a-f]{64}")
_CONTROL_RE: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WINDOWS_ABSOLUTE_RE: Final = re.compile(r"^[A-Za-z]:[\\/]")
_DASH: Final[str] = "—"
_KNOWN_MATERIAL_VALUES: Final[tuple[str, ...]] = (
    "base_color", "metallic", "roughness", "alpha", "emission_color", "emission_strength", "normal_strength",
)
_LEVEL_ORDER: Final[tuple[IssueLevel, ...]] = (IssueLevel.ERROR, IssueLevel.WARNING, IssueLevel.INFO)


class HtmlReportError(ReportFormatError):
    """Entrada inválida para o relatório HTML (manifesto, validação ou opções).

    Herda de :class:`~catalog_anchor.core.report.ReportFormatError` para que chamadores que já
    tratam relatórios malformados também tratem esta falha.
    """


class HtmlReportWriteError(OSError):
    """Falha ao gravar o arquivo HTML (permissão, disco cheio, destino inválido)."""


# --------------------------------------------------------------------------- rótulos

_LABELS: Final[dict[str, dict[str, str]]] = {
    "doc_title": {"pt_BR": "Relatório Catalog Anchor", "en_US": "Catalog Anchor Report"},
    "doc_title_asset": {"pt_BR": "Relatório Catalog Anchor — {name}", "en_US": "Catalog Anchor Report — {name}"},
    "subtitle": {
        "pt_BR": "Relatório documental de validação e exportação",
        "en_US": "Validation and export documentation report",
    },
    "skip_link": {"pt_BR": "Pular para o conteúdo", "en_US": "Skip to content"},
    "toc": {"pt_BR": "Sumário", "en_US": "Contents"},
    "section_summary": {"pt_BR": "Resumo", "en_US": "Summary"},
    "section_issues": {"pt_BR": "Issues por severidade", "en_US": "Issues by severity"},
    "section_codes": {"pt_BR": "Ocorrências por código", "en_US": "Occurrences by code"},
    "section_materials": {"pt_BR": "BOM de materiais", "en_US": "Material BOM"},
    "section_textures": {"pt_BR": "BOM de texturas", "en_US": "Texture BOM"},
    "section_meshes": {"pt_BR": "Malhas", "en_US": "Meshes"},
    "section_files": {"pt_BR": "Arquivos publicados", "en_US": "Published files"},
    "section_verification": {"pt_BR": "Verificação", "en_US": "Verification"},
    "section_coordinates": {"pt_BR": "Sistema de coordenadas", "en_US": "Coordinate system"},
    "section_export": {"pt_BR": "Exportação", "en_US": "Export"},
    "section_options": {"pt_BR": "Opções de exportação", "en_US": "Export options"},
    "section_profile_notes": {"pt_BR": "Notas do perfil", "en_US": "Profile notes"},
    "verdict": {"pt_BR": "Resultado", "en_US": "Result"},
    "verdict_passed": {"pt_BR": "Aprovado", "en_US": "Passed"},
    "verdict_warnings": {"pt_BR": "Aprovado com avisos", "en_US": "Passed with warnings"},
    "verdict_failed": {"pt_BR": "Reprovado", "en_US": "Failed"},
    "verdict_not_validated": {"pt_BR": "Sem relatório de validação", "en_US": "No validation report"},
    "level_error": {"pt_BR": "Erro", "en_US": "Error"},
    "level_warning": {"pt_BR": "Aviso", "en_US": "Warning"},
    "level_info": {"pt_BR": "Informação", "en_US": "Info"},
    "levels_error": {"pt_BR": "Erros", "en_US": "Errors"},
    "levels_warning": {"pt_BR": "Avisos", "en_US": "Warnings"},
    "levels_info": {"pt_BR": "Informações", "en_US": "Information"},
    "col_severity": {"pt_BR": "Severidade", "en_US": "Severity"},
    "col_code": {"pt_BR": "Código", "en_US": "Code"},
    "col_path": {"pt_BR": "Objeto/caminho", "en_US": "Object/path"},
    "col_message": {"pt_BR": "Mensagem", "en_US": "Message"},
    "col_count": {"pt_BR": "Ocorrências", "en_US": "Occurrences"},
    "no_issues": {"pt_BR": "Nenhuma issue registrada.", "en_US": "No issues recorded."},
    "no_level_issues": {"pt_BR": "Nenhuma issue neste nível.", "en_US": "No issues at this level."},
    "no_validation": {
        "pt_BR": "Nenhum relatório de validação foi fornecido; as issues não estão disponíveis neste documento.",
        "en_US": "No validation report was provided; issues are not available in this document.",
    },
    "issue_messages_note": {
        "pt_BR": "As mensagens das issues são reproduzidas como emitidas pelas regras.",
        "en_US": "Issue messages are reproduced exactly as emitted by the rules (pt-BR).",
    },
    "checked_objects": {"pt_BR": "Objetos verificados", "en_US": "Objects checked"},
    "col_material": {"pt_BR": "Material", "en_US": "Material"},
    "col_used_by": {"pt_BR": "Usado por", "en_US": "Used by"},
    "col_base_color": {"pt_BR": "Cor base", "en_US": "Base color"},
    "col_metallic": {"pt_BR": "Metálico", "en_US": "Metallic"},
    "col_roughness": {"pt_BR": "Rugosidade", "en_US": "Roughness"},
    "col_alpha": {"pt_BR": "Alfa", "en_US": "Alpha"},
    "col_emission": {"pt_BR": "Emissão", "en_US": "Emission"},
    "col_normal_strength": {"pt_BR": "Força da normal", "en_US": "Normal strength"},
    "col_textures": {"pt_BR": "Texturas", "en_US": "Textures"},
    "col_evaluation": {"pt_BR": "Avaliação", "en_US": "Evaluation"},
    "col_warnings": {"pt_BR": "Avisos", "en_US": "Warnings"},
    "col_other_values": {"pt_BR": "Outros valores", "en_US": "Other values"},
    "viewport_color": {"pt_BR": "cor do viewport", "en_US": "viewport color"},
    "evaluation_constant": {"pt_BR": "Constante", "en_US": "Constant"},
    "evaluation_not_evaluated": {"pt_BR": "Não avaliado", "en_US": "Not evaluated"},
    "evaluation_unknown": {"pt_BR": "Não informado", "en_US": "Not reported"},
    "col_texture": {"pt_BR": "Textura", "en_US": "Texture"},
    "col_image": {"pt_BR": "Imagem", "en_US": "Image"},
    "col_file": {"pt_BR": "Arquivo", "en_US": "File"},
    "col_color_space": {"pt_BR": "Espaço de cor", "en_US": "Color space"},
    "col_origin": {"pt_BR": "Origem", "en_US": "Source"},
    "col_exists": {"pt_BR": "Arquivo existe", "en_US": "File exists"},
    "col_materials": {"pt_BR": "Materiais", "en_US": "Materials"},
    "col_resolution": {"pt_BR": "Resolução", "en_US": "Resolution"},
    "origin_packed": {"pt_BR": "Empacotada no .blend", "en_US": "Packed in .blend"},
    "origin_generated": {"pt_BR": "Gerada", "en_US": "Generated"},
    "origin_udim": {"pt_BR": "UDIM (tiles)", "en_US": "UDIM (tiles)"},
    "origin_external": {"pt_BR": "Arquivo externo", "en_US": "External file"},
    "yes": {"pt_BR": "Sim", "en_US": "Yes"},
    "no": {"pt_BR": "Não", "en_US": "No"},
    "unknown": {"pt_BR": "Desconhecido", "en_US": "Unknown"},
    "col_mesh": {"pt_BR": "Malha", "en_US": "Mesh"},
    "col_kind": {"pt_BR": "Tipo", "en_US": "Kind"},
    "col_lod": {"pt_BR": "LOD", "en_US": "LOD"},
    "col_triangles": {"pt_BR": "Triângulos", "en_US": "Triangles"},
    "col_vertices": {"pt_BR": "Vértices", "en_US": "Vertices"},
    "col_dimensions": {"pt_BR": "Dimensões (m)", "en_US": "Dimensions (m)"},
    "col_file_path": {"pt_BR": "Caminho", "en_US": "Path"},
    "col_format": {"pt_BR": "Formato", "en_US": "Format"},
    "col_size": {"pt_BR": "Tamanho", "en_US": "Size"},
    "col_sha256": {"pt_BR": "SHA-256", "en_US": "SHA-256"},
    "total": {"pt_BR": "Total", "en_US": "Total"},
    "hash_invalid": {"pt_BR": "hash ausente ou inválido", "en_US": "missing or invalid hash"},
    "no_materials": {"pt_BR": "Nenhum material registrado no manifesto.", "en_US": "No materials recorded in the manifest."},
    "no_textures": {"pt_BR": "Nenhuma textura registrada no manifesto.", "en_US": "No textures recorded in the manifest."},
    "no_meshes": {"pt_BR": "Nenhuma malha registrada no manifesto.", "en_US": "No meshes recorded in the manifest."},
    "no_files": {
        "pt_BR": "Nenhum arquivo publicado (exportação não concluída ou apenas preparada).",
        "en_US": "No published files (export not completed or only prepared).",
    },
    "no_manifest": {
        "pt_BR": "Nenhum manifesto foi fornecido: o documento contém somente a validação.",
        "en_US": "No manifest was provided: this document only contains the validation.",
    },
    "truncated": {
        "pt_BR": "Exibindo {shown} de {total} linhas; {omitted} omitidas.",
        "en_US": "Showing {shown} of {total} rows; {omitted} omitted.",
    },
    "field_name": {"pt_BR": "Asset", "en_US": "Asset"},
    "field_id": {"pt_BR": "ID do asset", "en_US": "Asset ID"},
    "field_source_blend": {"pt_BR": ".blend de origem", "en_US": "Source .blend"},
    "field_source_scene": {"pt_BR": "Cena de origem", "en_US": "Source scene"},
    "field_target": {"pt_BR": "Destino", "en_US": "Target"},
    "field_profile": {"pt_BR": "Perfil", "en_US": "Profile"},
    "field_profile_label": {"pt_BR": "Nome do perfil", "en_US": "Profile name"},
    "field_format": {"pt_BR": "Formato", "en_US": "Format"},
    "field_status": {"pt_BR": "Status da exportação", "en_US": "Export status"},
    "field_addon_version": {"pt_BR": "Versão do add-on", "en_US": "Add-on version"},
    "field_blender_version": {"pt_BR": "Versão do Blender", "en_US": "Blender version"},
    "field_schema": {"pt_BR": "Schema do manifesto", "en_US": "Manifest schema"},
    "field_unit_system": {"pt_BR": "Sistema de unidades", "en_US": "Unit system"},
    "field_unit_scale": {"pt_BR": "Escala da unidade", "en_US": "Unit scale"},
    "field_unit_name": {"pt_BR": "Unidade do perfil", "en_US": "Profile unit"},
    "field_scene_forward_axis": {"pt_BR": "Eixo frontal da cena", "en_US": "Scene forward axis"},
    "field_scene_up_axis": {"pt_BR": "Eixo vertical da cena", "en_US": "Scene up axis"},
    "field_target_forward_axis": {"pt_BR": "Eixo frontal do destino", "en_US": "Target forward axis"},
    "field_target_up_axis": {"pt_BR": "Eixo vertical do destino", "en_US": "Target up axis"},
    "field_file_forward_axis": {"pt_BR": "Eixo frontal do arquivo", "en_US": "File forward axis"},
    "field_file_up_axis": {"pt_BR": "Eixo vertical do arquivo", "en_US": "File up axis"},
    "field_file_handedness": {"pt_BR": "Lateralidade do arquivo", "en_US": "File handedness"},
    "field_file_units": {"pt_BR": "Unidade do arquivo", "en_US": "File units"},
    "field_level": {"pt_BR": "Nível", "en_US": "Level"},
    "field_external_validator": {"pt_BR": "Validador externo", "en_US": "External validator"},
    "field_khronos_validated": {"pt_BR": "Validado pelo Khronos glTF Validator", "en_US": "Khronos glTF Validator passed"},
    "field_engine_import_verified": {"pt_BR": "Importação em engine verificada", "en_US": "Engine import verified"},
    "field_kind": {"pt_BR": "Tipo", "en_US": "Kind"},
    "field_tool": {"pt_BR": "Ferramenta", "en_US": "Tool"},
    "field_version": {"pt_BR": "Versão", "en_US": "Version"},
    "field_passed": {"pt_BR": "Aprovado", "en_US": "Passed"},
    "field_details": {"pt_BR": "Detalhes", "en_US": "Details"},
    "status_prepared": {"pt_BR": "Preparado", "en_US": "Prepared"},
    "status_verified": {"pt_BR": "Verificado", "en_US": "Verified"},
    "status_failed": {"pt_BR": "Falhou", "en_US": "Failed"},
    "verification_not_exported": {"pt_BR": "Não exportado", "en_US": "Not exported"},
    "verification_local_structural": {"pt_BR": "Estrutural local", "en_US": "Local structural"},
    "verification_external_specification": {"pt_BR": "Especificação externa", "en_US": "External specification"},
    "verification_not_run": {"pt_BR": "não executado", "en_US": "not run"},
    "verification_note": {
        "pt_BR": "“Estrutural local” confirma tamanho, SHA-256 e estrutura dos arquivos gerados; não equivale à validação Khronos nem à importação em engine.",
        "en_US": "“Local structural” confirms size, SHA-256 and structure of the generated files; it is not equivalent to Khronos validation or engine import.",
    },
    "no_verification": {"pt_BR": "O manifesto não registra verificação.", "en_US": "The manifest records no verification."},
    "stat_meshes": {"pt_BR": "Malhas", "en_US": "Meshes"},
    "stat_triangles": {"pt_BR": "Triângulos", "en_US": "Triangles"},
    "stat_materials": {"pt_BR": "Materiais", "en_US": "Materials"},
    "stat_textures": {"pt_BR": "Texturas", "en_US": "Textures"},
    "stat_files": {"pt_BR": "Arquivos", "en_US": "Files"},
    "stat_size": {"pt_BR": "Tamanho total", "en_US": "Total size"},
    "stat_errors": {"pt_BR": "Erros", "en_US": "Errors"},
    "stat_warnings": {"pt_BR": "Avisos", "en_US": "Warnings"},
    "footer_generated_by": {
        "pt_BR": "Gerado pelo Catalog Anchor a partir de {schema}.",
        "en_US": "Generated by Catalog Anchor from {schema}.",
    },
    "footer_generated_at": {"pt_BR": "Gerado em {when}.", "en_US": "Generated at {when}."},
    "footer_print_hint": {
        "pt_BR": "Para obter um PDF, use Imprimir → Salvar como PDF.",
        "en_US": "To obtain a PDF, use Print → Save as PDF.",
    },
    "validation_only": {"pt_BR": "validação sem manifesto", "en_US": "validation without manifest"},
}

_FIELD_LABEL_KEYS: Final[dict[str, str]] = {
    key: f"field_{key}" for key in (
        "name", "id", "source_blend", "source_scene", "target", "profile", "format", "status",
        "addon_version", "blender_version", "schema", "unit_system", "unit_scale", "unit_name",
        "scene_forward_axis", "scene_up_axis", "target_forward_axis", "target_up_axis",
        "file_forward_axis", "file_up_axis", "file_handedness", "file_units", "level",
        "external_validator", "khronos_validated", "engine_import_verified", "kind", "tool",
        "version", "passed", "details",
    )
}


# --------------------------------------------------------------------------- opções e modelo

def normalize_report_locale(value: str) -> str:
    """Normaliza um identificador de local para ``pt_BR`` ou ``en_US``.

    Aceita variantes comuns (``pt-BR``, ``pt``, ``pt_PT``, ``EN``, ``en-GB``).

    Args:
        value: Identificador informado pelo usuário.

    Returns:
        Um dos valores de :data:`SUPPORTED_LOCALES`.

    Raises:
        HtmlReportError: Valor vazio, não textual ou de idioma sem rótulos.
    """
    if not isinstance(value, str) or not value.strip():
        raise HtmlReportError(f"Idioma do relatório inválido: {value!r}; use um de {', '.join(SUPPORTED_LOCALES)}.")
    normalized = value.strip().replace("-", "_")
    for locale in SUPPORTED_LOCALES:
        if normalized.casefold() == locale.casefold():
            return locale
    language = normalized.split("_", 1)[0].casefold()
    for locale in SUPPORTED_LOCALES:
        if locale.split("_", 1)[0].casefold() == language:
            return locale
    raise HtmlReportError(
        f"Idioma do relatório não suportado: {value!r}; use um de {', '.join(SUPPORTED_LOCALES)}."
    )


@dataclass(frozen=True)
class HtmlReportOptions:
    """Opções de apresentação do documento.

    Attributes:
        locale: Idioma dos rótulos (``pt_BR``/``en_US``; variantes são normalizadas).
        theme: ``auto`` (segue o sistema), ``light`` ou ``dark``. A impressão é sempre clara.
        title: Título explícito; padrão ``Relatório Catalog Anchor — <asset>``.
        generated_at: Carimbo textual exibido no rodapé (ex.: ISO-8601). Omitido por padrão
            para manter a saída determinística.
        include_meshes: Inclui o inventário de malhas.
        redact_paths: Reduz caminhos absolutos de texturas ao nome do arquivo.
        max_rows: Máximo de linhas por tabela antes de truncar (>= 1).

    Raises:
        HtmlReportError: Algum campo fora do contrato.
    """

    locale: str = DEFAULT_LOCALE
    theme: str = "auto"
    title: str | None = None
    generated_at: str | None = None
    include_meshes: bool = True
    redact_paths: bool = True
    max_rows: int = DEFAULT_MAX_ROWS

    def __post_init__(self) -> None:
        object.__setattr__(self, "locale", normalize_report_locale(self.locale))
        if self.theme not in THEMES:
            raise HtmlReportError(f"Tema inválido: {self.theme!r}; use um de {', '.join(THEMES)}.")
        if self.title is not None:
            if not isinstance(self.title, str) or not self.title.strip():
                raise HtmlReportError("O título do relatório deve ser um texto não vazio ou None.")
            if len(self.title) > MAX_TITLE_LENGTH:
                raise HtmlReportError(f"O título do relatório excede {MAX_TITLE_LENGTH} caracteres.")
            object.__setattr__(self, "title", self.title.strip())
        if self.generated_at is not None:
            if not isinstance(self.generated_at, str) or not self.generated_at.strip():
                raise HtmlReportError("generated_at deve ser um texto não vazio ou None.")
            if len(self.generated_at) > MAX_GENERATED_AT_LENGTH:
                raise HtmlReportError(f"generated_at excede {MAX_GENERATED_AT_LENGTH} caracteres.")
        if isinstance(self.max_rows, bool) or not isinstance(self.max_rows, int) or self.max_rows < 1:
            raise HtmlReportError(f"max_rows deve ser um inteiro >= 1; recebido: {self.max_rows!r}.")
        for name in ("include_meshes", "redact_paths"):
            if not isinstance(getattr(self, name), bool):
                raise HtmlReportError(f"{name} deve ser booleano.")


@dataclass(frozen=True)
class IssueRow:
    """Issue normalizada para exibição."""

    level: IssueLevel
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class MaterialBomRow:
    """Linha do BOM de materiais (manifesto v3 ``principled_pbr`` ou v3.1 ``values``).

    Cores são RGBA lineares (espaço de cena do Blender); a exibição converte para sRGB.
    ``base_color_source`` vale ``"values"``, ``"viewport"`` (fallback de ``diffuse_color``)
    ou ``None`` quando não há cor.
    """

    name: str
    used_by: tuple[str, ...] = ()
    base_color: tuple[float, float, float, float] | None = None
    base_color_source: str | None = None
    metallic: float | None = None
    roughness: float | None = None
    alpha: float | None = None
    emission_color: tuple[float, float, float, float] | None = None
    emission_strength: float | None = None
    normal_strength: float | None = None
    textures: tuple[str, ...] = ()
    evaluation: str | None = None
    warnings: tuple[str, ...] = ()
    extra_values: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True)
class TextureBomRow:
    """Linha do BOM de texturas.

    ``origin`` vale ``packed``, ``generated``, ``udim`` ou ``external``.
    """

    name: str
    image_name: str = ""
    path_hint: str = ""
    origin: str = "external"
    file_exists: bool | None = None
    color_space: str = ""
    materials: tuple[str, ...] = ()
    resolution: tuple[int, int] | None = None


@dataclass(frozen=True)
class MeshRow:
    """Linha do inventário de malhas."""

    name: str
    kind: str = ""
    lod_index: int | None = None
    triangle_count: int | None = None
    vertex_count: int | None = None
    materials: tuple[str, ...] = ()
    dimensions: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class FileRow:
    """Arquivo publicado registrado em ``export.output_files``."""

    path: str
    format: str = ""
    size_bytes: int | None = None
    sha256: str | None = None

    @property
    def hash_valid(self) -> bool:
        """``True`` quando ``sha256`` tem 64 dígitos hexadecimais minúsculos."""
        return isinstance(self.sha256, str) and _SHA256_RE.fullmatch(self.sha256) is not None


@dataclass(frozen=True)
class ReportModel:
    """Dados do relatório já normalizados, independentes de idioma e de HTML.

    Attributes:
        has_manifest: Indica se um manifesto foi fornecido.
        schema: Identificador do schema de origem (antes de migração).
        asset: Pares ``(campo, valor)`` do bloco ``asset``.
        export: Pares do bloco ``export`` (exceto opções, arquivos e verificação).
        export_options: Pares de ``export.options``.
        coordinate_system: Pares de ``coordinate_system``.
        verification: Pares de ``export.verification`` (+ indicadores de alto nível v3.1).
        profile_label: Rótulo legível do perfil (``profile_info.label``).
        profile_notes: Notas do perfil.
        materials/textures/meshes/files: Linhas das tabelas.
        validation_provided: Se um relatório de validação foi fornecido.
        checked: Objetos verificados pela validação.
        issues: Issues normalizadas e ordenadas (severidade, código, caminho, mensagem).
    """

    has_manifest: bool
    schema: str = ""
    asset: tuple[tuple[str, Any], ...] = ()
    export: tuple[tuple[str, Any], ...] = ()
    export_options: tuple[tuple[str, Any], ...] = ()
    coordinate_system: tuple[tuple[str, Any], ...] = ()
    verification: tuple[tuple[str, Any], ...] = ()
    profile_label: str = ""
    profile_notes: tuple[str, ...] = ()
    materials: tuple[MaterialBomRow, ...] = ()
    textures: tuple[TextureBomRow, ...] = ()
    meshes: tuple[MeshRow, ...] = ()
    files: tuple[FileRow, ...] = ()
    validation_provided: bool = False
    checked: int | None = None
    issues: tuple[IssueRow, ...] = ()

    def issues_at(self, level: IssueLevel) -> tuple[IssueRow, ...]:
        """Issues de um nível, preservando a ordem do modelo."""
        return tuple(issue for issue in self.issues if issue.level is level)

    @property
    def error_count(self) -> int:
        """Quantidade de erros."""
        return len(self.issues_at(IssueLevel.ERROR))

    @property
    def warning_count(self) -> int:
        """Quantidade de avisos."""
        return len(self.issues_at(IssueLevel.WARNING))

    @property
    def info_count(self) -> int:
        """Quantidade de informações."""
        return len(self.issues_at(IssueLevel.INFO))

    @property
    def total_bytes(self) -> int:
        """Soma dos tamanhos conhecidos dos arquivos publicados."""
        return sum(item.size_bytes for item in self.files if item.size_bytes is not None)

    @property
    def total_triangles(self) -> int | None:
        """Soma dos triângulos conhecidos; ``None`` se nenhuma malha informa contagem."""
        counts = [item.triangle_count for item in self.meshes if item.triangle_count is not None]
        return sum(counts) if counts else None

    @property
    def code_counts(self) -> tuple[tuple[IssueLevel, str, int], ...]:
        """Ocorrências por ``(nível, código)``: severidade, contagem decrescente, código."""
        counter = Counter((issue.level, issue.code) for issue in self.issues)
        return tuple(
            (level, code, count)
            for (level, code), count in sorted(counter.items(), key=lambda item: (item[0][0].rank, -item[1], item[0][1]))
        )

    @property
    def export_status(self) -> str:
        """Valor de ``export.status`` ou ``""``."""
        return str(dict(self.export).get("status") or "")

    @property
    def verdict(self) -> str:
        """``failed``, ``warnings``, ``passed`` ou ``not_validated``."""
        if self.error_count or self.export_status == "failed":
            return "failed"
        if not self.validation_provided:
            return "not_validated"
        return "warnings" if self.warning_count else "passed"


# --------------------------------------------------------------------------- normalização de entrada

def _where(path: str) -> str:
    return path or "manifesto"


def _as_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise HtmlReportError(f"{_where(path)} deve ser um objeto JSON; recebido: {type(value).__name__}.")
    return value


def _as_sequence(value: Any, path: str) -> Sequence[Any]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise HtmlReportError(f"{_where(path)} deve ser uma lista JSON; recebido: {type(value).__name__}.")
    return value


def _mapping_items(value: Any, path: str) -> list[Mapping[str, Any]]:
    items = []
    for index, item in enumerate(_as_sequence(value, path)):
        if not isinstance(item, Mapping):
            raise HtmlReportError(f"{path}[{index}] deve ser um objeto JSON; recebido: {type(item).__name__}.")
        items.append(item)
    return items


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number(value: Any) -> float | None:
    if not _is_number(value):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _bool_or_none(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _color(value: Any) -> tuple[float, float, float, float] | None:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) not in (3, 4):
        return None
    components = [_number(item) for item in value]
    if any(item is None for item in components):
        return None
    if len(components) == 3:
        components.append(1.0)
    red, green, blue, alpha = (float(item) for item in components)  # type: ignore[arg-type]
    return (red, green, blue, alpha)


def _vec3(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 3:
        return None
    components = [_number(item) for item in value]
    if any(item is None for item in components):
        return None
    x, y, z = (float(item) for item in components)  # type: ignore[arg-type]
    return (x, y, z)


def _names(value: Any) -> list[str]:
    """Lista de nomes tolerante: textos ou objetos com ``name``/``image_name``."""
    if value is None or isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        return [value] if isinstance(value, str) and value else []
    names: list[str] = []
    for item in value:
        if isinstance(item, str):
            if item:
                names.append(item)
        elif isinstance(item, Mapping):
            candidate = item.get("name") or item.get("image_name")
            if isinstance(candidate, str) and candidate:
                names.append(candidate)
    return names


def _warning_texts(value: Any) -> tuple[str, ...]:
    texts: list[str] = []
    if isinstance(value, str):
        return (value,) if value else ()
    for item in _as_sequence(value, "materials[].warnings") if value is not None else ():
        if isinstance(item, Mapping):
            code, message = _text(item.get("code")), _text(item.get("message"))
            texts.append(f"{code}: {message}" if code and message else code or message or json.dumps(dict(item), sort_keys=True, default=str))
        elif item is not None:
            texts.append(_text(item))
    return tuple(text for text in texts if text)


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple((str(key), _freeze(value[key])) for key in sorted(value, key=str))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _normalize_manifest(manifest: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    """Valida o schema e migra v1/v2 em memória; retorna ``(schema_original, manifesto)``."""
    if not isinstance(manifest, Mapping):
        raise HtmlReportError(f"O manifesto deve ser um objeto JSON; recebido: {type(manifest).__name__}.")
    schema = manifest.get("schema")
    if not isinstance(schema, str):
        raise HtmlReportError(
            "O manifesto não tem o campo 'schema'; forneça um arquivo *.catalog.json gerado pelo Catalog Anchor."
        )
    match = _SCHEMA_RE.fullmatch(schema)
    if match is None:
        raise HtmlReportError(f"Schema de manifesto desconhecido: {schema!r}; esperado catalog_anchor.export_manifest/vN.")
    major = int(match.group("major"))
    if major in (1, 2):
        from .migrations import migrate_manifest_to_latest

        try:
            migrated = migrate_manifest_to_latest(dict(manifest))
        except (ValueError, KeyError, TypeError) as exc:
            raise HtmlReportError(f"Não foi possível migrar o manifesto {schema}: {exc}") from exc
        LOGGER.info("Manifesto %s migrado em memória para %s.", schema, migrated.get("schema"))
        return schema, migrated
    if major != 3:
        raise HtmlReportError(
            f"Schema de manifesto {schema!r} não é suportado por esta versão; atualize o Catalog Anchor."
        )
    return schema, manifest


def _issue_from_loose(data: Any, default_level: IssueLevel, path: str) -> Issue:
    if isinstance(data, Issue):
        return data
    if not isinstance(data, Mapping):
        raise HtmlReportError(f"{path} deve ser um objeto de issue; recebido: {type(data).__name__}.")
    try:
        return Issue(
            data.get("level", default_level),
            data.get("code"),
            _text(data.get("message")),
            _text(data.get("path")),
        )
    except InvalidIssueError as exc:
        raise HtmlReportError(f"{path} inválida: {exc}") from exc


def coerce_validation(value: Any) -> ValidationReport | None:
    """Converte as formas de validação aceitas em :class:`ValidationReport`.

    Formas aceitas: ``ValidationReport``; saída de ``ValidationReport.to_dict`` (ou o payload
    do operador de validação, que a estende); ``ExportResult.to_dict`` (usa
    ``validation_report`` + ``errors``/``warnings``); payload de lote com ``results``; ou
    uma sequência de :class:`Issue`. Issues repetidas são removidas.

    Args:
        value: Validação em uma das formas acima, ou ``None``.

    Returns:
        Relatório normalizado ou ``None`` quando ``value`` é ``None``.

    Raises:
        HtmlReportError: Forma não reconhecida ou issue fora do contrato.
    """
    if value is None:
        return None
    if isinstance(value, ValidationReport):
        report = ValidationReport(issues=list(value.issues), checked=value.checked)
    elif isinstance(value, Mapping):
        report = _validation_from_mapping(value, "validação")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        report = ValidationReport(
            issues=[_issue_from_loose(item, IssueLevel.ERROR, f"validação[{index}]") for index, item in enumerate(value)]
        )
    else:
        raise HtmlReportError(f"Validação em formato não reconhecido: {type(value).__name__}.")
    report.deduplicate()
    return report


def _validation_from_mapping(data: Mapping[str, Any], path: str) -> ValidationReport:
    if "results" in data and "issues" not in data and "validation_report" not in data:
        merged = ValidationReport()
        for index, item in enumerate(_mapping_items(data.get("results"), f"{path}.results")):
            merged = merged.merge(_validation_from_mapping(item, f"{path}.results[{index}]"))
        return merged
    if "validation_report" in data:
        base = _report_from_dict(_as_mapping(data.get("validation_report"), f"{path}.validation_report"), f"{path}.validation_report")
    elif "issues" in data:
        base = _report_from_dict(data, path)
    elif "errors" in data or "warnings" in data:
        base = ValidationReport()
    else:
        raise HtmlReportError(
            f"{path} não contém 'issues', 'validation_report', 'errors' nem 'results'; "
            "forneça a saída de ValidationReport.to_dict ou ExportResult.to_dict."
        )
    extra: list[Issue] = []
    for key, level in (("errors", IssueLevel.ERROR), ("warnings", IssueLevel.WARNING)):
        for index, item in enumerate(_as_sequence(data.get(key), f"{path}.{key}")):
            extra.append(_issue_from_loose(item, level, f"{path}.{key}[{index}]"))
    base.extend(extra)
    return base


def _report_from_dict(data: Mapping[str, Any], path: str) -> ValidationReport:
    try:
        return ValidationReport.from_dict(data)
    except (ReportFormatError, InvalidIssueError) as exc:
        raise HtmlReportError(f"{path} inválida: {exc}") from exc


def _texture_origin(entry: Mapping[str, Any]) -> str:
    if entry.get("packed") is True:
        return "packed"
    if entry.get("generated") is True:
        return "generated"
    if entry.get("tiled") is True:
        return "udim"
    return "external"


def _resolution(entry: Mapping[str, Any]) -> tuple[int, int] | None:
    size = entry.get("size", entry.get("resolution"))
    if isinstance(size, Sequence) and not isinstance(size, (str, bytes)) and len(size) == 2:
        width, height = _int(size[0]), _int(size[1])
    else:
        width, height = _int(entry.get("width")), _int(entry.get("height"))
    if width is None or height is None or width <= 0 or height <= 0:
        return None
    return (width, height)


def _material_row(entry: Mapping[str, Any], index: int, texture_users: Mapping[str, set[str]]) -> MaterialBomRow:
    path = f"materials[{index}]"
    name = _text(entry.get("name"))
    if not name:
        raise HtmlReportError(f"{path}.name deve ser um texto não vazio.")
    raw_values = entry.get("values") if entry.get("values") is not None else entry.get("principled_pbr")
    values = _as_mapping(raw_values, f"{path}.values")
    base_color = _color(values.get("base_color"))
    base_source: str | None = "values" if base_color is not None else None
    if base_color is None:
        base_color = _color(entry.get("diffuse_color"))
        base_source = "viewport" if base_color is not None else None
    textures = set(_names(entry.get("image_names"))) | set(_names(entry.get("textures"))) | texture_users.get(name, set())
    evaluation = entry.get("evaluation")
    return MaterialBomRow(
        name=name,
        used_by=tuple(sorted(set(_names(entry.get("used_by"))))),
        base_color=base_color,
        base_color_source=base_source,
        metallic=_number(values.get("metallic")),
        roughness=_number(values.get("roughness")),
        alpha=_number(values.get("alpha")),
        emission_color=_color(values.get("emission_color")),
        emission_strength=_number(values.get("emission_strength")),
        normal_strength=_number(values.get("normal_strength")),
        textures=tuple(sorted(textures)),
        evaluation=evaluation if isinstance(evaluation, str) and evaluation else None,
        warnings=_warning_texts(entry.get("warnings")),
        extra_values=tuple((str(key), _freeze(values[key])) for key in sorted(values, key=str) if key not in _KNOWN_MATERIAL_VALUES),
    )


def _texture_row(entry: Mapping[str, Any], index: int) -> TextureBomRow:
    name = _text(entry.get("name")) or _text(entry.get("image_name"))
    if not name:
        raise HtmlReportError(f"textures[{index}] precisa de 'name' ou 'image_name'.")
    return TextureBomRow(
        name=name,
        image_name=_text(entry.get("image_name")),
        path_hint=_text(entry.get("path_hint")),
        origin=_texture_origin(entry),
        file_exists=_bool_or_none(entry.get("file_exists")),
        color_space=_text(entry.get("color_space")),
        materials=tuple(sorted(set(_names(entry.get("users_materials"))))),
        resolution=_resolution(entry),
    )


def _mesh_row(entry: Mapping[str, Any], index: int) -> MeshRow:
    name = _text(entry.get("name"))
    if not name:
        raise HtmlReportError(f"meshes[{index}].name deve ser um texto não vazio.")
    return MeshRow(
        name=name,
        kind=_text(entry.get("kind")),
        lod_index=_int(entry.get("lod_index")),
        triangle_count=_int(entry.get("triangle_count")),
        vertex_count=_int(entry.get("vertex_count")),
        materials=tuple(_names(entry.get("materials"))),
        dimensions=_vec3(entry.get("dimensions")),
    )


def _file_row(entry: Mapping[str, Any], index: int) -> FileRow:
    path = _text(entry.get("path"))
    if not path:
        raise HtmlReportError(f"export.output_files[{index}].path deve ser um texto não vazio.")
    size = _int(entry.get("size_bytes"))
    sha = entry.get("sha256")
    return FileRow(
        path=path,
        format=_text(entry.get("format")),
        size_bytes=size if size is not None and size >= 0 else None,
        sha256=sha if isinstance(sha, str) else None,
    )


def _pairs(mapping: Mapping[str, Any], preferred: Sequence[str], *, exclude: Iterable[str] = ()) -> tuple[tuple[str, Any], ...]:
    excluded = set(exclude)
    keys = [key for key in preferred if key in mapping and key not in excluded]
    keys += sorted((str(key) for key in mapping if key not in preferred and key not in excluded), key=str)
    return tuple((key, _freeze(mapping[key])) for key in keys)


def build_report_model(manifest: Mapping[str, Any] | None = None, validation: Any = None) -> ReportModel:
    """Extrai do manifesto e da validação os dados exibidos no relatório.

    Args:
        manifest: Manifesto Catalog Anchor (v3/v3.x; v1/v2 são migrados) ou ``None``.
        validation: Qualquer forma aceita por :func:`coerce_validation`, ou ``None``.

    Returns:
        Modelo imutável e ordenado deterministicamente.

    Raises:
        HtmlReportError: Ambos ausentes, schema desconhecido ou estrutura inválida.
    """
    report = coerce_validation(validation)
    issues = ()
    if report is not None:
        issues = tuple(
            IssueRow(issue.level, issue.code, issue.path, issue.message)
            for issue in sorted(report.issues, key=lambda item: (item.level.rank, item.code, item.path, item.message))
        )
    if manifest is None:
        if report is None:
            raise HtmlReportError("Forneça um manifesto, um relatório de validação ou ambos.")
        return ReportModel(has_manifest=False, validation_provided=True, checked=report.checked, issues=issues)

    schema, data = _normalize_manifest(manifest)
    asset = _as_mapping(data.get("asset"), "asset")
    export = _as_mapping(data.get("export"), "export")
    verification = dict(_as_mapping(export.get("verification"), "export.verification"))
    for key in ("khronos_validated", "engine_import_verified"):
        for container in (data, export):
            if key in container and key not in verification:
                verification[key] = container[key]
    profile_info = _as_mapping(data.get("profile_info"), "profile_info")

    texture_entries = _mapping_items(data.get("textures"), "textures")
    textures = tuple(sorted((_texture_row(entry, index) for index, entry in enumerate(texture_entries)), key=lambda row: (row.name, row.image_name)))
    texture_users: dict[str, set[str]] = {}
    for row in textures:
        for material in row.materials:
            texture_users.setdefault(material, set()).add(row.image_name or row.name)

    materials = tuple(sorted(
        (_material_row(entry, index, texture_users) for index, entry in enumerate(_mapping_items(data.get("materials"), "materials"))),
        key=lambda row: row.name,
    ))
    meshes = tuple(sorted(
        (_mesh_row(entry, index) for index, entry in enumerate(_mapping_items(data.get("meshes"), "meshes"))),
        key=lambda row: row.name,
    ))
    files = tuple(sorted(
        (_file_row(entry, index) for index, entry in enumerate(_mapping_items(export.get("output_files"), "export.output_files"))),
        key=lambda row: row.path,
    ))
    notes = tuple(_text(item) for item in _as_sequence(profile_info.get("notes"), "profile_info.notes") if _text(item))
    return ReportModel(
        has_manifest=True,
        schema=schema,
        asset=_pairs(asset, ("name", "id", "source_blend", "source_scene")),
        export=_pairs(
            export,
            ("target", "profile", "format", "status", "addon_version", "blender_version"),
            exclude=("options", "output_files", "verification"),
        ),
        export_options=_pairs(_as_mapping(export.get("options"), "export.options"), ()),
        coordinate_system=_pairs(_as_mapping(data.get("coordinate_system"), "coordinate_system"), (
            "unit_system", "unit_scale", "unit_name", "scene_forward_axis", "scene_up_axis",
            "file_forward_axis", "file_up_axis", "file_handedness", "file_units",
        )),
        verification=_pairs(verification, ("level", "external_validator", "khronos_validated", "engine_import_verified")),
        profile_label=_text(profile_info.get("label")),
        profile_notes=notes,
        materials=materials,
        textures=textures,
        meshes=meshes,
        files=files,
        validation_provided=report is not None,
        checked=report.checked if report is not None else None,
        issues=issues,
    )


# --------------------------------------------------------------------------- formatação

class _Html(str):
    """Fragmento HTML confiável (produzido por este módulo, já escapado)."""

    __slots__ = ()


def _clean(value: str) -> str:
    text = value.encode("utf-8", "replace").decode("utf-8")
    return _CONTROL_RE.sub("�", text)


def _esc(value: Any) -> _Html:
    """Escapa qualquer valor para texto/atributo HTML."""
    if isinstance(value, _Html):
        return value
    return _Html(html.escape(_clean(_text(value)), quote=True))


def _join(parts: Iterable[str]) -> _Html:
    return _Html("".join(part if isinstance(part, _Html) else _esc(part) for part in parts))


def _format_number(value: int | float, locale: str, *, max_decimals: int = 4, min_decimals: int = 0) -> str:
    """Formata número com separadores do local; não finitos viram travessão."""
    if isinstance(value, bool):
        raise TypeError("Booleanos não são números de exibição.")
    if isinstance(value, int):
        text = f"{value:,d}"
    else:
        if not math.isfinite(value):
            return _DASH
        text = f"{value:,.{max_decimals}f}"
        whole, _, fraction = text.partition(".")
        fraction = fraction.rstrip("0")
        if len(fraction) < min_decimals:
            fraction = fraction.ljust(min_decimals, "0")
        text = f"{whole}.{fraction}" if fraction else whole
        if text.startswith("-") and not any(ch in "123456789" for ch in text):
            text = text[1:]
    if locale == "pt_BR":
        text = text.translate(str.maketrans({",": ".", ".": ","}))
    return text


def _format_bytes(size: int, locale: str) -> str:
    if size < 1024:
        return f"{_format_number(size, locale)} B"
    value = float(size)
    unit = "B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024.0
        if value < 1024.0:
            break
    return f"{_format_number(value, locale, max_decimals=1, min_decimals=1)} {unit}"


def _linear_to_srgb_channel(value: float) -> int:
    clamped = min(max(value, 0.0), 1.0)
    encoded = clamped * 12.92 if clamped <= 0.0031308 else 1.055 * (clamped ** (1.0 / 2.4)) - 0.055
    return int(round(min(max(encoded, 0.0), 1.0) * 255.0))


def linear_rgba_to_hex(color: Sequence[float]) -> str:
    """Converte RGB linear (Blender) para ``#RRGGBB`` sRGB.

    Args:
        color: Três ou quatro componentes lineares; valores fora de [0, 1] são limitados.

    Returns:
        Cor hexadecimal em maiúsculas (o alfa é ignorado).

    Raises:
        ValueError: Menos de três componentes ou componente não finito.
    """
    if len(color) < 3:
        raise ValueError("A cor precisa de ao menos três componentes.")
    channels = []
    for component in color[:3]:
        value = float(component)
        if not math.isfinite(value):
            raise ValueError("Componentes de cor devem ser finitos.")
        channels.append(_linear_to_srgb_channel(value))
    return "#{:02X}{:02X}{:02X}".format(*channels)


def _display_path(value: str, redact: bool) -> str:
    if not value or not redact:
        return value
    if value.startswith("//"):
        return value  # relativo ao .blend: não expõe a máquina do autor
    if value.startswith(("/", "\\")) or _WINDOWS_ABSOLUTE_RE.match(value) or value.startswith("~"):
        name = re.split(r"[\\/]", value.rstrip("\\/"))[-1]
        return f"…/{name}" if name else "…"
    return value


class _Renderer:
    """Monta o documento a partir de um :class:`ReportModel`."""

    def __init__(self, model: ReportModel, options: HtmlReportOptions) -> None:
        self.model = model
        self.options = options
        self.locale = options.locale

    # ----- utilidades
    def t(self, key: str, **fields: Any) -> str:
        text = _LABELS[key][self.locale]
        return text.format(**fields) if fields else text

    def num(self, value: int | float | None, **kwargs: Any) -> str:
        return _DASH if value is None else _format_number(value, self.locale, **kwargs)

    def yes_no(self, value: bool | None) -> _Html:
        if value is None:
            return _join([_Html('<span class="badge tone-neutral">'), self.t("unknown"), _Html("</span>")])
        tone = "ok" if value else "error"
        return _join([_Html(f'<span class="badge tone-{tone}">'), self.t("yes" if value else "no"), _Html("</span>")])

    def field_label(self, key: str) -> str:
        label_key = _FIELD_LABEL_KEYS.get(key)
        return self.t(label_key) if label_key else key.replace("_", " ").strip().capitalize() or key

    def plain(self, value: Any) -> str:
        if value is None:
            return _DASH
        if isinstance(value, bool):
            return self.t("yes" if value else "no")
        if _is_number(value):
            return self.num(value)
        if isinstance(value, tuple) and value and all(isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) for item in value):
            return "; ".join(f"{key}: {self.plain(item)}" for key, item in value)
        if isinstance(value, (tuple, list)):
            return ", ".join(self.plain(item) for item in value) if value else _DASH
        text = _text(value)
        return text if text else _DASH

    def value_html(self, key: str, value: Any) -> _Html:
        if isinstance(value, bool):
            return self.yes_no(value)
        if key == "status" and isinstance(value, str) and f"status_{value}" in _LABELS:
            return _join([self.t(f"status_{value}"), _Html(" <code>"), value, _Html("</code>")])
        if key == "level" and isinstance(value, str) and f"verification_{value}" in _LABELS:
            return _join([self.t(f"verification_{value}"), _Html(" <code>"), value, _Html("</code>")])
        if key == "external_validator" and value == "not_run":
            return _join([self.t("verification_not_run"), _Html(" <code>not_run</code>")])
        if key in {"target", "profile", "format", "id", "schema"} and isinstance(value, str) and value:
            return _join([_Html("<code>"), value, _Html("</code>")])
        return _esc(self.plain(value))

    def dl(self, pairs: Iterable[tuple[str, Any]], *, extra: Iterable[tuple[str, _Html]] = ()) -> _Html:
        rows = [_join([_Html("<dt>"), self.field_label(key), _Html("</dt><dd>"), self.value_html(key, value), _Html("</dd>")]) for key, value in pairs]
        rows.extend(_join([_Html("<dt>"), label, _Html("</dt><dd>"), value, _Html("</dd>")]) for label, value in extra)
        if not rows:
            return _Html("")
        return _join([_Html('<dl class="kv">'), *rows, _Html("</dl>")])

    def empty(self, key: str) -> _Html:
        return _join([_Html('<p class="empty">'), self.t(key), _Html("</p>")])

    def table(
        self,
        table_id: str,
        caption: str,
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        *,
        numeric: Iterable[int] = (),
        row_header: bool = True,
        footer: Sequence[Any] | None = None,
    ) -> _Html:
        numeric_columns = set(numeric)
        limit = self.options.max_rows
        shown = rows[:limit]
        caption_id = f"{table_id}-caption"
        parts: list[str] = [
            _Html(f'<div class="table-wrap" role="region" aria-labelledby="{caption_id}" tabindex="0">'),
            _Html(f'<table id="{table_id}"><caption id="{caption_id}">'), _esc(caption), _Html("</caption><thead><tr>"),
        ]
        for index, header in enumerate(headers):
            css = ' class="num"' if index in numeric_columns else ""
            parts.append(_join([_Html(f'<th scope="col"{css}>'), header, _Html("</th>")]))
        parts.append(_Html("</tr></thead><tbody>"))
        for row in shown:
            parts.append(_Html("<tr>"))
            for index, cell in enumerate(row):
                css = ' class="num"' if index in numeric_columns else ""
                tag = "th" if index == 0 and row_header else "td"
                scope = ' scope="row"' if tag == "th" else ""
                parts.append(_join([_Html(f"<{tag}{scope}{css}>"), cell if isinstance(cell, _Html) else _esc(cell), _Html(f"</{tag}>")]))
            parts.append(_Html("</tr>"))
        parts.append(_Html("</tbody>"))
        if footer is not None:
            parts.append(_Html("<tfoot><tr>"))
            for index, cell in enumerate(footer):
                css = ' class="num"' if index in numeric_columns else ""
                tag = "th" if index == 0 else "td"
                scope = ' scope="row"' if tag == "th" else ""
                parts.append(_join([_Html(f"<{tag}{scope}{css}>"), cell if isinstance(cell, _Html) else _esc(cell), _Html(f"</{tag}>")]))
            parts.append(_Html("</tr></tfoot>"))
        parts.append(_Html("</table></div>"))
        if len(rows) > limit:
            LOGGER.warning("Tabela %s truncada: %d de %d linhas exibidas.", table_id, limit, len(rows))
            parts.append(_join([
                _Html('<p class="note" role="note">'),
                self.t("truncated", shown=self.num(limit), total=self.num(len(rows)), omitted=self.num(len(rows) - limit)),
                _Html("</p>"),
            ]))
        return _join(parts)

    def swatch(self, color: tuple[float, float, float, float] | None, *, note: str | None = None) -> _Html:
        if color is None:
            return _esc(_DASH)
        hex_color = linear_rgba_to_hex(color)
        opacity = _format_number(min(max(color[3], 0.0), 1.0), "en_US", max_decimals=3)
        parts: list[str] = [
            _Html(
                '<svg class="swatch" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">'
                f'<rect x="0.5" y="0.5" width="15" height="15" rx="3" fill="{hex_color}" fill-opacity="{opacity}" '
                'stroke="currentColor" stroke-opacity="0.45"/></svg>'
            ),
            _Html("<code>"), hex_color, _Html("</code>"),
        ]
        if color[3] < 1.0:
            parts.append(f" · α {self.num(color[3], max_decimals=3)}")
        if note:
            parts.append(f" ({note})")
        return _join(parts)

    def list_cell(self, values: Sequence[str]) -> _Html:
        if not values:
            return _esc(_DASH)
        if len(values) == 1:
            return _esc(values[0])
        return _join([_Html('<ul class="plain">'), *(_join([_Html("<li>"), value, _Html("</li>")]) for value in values), _Html("</ul>")])

    def level_badge(self, level: IssueLevel) -> _Html:
        return _join([_Html(f'<span class="badge tone-{level.value}">'), self.t(f"level_{level.value}"), _Html("</span>")])

    # ----- seções
    def section(self, section_id: str, title: str, body: Iterable[str]) -> _Html:
        return _join([
            _Html(f'<section id="{section_id}" aria-labelledby="{section_id}-title"><h2 id="{section_id}-title">'),
            title, _Html("</h2>"), *body, _Html("</section>"),
        ])

    def sections(self) -> list[tuple[str, str, _Html]]:
        model = self.model
        result = [("summary", self.t("section_summary"), self.summary())]
        result.append(("issues", self.t("section_issues"), self.issues()))
        if model.has_manifest:
            result.append(("materials", self.t("section_materials"), self.materials()))
            result.append(("textures", self.t("section_textures"), self.textures()))
            if self.options.include_meshes:
                result.append(("meshes", self.t("section_meshes"), self.meshes()))
            result.append(("files", self.t("section_files"), self.files()))
            result.append(("verification", self.t("section_verification"), self.verification()))
        return result

    def stats(self) -> _Html:
        model = self.model
        items: list[tuple[str, str]] = []
        if model.has_manifest:
            items += [
                (self.t("stat_meshes"), self.num(len(model.meshes))),
                (self.t("stat_triangles"), self.num(model.total_triangles)),
                (self.t("stat_materials"), self.num(len(model.materials))),
                (self.t("stat_textures"), self.num(len(model.textures))),
                (self.t("stat_files"), self.num(len(model.files))),
                (self.t("stat_size"), _format_bytes(model.total_bytes, self.locale) if model.files else _DASH),
            ]
        if model.validation_provided:
            items += [(self.t("stat_errors"), self.num(model.error_count)), (self.t("stat_warnings"), self.num(model.warning_count))]
        return _join([
            _Html('<ul class="stats">'),
            *(_join([_Html('<li><span class="stat-value">'), value, _Html('</span><span class="stat-label">'), label, _Html("</span></li>")]) for label, value in items),
            _Html("</ul>"),
        ])

    def summary(self) -> _Html:
        model = self.model
        parts: list[str] = [self.stats()]
        if not model.has_manifest:
            parts.append(_join([_Html('<p class="note" role="note">'), self.t("no_manifest"), _Html("</p>")]))
            if model.checked is not None:
                parts.append(self.dl((), extra=((self.t("checked_objects"), _esc(self.num(model.checked))),)))
            return _join(parts)
        extra: list[tuple[str, _Html]] = [(self.t("field_schema"), _join([_Html("<code>"), model.schema, _Html("</code>")]))]
        if model.checked is not None:
            extra.append((self.t("checked_objects"), _esc(self.num(model.checked))))
        parts.append(self.dl(model.asset, extra=extra))
        parts.append(_join([_Html("<h3>"), self.t("section_export"), _Html("</h3>")]))
        profile_extra: list[tuple[str, _Html]] = []
        if model.profile_label:
            profile_extra.append((self.t("field_profile_label"), _esc(model.profile_label)))
        parts.append(self.dl(model.export, extra=profile_extra))
        if model.export_options:
            parts.append(_join([_Html("<h3>"), self.t("section_options"), _Html("</h3>")]))
            parts.append(self.dl(model.export_options))
        if model.coordinate_system:
            parts.append(_join([_Html("<h3>"), self.t("section_coordinates"), _Html("</h3>")]))
            parts.append(self.dl(model.coordinate_system))
        if model.profile_notes:
            parts.append(_join([_Html("<h3>"), self.t("section_profile_notes"), _Html("</h3>")]))
            parts.append(_join([_Html('<ul class="plain">'), *(_join([_Html("<li>"), note, _Html("</li>")]) for note in model.profile_notes), _Html("</ul>")]))
        return _join(parts)

    def issues(self) -> _Html:
        model = self.model
        if not model.validation_provided:
            return _join([_Html('<p class="note" role="note">'), self.t("no_validation"), _Html("</p>")])
        parts: list[str] = []
        if not model.issues:
            parts.append(self.empty("no_issues"))
            return _join(parts)
        parts.append(_join([_Html('<p class="muted">'), self.t("issue_messages_note"), _Html("</p>")]))
        parts.append(_join([_Html('<h3 id="issues-codes">'), self.t("section_codes"), _Html("</h3>")]))
        parts.append(self.table(
            "table-issue-codes",
            self.t("section_codes"),
            (self.t("col_code"), self.t("col_severity"), self.t("col_count")),
            [(_join([_Html("<code>"), code, _Html("</code>")]), self.level_badge(level), self.num(count)) for level, code, count in model.code_counts],
            numeric=(2,),
        ))
        for level in _LEVEL_ORDER:
            rows = model.issues_at(level)
            heading = f"{self.t(f'levels_{level.value}')} ({self.num(len(rows))})"
            parts.append(_join([_Html(f'<h3 id="issues-{level.value}">'), self.level_badge(level), " ", heading, _Html("</h3>")]))
            if not rows:
                parts.append(self.empty("no_level_issues"))
                continue
            parts.append(self.table(
                f"table-issues-{level.value}",
                heading,
                (self.t("col_code"), self.t("col_path"), self.t("col_message")),
                [(_join([_Html("<code>"), issue.code, _Html("</code>")]), issue.path or _DASH, issue.message or _DASH) for issue in rows],
            ))
        return _join(parts)

    def evaluation(self, value: str | None) -> _Html:
        if value is None:
            return _esc(self.t("evaluation_unknown"))
        key = f"evaluation_{value}"
        label = self.t(key) if key in _LABELS else value
        tone = {"constant": "ok", "not_evaluated": "warning"}.get(value, "neutral")
        return _join([_Html(f'<span class="badge tone-{tone}">'), label, _Html("</span>")])

    def materials(self) -> _Html:
        rows = []
        for row in self.model.materials:
            emission: _Html
            if row.emission_color is None and row.emission_strength is None:
                emission = _esc(_DASH)
            else:
                emission = _join([
                    self.swatch(row.emission_color) if row.emission_color is not None else _esc(""),
                    f" × {self.num(row.emission_strength, max_decimals=3)}" if row.emission_strength is not None else "",
                ])
            note = self.t("viewport_color") if row.base_color_source == "viewport" else None
            rows.append((
                row.name,
                self.list_cell(row.used_by),
                self.swatch(row.base_color, note=note),
                self.num(row.metallic, max_decimals=3),
                self.num(row.roughness, max_decimals=3),
                self.num(row.alpha, max_decimals=3),
                emission,
                self.num(row.normal_strength, max_decimals=3),
                self.list_cell(row.textures),
                self.evaluation(row.evaluation),
                self.list_cell(row.warnings),
                self.list_cell([f"{key}: {self.plain(value)}" for key, value in row.extra_values]),
            ))
        if not rows:
            return self.empty("no_materials")
        return self.table(
            "table-materials",
            self.t("section_materials"),
            (
                self.t("col_material"), self.t("col_used_by"), self.t("col_base_color"), self.t("col_metallic"),
                self.t("col_roughness"), self.t("col_alpha"), self.t("col_emission"), self.t("col_normal_strength"),
                self.t("col_textures"), self.t("col_evaluation"), self.t("col_warnings"), self.t("col_other_values"),
            ),
            rows,
            numeric=(3, 4, 5, 7),
        )

    def textures(self) -> _Html:
        model = self.model
        if not model.textures:
            return self.empty("no_textures")
        with_resolution = any(row.resolution is not None for row in model.textures)
        headers = [
            self.t("col_texture"), self.t("col_image"), self.t("col_file"), self.t("col_origin"),
            self.t("col_exists"), self.t("col_color_space"), self.t("col_materials"),
        ]
        if with_resolution:
            headers.append(self.t("col_resolution"))
        rows = []
        for row in model.textures:
            path = _display_path(row.path_hint, self.options.redact_paths)
            cells: list[Any] = [
                row.name,
                row.image_name or _DASH,
                _join([_Html("<code>"), path, _Html("</code>")]) if path else _esc(_DASH),
                self.t(f"origin_{row.origin}"),
                self.yes_no(row.file_exists) if row.origin == "external" else _esc(_DASH),
                row.color_space or _DASH,
                self.list_cell(row.materials),
            ]
            if with_resolution:
                cells.append(f"{self.num(row.resolution[0])} × {self.num(row.resolution[1])}" if row.resolution else _DASH)
            rows.append(cells)
        return self.table("table-textures", self.t("section_textures"), headers, rows)

    def meshes(self) -> _Html:
        model = self.model
        if not model.meshes:
            return self.empty("no_meshes")
        rows = [
            (
                row.name,
                _join([_Html("<code>"), row.kind, _Html("</code>")]) if row.kind else _esc(_DASH),
                self.num(row.lod_index),
                self.num(row.triangle_count),
                self.num(row.vertex_count),
                self.list_cell(row.materials),
                " × ".join(self.num(value, max_decimals=4) for value in row.dimensions) if row.dimensions else _DASH,
            )
            for row in model.meshes
        ]
        footer = (self.t("total"), "", "", self.num(model.total_triangles), "", "", "")
        return self.table(
            "table-meshes",
            self.t("section_meshes"),
            (
                self.t("col_mesh"), self.t("col_kind"), self.t("col_lod"), self.t("col_triangles"),
                self.t("col_vertices"), self.t("col_materials"), self.t("col_dimensions"),
            ),
            rows,
            numeric=(2, 3, 4),
            footer=footer,
        )

    def files(self) -> _Html:
        model = self.model
        if not model.files:
            return self.empty("no_files")
        rows = []
        for row in model.files:
            if row.hash_valid:
                digest: _Html = _join([_Html('<code class="hash">'), row.sha256 or "", _Html("</code>")])
            else:
                digest = _join([_Html('<span class="badge tone-error">'), self.t("hash_invalid"), _Html("</span>")])
            size = (
                _join([_format_bytes(row.size_bytes, self.locale), _Html('<br><span class="muted">'), f"{self.num(row.size_bytes)} B", _Html("</span>")])
                if row.size_bytes is not None else _esc(_DASH)
            )
            rows.append((_join([_Html("<code>"), row.path, _Html("</code>")]), row.format or _DASH, size, digest))
        footer = (self.t("total"), "", _format_bytes(model.total_bytes, self.locale), "")
        return self.table(
            "table-files",
            self.t("section_files"),
            (self.t("col_file_path"), self.t("col_format"), self.t("col_size"), self.t("col_sha256")),
            rows,
            numeric=(2,),
            footer=footer,
        )

    def verification_value(self, key: str, value: Any, depth: int = 0) -> _Html:
        if isinstance(value, tuple) and value and all(isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) for item in value):
            if depth >= 2:
                return _esc(self.plain(value))
            return _join([
                _Html('<dl class="kv">'),
                *(_join([_Html("<dt>"), self.field_label(sub_key), _Html("</dt><dd>"), self.verification_value(sub_key, sub_value, depth + 1), _Html("</dd>")]) for sub_key, sub_value in value),
                _Html("</dl>"),
            ])
        if isinstance(value, tuple) and value and all(_is_record(item) for item in value):
            columns: list[str] = []
            for record in value:
                for sub_key, _ in record:
                    if sub_key not in columns:
                        columns.append(sub_key)
            preferred = ["kind", "tool", "version", "passed", "details"]
            columns = [name for name in preferred if name in columns] + sorted(name for name in columns if name not in preferred)
            rows = []
            for record in value:
                data = dict(record)
                rows.append([self.verification_value(name, data.get(name), depth + 1) if name in data else _esc(_DASH) for name in columns])
            return self.table(f"table-verification-{_slug(key)}", self.field_label(key), [self.field_label(name) for name in columns], rows, row_header=False)
        return self.value_html(key, value)

    def verification(self) -> _Html:
        model = self.model
        if not model.verification:
            return self.empty("no_verification")
        parts: list[str] = [_Html('<dl class="kv">')]
        for key, value in model.verification:
            parts.append(_join([_Html("<dt>"), self.field_label(key), _Html("</dt><dd>"), self.verification_value(key, value), _Html("</dd>")]))
        parts.append(_Html("</dl>"))
        level = dict(model.verification).get("level")
        if level == "local_structural":
            parts.append(_join([_Html('<p class="note" role="note">'), self.t("verification_note"), _Html("</p>")]))
        return _join(parts)

    # ----- documento
    def title(self) -> str:
        if self.options.title:
            return self.options.title
        name = _text(dict(self.model.asset).get("name"))
        return self.t("doc_title_asset", name=name) if name else self.t("doc_title")

    def verdict(self) -> _Html:
        verdict = self.model.verdict
        tone = {"passed": "ok", "warnings": "warning", "failed": "error", "not_validated": "neutral"}[verdict]
        return _join([
            _Html(f'<p class="verdict tone-{tone}" role="status">'), f"{self.t('verdict')}: ", self.t(f"verdict_{verdict}"), _Html("</p>"),
        ])

    def render(self) -> str:
        title = self.title()
        sections = self.sections()
        nav_items = []
        for section_id, section_title, _ in sections:
            label = section_title
            if section_id == "issues" and self.model.validation_provided:
                label = f"{section_title} ({self.num(len(self.model.issues))})"
            nav_items.append(_join([_Html(f'<li><a href="#{section_id}">'), label, _Html("</a></li>")]))
        html_lang = self.locale.replace("_", "-")
        footer_parts: list[str] = [
            _Html("<p>"),
            self.t("footer_generated_by", schema=self.model.schema or self.t("validation_only")),
        ]
        if self.options.generated_at:
            footer_parts += [" ", self.t("footer_generated_at", when=self.options.generated_at.strip())]
        footer_parts += [" ", self.t("footer_print_hint"), _Html("</p>")]
        document = [
            _Html("<!DOCTYPE html>\n"),
            _Html(f'<html lang="{html_lang}" data-theme="{self.options.theme}">\n<head>\n<meta charset="utf-8">\n'),
            _Html(f'<meta http-equiv="Content-Security-Policy" content="{CONTENT_SECURITY_POLICY}">\n'),
            _Html('<meta name="viewport" content="width=device-width, initial-scale=1">\n'),
            _Html(f'<meta name="color-scheme" content="{_COLOR_SCHEME_META[self.options.theme]}">\n'),
            _Html('<meta name="referrer" content="no-referrer">\n<meta name="generator" content="Catalog Anchor">\n'),
            _Html("<title>"), title, _Html("</title>\n"),
            _Html(f"<style>{REPORT_CSS}</style>\n</head>\n<body>\n"),
            _Html('<a class="skip-link" href="#main">'), self.t("skip_link"), _Html("</a>\n"),
            _Html('<div class="page">\n<header class="report-header">\n<h1>'), title, _Html("</h1>\n"),
            _Html('<p class="subtitle">'), self.t("subtitle"), _Html("</p>\n"), self.verdict(), _Html("\n</header>\n"),
            _Html('<nav class="toc" aria-label="'), _esc(self.t("toc")), _Html('"><ol>'), *nav_items, _Html("</ol></nav>\n"),
            _Html('<main id="main" tabindex="-1">\n'),
            *(_join([self.section(section_id, section_title, [body]), _Html("\n")]) for section_id, section_title, body in sections),
            _Html('</main>\n<footer class="report-footer">'), *footer_parts, _Html("</footer>\n</div>\n</body>\n</html>\n"),
        ]
        return _join(document)


def _is_record(value: Any) -> bool:
    return isinstance(value, tuple) and bool(value) and all(isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) for item in value)


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "item"


# --------------------------------------------------------------------------- CSS embutido

_LIGHT_VARS: Final[dict[str, str]] = {
    "--bg": "#ffffff", "--fg": "#1f2328", "--muted": "#59636e", "--surface": "#f6f8fa", "--border": "#d1d9e0",
    "--accent": "#0550ae",
    "--error-bg": "#ffebe9", "--error-fg": "#a0111f", "--error-border": "#ff8182",
    "--warning-bg": "#fff8c5", "--warning-fg": "#6c4400", "--warning-border": "#d4a72c",
    "--info-bg": "#ddf4ff", "--info-fg": "#0a3069", "--info-border": "#54aeff",
    "--ok-bg": "#dafbe1", "--ok-fg": "#0f5323", "--ok-border": "#4ac26b",
    "--neutral-bg": "#eff2f5", "--neutral-fg": "#3d444d", "--neutral-border": "#d1d9e0",
}
_DARK_VARS: Final[dict[str, str]] = {
    "--bg": "#0d1117", "--fg": "#e6edf3", "--muted": "#9198a1", "--surface": "#151b23", "--border": "#3d444d",
    "--accent": "#79b8ff",
    "--error-bg": "#3c1618", "--error-fg": "#ffa198", "--error-border": "#da3633",
    "--warning-bg": "#352a0c", "--warning-fg": "#f2cc60", "--warning-border": "#9e6a03",
    "--info-bg": "#0c2d6b", "--info-fg": "#a5d6ff", "--info-border": "#1f6feb",
    "--ok-bg": "#0f2d1a", "--ok-fg": "#7ee787", "--ok-border": "#238636",
    "--neutral-bg": "#212830", "--neutral-fg": "#d1d7e0", "--neutral-border": "#3d444d",
}
_COLOR_SCHEME_META: Final[dict[str, str]] = {"auto": "light dark", "light": "light", "dark": "dark"}


def _vars(values: Mapping[str, str]) -> str:
    return "".join(f"{name}:{value};" for name, value in values.items())


def _build_css() -> str:
    light, dark = _vars(_LIGHT_VARS), _vars(_DARK_VARS)
    tones = "".join(
        f".tone-{tone}{{background:var(--{tone}-bg);color:var(--{tone}-fg);border-color:var(--{tone}-border)}}"
        for tone in ("error", "warning", "info", "ok", "neutral")
    )
    return (
        f":root{{color-scheme:light;{light}}}"
        f'@media (prefers-color-scheme: dark){{:root:not([data-theme="light"]){{color-scheme:dark;{dark}}}}}'
        f':root[data-theme="dark"]{{color-scheme:dark;{dark}}}'
        "*,*::before,*::after{box-sizing:border-box}"
        "html{-webkit-text-size-adjust:100%;text-size-adjust:100%}"
        "body{margin:0;background:var(--bg);color:var(--fg);"
        'font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans","Helvetica Neue",Arial,sans-serif;'
        "font-size:1rem;line-height:1.5}"
        ".page{max-width:76rem;margin:0 auto;padding:1.5rem}"
        "a{color:var(--accent)}"
        "a:focus-visible,.table-wrap:focus-visible,main:focus-visible{outline:3px solid var(--accent);outline-offset:2px}"
        ".skip-link{position:absolute;left:-10000px;top:auto;width:1px;height:1px;overflow:hidden}"
        ".skip-link:focus{position:static;display:inline-block;width:auto;height:auto;margin:.5rem 1.5rem;"
        "padding:.5rem .75rem;background:var(--surface);color:var(--fg);border:2px solid var(--accent)}"
        ".report-header{border-bottom:1px solid var(--border);padding-bottom:1rem;margin-bottom:1rem}"
        "h1{font-size:1.75rem;line-height:1.25;margin:0 0 .25rem}"
        "h2{font-size:1.35rem;margin:2rem 0 .75rem;padding-bottom:.25rem;border-bottom:1px solid var(--border)}"
        "h3{font-size:1.1rem;margin:1.25rem 0 .5rem}"
        ".subtitle,.muted{color:var(--muted)}.subtitle{margin:0}"
        ".verdict{display:inline-block;margin:.75rem 0 0;padding:.35rem .75rem;border-radius:.375rem;border:1px solid;font-weight:600}"
        ".badge{display:inline-block;padding:.05rem .5rem;border-radius:999px;border:1px solid;font-size:.8125rem;"
        "font-weight:600;line-height:1.4;white-space:nowrap}"
        f"{tones}"
        ".toc ol{display:flex;flex-wrap:wrap;gap:.25rem 1.25rem;padding:0;margin:0;list-style:none}"
        ".stats{display:grid;grid-template-columns:repeat(auto-fill,minmax(9.5rem,1fr));gap:.75rem;padding:0;margin:1rem 0;list-style:none}"
        ".stats li{background:var(--surface);border:1px solid var(--border);border-radius:.5rem;padding:.75rem}"
        ".stat-value{display:block;font-size:1.35rem;font-weight:700;font-variant-numeric:tabular-nums}"
        ".stat-label{display:block;color:var(--muted);font-size:.875rem}"
        "dl.kv{display:grid;grid-template-columns:minmax(11rem,max-content) 1fr;gap:.35rem 1rem;margin:0 0 1rem}"
        "dl.kv dt{font-weight:600;color:var(--muted)}dl.kv dd{margin:0;overflow-wrap:anywhere}"
        ".table-wrap{overflow-x:auto;margin:.5rem 0 1rem;border:1px solid var(--border);border-radius:.5rem}"
        "table{border-collapse:collapse;width:100%;font-size:.9375rem}"
        "caption{caption-side:top;text-align:left;font-weight:600;padding:.5rem .75rem;background:var(--surface);"
        "border-bottom:1px solid var(--border)}"
        "th,td{padding:.45rem .75rem;text-align:left;vertical-align:top;border-bottom:1px solid var(--border)}"
        "thead th{background:var(--surface);white-space:nowrap}tbody th{font-weight:600}"
        "tfoot th,tfoot td{font-weight:700;border-top:2px solid var(--border);border-bottom:0}"
        "td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}"
        'code{font-family:ui-monospace,SFMono-Regular,"Cascadia Mono",Consolas,"Liberation Mono",monospace;font-size:.875em}'
        "code.hash{overflow-wrap:anywhere;word-break:break-all}"
        ".swatch{display:inline-block;vertical-align:-.2em;margin-right:.35rem;print-color-adjust:exact;-webkit-print-color-adjust:exact}"
        "ul.plain{margin:0;padding-left:1.1rem}"
        ".note{padding:.5rem .75rem;border-left:4px solid var(--info-border);background:var(--info-bg);color:var(--info-fg);border-radius:.25rem}"
        ".empty{color:var(--muted);font-style:italic}"
        ".report-footer{margin-top:2.5rem;padding-top:1rem;border-top:1px solid var(--border);color:var(--muted);font-size:.875rem}"
        "@media (max-width:40rem){.page{padding:1rem}dl.kv{grid-template-columns:1fr}}"
        "@media (forced-colors:active){.badge,.verdict,.note{border:1px solid CanvasText;forced-color-adjust:auto}}"
        "@page{margin:14mm}"
        "@media print{"
        f':root,:root:not([data-theme="light"]),:root[data-theme="dark"]{{color-scheme:light;{light}}}'
        "body{font-size:10pt}.page{max-width:none;padding:0}"
        ".toc,.skip-link{display:none}"
        ".table-wrap{overflow:visible;border:0}table{font-size:9pt}"
        "thead{display:table-header-group}tfoot{display:table-row-group}"
        "tr,.stats li,dl.kv,.note{break-inside:avoid}h2,h3{break-after:avoid}"
        "a{color:inherit;text-decoration:none}"
        ".badge,.verdict,.note,.stats li{print-color-adjust:exact;-webkit-print-color-adjust:exact}"
        "}"
    )


#: CSS embutido no documento (constante para permitir hash na CSP).
REPORT_CSS: Final[str] = _build_css()
_CSS_HASH: Final[str] = base64.b64encode(hashlib.sha256(REPORT_CSS.encode("utf-8")).digest()).decode("ascii")
#: CSP do documento: apenas o ``<style>`` embutido (por hash) e imagens ``data:``.
CONTENT_SECURITY_POLICY: Final[str] = (
    f"default-src 'none'; style-src 'sha256-{_CSS_HASH}'; img-src data:; "
    "base-uri 'none'; form-action 'none'"
)


# --------------------------------------------------------------------------- API pública

def render_report_html(
    manifest: Mapping[str, Any] | None = None,
    *,
    validation: Any = None,
    options: HtmlReportOptions | None = None,
) -> str:
    """Gera o documento HTML completo.

    Args:
        manifest: Manifesto Catalog Anchor (dicionário JSON) ou ``None`` para um relatório
            somente de validação.
        validation: Validação em qualquer forma aceita por :func:`coerce_validation`.
        options: Opções de apresentação; padrão :class:`HtmlReportOptions`.

    Returns:
        Documento HTML5 autônomo (texto Unicode, terminado em ``\\n``).

    Raises:
        HtmlReportError: Entrada ausente ou inválida.
    """
    selected = options or HtmlReportOptions()
    if not isinstance(selected, HtmlReportOptions):
        raise HtmlReportError(f"options deve ser HtmlReportOptions; recebido: {type(selected).__name__}.")
    model = build_report_model(manifest, validation)
    return _Renderer(model, selected).render()


def write_report_html(destination: str | Path, document: str, *, root: str | Path | None = None) -> Path:
    """Grava o documento de forma atômica (arquivo temporário + ``os.replace``).

    Args:
        destination: Caminho do arquivo ``.html``/``.htm``. Com ``root``, é interpretado como
            caminho relativo e confinado a ``root``.
        document: Conteúdo HTML gerado por :func:`render_report_html`.
        root: Diretório que deve conter o destino (opcional).

    Returns:
        Caminho absoluto gravado.

    Raises:
        HtmlReportError: Documento não textual, extensão inválida ou destino fora de ``root``.
        HtmlReportWriteError: Falha de E/S ao gravar.
    """
    if not isinstance(document, str):
        raise HtmlReportError(f"O documento deve ser texto; recebido: {type(document).__name__}.")
    if root is not None:
        try:
            target = confined_output_path(root, str(destination))
        except ValueError as exc:
            raise HtmlReportError(f"Destino do relatório inválido: {exc}") from exc
    else:
        target = Path(destination).expanduser().resolve()
    if target.suffix.lower() not in HTML_SUFFIXES:
        raise HtmlReportError(f"O relatório deve ter extensão .html ou .htm; recebido: {target.name!r}.")
    if target.exists() and not target.is_file():
        raise HtmlReportError(f"O destino {target} existe e não é um arquivo.")
    temp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temp_name = stream.name
            stream.write(document)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        temp_name = None
    except OSError as exc:
        raise HtmlReportWriteError(f"Não foi possível gravar o relatório em {target}: {exc.strerror or exc}") from exc
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
            except OSError as cleanup_error:
                LOGGER.warning("Arquivo temporário %s não pôde ser removido: %s", temp_name, cleanup_error)
    LOGGER.info("Relatório HTML gravado em %s.", target)
    return target


def _read_json(path: Path, what: str) -> Any:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise HtmlReportError(f"Não foi possível acessar o {what} {path}: {exc.strerror or exc}") from exc
    if not path.is_file():
        raise HtmlReportError(f"O {what} {path} não é um arquivo.")
    if size > MAX_INPUT_BYTES:
        raise HtmlReportError(f"O {what} {path} excede {MAX_INPUT_BYTES // (1024 * 1024)} MiB.")
    try:
        return json.loads(path.read_bytes().decode("utf-8-sig"))
    except OSError as exc:
        raise HtmlReportError(f"Não foi possível ler o {what} {path}: {exc.strerror or exc}") from exc
    except UnicodeDecodeError as exc:
        raise HtmlReportError(f"O {what} {path} não está em UTF-8: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise HtmlReportError(f"O {what} {path} não é JSON válido (linha {exc.lineno}, coluna {exc.colno}): {exc.msg}.") from exc
    except RecursionError as exc:
        raise HtmlReportError(f"O {what} {path} está aninhado demais para ser lido.") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.core.report_html",
        description="Gera um relatório HTML autônomo, acessível e imprimível a partir de um manifesto Catalog Anchor.",
        epilog=(
            "Códigos de saída: 0 sucesso; 1 validação com erros e --fail-on-errors; "
            "2 uso incorreto; 3 entrada inválida; 4 falha ao gravar."
        ),
    )
    parser.add_argument("manifest", nargs="?", type=Path, help="Manifesto *.catalog.json (omita para usar só --validation).")
    parser.add_argument("-v", "--validation", type=Path, help="JSON de validação (ValidationReport, ExportResult ou lote).")
    parser.add_argument("-o", "--output", default="-", help="Arquivo .html de saída; '-' escreve no stdout (padrão).")
    parser.add_argument("--locale", default=DEFAULT_LOCALE, help="Idioma dos rótulos: pt_BR (padrão) ou en_US.")
    parser.add_argument("--theme", choices=THEMES, default="auto", help="Tema de cores (impressão é sempre clara).")
    parser.add_argument("--title", help="Título do documento.")
    parser.add_argument("--generated-at", help="Carimbo exibido no rodapé (ex.: 2026-12-13T10:00:00Z).")
    parser.add_argument("--no-meshes", action="store_true", help="Omite o inventário de malhas.")
    parser.add_argument("--show-full-paths", action="store_true", help="Exibe caminhos absolutos de texturas sem redação.")
    parser.add_argument("--max-rows", type=int, default=DEFAULT_MAX_ROWS, help=f"Linhas por tabela (padrão {DEFAULT_MAX_ROWS}).")
    parser.add_argument("--fail-on-errors", action="store_true", help="Sai com código 1 se a validação tiver erros.")
    parser.add_argument("--json", action="store_true", help="Imprime um resumo JSON no stdout (exige --output arquivo).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI; retorna o código de saída documentado no módulo."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse encerra com 0 (--help) ou 2 (uso incorreto)
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    if args.manifest is None and args.validation is None:
        print("erro: informe um manifesto, --validation ou ambos.", file=sys.stderr)
        return EXIT_USAGE
    if args.json and args.output == "-":
        print("erro: --json exige --output com um arquivo .html.", file=sys.stderr)
        return EXIT_USAGE
    try:
        options = HtmlReportOptions(
            locale=args.locale,
            theme=args.theme,
            title=args.title,
            generated_at=args.generated_at,
            include_meshes=not args.no_meshes,
            redact_paths=not args.show_full_paths,
            max_rows=args.max_rows,
        )
    except HtmlReportError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return EXIT_USAGE
    try:
        manifest = _read_json(args.manifest, "manifesto") if args.manifest is not None else None
        validation = _read_json(args.validation, "relatório de validação") if args.validation is not None else None
        model = build_report_model(manifest, validation)
        document = _Renderer(model, options).render()
    except HtmlReportError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    if args.output == "-":
        sys.stdout.write(document)
        written: Path | None = None
    else:
        try:
            written = write_report_html(args.output, document)
        except HtmlReportError as exc:
            print(f"erro: {exc}", file=sys.stderr)
            return EXIT_USAGE
        except HtmlReportWriteError as exc:
            print(f"erro: {exc}", file=sys.stderr)
            return EXIT_OUTPUT_ERROR
    exit_code = EXIT_VALIDATION_ERRORS if args.fail_on_errors and model.error_count else EXIT_OK
    if args.json:
        summary = {
            "output": str(written) if written is not None else None,
            "locale": options.locale,
            "verdict": model.verdict,
            "issues": {"error": model.error_count, "warning": model.warning_count, "info": model.info_count},
            "materials": len(model.materials),
            "textures": len(model.textures),
            "meshes": len(model.meshes),
            "files": len(model.files),
            "bytes": len(document.encode("utf-8")),
            "exit_code": exit_code,
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return exit_code


__all__ = [
    "CONTENT_SECURITY_POLICY", "DEFAULT_LOCALE", "DEFAULT_MAX_ROWS", "EXIT_INPUT_ERROR", "EXIT_OK",
    "EXIT_OUTPUT_ERROR", "EXIT_USAGE", "EXIT_VALIDATION_ERRORS", "FileRow", "HtmlReportError",
    "HtmlReportOptions", "HtmlReportWriteError", "IssueRow", "MaterialBomRow", "MeshRow", "REPORT_CSS",
    "ReportModel", "SUPPORTED_LOCALES", "THEMES", "TextureBomRow", "build_report_model", "coerce_validation",
    "linear_rgba_to_hex", "main", "normalize_report_locale", "render_report_html", "write_report_html",
]


if __name__ == "__main__":  # pragma: no cover - execução direta
    sys.exit(main())
