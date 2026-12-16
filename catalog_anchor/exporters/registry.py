"""Registro de exportadores por plugin (P3-1): opções, validação e extensões.

Propósito
    Dar um ponto único de descoberta aos exportadores (FBX, glTF/GLB, OBJ, USD e a cadeia
    glTF + ``gltfpack``) sem alterar suas implementações. Cada :class:`Exporter` declara:

    * ``extensions``: sufixos aceitos (``.fbx``, ``.glb``...), conferidos antes de qualquer
      chamada ao Blender;
    * ``options``: :class:`ExportOption` com tipo, faixa e valores permitidos das opções de
      operador mais usadas; ``reserved_options`` são controladas pelo exportador e recusadas;
    * ``validate_file``: validação estrutural do arquivo gerado (a mesma de cada módulo).

    Todos os exportadores registrados são chamados com a assinatura de
    :func:`catalog_anchor.exporters.fbx.export_fbx`::

        export(filepath, *, selected_only=True, bpy_module=None, operator_options=None) -> ExportArtifact

Limites
    * Opções não declaradas em ``options`` são repassadas ao operador do Blender, que as
      valida em tempo de execução (OBJ/USD consultam o RNA do operador). Só ``gltfpack`` é
      estrito: seu mapeamento é validado por ``GltfpackOptions.from_mapping``.
    * ``gltfpack`` é um pós-processador: o exportador registrado exporta um GLB temporário
      (``export_gltf``), otimiza-o com o executável externo e grava o destino de forma atômica.
      Para otimizar um GLB já existente use ``optimize_glb``.
    * Este módulo não importa ``bpy``; o Blender só é tocado dentro dos exportadores.
"""

from __future__ import annotations

import dataclasses
import math
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.results import ExportArtifact
from . import fbx as _fbx
from . import gltf as _gltf
from . import gltfpack as _gltfpack
from . import obj as _obj
from . import usd as _usd

ExportCallable = Callable[..., ExportArtifact]

OPTION_KINDS = ("bool", "int", "float", "str", "enum", "enum_set", "any")


class ExporterRegistryError(ValueError):
    """Registro inválido: identificador duplicado/desconhecido ou extensão incompatível."""


class ExporterOptionError(ValueError):
    """Opções de exportação inválidas segundo o :class:`Exporter` (antes de chamar o Blender)."""


