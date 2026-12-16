"""Exportador Wavefront OBJ/MTL real via ``bpy.ops.wm.obj_export`` com validação estrutural.

Propósito
    Executar o exportador oficial (C++) do Blender para OBJ, exigir status ``FINISHED`` e
    validar o resultado sem Blender: sintaxe de ``v``/``vt``/``vn``/``f``/``l``/``p``,
    índices no intervalo (inclusive índices negativos relativos), bibliotecas ``mtllib``
    existentes e confinadas à pasta do OBJ, materiais usados definidos e texturas do MTL
    confinadas e presentes. O retorno é o mesmo ``ExportArtifact`` dos exportadores
    FBX/glTF, com SHA-256 e arquivos auxiliares (MTL e texturas copiadas).

Limites
    * A validação é estrutural (preflight local): não interpreta curvas/superfícies
      livres além de verificar índices de ``curv``, nem avalia a fidelidade visual.
    * Caminhos absolutos, URLs, prefixos ``//`` do Blender e referências que escapam da
      pasta de exportação são rejeitados porque não são portáveis.
    * Opções do operador variam entre Blender 4.2 LTS e 5.x; as opções padrão são
      filtradas pelas propriedades RNA realmente expostas pelo operador e opções
      explícitas desconhecidas são rejeitadas com mensagem acionável.
    * Este módulo não importa ``bpy`` no carregamento; o módulo é injetável
      (``bpy_module``) para testes com dublês.

Códigos adicionais (estáveis)
    ``OBJ_NO_GEOMETRY``/``OBJ_FILE_EMPTY``/``OBJ_FILE_MISSING`` (arquivo sem conteúdo útil), ``OBJ_MTLLIB_INVALID``,
    ``OBJ_MATERIAL_UNDEFINED``/``OBJ_MATERIAL_WITHOUT_LIBRARY`` (materiais), ``MTL_FILE_MISSING``, ``MTL_EMPTY``,
    ``MTL_DUPLICATE_MATERIAL``, ``MTL_UNKNOWN_STATEMENT``, ``MTL_TEXTURE_OPTION_INVALID`` e ``MTL_TEXTURE_PATH_MISSING``.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.report import Issue, IssueLevel
from ..core.results import ExportArtifact

LOGGER = logging.getLogger(__name__)

#: Identificador do operador oficial registrado no artefato.
OBJ_OPERATOR_IDNAME = "bpy.ops.wm.obj_export"
#: Categoria/nome do operador em ``bpy.ops``.
OBJ_OPERATOR_PATH = ("wm", "obj_export")
#: Extensão obrigatória do arquivo de saída.
OBJ_SUFFIX = ".obj"
#: Tamanho máximo de uma linha física (protege contra arquivos corrompidos/hostis).
MAX_LINE_BYTES = 8 * 1024 * 1024
#: Tamanho dos blocos usados no cálculo de hash.
HASH_CHUNK_BYTES = 1024 * 1024
#: Mínimo de vértices de um polígono ``f``.
MIN_POLYGON_VERTICES = 3
#: Mínimo de vértices de uma polilinha ``l``.
MIN_POLYLINE_VERTICES = 2
#: Quantidades de componentes aceitas em ``v`` (xyz, xyzw, xyz+rgb, xyzw+rgb).
VERTEX_COMPONENT_COUNTS = frozenset({3, 4, 6, 7})
#: Faixa de componentes aceitos em ``vt`` e ``vp``.
TEXCOORD_COMPONENT_RANGE = (1, 3)
#: Quantidade exata de componentes de ``vn``.
NORMAL_COMPONENT_COUNT = 3
#: Faixa válida do modelo de iluminação ``illum``.
MTL_ILLUM_RANGE = (0, 10)

#: Diretivas MTL que referenciam arquivos de textura.
MTL_TEXTURE_DIRECTIVES = frozenset({
    "map_ka", "map_kd", "map_ks", "map_ns", "map_d", "map_tr", "map_bump", "bump", "disp", "decal",
    "refl", "map_refl", "norm", "map_ke", "map_pr", "map_pm", "map_ps", "map_pc", "map_pcr", "map_aniso", "map_anisor",
})
#: Opções de textura MTL com quantidade fixa de argumentos.
MTL_TEXTURE_OPTION_ARITY: Mapping[str, int] = {
    "-blendu": 1, "-blendv": 1, "-bm": 1, "-boost": 1, "-cc": 1, "-clamp": 1,
    "-imfchan": 1, "-texres": 1, "-type": 1, "-mm": 2,
}
#: Opções de textura MTL com 1 a 3 números (deslocamento, escala, turbulência).
MTL_TEXTURE_VECTOR_OPTIONS = frozenset({"-o", "-s", "-t"})
#: Diretivas MTL de cor (1 ou 3 números, ou formas ``spectral``/``xyz``).
MTL_COLOR_DIRECTIVES = frozenset({"ka", "kd", "ks", "ke", "tf"})
#: Diretivas MTL escalares.
MTL_SCALAR_DIRECTIVES = frozenset({
    "ns", "ni", "d", "tr", "pr", "pm", "ps", "pc", "pcr", "aniso", "anisor", "sharpness",
})

#: Diretivas OBJ aceitas sem validação semântica (atributos legados/livres).
_OBJ_PASSTHROUGH = frozenset({
    "cstype", "deg", "bmat", "step", "parm", "trim", "hole", "scrv", "sp", "end", "con",
    "usemap", "maplib", "lod", "bevel", "c_interp", "d_interp", "trace_obj", "shadow_obj",
    "ctech", "stech", "mg", "call", "csh",
})
_FACE_TOKEN = re.compile(r"^(-?\d+)(?:/(-?\d*)(?:/(-?\d+))?)?$")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:")
_NUMBER = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")

#: Opções padrão presentes em todas as versões suportadas (4.2 LTS a 5.x).
_CORE_DEFAULTS: Mapping[str, Any] = {
    "export_animation": False,
    "forward_axis": "NEGATIVE_Z",
    "up_axis": "Y",
    "global_scale": 1.0,
    "apply_modifiers": True,
    "export_eval_mode": "DAG_EVAL_RENDER",
    "export_uv": True,
    "export_normals": True,
    "export_colors": False,
    "export_materials": True,
    "path_mode": "COPY",
    "export_triangulated_mesh": False,
    "export_object_groups": False,
    "export_material_groups": False,
    "export_vertex_groups": False,
    "export_smooth_groups": False,
}
#: Opções padrão que só são enviadas quando o operador confirma suportá-las.
_VERSIONED_DEFAULTS: Mapping[str, Any] = {
    "export_pbr_extensions": True,
    "apply_transform": True,
    "export_curves_as_nurbs": False,
}
#: Opções controladas pelo exportador; não podem ser sobrescritas via ``operator_options``.
_RESERVED_OPTIONS = frozenset({"filepath", "export_selected_objects"})


class ExportError(RuntimeError):
    """Falha explícita na exportação ou validação OBJ/MTL."""


class ExportOptionError(ExportError, ValueError):
    """Opções de exportação inválidas, reservadas ou inexistentes nesta versão do Blender."""


class ObjValidationError(ExportError):
    """Violação estrutural de um arquivo OBJ/MTL.

    Attributes:
        code: Código estável em MAIÚSCULAS (por exemplo ``OBJ_INDEX_OUT_OF_RANGE``).
        file: Caminho do arquivo inspecionado.
        line: Linha (1-based) da violação, quando aplicável.
    """

    def __init__(self, code: str, message: str, *, file: Path | str, line: int | None = None) -> None:
        self.code = code
        self.file = str(file)
        self.line = line
        location = Path(self.file).name + (f":{line}" if line is not None else "")
        super().__init__(f"[{code}] {location}: {message}")


@dataclass(frozen=True)
class MtlValidationReport:
    """Resumo validado de uma biblioteca MTL.

    Attributes:
        path: Caminho absoluto do MTL.
        materials: Nomes de materiais na ordem de definição (sem duplicatas).
        textures: Texturas referenciadas, resolvidas e confinadas (ordenadas).
        warnings: Avisos não bloqueantes (``Issue`` com nível ``warning``).
    """

    path: str
    materials: tuple[str, ...] = ()
    textures: tuple[str, ...] = ()
    warnings: tuple[Issue, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável."""
        return {
            "path": self.path,
            "materials": list(self.materials),
            "textures": list(self.textures),
            "warnings": [item.to_dict() for item in self.warnings],
        }


