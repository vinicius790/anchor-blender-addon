"""Perfis de destino (engines e plataformas) e convenções de formato, sem dependência de ``bpy``.

Propósito
    Um :class:`TargetProfile` declara, para um destino (Unreal, Unity, Godot, Web, Mobile,
    produto Web), os formatos aceitos, as convenções de eixos que o exportador deve
    gravar em cada formato, capacidades (sockets, colisões, LODs, animação), versões de
    engine verificadas e, opcionalmente, um orçamento técnico padrão (:class:`Budget`).

Limites
    * Perfis descrevem convenções *declaradas* e orçamentos de referência; não provam que a
      importação na engine funciona. Isso é responsabilidade da verificação externa
      (import golden, Khronos glTF Validator) registrada no manifesto.
    * Os orçamentos de ``mobile`` e ``web_product`` são pontos de partida conservadores e
      devem ser ajustados por projeto (presets e ``catalog_anchor.toml`` em ``core.config``).
    * ``Budget``, ``RuleOptions`` e ``RULE_GROUPS`` vivem em :mod:`catalog_anchor.core.models`
      e são reexportados aqui por compatibilidade: é o mesmo objeto, nunca uma cópia.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Final

from .models import (
    KNOWN_EXPORT_FORMATS,
    RULE_GROUPS,
    Budget,
    ModelValidationError,
    RuleOptions,
    is_identifier,
)

#: Formatos glTF 2.0 (mesma convenção de eixos: +Y up, +Z forward).
GLTF_FORMATS: frozenset[str] = frozenset({"GLB", "GLTF", "GLTF_SEPARATE"})
#: Formatos USD (o USDZ é um pacote USD; mesma convenção de eixos).
USD_FORMATS: frozenset[str] = frozenset({"USD", "USDZ"})
#: Codificações USD explícitas (``.usda`` texto, ``.usdc`` binário): mesma convenção de eixos do USD.
USD_ENCODING_FORMATS: frozenset[str] = frozenset({"USDA", "USDC"})

#: Eixo com sinal opcional, como aceito pelos exportadores do Blender (``-Z``, ``Y``, ``+Z``).
_AXIS_PATTERN = re.compile(r"[+-]?[XYZ]")
#: Versão de engine/runtime: componentes numéricos separados por ponto (``5.4``, ``2022.3``).
_VERSION_PATTERN = re.compile(r"\d+(?:\.\d+)*")


class ProfileError(ModelValidationError):
    """Perfil de destino inconsistente ou consulta de formato sem convenção definida."""

    prefix = "Perfil inválido"


class UnknownProfileError(ProfileError):
    """Identificador de perfil inexistente em :data:`PROFILES`."""

    prefix = "Perfil desconhecido"


def _axis_letter(axis: str) -> str:
    return axis.lstrip("+-")


def _axis_errors(owner: str, forward: object, up: object) -> list[str]:
    errors: list[str] = []
    for label, value in (("forward", forward), ("up", up)):
        if not isinstance(value, str) or _AXIS_PATTERN.fullmatch(value) is None:
            errors.append(f"{owner} {label} deve ser um eixo como '-Z', 'Y' ou '+Z'; recebido: {value!r}.")
    if not errors and _axis_letter(str(forward)) == _axis_letter(str(up)):
        errors.append(f"{owner}: forward ({forward}) e up ({up}) não podem usar o mesmo eixo.")
    return errors


def _text_tuple_errors(name: str, value: object) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        return [f"{name} deve ser uma tupla de textos; recebido: {type(value).__name__}."]
    bad = [repr(item) for item in value if not isinstance(item, str) or not item.strip()]
    return [f"{name} contém itens vazios ou não textuais: {', '.join(bad)}."] if bad else []


@dataclass(frozen=True)
class TargetProfile:
    """Destino de exportação com convenções de formato, capacidades e orçamento padrão.

    Os campos de eixo descrevem o que o *arquivo exportado* deve declarar, não a
    orientação da cena Blender (que é sempre ``-Y`` forward / ``Z`` up).

    Attributes:
        id: Identificador ``snake_case`` estável (chave de :data:`PROFILES`).
        label: Nome legível para UI.
        default_format: Formato padrão; precisa estar em ``supported_formats``.
        supported_formats: Formatos aceitos (normalizados em maiúsculas, sem repetição).
        fbx_axis_forward: Eixo forward gravado em FBX.
        fbx_axis_up: Eixo up gravado em FBX.
        gltf_axis_forward: Convenção glTF 2.0 (``+Z``); informativa, o padrão é fixo.
        gltf_axis_up: Convenção glTF 2.0 (``+Y``); informativa, o padrão é fixo.
        unit_name: Unidade de destino declarada no manifesto.
        supports_sockets: Destino consome empties ``SOCKET_``.
        supports_collisions: Destino consome colisões ``UCX_``/``UBX_``/``USP_``/``UCP_``.
        supports_lods: Destino consome cadeias ``_LODn``.
        supports_animations: Destino consome armatures/actions.
        minimum_uv_layers: Mínimo de UV layers por mesh renderizável.
        notes: Notas técnicas exibidas na UI e no manifesto.
        engine_dependencies: Plugins/pacotes exigidos no destino.
        budget: Orçamento técnico padrão; ``None`` quando o destino não impõe limites.
        engine_versions: Versões da engine verificadas (prefixos ``major.minor``).
        obj_axis_forward: Eixo forward do OBJ (padrão do ``wm.obj_export``: ``-Z``).
        obj_axis_up: Eixo up do OBJ (padrão do ``wm.obj_export``: ``Y``).
        usd_axis_forward: Eixo forward do USD; ``-Y`` = orientação nativa do Blender.
        usd_axis_up: Eixo up do USD; ``Z`` = nativo (o stage declara ``upAxis``).

    Raises:
        ProfileError: Identificador, formatos, eixos, versões ou orçamento inválidos.
    """

    id: str
    label: str
    default_format: str
    supported_formats: tuple[str, ...]
    fbx_axis_forward: str = "-Z"
    fbx_axis_up: str = "Y"
    gltf_axis_forward: str = "+Z"
    gltf_axis_up: str = "+Y"
    unit_name: str = "meter"
    supports_sockets: bool = True
    supports_collisions: bool = True
    supports_lods: bool = True
    supports_animations: bool = True
    minimum_uv_layers: int = 1
    notes: tuple[str, ...] = ()
    engine_dependencies: tuple[str, ...] = ()
    budget: Budget | None = None
    engine_versions: tuple[str, ...] = ()
    obj_axis_forward: str = "-Z"
    obj_axis_up: str = "Y"
    usd_axis_forward: str = "-Y"
    usd_axis_up: str = "Z"

    def __post_init__(self) -> None:
        errors: list[str] = []
        if not is_identifier(self.id):
            errors.append(f"id deve ser snake_case ASCII iniciado por letra; recebido: {self.id!r}.")
        if not isinstance(self.label, str) or not self.label.strip():
            errors.append("label deve ser um texto não vazio.")

        formats = self.supported_formats
        if isinstance(formats, (str, bytes)) or not isinstance(formats, Iterable):
            errors.append("supported_formats deve ser uma tupla de formatos, não um texto isolado.")
            normalized: tuple[str, ...] = ()
        else:
            normalized = tuple(str(item).strip().upper() for item in formats)
            unknown = sorted(set(normalized) - set(KNOWN_EXPORT_FORMATS))
            if not normalized:
                errors.append("supported_formats não pode ser vazio.")
            if unknown:
                errors.append(
                    f"supported_formats contém formatos desconhecidos: {', '.join(unknown)} "
                    f"(válidos: {', '.join(KNOWN_EXPORT_FORMATS)})."
                )
            if len(set(normalized)) != len(normalized):
                errors.append("supported_formats contém formatos repetidos.")
            object.__setattr__(self, "supported_formats", normalized)

        default = str(self.default_format).strip().upper()
        if normalized and default not in normalized:
            errors.append(f"default_format {self.default_format!r} não está em supported_formats {normalized}.")
        object.__setattr__(self, "default_format", default)

        errors += _axis_errors("FBX", self.fbx_axis_forward, self.fbx_axis_up)
        errors += _axis_errors("glTF", self.gltf_axis_forward, self.gltf_axis_up)
        errors += _axis_errors("OBJ", self.obj_axis_forward, self.obj_axis_up)
        errors += _axis_errors("USD", self.usd_axis_forward, self.usd_axis_up)

        for name in ("supports_sockets", "supports_collisions", "supports_lods", "supports_animations"):
            if not isinstance(getattr(self, name), bool):
                errors.append(f"{name} deve ser booleano; recebido: {getattr(self, name)!r}.")
        uv_layers = self.minimum_uv_layers
        if isinstance(uv_layers, bool) or not isinstance(uv_layers, int) or not 0 <= uv_layers <= 8:
            errors.append(f"minimum_uv_layers deve ser um inteiro em [0, 8] (limite do Blender); recebido: {uv_layers!r}.")

        for name in ("notes", "engine_dependencies", "engine_versions"):
            value = getattr(self, name)
            problems = _text_tuple_errors(name, value)
            errors += problems
            if not problems:
                object.__setattr__(self, name, tuple(value))
        if not _text_tuple_errors("engine_versions", self.engine_versions):
            bad_versions = [v for v in self.engine_versions if _VERSION_PATTERN.fullmatch(v) is None]
            if bad_versions:
                errors.append(f"engine_versions deve conter versões numéricas como '5.4'; recebido: {bad_versions}.")

        if self.budget is not None and not isinstance(self.budget, Budget):
            errors.append(f"budget deve ser Budget ou None; recebido: {type(self.budget).__name__}.")
        if errors:
            raise ProfileError(errors)

    def supports_engine_version(self, version: str) -> bool | None:
        """Indica se ``version`` pertence a uma das versões verificadas.

        Args:
            version: Versão completa da engine (``"5.4.2"``, ``"v4.3"``, ``"6000.0.23f1"``).

        Returns:
            ``None`` quando o perfil não declara versões; caso contrário, casamento por
            prefixo de componentes (``"4.3"`` aceita ``"4.3"`` e ``"4.3.1"``, não ``"4.30"``).
        """
        if not self.engine_versions:
            return None
        text = str(version).strip().lower().removeprefix("v")
        return any(text == item or text.startswith(item + ".") for item in self.engine_versions)

    def supports_format(self, value: str) -> bool:
        """Indica se o formato (sem distinção de maiúsculas) é aceito pelo perfil."""
        return str(value).strip().upper() in self.supported_formats

    def axes_for_format(self, value: str) -> tuple[str, str]:
        """Convenção de eixos ``(forward, up)`` que o arquivo do formato deve declarar.

        Args:
            value: Formato (``FBX``, ``GLB``, ``GLTF``, ``GLTF_SEPARATE``, ``OBJ``, ``USD``, ``USDA``, ``USDC``,
                ``USDZ``).

        Returns:
            Tupla ``(forward, up)``.

        Raises:
            ProfileError: Formato sem convenção de eixos conhecida.
        """
        fmt = str(value).strip().upper()
        if fmt == "FBX":
            return self.fbx_axis_forward, self.fbx_axis_up
        if fmt in GLTF_FORMATS:
            return self.gltf_axis_forward, self.gltf_axis_up
        if fmt == "OBJ":
            return self.obj_axis_forward, self.obj_axis_up
        if fmt in USD_FORMATS or fmt in USD_ENCODING_FORMATS:
            return self.usd_axis_forward, self.usd_axis_up
        raise ProfileError([
            f"Formato sem convenção de eixos definida: {value!r} (conhecidos: {', '.join(KNOWN_EXPORT_FORMATS)})."
        ])

    def with_budget(self, budget: Budget | None) -> TargetProfile:
        """Cópia do perfil com outro orçamento padrão (``None`` remove os limites)."""
        return replace(self, budget=budget)

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON determinística (para CLI, UI e diagnósticos)."""
        return {
            "id": self.id,
            "label": self.label,
            "default_format": self.default_format,
            "supported_formats": list(self.supported_formats),
            "axes": {
                fmt: list(self.axes_for_format(fmt)) for fmt in ("FBX", "GLB", "OBJ", "USD")
            },
            "unit_name": self.unit_name,
            "supports_sockets": self.supports_sockets,
            "supports_collisions": self.supports_collisions,
            "supports_lods": self.supports_lods,
            "supports_animations": self.supports_animations,
            "minimum_uv_layers": self.minimum_uv_layers,
            "notes": list(self.notes),
            "engine_dependencies": list(self.engine_dependencies),
            "engine_versions": list(self.engine_versions),
            "budget": self.budget.to_dict() if self.budget is not None else None,
        }

    # Compatibilidade de API com 0.2.x; significam exclusivamente opções FBX.
    @property
    def forward_axis(self) -> str:
        """Alias legado de ``fbx_axis_forward``."""
        return self.fbx_axis_forward

    @property
    def up_axis(self) -> str:
        """Alias legado de ``fbx_axis_up``."""
        return self.fbx_axis_up