@dataclass(frozen=True)
class ExportOption:
    """Especificação de uma opção de exportação.

    Attributes:
        name: Nome da opção (chave de ``operator_options``).
        kind: ``bool``, ``int``, ``float``, ``str``, ``enum``, ``enum_set`` ou ``any``.
        default: Valor padrão aplicado pelo exportador (``None`` = decidido pelo Blender).
        description: Texto curto para UI/documentação.
        choices: Valores válidos de ``enum``/``enum_set``.
        minimum: Limite inferior inclusivo de ``int``/``float``.
        maximum: Limite superior inclusivo de ``int``/``float``.
        exclusive_minimum: ``True`` torna ``minimum`` exclusivo (por exemplo escala > 0).
    """

    name: str
    kind: str = "any"
    default: Any = None
    description: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    exclusive_minimum: bool = False

    def __post_init__(self) -> None:
        if not self.name:
            raise ExporterRegistryError("ExportOption.name não pode ser vazio.")
        if self.kind not in OPTION_KINDS:
            raise ExporterRegistryError(f"Tipo de opção desconhecido para {self.name!r}: {self.kind!r} (válidos: {', '.join(OPTION_KINDS)}).")
        if self.kind in {"enum", "enum_set"} and not self.choices:
            raise ExporterRegistryError(f"A opção {self.name!r} do tipo {self.kind} exige 'choices'.")

    def validate(self, value: Any) -> Any:
        """Valida e normaliza ``value``.

        Raises:
            ExporterOptionError: Tipo, faixa ou valor fora de ``choices``.
        """
        kind = self.kind
        if kind == "any":
            return value
        if kind == "bool":
            if not isinstance(value, bool):
                raise self._error(value, "um booleano")
            return value
        if kind in {"int", "float"}:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind == "int" and not isinstance(value, int)):
                raise self._error(value, "um inteiro" if kind == "int" else "um número")
            if not math.isfinite(value):
                raise self._error(value, "um número finito")
            number = value if kind == "int" else float(value)
            if self.minimum is not None and (number <= self.minimum if self.exclusive_minimum else number < self.minimum):
                raise self._error(value, f"{'>' if self.exclusive_minimum else '>='} {self.minimum:g}")
            if self.maximum is not None and number > self.maximum:
                raise self._error(value, f"<= {self.maximum:g}")
            return number
        if kind == "str":
            if not isinstance(value, str):
                raise self._error(value, "um texto")
            return value
        if kind == "enum":
            if not isinstance(value, str) or value not in self.choices:
                raise self._error(value, f"um de {', '.join(self.choices)}")
            return value
        if isinstance(value, (str, bytes)) or not isinstance(value, (set, frozenset, list, tuple)):
            raise self._error(value, "um conjunto de textos")
        invalid = sorted(str(item) for item in value if not isinstance(item, str) or item not in self.choices)
        if invalid:
            raise self._error(invalid, f"itens de {', '.join(self.choices)}")
        return set(value)

    def _error(self, value: Any, expected: str) -> ExporterOptionError:
        return ExporterOptionError(f"Opção {self.name!r} inválida: esperado {expected}; recebido {value!r}.")

    def to_dict(self) -> dict[str, Any]:
        """Descrição JSON-serializável da opção."""
        return {
            "name": self.name, "kind": self.kind,
            "default": sorted(self.default) if isinstance(self.default, (set, frozenset)) else self.default,
            "description": self.description, "choices": list(self.choices),
            "minimum": self.minimum, "maximum": self.maximum, "exclusive_minimum": self.exclusive_minimum,
        }