@dataclass(frozen=True)
class ObjValidationReport:
    """Resumo estrutural de um OBJ validado (útil para verificações de roundtrip).

    Attributes:
        path: Caminho absoluto do OBJ.
        vertex_count: Quantidade de ``v``.
        texcoord_count: Quantidade de ``vt``.
        normal_count: Quantidade de ``vn``.
        face_count: Quantidade de ``f``/``fo``.
        triangle_count: Triângulos equivalentes (soma de ``n - 2`` por face).
        polyline_count: Quantidade de ``l``.
        point_count: Quantidade de ``p``.
        curve_count: Quantidade de ``curv``/``surf``.
        object_names: Nomes declarados por ``o`` na ordem de aparição.
        materials_used: Materiais referenciados por ``usemtl`` (ordenados, sem vazio).
        material_libraries: Bibliotecas MTL validadas.
        warnings: Avisos não bloqueantes do OBJ e dos MTLs.
    """

    path: str
    vertex_count: int = 0
    texcoord_count: int = 0
    normal_count: int = 0
    face_count: int = 0
    triangle_count: int = 0
    polyline_count: int = 0
    point_count: int = 0
    curve_count: int = 0
    object_names: tuple[str, ...] = ()
    materials_used: tuple[str, ...] = ()
    material_libraries: tuple[MtlValidationReport, ...] = ()
    warnings: tuple[Issue, ...] = ()

    @property
    def materials_defined(self) -> tuple[str, ...]:
        """Materiais definidos em todas as bibliotecas, em ordem estável."""
        seen: dict[str, None] = {}
        for library in self.material_libraries:
            for name in library.materials:
                seen.setdefault(name, None)
        return tuple(seen)

    @property
    def textures(self) -> tuple[str, ...]:
        """Texturas referenciadas por todas as bibliotecas (ordenadas, únicas)."""
        return tuple(sorted({texture for library in self.material_libraries for texture in library.textures}))

    @property
    def auxiliary_files(self) -> tuple[str, ...]:
        """MTLs e texturas que acompanham o OBJ (ordenados, únicos)."""
        files = {library.path for library in self.material_libraries}
        files.update(self.textures)
        return tuple(sorted(files))

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON estável."""
        return {
            "path": self.path,
            "vertex_count": self.vertex_count,
            "texcoord_count": self.texcoord_count,
            "normal_count": self.normal_count,
            "face_count": self.face_count,
            "triangle_count": self.triangle_count,
            "polyline_count": self.polyline_count,
            "point_count": self.point_count,
            "curve_count": self.curve_count,
            "object_names": list(self.object_names),
            "materials_used": list(self.materials_used),
            "material_libraries": [library.to_dict() for library in self.material_libraries],
            "auxiliary_files": list(self.auxiliary_files),
            "warnings": [item.to_dict() for item in self.warnings],
        }


# ---------------------------------------------------------------------------
# Leitura de linhas e utilitários de caminho
# ---------------------------------------------------------------------------


def _logical_lines(path: Path, code_prefix: str) -> Iterator[tuple[int, str]]:
    """Itera linhas lógicas (com continuação ``\\``) já decodificadas em UTF-8.

    Raises:
        ObjValidationError: Linha longa demais ou bytes que não são UTF-8.
    """
    pending: list[str] = []
    pending_start = 0
    pending_size = 0
    number = 0
    with path.open("rb") as stream:
        while True:
            raw = stream.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            number += 1
            if len(raw) > MAX_LINE_BYTES:
                raise ObjValidationError(
                    f"{code_prefix}_LINE_TOO_LONG",
                    f"linha excede {MAX_LINE_BYTES} bytes; o arquivo parece corrompido.",
                    file=path,
                    line=number,
                )
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ObjValidationError(
                    f"{code_prefix}_ENCODING_INVALID",
                    "conteúdo não é UTF-8 válido; reexporte pelo Blender ou converta a codificação.",
                    file=path,
                    line=number,
                ) from exc
            if number == 1:
                text = text.lstrip("﻿")
            text = text.rstrip("\r\n")
            if text.endswith("\\"):
                if not pending:
                    pending_start = number
                pending.append(text[:-1])
                pending_size += len(raw)
                if pending_size > MAX_LINE_BYTES:  # milhões de continuações juntariam uma "linha" gigante na memória
                    raise ObjValidationError(
                        f"{code_prefix}_LINE_TOO_LONG",
                        f"linha lógica (com continuações '\\') excede {MAX_LINE_BYTES} bytes; o arquivo parece corrompido.",
                        file=path,
                        line=pending_start,
                    )
                continue
            if pending:
                pending.append(text)
                yield pending_start, " ".join(pending)
                pending = []
                pending_size = 0
            else:
                yield number, text
    if pending:
        yield pending_start, " ".join(pending)


def _confined_reference(raw: str, base: Path, root: Path, *, code_prefix: str, source: Path, line: int, label: str) -> Path:
    """Resolve uma referência relativa garantindo que permaneça dentro de ``root``.

    Args:
        raw: Texto da referência como aparece no arquivo.
        base: Pasta a partir da qual a referência é resolvida.
        root: Pasta de exportação que delimita o pacote.
        code_prefix: ``OBJ`` ou ``MTL`` (prefixo dos códigos de erro).
        source: Arquivo que contém a referência (para mensagens).
        line: Linha da referência.
        label: Descrição humana do recurso ("biblioteca MTL", "textura").

    Returns:
        Caminho absoluto resolvido do recurso existente.

    Raises:
        ObjValidationError: Referência vazia, absoluta, URL, fora da pasta ou ausente.
    """
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1].strip()
    if not value:
        raise ObjValidationError(f"{code_prefix}_PATH_EMPTY", f"{label} sem caminho.", file=source, line=line)
    if "\x00" in value:
        raise ObjValidationError(f"{code_prefix}_PATH_INVALID", f"{label} contém byte NUL.", file=source, line=line)
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PATH.match(normalized):
        raise ObjValidationError(
            f"{code_prefix}_PATH_NOT_PORTABLE",
            f"{label} usa caminho absoluto ({value!r}); exporte com path_mode='COPY' ou 'STRIP' para referências relativas.",
            file=source,
            line=line,
        )
    if _URL_SCHEME.match(normalized):
        raise ObjValidationError(
            f"{code_prefix}_PATH_NOT_PORTABLE",
            f"{label} usa URL/esquema ({value!r}); somente arquivos relativos à pasta de exportação são aceitos.",
            file=source,
            line=line,
        )
    try:
        candidate = (base / normalized).resolve()
    except (OSError, RuntimeError, ValueError) as exc:  # nome inválido no sistema de arquivos / laço de symlink
        raise ObjValidationError(f"{code_prefix}_PATH_INVALID", f"{label} não pôde ser resolvida: {value!r}.", file=source, line=line) from exc
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ObjValidationError(
            f"{code_prefix}_PATH_NOT_CONFINED",
            f"{label} escapa da pasta de exportação: {value!r}.",
            file=source,
            line=line,
        ) from exc
    if not candidate.is_file():
        raise ObjValidationError(
            f"{code_prefix}_REFERENCE_MISSING",
            f"{label} não encontrada: {value!r}. Verifique se as imagens existem em disco (não empacotadas) "
            "e se a exportação usou path_mode='COPY'.",
            file=source,
            line=line,
        )
    return candidate


def _parse_floats(tokens: list[str], *, code: str, label: str, file: Path, line: int) -> list[float]:
    values: list[float] = []
    for token in tokens:
        if _NUMBER.match(token) is None:
            raise ObjValidationError(code, f"{label} contém valor não numérico: {token!r}.", file=file, line=line)
        value = float(token)
        if not math.isfinite(value):
            raise ObjValidationError(code, f"{label} contém valor não finito: {token!r}.", file=file, line=line)
        values.append(value)
    return values


def _split_statement(text: str) -> tuple[str, str]:
    """Separa diretiva e argumentos por qualquer espaço em branco (espaço ou tab)."""
    parts = text.split(None, 1)
    return parts[0], (parts[1].strip() if len(parts) > 1 else "")


def _strip_inline_comment(text: str) -> str:
    position = text.find("#")
    return text if position < 0 else text[:position]


# ---------------------------------------------------------------------------
# MTL
# ---------------------------------------------------------------------------


def _texture_path_text(line_text: str, directive: str, *, file: Path, line: int) -> str:
    """Remove opções de uma diretiva ``map_*`` e devolve o caminho preservando espaços."""
    spans = [(match.group(0), match.start()) for match in re.finditer(r"\S+", line_text)]
    # spans[0] é a própria diretiva.
    index = 1
    while index < len(spans):
        token = spans[index][0]
        lowered = token.lower()
        if lowered in MTL_TEXTURE_VECTOR_OPTIONS:
            consumed = 0
            while consumed < 3 and index + 1 + consumed < len(spans) and _NUMBER.match(spans[index + 1 + consumed][0]):
                consumed += 1
            if consumed == 0:
                raise ObjValidationError(
                    "MTL_TEXTURE_OPTION_INVALID", f"opção {token} de {directive} exige 1 a 3 números.", file=file, line=line
                )
            index += 1 + consumed
            continue
        arity = MTL_TEXTURE_OPTION_ARITY.get(lowered)
        if arity is not None:
            if index + arity >= len(spans):
                raise ObjValidationError(
                    "MTL_TEXTURE_OPTION_INVALID",
                    f"opção {token} de {directive} exige {arity} argumento(s) antes do caminho.",
                    file=file,
                    line=line,
                )
            index += 1 + arity
            continue
        if token.startswith("-") and _NUMBER.match(token) is None and len(token) > 1 and index + 1 < len(spans):
            raise ObjValidationError(
                "MTL_TEXTURE_OPTION_INVALID", f"opção de textura desconhecida {token!r} em {directive}.", file=file, line=line
            )
        return line_text[spans[index][1]:].strip()
    raise ObjValidationError("MTL_TEXTURE_PATH_MISSING", f"{directive} não informa arquivo de textura.", file=file, line=line)


def validate_mtl_file(path: str | Path, *, root: str | Path | None = None) -> MtlValidationReport:
    """Valida uma biblioteca MTL e suas texturas.

    Args:
        path: Arquivo ``.mtl``.
        root: Pasta que delimita as referências (padrão: pasta do MTL).

    Returns:
        ``MtlValidationReport`` com materiais, texturas resolvidas e avisos.

    Raises:
        ObjValidationError: Arquivo ausente, sintaxe inválida, valor não finito,
            textura ausente/absoluta/fora da pasta.
    """
    mtl = Path(path).expanduser().resolve()
    boundary = Path(root).expanduser().resolve() if root is not None else mtl.parent
    if not mtl.is_file():
        raise ObjValidationError("MTL_FILE_MISSING", "biblioteca MTL ausente.", file=mtl)
    materials: dict[str, None] = {}
    textures: set[str] = set()
    warnings: list[Issue] = []
    unknown_seen: set[str] = set()
    current: str | None = None
    for line_number, text in _logical_lines(mtl, "MTL"):
        stripped = text.strip()
        if not stripped or stripped.startswith("#"):
            continue
        keyword, rest = _split_statement(stripped)
        keyword_lower = keyword.lower()
        location = f"{mtl.name}:{line_number}"
        if keyword_lower == "newmtl":
            if not rest:
                raise ObjValidationError("MTL_MATERIAL_NAME_MISSING", "newmtl sem nome de material.", file=mtl, line=line_number)
            if rest in materials:
                warnings.append(Issue(IssueLevel.WARNING, "MTL_DUPLICATE_MATERIAL", f"Material {rest!r} definido mais de uma vez.", location))
            materials.setdefault(rest, None)
            current = rest
            continue
        if current is None:
            raise ObjValidationError(
                "MTL_STATEMENT_OUTSIDE_MATERIAL",
                f"diretiva {keyword!r} aparece antes de qualquer newmtl.",
                file=mtl,
                line=line_number,
            )
        if keyword_lower in MTL_TEXTURE_DIRECTIVES:
            reference = _texture_path_text(stripped, keyword, file=mtl, line=line_number)
            resolved = _confined_reference(
                reference, mtl.parent, boundary, code_prefix="MTL", source=mtl, line=line_number, label=f"Textura de {keyword}"
            )
            textures.add(str(resolved))
            continue
        tokens = _strip_inline_comment(rest).split()
        if keyword_lower in MTL_COLOR_DIRECTIVES:
            if tokens and tokens[0].lower() in {"spectral", "xyz"}:
                if len(tokens) < 2:
                    raise ObjValidationError("MTL_VALUE_INVALID", f"{keyword} {tokens[0]} sem valores.", file=mtl, line=line_number)
                continue
            if len(tokens) not in {1, 3}:
                raise ObjValidationError("MTL_VALUE_INVALID", f"{keyword} exige 1 ou 3 números.", file=mtl, line=line_number)
            _parse_floats(tokens, code="MTL_VALUE_INVALID", label=keyword, file=mtl, line=line_number)
            continue
        if keyword_lower in MTL_SCALAR_DIRECTIVES:
            if keyword_lower == "d" and tokens and tokens[0].lower() == "-halo":
                tokens = tokens[1:]
            if len(tokens) != 1:
                raise ObjValidationError("MTL_VALUE_INVALID", f"{keyword} exige exatamente 1 número.", file=mtl, line=line_number)
            _parse_floats(tokens, code="MTL_VALUE_INVALID", label=keyword, file=mtl, line=line_number)
            continue
        if keyword_lower == "illum":
            if len(tokens) != 1 or not tokens[0].isdigit() or not MTL_ILLUM_RANGE[0] <= int(tokens[0]) <= MTL_ILLUM_RANGE[1]:
                raise ObjValidationError(
                    "MTL_VALUE_INVALID",
                    f"illum deve ser inteiro entre {MTL_ILLUM_RANGE[0]} e {MTL_ILLUM_RANGE[1]}.",
                    file=mtl,
                    line=line_number,
                )
            continue
        if keyword_lower not in unknown_seen:
            unknown_seen.add(keyword_lower)
            warnings.append(Issue(IssueLevel.WARNING, "MTL_UNKNOWN_STATEMENT", f"Diretiva MTL não reconhecida: {keyword!r}.", location))
    if not materials:
        warnings.append(Issue(IssueLevel.WARNING, "MTL_EMPTY", "Biblioteca MTL não define materiais.", mtl.name))
    return MtlValidationReport(
        path=str(mtl),
        materials=tuple(materials),
        textures=tuple(sorted(textures)),
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# OBJ
# ---------------------------------------------------------------------------


@dataclass
class _ObjState:
    """Estado mutável da varredura de um OBJ (interno)."""

    path: Path
    counts: dict[str, int] = field(default_factory=lambda: {"v": 0, "vt": 0, "vn": 0, "vp": 0})
    forward: dict[str, tuple[int, int]] = field(default_factory=dict)
    faces: int = 0
    triangles: int = 0
    polylines: int = 0
    points: int = 0
    curves: int = 0
    degenerate_faces: int = 0
    first_degenerate_line: int | None = None
    objects: list[str] = field(default_factory=list)
    materials_used: dict[str, int] = field(default_factory=dict)
    mtllibs: list[tuple[Path, int]] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    unknown_seen: set[str] = field(default_factory=set)

    def resolve(self, raw: str, kind: str, line: int) -> int:
        """Converte índice OBJ (1-based ou negativo relativo) em índice absoluto validado."""
        try:
            value = int(raw)
        except ValueError as exc:
            raise ObjValidationError("OBJ_FACE_INVALID", f"índice não inteiro: {raw!r}.", file=self.path, line=line) from exc
        count = self.counts[kind]
        if value == 0:
            raise ObjValidationError(
                "OBJ_INDEX_OUT_OF_RANGE", f"índice {kind} 0 é inválido (OBJ usa índices a partir de 1).", file=self.path, line=line
            )
        if value < 0:
            resolved = count + value + 1
            if resolved < 1:
                raise ObjValidationError(
                    "OBJ_INDEX_OUT_OF_RANGE",
                    f"índice relativo {kind} {value} aponta antes do primeiro elemento (existem {count}).",
                    file=self.path,
                    line=line,
                )
            return resolved
        if value > count:
            previous = self.forward.get(kind)
            if previous is None or value > previous[0]:
                self.forward[kind] = (value, line)
        return value


def _parse_element_tokens(state: _ObjState, tokens: list[str], keyword: str, line: int, *, allow_normals: bool) -> list[int]:
    """Valida tokens ``v[/vt[/vn]]`` de ``f``/``l``/``p``/``surf``; retorna índices de vértice."""
    shape: tuple[bool, bool] | None = None
    vertices: list[int] = []
    for token in tokens:
        match = _FACE_TOKEN.match(token)
        if match is None:
            raise ObjValidationError("OBJ_FACE_INVALID", f"elemento {keyword} malformado: {token!r}.", file=state.path, line=line)
        vertex_raw, texcoord_raw, normal_raw = match.group(1), match.group(2), match.group(3)
        has_texcoord = bool(texcoord_raw)
        has_normal = normal_raw is not None
        if texcoord_raw is not None and not texcoord_raw and not has_normal:
            raise ObjValidationError("OBJ_FACE_INVALID", f"elemento {keyword} malformado: {token!r}.", file=state.path, line=line)
        if has_normal and not allow_normals:
            raise ObjValidationError(
                "OBJ_FACE_INVALID", f"{keyword} não aceita normais ({token!r}).", file=state.path, line=line
            )
        current_shape = (has_texcoord, has_normal)
        if shape is None:
            shape = current_shape
        elif shape != current_shape:
            raise ObjValidationError(
                "OBJ_FACE_INVALID", f"{keyword} mistura formatos de índice (v, v/vt, v//vn, v/vt/vn).", file=state.path, line=line
            )
        vertices.append(state.resolve(vertex_raw, "v", line))
        if has_texcoord:
            state.resolve(texcoord_raw or "", "vt", line)
        if has_normal:
            state.resolve(normal_raw or "", "vn", line)
    return vertices


def _handle_obj_statement(state: _ObjState, keyword: str, rest: str, line: int) -> None:
    lowered = keyword.lower()
    path = state.path
    if lowered in {"v", "vt", "vn", "vp", "f", "fo", "l", "p", "curv", "curv2", "surf"}:
        tokens = _strip_inline_comment(rest).split()
    else:
        tokens = rest.split()
    if lowered == "v":
        if len(tokens) not in VERTEX_COMPONENT_COUNTS:
            raise ObjValidationError("OBJ_VERTEX_INVALID", "v exige 3, 4, 6 ou 7 números.", file=path, line=line)
        _parse_floats(tokens, code="OBJ_VERTEX_INVALID", label="v", file=path, line=line)
        state.counts["v"] += 1
    elif lowered in {"vt", "vp"}:
        low, high = TEXCOORD_COMPONENT_RANGE
        code = "OBJ_TEXCOORD_INVALID" if lowered == "vt" else "OBJ_PARAMETER_INVALID"
        if not low <= len(tokens) <= high:
            raise ObjValidationError(code, f"{lowered} exige de {low} a {high} números.", file=path, line=line)
        _parse_floats(tokens, code=code, label=lowered, file=path, line=line)
        state.counts[lowered] += 1
    elif lowered == "vn":
        if len(tokens) != NORMAL_COMPONENT_COUNT:
            raise ObjValidationError("OBJ_NORMAL_INVALID", "vn exige exatamente 3 números.", file=path, line=line)
        _parse_floats(tokens, code="OBJ_NORMAL_INVALID", label="vn", file=path, line=line)
        state.counts["vn"] += 1
    elif lowered in {"f", "fo"}:
        if len(tokens) < MIN_POLYGON_VERTICES:
            raise ObjValidationError("OBJ_FACE_INVALID", f"face com menos de {MIN_POLYGON_VERTICES} vértices.", file=path, line=line)
        vertices = _parse_element_tokens(state, tokens, "f", line, allow_normals=True)
        if len(set(vertices)) < len(vertices):
            state.degenerate_faces += 1
            if state.first_degenerate_line is None:
                state.first_degenerate_line = line
        state.faces += 1
        state.triangles += len(vertices) - 2
    elif lowered == "l":
        if len(tokens) < MIN_POLYLINE_VERTICES:
            raise ObjValidationError("OBJ_LINE_INVALID", f"l exige ao menos {MIN_POLYLINE_VERTICES} vértices.", file=path, line=line)
        _parse_element_tokens(state, tokens, "l", line, allow_normals=False)
        state.polylines += 1
    elif lowered == "p":
        if not tokens:
            raise ObjValidationError("OBJ_POINT_INVALID", "p exige ao menos 1 vértice.", file=path, line=line)
        for token in tokens:
            if "/" in token:
                raise ObjValidationError("OBJ_POINT_INVALID", f"p aceita apenas índices de vértice: {token!r}.", file=path, line=line)
            state.resolve(token, "v", line)
        state.points += 1
    elif lowered in {"curv", "curv2"}:
        offset = 2 if lowered == "curv" else 0
        minimum = offset + 2
        if len(tokens) < minimum:
            raise ObjValidationError("OBJ_CURVE_INVALID", f"{lowered} com argumentos insuficientes.", file=path, line=line)
        if offset:
            _parse_floats(tokens[:offset], code="OBJ_CURVE_INVALID", label=lowered, file=path, line=line)
        kind = "v" if lowered == "curv" else "vp"
        for token in tokens[offset:]:
            state.resolve(token, kind, line)
        state.curves += 1
    elif lowered == "surf":
        if len(tokens) < 5:
            raise ObjValidationError("OBJ_CURVE_INVALID", "surf exige 4 parâmetros e ao menos 1 vértice.", file=path, line=line)
        _parse_floats(tokens[:4], code="OBJ_CURVE_INVALID", label="surf", file=path, line=line)
        _parse_element_tokens(state, tokens[4:], "surf", line, allow_normals=True)
        state.curves += 1
    elif lowered == "o":
        name = rest.strip()
        if not name:
            state.warnings.append(Issue(IssueLevel.WARNING, "OBJ_OBJECT_NAME_MISSING", "Diretiva 'o' sem nome.", f"{path.name}:{line}"))
        else:
            state.objects.append(name)
    elif lowered == "g":
        return
    elif lowered == "s":
        value = rest.strip().lower()
        if value not in {"off", "on"} and not value.isdigit():
            state.warnings.append(
                Issue(IssueLevel.WARNING, "OBJ_SMOOTH_GROUP_INVALID", f"Grupo de suavização inválido: {rest.strip()!r}.", f"{path.name}:{line}")
            )
    elif lowered == "usemtl":
        name = rest.strip()
        if name:
            state.materials_used.setdefault(name, line)
    elif lowered == "mtllib":
        _register_mtllibs(state, rest, line)
    elif lowered in _OBJ_PASSTHROUGH:
        return
    elif lowered not in state.unknown_seen:
        state.unknown_seen.add(lowered)
        state.warnings.append(
            Issue(IssueLevel.WARNING, "OBJ_UNKNOWN_STATEMENT", f"Diretiva OBJ não reconhecida: {keyword!r}.", f"{path.name}:{line}")
        )


def _is_existing_file(root: Path, relative: str) -> bool:
    """``(root / relative)`` é um arquivo? Nomes inválidos (NUL, laço de symlink) contam como "não" em vez de lançar."""
    try:
        return "\x00" not in relative and (root / relative).resolve().is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def _register_mtllibs(state: _ObjState, rest: str, line: int) -> None:
    """Resolve ``mtllib``: tenta o resto da linha inteiro (nomes com espaço) e depois cada token."""
    root = state.path.parent
    value = rest.strip()
    if not value:
        raise ObjValidationError("OBJ_MTLLIB_INVALID", "mtllib sem arquivo.", file=state.path, line=line)
    # O Blender grava o nome inteiro (que pode conter espaços); a especificação permite
    # vários arquivos separados por espaço. O nome inteiro tem prioridade quando existe.
    if any(char.isspace() for char in value) and _is_existing_file(root, value.replace("\\", "/")):
        candidates = [value]
    else:
        candidates = value.split()
    for candidate in candidates:
        resolved = _confined_reference(
            candidate, root, root, code_prefix="OBJ", source=state.path, line=line, label="Biblioteca MTL"
        )
        if all(existing != resolved for existing, _ in state.mtllibs):
            state.mtllibs.append((resolved, line))


def validate_obj_file(path: str | Path) -> ObjValidationReport:
    """Valida um OBJ exportado e suas bibliotecas MTL/texturas sem Blender.

    Args:
        path: Arquivo ``.obj``.

    Returns:
        ``ObjValidationReport`` com contagens, materiais e arquivos auxiliares.

    Raises:
        ObjValidationError: Arquivo ausente/vazio, sintaxe inválida, índice fora do
            intervalo, ausência de geometria, MTL ausente/fora da pasta, material usado
            sem definição ou textura inválida.
    """
    obj = Path(path).expanduser().resolve()
    if not obj.is_file():
        raise ObjValidationError("OBJ_FILE_MISSING", "arquivo OBJ ausente.", file=obj)
    if obj.stat().st_size == 0:
        raise ObjValidationError("OBJ_FILE_EMPTY", "arquivo OBJ vazio.", file=obj)
    state = _ObjState(path=obj)
    for line_number, text in _logical_lines(obj, "OBJ"):
        stripped = text.strip()
        if not stripped or stripped.startswith("#"):
            continue
        keyword, rest = _split_statement(stripped)
        _handle_obj_statement(state, keyword, rest, line_number)

    for kind, (value, line) in sorted(state.forward.items()):
        if value > state.counts[kind]:
            raise ObjValidationError(
                "OBJ_INDEX_OUT_OF_RANGE",
                f"índice {kind} {value} excede a quantidade declarada ({state.counts[kind]}).",
                file=obj,
                line=line,
            )
    if state.counts["v"] == 0 or (state.faces + state.polylines + state.points + state.curves) == 0:
        raise ObjValidationError(
            "OBJ_NO_GEOMETRY",
            "OBJ não contém vértices e elementos (f/l/p/curv); verifique o escopo/seleção da exportação.",
            file=obj,
        )
    if state.degenerate_faces:
        state.warnings.append(
            Issue(
                IssueLevel.WARNING,
                "OBJ_DEGENERATE_FACE",
                f"{state.degenerate_faces} face(s) repetem vértices; limpe a malha (Merge by Distance).",
                f"{obj.name}:{state.first_degenerate_line}",
            )
        )

    libraries: list[MtlValidationReport] = []
    for library_path, _ in state.mtllibs:
        library = validate_mtl_file(library_path, root=obj.parent)
        libraries.append(library)
        state.warnings.extend(library.warnings)
    defined = {name for library in libraries for name in library.materials}
    for name, line in sorted(state.materials_used.items(), key=lambda item: item[1]):
        if libraries and name not in defined:
            raise ObjValidationError(
                "OBJ_MATERIAL_UNDEFINED",
                f"usemtl {name!r} não está definido nas bibliotecas MTL referenciadas.",
                file=obj,
                line=line,
            )
        if not libraries:
            state.warnings.append(
                Issue(IssueLevel.WARNING, "OBJ_MATERIAL_WITHOUT_LIBRARY", f"usemtl {name!r} sem mtllib declarada.", f"{obj.name}:{line}")
            )
            break

    return ObjValidationReport(
        path=str(obj),
        vertex_count=state.counts["v"],
        texcoord_count=state.counts["vt"],
        normal_count=state.counts["vn"],
        face_count=state.faces,
        triangle_count=state.triangles,
        polyline_count=state.polylines,
        point_count=state.points,
        curve_count=state.curves,
        object_names=tuple(state.objects),
        materials_used=tuple(sorted(state.materials_used)),
        material_libraries=tuple(libraries),
        warnings=tuple(state.warnings),
    )


# ---------------------------------------------------------------------------
# Exportação via Blender
# ---------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_bpy(bpy_module: Any | None) -> Any:
    if bpy_module is not None:
        return bpy_module
    try:
        import bpy  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ExportError("Exportação OBJ real exige execução dentro do Blender (bpy indisponível).") from exc
    return bpy


def _resolve_operator(bpy_module: Any) -> Any:
    category, name = OBJ_OPERATOR_PATH
    submodule = getattr(getattr(bpy_module, "ops", None), category, None)
    operator = getattr(submodule, name, None) if submodule is not None and name in dir(submodule) else None
    if operator is None or not callable(operator):
        raise ExportError(
            "Exportador OBJ (bpy.ops.wm.obj_export) indisponível nesta instalação do Blender; "
            "use Blender 4.2 LTS ou superior com o módulo de I/O Wavefront habilitado."
        )
    return operator


def operator_property_names(operator: Any) -> frozenset[str] | None:
    """Lista as propriedades RNA expostas por um operador ``bpy.ops``.

    Args:
        operator: Objeto chamável de ``bpy.ops`` (ou dublê de teste).

    Returns:
        Conjunto de identificadores, ou ``None`` quando a introspecção não é possível
        (dublês sem ``get_rna_type``); nesse caso o chamador deve usar só opções estáveis.
    """
    getter = getattr(operator, "get_rna_type", None)
    if not callable(getter):
        return None
    try:
        rna_type = getter()
    except (KeyError, RuntimeError, AttributeError, TypeError) as exc:
        LOGGER.debug("Introspecção RNA indisponível para o operador: %s", exc)
        return None
    properties = getattr(rna_type, "properties", None)
    if properties is None:
        return None
    names = {identifier for identifier in (getattr(item, "identifier", None) for item in properties) if isinstance(identifier, str)}
    names.discard("rna_type")
    return frozenset(names) or None


def default_obj_operator_options(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    supported: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Monta as opções padrão do operador OBJ compatíveis com a versão em execução.

    Args:
        filepath: Caminho absoluto de saída.
        selected_only: Exporta apenas a seleção.
        supported: Propriedades suportadas (``operator_property_names``) ou ``None``.

    Returns:
        Dicionário pronto para ``bpy.ops.wm.obj_export``; opções versionadas só entram
        quando ``supported`` confirma que existem.
    """
    options: dict[str, Any] = {"filepath": str(filepath), "export_selected_objects": bool(selected_only)}
    for name, value in _CORE_DEFAULTS.items():
        if supported is None or name in supported:
            options[name] = value
    if supported is not None:
        for name, value in _VERSIONED_DEFAULTS.items():
            if name in supported:
                options[name] = value
    dropped = sorted(name for name in (*_CORE_DEFAULTS, *_VERSIONED_DEFAULTS) if name not in options)
    if dropped:
        LOGGER.debug("Opções OBJ omitidas por não existirem nesta versão: %s", ", ".join(dropped))
    return options