#: Orçamento móvel: aparelhos intermediários (GPUs tile-based, 3–4 GB de RAM).
MOBILE_BUDGET = Budget(
    max_triangles=15_000,
    max_materials=3,
    max_texture_size_px=1024,
    max_file_size_mb=8.0,
    max_uv_overlap_ratio=0.05,
    min_texel_density_px_per_m=128.0,
    max_texel_density_px_per_m=1024.0,
    max_lod_ratio=0.5,
)

#: Orçamento de visualizador Web de produto (GLB único carregado sob demanda).
WEB_PRODUCT_BUDGET = Budget(
    max_triangles=100_000,
    max_materials=8,
    max_texture_size_px=2048,
    max_file_size_mb=15.0,
    max_uv_overlap_ratio=0.02,
)

PROFILES: dict[str, TargetProfile] = {
    "unreal": TargetProfile(
        id="unreal",
        label="Unreal Engine",
        default_format="FBX",
        supported_formats=("FBX",),
        notes=(
            "O exportador configura FBX em -Z forward / Y up; o importador do Unreal ainda precisa ser validado na versão-alvo.",
            "Convenções UCX_, LOD e sockets são verificadas pelo Catalog Anchor; importação final deve ser confirmada no Unreal.",
        ),
        engine_versions=("5.3", "5.4", "5.5"),
    ),
    "unity": TargetProfile(
        id="unity",
        label="Unity",
        default_format="FBX",
        supported_formats=("FBX", "GLB", "GLTF"),
        notes=(
            "FBX é o caminho padrão; a conversão final de eixos e escala é responsabilidade do importador Unity.",
            "GLB/glTF depende de um importador compatível instalado no projeto Unity, como glTFast.",
        ),
        engine_dependencies=("glTFast (somente para o fluxo GLB/glTF)",),
        engine_versions=("2022.3", "6000.0"),
    ),
    "godot": TargetProfile(
        id="godot",
        label="Godot",
        default_format="GLB",
        supported_formats=("GLB", "GLTF"),
        notes=(
            "O arquivo glTF segue glTF 2.0: sistema destro, +Y up, +Z forward e unidades em metros.",
            "A convenção de frente do asset e a orientação da câmera do Godot são conceitos distintos; não aplique rotações corretivas sem conferir o modelo.",
        ),
        engine_versions=("4.2", "4.3", "4.4"),
    ),
    "web": TargetProfile(
        id="web",
        label="Web",
        default_format="GLB",
        supported_formats=("GLB", "GLTF"),
        notes=(
            "O arquivo segue glTF 2.0: sistema destro, +Y up, +Z forward e unidades em metros.",
            "O runtime consumidor deve suportar todas as extensões declaradas pelo arquivo.",
        ),
    ),
    "mobile": TargetProfile(
        id="mobile",
        label="Mobile",
        default_format="GLB",
        supported_formats=("GLB", "GLTF", "FBX"),
        notes=(
            "Fluxo recomendado: analisar → gerar/validar LODs (cada nível com no máximo metade dos triângulos) → exportar; "
            "o orçamento é conservador para aparelhos intermediários e deve ser ajustado por projeto.",
            "Mantenha cada primitiva com até 65.535 vértices para caber em índices de 16 bits, ainda mais rápidos ou "
            "exigidos em GPUs móveis antigas.",
            "Texturas de até 1024 px em potência de dois (mipmaps); prefira compressão ASTC/ETC2 — em glTF, KTX2/Basis "
            "Universal via KHR_texture_basisu.",
            "Skinning com no máximo 4 influências por vértice (um conjunto JOINTS_0/WEIGHTS_0 em glTF) e esqueletos enxutos.",
            "KHR_mesh_quantization, KHR_draco_mesh_compression e EXT_meshopt_compression são opcionais e aplicados por "
            "ferramenta externa (ex.: gltfpack); o add-on nunca os embute.",
            "Cada material gera ao menos uma draw call; poucos materiais por objeto e atlas compartilhados reduzem o custo "
            "de CPU. Confirme os limites reais no dispositivo-alvo.",
        ),
        budget=MOBILE_BUDGET,
    ),
    "web_product": TargetProfile(
        id="web_product",
        label="Web (produto 3D)",
        default_format="GLB",
        supported_formats=("GLB",),
        supports_sockets=False,
        supports_collisions=False,
        supports_lods=False,
        notes=(
            "GLB único (glTF 2.0 binário) e leve para visualizadores de produto (ex.: <model-viewer>, three.js, "
            "Babylon.js): até 100 mil triângulos, 15 MB e texturas de até 2048 px.",
            "Extensões KHR_materials_* (clearcoat, transmission, sheen, specular, ior, volume) e KHR_materials_variants "
            "só devem ser usadas se o visualizador as suportar; extensões em extensionsRequired impedem o carregamento "
            "em runtimes sem suporte.",
            "Compressão Draco/meshopt e texturas KTX2 são opcionais, feitas por ferramenta externa (ex.: gltfpack) e "
            "nunca embutidas no add-on; valide o arquivo final com o Khronos glTF Validator.",
            "Base color e emissive em sRGB; normal, metallic/roughness e oclusão em dados lineares. Sockets, colisões e "
            "LODs não são consumidos pelo visualizador.",
        ),
        budget=WEB_PRODUCT_BUDGET,
    ),
}