@dataclass(frozen=True)
class Exporter:
    """Exportador registrável (somente dados e callables; sem estado).

    Attributes:
        id: Identificador estável em minúsculas (``fbx``, ``gltf``...).
        label: Nome de exibição.
        extensions: Sufixos aceitos, em minúsculas e com ponto.
        export_fn: Função com a assinatura de ``export_fbx``.
        validate_fn: Valida o arquivo gerado (lança a exceção do próprio módulo).
        options: Opções declaradas.
        reserved_options: Chaves controladas pelo exportador (recusadas em ``operator_options``).
        options_validator: Validador estrito opcional (sobrepõe a validação por ``options``).
        postprocess: ``True`` para cadeias que dependem de ferramenta externa (``gltfpack``).
        description: Texto curto.
    """

    id: str
    label: str
    extensions: tuple[str, ...]
    export_fn: ExportCallable
    validate_fn: Callable[[str | Path], Any]
    options: tuple[ExportOption, ...] = ()
    reserved_options: frozenset[str] = frozenset()
    options_validator: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None
    postprocess: bool = False
    description: str = ""
    _by_name: Mapping[str, ExportOption] = field(init=False, repr=False, compare=False, hash=False, default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id or self.id != self.id.lower() or not self.id.replace("_", "").isalnum():
            raise ExporterRegistryError(f"Identificador de exportador inválido: {self.id!r} (use minúsculas, dígitos e '_').")
        if not self.extensions or any(not ext.startswith(".") or ext != ext.lower() or len(ext) < 2 for ext in self.extensions):
            raise ExporterRegistryError(f"Extensões inválidas em {self.id!r}: {self.extensions!r} (use '.ext' em minúsculas).")
        names = [item.name for item in self.options]
        if len(set(names)) != len(names):
            raise ExporterRegistryError(f"Opções duplicadas em {self.id!r}.")
        clash = sorted(set(names) & set(self.reserved_options))
        if clash:
            raise ExporterRegistryError(f"Opções declaradas e reservadas ao mesmo tempo em {self.id!r}: {', '.join(clash)}.")
        object.__setattr__(self, "_by_name", {item.name: item for item in self.options})

    def supports(self, path: str | Path) -> bool:
        """Indica se a extensão de ``path`` é aceita."""
        return Path(path).suffix.lower() in self.extensions

    def validate_path(self, path: str | Path) -> Path:
        """Confere a extensão de ``path``.

        Raises:
            ExporterRegistryError: Extensão ausente ou não suportada.
        """
        target = Path(path)
        if not self.supports(target):
            raise ExporterRegistryError(
                f"O exportador {self.id!r} aceita {', '.join(self.extensions)}; recebido: {target.suffix or 'sem extensão'}."
            )
        return target

    def validate_options(self, options: Mapping[str, Any] | None) -> dict[str, Any]:
        """Valida ``operator_options`` e devolve uma cópia normalizada.

        Raises:
            ExporterOptionError: Não é mapeamento, chave reservada ou valor inválido.
        """
        if options is None:
            return {}
        if not isinstance(options, Mapping):
            raise ExporterOptionError(f"As opções devem ser um mapeamento; recebido {type(options).__name__}.")
        reserved = sorted(str(key) for key in options if key in self.reserved_options)
        if reserved:
            raise ExporterOptionError(
                f"As opções {', '.join(reserved)} são controladas pelo exportador {self.id!r}; use os parâmetros do export."
            )
        if self.options_validator is not None:
            return self.options_validator(options)
        normalized: dict[str, Any] = {}
        for key, value in options.items():
            spec = self._by_name.get(key)
            normalized[key] = spec.validate(value) if spec is not None else value
        return normalized

    def export(
        self,
        filepath: str | Path,
        *,
        selected_only: bool = True,
        bpy_module: Any | None = None,
        operator_options: Mapping[str, Any] | None = None,
    ) -> ExportArtifact:
        """Valida extensão e opções e executa o exportador.

        Raises:
            ExporterRegistryError: Extensão incompatível.
            ExporterOptionError: Opções inválidas.
            Exception: Erros do próprio exportador (``ExportError`` e derivados).
        """
        self.validate_path(filepath)
        options = self.validate_options(operator_options)
        return self.export_fn(filepath, selected_only=selected_only, bpy_module=bpy_module, operator_options=options)

    def validate_file(self, path: str | Path) -> Any:
        """Valida estruturalmente um arquivo já gerado (não altera o arquivo)."""
        return self.validate_fn(path)

    def describe(self) -> dict[str, Any]:
        """Descrição JSON-serializável (UI, CLI, documentação)."""
        return {
            "id": self.id, "label": self.label, "extensions": list(self.extensions),
            "postprocess": self.postprocess, "description": self.description,
            "reserved_options": sorted(self.reserved_options), "options": [item.to_dict() for item in self.options],
        }


class ExporterRegistry:
    """Coleção ordenada (por registro) de :class:`Exporter` com busca por id e extensão."""

    def __init__(self, exporters: Iterable[Exporter] = ()) -> None:
        self._items: dict[str, Exporter] = {}
        for item in exporters:
            self.register(item)

    def register(self, exporter: Exporter, *, replace: bool = False) -> Exporter:
        """Registra ``exporter``.

        Raises:
            ExporterRegistryError: Tipo inválido ou id já registrado (sem ``replace``).
        """
        if not isinstance(exporter, Exporter):
            raise ExporterRegistryError(f"Esperado Exporter; recebido {type(exporter).__name__}.")
        if exporter.id in self._items and not replace:
            raise ExporterRegistryError(f"Já existe um exportador {exporter.id!r}; use replace=True para substituí-lo.")
        self._items[exporter.id] = exporter
        return exporter

    def unregister(self, exporter_id: str) -> Exporter:
        """Remove e devolve um exportador.

        Raises:
            ExporterRegistryError: Id desconhecido.
        """
        exporter = self.get(exporter_id)
        del self._items[exporter_id]
        return exporter

    def get(self, exporter_id: str) -> Exporter:
        """Busca por id.

        Raises:
            ExporterRegistryError: Id desconhecido (a mensagem lista os disponíveis).
        """
        try:
            return self._items[str(exporter_id).lower()]
        except KeyError:
            raise ExporterRegistryError(
                f"Exportador desconhecido: {exporter_id!r}; disponíveis: {', '.join(self._items) or 'nenhum'}."
            ) from None

    def for_path(self, path: str | Path, *, include_postprocess: bool = False) -> tuple[Exporter, ...]:
        """Exportadores cuja extensão aceita ``path`` (na ordem de registro).

        Args:
            path: Caminho de saída.
            include_postprocess: Inclui cadeias com ferramenta externa (``gltfpack``).
        """
        return tuple(
            item for item in self._items.values()
            if item.supports(path) and (include_postprocess or not item.postprocess)
        )

    def resolve(self, path: str | Path) -> Exporter:
        """Exportador padrão (não pós-processador) para a extensão de ``path``.

        Raises:
            ExporterRegistryError: Nenhum exportador aceita a extensão.
        """
        found = self.for_path(path)
        if not found:
            raise ExporterRegistryError(
                f"Nenhum exportador registrado aceita {Path(path).suffix or 'sem extensão'}; extensões: {', '.join(self.extensions())}."
            )
        return found[0]

    def ids(self) -> tuple[str, ...]:
        """Identificadores na ordem de registro."""
        return tuple(self._items)

    def extensions(self) -> tuple[str, ...]:
        """União ordenada das extensões de todos os exportadores."""
        return tuple(sorted({ext for item in self._items.values() for ext in item.extensions}))

    def __contains__(self, exporter_id: object) -> bool:
        return isinstance(exporter_id, str) and exporter_id.lower() in self._items

    def __iter__(self) -> Iterator[Exporter]:
        return iter(tuple(self._items.values()))

    def __len__(self) -> int:
        return len(self._items)


# ---------------------------------------------------------------------------
# Cadeia glTF + gltfpack
# ---------------------------------------------------------------------------


def export_gltfpack(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    bpy_module: Any | None = None,
    operator_options: dict[str, Any] | None = None,
) -> ExportArtifact:
    """Exporta GLB, otimiza com o ``gltfpack`` externo e grava ``filepath`` (``.glb``).

    O GLB intermediário vive em uma pasta temporária ao lado do destino e é removido ao final;
    o destino só é substituído após a verificação do resultado (troca atômica de ``optimize_glb``).

    Args:
        filepath: Destino ``.glb``.
        selected_only: Exporta apenas a seleção.
        bpy_module: Módulo ``bpy`` injetável (testes).
        operator_options: Campos de ``GltfpackOptions`` (``compression``, ``keep_nodes``...).

    Returns:
        ``ExportArtifact`` do GLB otimizado.

    Raises:
        ValueError: Extensão diferente de ``.glb`` ou opções inválidas.
        ExportError: Falha do exportador glTF ou do ``gltfpack`` (``GltfpackError``).
    """
    path = Path(filepath).expanduser().resolve()
    if path.suffix.lower() != ".glb":
        raise ExporterRegistryError(f"gltfpack grava somente .glb; recebido: {path.suffix or 'sem extensão'}.")
    options = _gltfpack.GltfpackOptions.from_mapping(operator_options or {})
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".catalog-gltfpack-", dir=path.parent) as stage:
        staged = Path(stage) / path.name
        _gltf.export_gltf(staged, selected_only=selected_only, export_format="GLB", bpy_module=bpy_module)
        result = _gltfpack.optimize_glb(staged, path, options=options, overwrite=True)
    if result.artifact is None:
        raise _gltf.ExportError("O gltfpack terminou sem gerar o artefato final; verifique o destino.")
    return result.artifact