def _merge_user_options(options: dict[str, Any], user: Mapping[str, Any] | None, supported: frozenset[str] | None) -> dict[str, Any]:
    if user is None:
        return options
    if not isinstance(user, Mapping):
        raise ExportOptionError(f"operator_options deve ser um dicionário; recebido: {type(user).__name__}.")
    for key in user:
        if not isinstance(key, str) or not key:
            raise ExportOptionError(f"Nome de opção OBJ inválido: {key!r}.")
        if key in _RESERVED_OPTIONS:
            raise ExportOptionError(
                f"A opção {key!r} é controlada pelo exportador (use os parâmetros filepath/selected_only)."
            )
        if supported is not None and key not in supported:
            raise ExportOptionError(
                f"A opção {key!r} não existe em bpy.ops.wm.obj_export nesta versão do Blender; remova-a ou atualize o Blender."
            )
    merged = dict(options)
    merged.update(user)
    return merged


def export_obj(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    bpy_module: Any | None = None,
    operator_options: dict[str, Any] | None = None,
) -> ExportArtifact:
    """Exporta OBJ/MTL pelo operador oficial e valida o resultado.

    Args:
        filepath: Caminho do ``.obj`` de saída (a pasta é criada quando necessário).
        selected_only: Exporta apenas os objetos selecionados.
        bpy_module: Módulo ``bpy`` injetável (testes); padrão importa ``bpy``.
        operator_options: Opções extras/overrides do operador (``filepath`` e
            ``export_selected_objects`` são reservadas).

    Returns:
        ``ExportArtifact`` com ``format="obj"``, SHA-256 e auxiliares (MTL, texturas).

    Raises:
        ValueError: Extensão diferente de ``.obj``.
        ExportOptionError: Opção reservada, desconhecida ou de tipo inválido.
        ExportError: ``bpy`` ou operador indisponível, exceção/status diferente de FINISHED.
        ObjValidationError: Arquivo gerado estruturalmente inválido.
    """
    path = Path(filepath).expanduser().resolve()
    if path.suffix.lower() != OBJ_SUFFIX:
        raise ValueError(f"A extensão do caminho ({path.suffix or 'sem extensão'}) não corresponde a OBJ ({OBJ_SUFFIX}).")
    module = _load_bpy(bpy_module)
    operator = _resolve_operator(module)
    supported = operator_property_names(operator)
    options = _merge_user_options(default_obj_operator_options(path, selected_only=selected_only, supported=supported), operator_options, supported)
    path.parent.mkdir(parents=True, exist_ok=True)
    LOGGER.info("Exportando OBJ para %s", path.name)
    try:
        status = operator(**options)
    except (RuntimeError, TypeError, ValueError, OSError) as exc:
        raise ExportError(f"Operador OBJ lançou exceção: {exc}") from exc
    if not isinstance(status, (set, frozenset, list, tuple)) or "FINISHED" not in status:
        raise ExportError(f"Operador OBJ não concluiu a exportação; status={status!r}.")
    report = validate_obj_file(path)
    for warning in report.warnings:
        LOGGER.warning("%s %s: %s", warning.code, warning.path, warning.message)
    return ExportArtifact(
        path=str(path),
        format="obj",
        size_bytes=path.stat().st_size,
        sha256=_file_sha256(path),
        auxiliary_files=report.auxiliary_files,
        exporter=OBJ_OPERATOR_IDNAME,
    )


__all__ = [
    "ExportError",
    "ExportOptionError",
    "MtlValidationReport",
    "OBJ_OPERATOR_IDNAME",
    "ObjValidationError",
    "ObjValidationReport",
    "default_obj_operator_options",
    "export_obj",
    "operator_property_names",
    "validate_mtl_file",
    "validate_obj_file",
]