#: Perfil neutro usado por módulos de regras quando nenhum destino foi escolhido.
GENERIC_PROFILE = TargetProfile(
    id="generic",
    label="Genérico",
    default_format="GLB",
    supported_formats=("FBX", "GLB", "GLTF", "GLTF_SEPARATE"),
)


#: Revisão da tabela de versões de engine (data ISO); muda sempre que uma convenção declarada muda.
ENGINE_PROFILE_TABLE_REVISION: Final[str] = "2026-12-15"


class UnknownEngineVersionError(ProfileError):
    """Engine ou versão sem linha na tabela :data:`ENGINE_VERSION_PROFILES`."""

    prefix = "Versão de engine não coberta"


@dataclass(frozen=True)
class EngineVersionProfile:
    """Convenções de uma engine numa faixa de versões (declaradas, não verificadas na engine).

    Attributes:
        engine: Identificador da engine (``unreal``, ``unity`` ou ``godot``).
        version: Prefixo de versão (``5.3`` casa com ``5.3.2``; ``5`` é a linha genérica de ``5.x``).
        label: Nome legível.
        up_axis: Eixo para cima nativo da engine (``Z`` ou ``Y``).
        forward_axis: Eixo para frente nativo da engine (``X``, ``Z``, ``+Z``...).
        handedness: ``left`` ou ``right``.
        meters_per_unit: Metros por unidade da engine (``0.01`` = 1 unidade é 1 cm).
        socket_prefix: Prefixo de empties de socket (``SOCKET_``); vazio quando a engine não usa convenção.
        collision_style: ``prefix`` (UCX_/UBX_...), ``suffix`` (-col, -convcol...) ou ``none``.
        collision_markers: Marcadores de colisão conforme ``collision_style``.
        lod_naming: Padrão de nome de LOD consumido pela engine (``_LOD{n}``) ou vazio.
        morph_targets: ``supported``, ``skeletal_only`` ou ``unverified``.
        preferred_format: Formato recomendado para a importação (``FBX`` ou ``GLB``).
        status: Estado da convenção (``declared``: documentada pelo projeto, sem teste na engine).
        notes: Observações de importação.
    """

    engine: str
    version: str
    label: str
    up_axis: str
    forward_axis: str
    handedness: str
    meters_per_unit: float
    socket_prefix: str
    collision_style: str
    collision_markers: tuple[str, ...]
    lod_naming: str
    morph_targets: str
    preferred_format: str
    status: str = "declared"
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialização determinística (relatórios e documentação)."""
        return {
            "engine": self.engine,
            "version": self.version,
            "label": self.label,
            "axes": {"up": self.up_axis, "forward": self.forward_axis},
            "handedness": self.handedness,
            "meters_per_unit": self.meters_per_unit,
            "socket_prefix": self.socket_prefix,
            "collision": {"style": self.collision_style, "markers": list(self.collision_markers)},
            "lod_naming": self.lod_naming,
            "morph_targets": self.morph_targets,
            "preferred_format": self.preferred_format,
            "status": self.status,
            "notes": list(self.notes),
        }


_UNREAL_NOTES: Final[tuple[str, ...]] = (
    "Importação FBX: marcadores UCX_/UBX_/USP_/UCP_ viram colisão e SOCKET_ viram sockets.",
    "Morph targets são importados para skeletal meshes; em static meshes não há garantia.",
    "Unidade da engine = 1 cm: a escala de importação precisa de conferência (1 m em Blender ≈ 100 unidades).",
)
_UNITY_NOTES: Final[tuple[str, ...]] = (
    "Colisores não usam convenção de nome: o projeto não grava UCX_ para Unity.",
    "GLB/glTF exige importador compatível (glTFast); o caminho padrão é FBX.",
    "LOD: configure o LOD Group no Unity; a convenção de nomes de LOD não é assumida.",
)
_GODOT_NOTES: Final[tuple[str, ...]] = (
    "glTF 2.0 importado com +Y para cima; o padrão de frente do glTF (+Z) é mantido.",
    "Colisão por sufixo de nome do nó: -col, -convcol, -colonly.",
    "LOD não tem convenção automática de nomes: use Visibility Range no Godot.",
)

#: Tabela versionada de convenções por engine. Linhas genéricas (``5``, ``4``) cobrem versões
#: menores sem linha própria; a linha mais específica vence.
ENGINE_VERSION_PROFILES: tuple[EngineVersionProfile, ...] = (
    *(
        EngineVersionProfile(
            engine="unreal", version=version, label=f"Unreal Engine {version}", up_axis="Z", forward_axis="X",
            handedness="left", meters_per_unit=0.01, socket_prefix="SOCKET_", collision_style="prefix",
            collision_markers=("UCX_", "UBX_", "USP_", "UCP_"), lod_naming="_LOD{n}", morph_targets="skeletal_only",
            preferred_format="FBX", notes=_UNREAL_NOTES,
        )
        for version in ("5", "5.0", "5.1", "5.2", "5.3", "5.4", "5.5")
    ),
    *(
        EngineVersionProfile(
            engine="unity", version=version, label=f"Unity {version}", up_axis="Y", forward_axis="Z",
            handedness="left", meters_per_unit=1.0, socket_prefix="", collision_style="none",
            collision_markers=(), lod_naming="", morph_targets="supported", preferred_format="FBX",
            notes=_UNITY_NOTES,
        )
        for version in ("2022.3", "6000.0")
    ),
    *(
        EngineVersionProfile(
            engine="godot", version=version, label=f"Godot {version}", up_axis="Y", forward_axis="+Z",
            handedness="right", meters_per_unit=1.0, socket_prefix="", collision_style="suffix",
            collision_markers=("-col", "-convcol", "-colonly"), lod_naming="", morph_targets="supported",
            preferred_format="GLB", notes=_GODOT_NOTES,
        )
        for version in ("4", "4.2", "4.3", "4.4")
    ),
)


def _version_matches(text: str, row_version: str) -> bool:
    return text == row_version or text.startswith(row_version + ".")


def engine_profile_for(engine: str, version: str) -> EngineVersionProfile:
    """Convenções da engine para a versão informada (prefixo mais específico vence).

    Args:
        engine: ``unreal``, ``unity`` ou ``godot`` (sem distinção de maiúsculas).
        version: Versão completa (``5.4.2``, ``v4.3``, ``6000.0.23f1``, ``2022.3.10f1``).

    Raises:
        UnknownEngineVersionError: Engine desconhecida ou versão fora das linhas da tabela.
    """
    key = str(engine).strip().lower()
    text = str(version).strip().lower().removeprefix("v")
    matches = [row for row in ENGINE_VERSION_PROFILES if row.engine == key and _version_matches(text, row.version)]
    if not matches:
        known = sorted({f"{row.engine} {row.version}" for row in ENGINE_VERSION_PROFILES})
        raise UnknownEngineVersionError([
            f"Engine/versão sem convenções registradas: {engine!r} {version!r} (linhas: {', '.join(known)})."
        ])
    return max(matches, key=lambda row: len(row.version))


def engine_profile_table() -> tuple[dict[str, Any], ...]:
    """Tabela completa em dicionários, ordenada por engine e versão (para documentação e relatórios)."""
    rows = sorted(ENGINE_VERSION_PROFILES, key=lambda row: (row.engine, row.version))
    return tuple(row.to_dict() for row in rows)


def available_profiles() -> tuple[str, ...]:
    """Identificadores de :data:`PROFILES` em ordem alfabética."""
    return tuple(sorted(PROFILES))


def get_profile(target: Any) -> TargetProfile:
    """Retorna o perfil registrado para ``target``.

    Args:
        target: Identificador (sem distinção de maiúsculas) ou enum cujo ``value`` é o
            identificador (por exemplo ``ExportTarget.GODOT``).

    Returns:
        O :class:`TargetProfile` registrado.

    Raises:
        UnknownProfileError: ``target`` não corresponde a nenhum perfil (subclasse de
            ``ValueError``; a mensagem contém "Destino não suportado" e os válidos).
    """
    key = str(getattr(target, "value", target)).strip().lower()
    try:
        return PROFILES[key]
    except KeyError as exc:
        raise UnknownProfileError([
            f"Destino não suportado: {target!r} (válidos: {', '.join(available_profiles())})"
        ]) from exc


__all__ = [
    "ENGINE_PROFILE_TABLE_REVISION", "ENGINE_VERSION_PROFILES", "GENERIC_PROFILE", "GLTF_FORMATS", "MOBILE_BUDGET",
    "PROFILES", "RULE_GROUPS", "USD_ENCODING_FORMATS", "USD_FORMATS", "WEB_PRODUCT_BUDGET", "Budget",
    "EngineVersionProfile", "ProfileError", "RuleOptions", "TargetProfile", "UnknownEngineVersionError",
    "UnknownProfileError", "available_profiles", "engine_profile_for", "engine_profile_table", "get_profile",
]