def _gltfpack_option_specs() -> tuple[ExportOption, ...]:
    """Especificações derivadas dos campos de ``GltfpackOptions``."""
    kinds = {"bool": "bool", "int": "int", "float": "float", "str": "str"}
    specs = []
    for item in dataclasses.fields(_gltfpack.GltfpackOptions):
        base = str(item.type).split("|")[0].strip()
        default = item.default if item.default is not dataclasses.MISSING else None
        specs.append(ExportOption(item.name, kinds.get(base, "any"), default, f"Opção gltfpack: {item.name}."))
    return tuple(specs)


def _gltfpack_validate_options(options: Mapping[str, Any]) -> dict[str, Any]:
    _gltfpack.GltfpackOptions.from_mapping(options)  # lança GltfpackOptionError (ValueError)
    return dict(options)


# ---------------------------------------------------------------------------
# Registro padrão
# ---------------------------------------------------------------------------

_AXES = ("X", "Y", "Z", "-X", "-Y", "-Z")
_OBJ_AXES = ("X", "Y", "Z", "NEGATIVE_X", "NEGATIVE_Y", "NEGATIVE_Z")


def _flag(name: str, default: bool, description: str) -> ExportOption:
    return ExportOption(name, "bool", default, description)


def default_exporters() -> tuple[Exporter, ...]:
    """Exportadores nativos, na ordem de registro: fbx, gltf, obj, usd, gltfpack."""
    scale = {"minimum": 0.0, "exclusive_minimum": True}
    return (
        Exporter(
            id="fbx", label="FBX", extensions=(".fbx",), export_fn=_fbx.export_fbx, validate_fn=_fbx.validate_fbx_file,
            reserved_options=frozenset({"filepath", "use_selection"}),
            description="FBX via bpy.ops.export_scene.fbx.",
            options=(
                ExportOption("axis_forward", "enum", "-Z", "Eixo frontal.", choices=_AXES),
                ExportOption("axis_up", "enum", "Y", "Eixo vertical.", choices=_AXES),
                ExportOption("apply_scale_options", "enum", "FBX_SCALE_ALL", "Como aplicar a escala.",
                             choices=("FBX_SCALE_NONE", "FBX_SCALE_UNITS", "FBX_SCALE_CUSTOM", "FBX_SCALE_ALL")),
                ExportOption("global_scale", "float", 1.0, "Escala global.", **scale),
                ExportOption("object_types", "enum_set", {"MESH", "EMPTY", "ARMATURE"}, "Tipos de objeto exportados.",
                             choices=("EMPTY", "CAMERA", "LIGHT", "ARMATURE", "MESH", "OTHER")),
                _flag("use_active_collection", False, "Somente a coleção ativa."),
                _flag("use_mesh_modifiers", True, "Aplica modificadores."),
                _flag("use_mesh_modifiers_render", True, "Usa modificadores de render."),
                _flag("use_custom_props", True, "Exporta propriedades customizadas."),
                _flag("use_metadata", True, "Grava metadados."),
                _flag("use_visible", False, "Somente objetos visíveis."),
                _flag("apply_unit_scale", True, "Aplica a escala de unidades."),
                _flag("bake_anim", False, "Exporta animações."),
                _flag("use_triangles", False, "Triangula a malha."),
                _flag("add_leaf_bones", False, "Adiciona ossos folha."),
            ),
        ),
        Exporter(
            id="gltf", label="glTF 2.0", extensions=(".glb", ".gltf"), export_fn=_gltf.export_gltf,
            validate_fn=_gltf.validate_gltf_file, reserved_options=frozenset({"filepath", "export_format", "use_selection"}),
            description="glTF/GLB via bpy.ops.export_scene.gltf; o formato segue a extensão.",
            options=(
                _flag("export_yup", True, "Converte para Y-up."),
                _flag("export_animations", False, "Exporta animações."),
                _flag("export_cameras", False, "Exporta câmeras."),
                _flag("export_lights", False, "Exporta luzes."),
                _flag("export_extras", True, "Exporta propriedades customizadas como extras."),
                ExportOption("export_materials", "enum", "EXPORT", "Política de materiais.",
                             choices=("EXPORT", "PLACEHOLDER", "NONE")),
            ),
        ),
        Exporter(
            id="obj", label="Wavefront OBJ", extensions=(".obj",), export_fn=_obj.export_obj,
            validate_fn=_obj.validate_obj_file, reserved_options=frozenset(_obj._RESERVED_OPTIONS),
            description="OBJ/MTL via bpy.ops.wm.obj_export.",
            options=(
                ExportOption("forward_axis", "enum", "NEGATIVE_Z", "Eixo frontal.", choices=_OBJ_AXES),
                ExportOption("up_axis", "enum", "Y", "Eixo vertical.", choices=_OBJ_AXES),
                ExportOption("global_scale", "float", 1.0, "Escala global.", **scale),
                _flag("apply_modifiers", True, "Aplica modificadores."),
                _flag("export_uv", True, "Exporta UVs."),
                _flag("export_normals", True, "Exporta normais."),
                _flag("export_colors", False, "Exporta cores de vértice."),
                _flag("export_materials", True, "Exporta o MTL."),
                ExportOption("path_mode", "enum", "COPY", "Política de caminhos de textura.",
                             choices=("AUTO", "ABSOLUTE", "RELATIVE", "MATCH", "STRIP", "COPY")),
                _flag("export_triangulated_mesh", False, "Triangula a malha."),
            ),
        ),
        Exporter(
            id="usd", label="OpenUSD", extensions=tuple(sorted(_usd.USD_SUFFIX_FORMATS)), export_fn=_usd.export_usd,
            validate_fn=_usd.validate_usd_file, reserved_options=frozenset(_usd._RESERVED_OPTIONS),
            description="USD/USDA/USDC/USDZ via bpy.ops.wm.usd_export; a codificação segue a extensão.",
            options=(
                _flag("export_animation", False, "Exporta animações."),
                _flag("export_uvmaps", True, "Exporta UVs."),
                _flag("export_normals", True, "Exporta normais."),
                _flag("export_materials", True, "Exporta materiais."),
                _flag("use_instancing", False, "Usa instâncias USD."),
                _flag("generate_preview_surface", True, "Gera UsdPreviewSurface."),
                _flag("relative_paths", True, "Caminhos relativos para texturas."),
                ExportOption("evaluation_mode", "enum", "RENDER", "Modo de avaliação.", choices=("RENDER", "VIEWPORT")),
            ),
        ),
        Exporter(
            id="gltfpack", label="glTF + gltfpack", extensions=(".glb",), export_fn=export_gltfpack,
            validate_fn=_gltfpack.summarize_gltf, options=_gltfpack_option_specs(),
            options_validator=_gltfpack_validate_options, postprocess=True,
            description="GLB otimizado pelo gltfpack externo (exporta GLB temporário e otimiza).",
        ),
    )


#: Registro padrão do pacote; plugins podem chamar :func:`register_exporter`.
REGISTRY = ExporterRegistry(default_exporters())


def register_exporter(exporter: Exporter, *, replace: bool = False) -> Exporter:
    """Registra ``exporter`` no :data:`REGISTRY` padrão."""
    return REGISTRY.register(exporter, replace=replace)


def get_exporter(exporter_id: str) -> Exporter:
    """Busca um exportador do :data:`REGISTRY` padrão por id."""
    return REGISTRY.get(exporter_id)


def list_exporters() -> tuple[Exporter, ...]:
    """Exportadores do :data:`REGISTRY` padrão, na ordem de registro."""
    return tuple(REGISTRY)


def exporter_for_path(path: str | Path) -> Exporter:
    """Exportador padrão para a extensão de ``path`` (ver :meth:`ExporterRegistry.resolve`)."""
    return REGISTRY.resolve(path)


__all__ = [
    "ExportOption",
    "Exporter",
    "ExporterOptionError",
    "ExporterRegistry",
    "ExporterRegistryError",
    "REGISTRY",
    "default_exporters",
    "export_gltfpack",
    "exporter_for_path",
    "get_exporter",
    "list_exporters",
    "register_exporter",
]
