"""Configuração por projeto (``catalog_anchor.toml``) e presets JSON, sem dependência de ``bpy``.

Propósito
    Resolver as :class:`RuleOptions` entregues aos módulos de regras a partir de camadas
    declarativas e versionáveis: o orçamento padrão do perfil de destino, um preset de
    classe de asset (``character``, ``environment``, ``fx``, ``low_poly``, ``ui_3d``,
    ``web_product``, ``mobile``), o arquivo ``catalog_anchor.toml`` do projeto e os
    overrides explícitos da UI/CLI.

Precedência (menor → maior)
    padrão do perfil < preset < ``catalog_anchor.toml`` < overrides (UI/CLI)

    * Orçamento: cada camada primeiro remove os limites listados em ``unset_budget`` e
      depois mescla os seus limites ``[budget]`` sobre os herdados.
    * ``rules.enabled_groups`` *substitui* o conjunto de grupos ativos; em seguida
      ``rules.disabled_groups`` remove grupos (na mesma camada).
    * Demais opções de ``[rules]``: a última camada que as declara vence.
    * Perfil: argumento explícito > overrides > projeto. Preset: argumento explícito >
      overrides > projeto. Presets não selecionam perfil nem preset (sem encadeamento).

Limites e segurança
    * Presets são carregados apenas pelo nome, entre os embutidos (nunca por caminho).
    * Arquivos maiores que :data:`MAX_CONFIG_FILE_BYTES` são recusados; ``NaN``/``Infinity``
      em JSON são rejeitados; a busca pelo ``catalog_anchor.toml`` sobe no máximo
      :data:`MAX_SEARCH_DEPTH` diretórios.
    * A validação é própria (sem ``jsonschema``) e reúne *todos* os problemas em
      :class:`ConfigError`. O JSON Schema documental é gerado por :func:`config_json_schema`
      e versionado em ``schemas/catalog-anchor-config-v1.schema.json``.
    * Nenhuma função altera a cena ou grava fora do diretório pedido; o modelo de
      configuração é gravado de forma atômica.

CLI
    ``python -m catalog_anchor.core.config --help`` (subcomandos ``check``, ``presets``,
    ``schema`` e ``init``). Códigos de saída: :data:`EXIT_OK` (0) sucesso,
    :data:`EXIT_INVALID_CONFIG` (1) configuração inválida ou schema divergente,
    :data:`EXIT_USAGE` (2) uso incorreto, :data:`EXIT_IO_ERROR` (3) erro de leitura/escrita.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from .models import (
    BUDGET_FIELD_SPECS,
    KNOWN_EXPORT_FORMATS,
    MAX_INT32,
    NAMING_PRESETS,
    RULE_GROUP_DESCRIPTIONS,
    RULE_GROUPS,
    Budget,
    BudgetError,
    ModelValidationError,
    RuleOptions,
    is_identifier,
)
from .profiles import PROFILES, TargetProfile, get_profile

LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constantes públicas
# ---------------------------------------------------------------------------

CONFIG_FILENAME: Final = "catalog_anchor.toml"
CONFIG_SCHEMA_VERSION: Final = 1
CONFIG_SCHEMA_ID: Final = "urn:catalog-anchor:schema:config:v1"
CONFIG_SCHEMA_FILENAME: Final = "catalog-anchor-config-v1.schema.json"
#: Presets embutidos, na ordem exibida pela UI.
PRESET_NAMES: tuple[str, ...] = ("character", "environment", "fx", "low_poly", "ui_3d", "web_product", "mobile")

PACKAGE_DIR: Final = Path(__file__).resolve().parent.parent
PRESETS_DIR: Final = PACKAGE_DIR / "presets"
SCHEMA_PATH: Final = PACKAGE_DIR / "schemas" / CONFIG_SCHEMA_FILENAME

#: Tamanho máximo aceito para ``catalog_anchor.toml`` e presets (configuração, não dados).
MAX_CONFIG_FILE_BYTES: Final = 256 * 1024
#: Quantidade máxima de diretórios ancestrais visitados na busca do arquivo de projeto.
MAX_SEARCH_DEPTH: Final = 64
#: Permissões do ``catalog_anchor.toml`` gravado por :func:`write_config_template` (rw-r--r--).
CONFIG_FILE_MODE: Final = 0o644
MAX_LABEL_LENGTH: Final = 120
MAX_DESCRIPTION_LENGTH: Final = 1000
MAX_NOTE_LENGTH: Final = 500
MAX_NOTES: Final = 32

LAYER_PROJECT: Final = "project"
LAYER_PRESET: Final = "preset"
LAYER_OVERRIDES: Final = "overrides"
LAYER_KINDS: tuple[str, ...] = (LAYER_PROJECT, LAYER_PRESET, LAYER_OVERRIDES)

#: Rótulo de proveniência de valores que nenhuma camada declarou.
DEFAULT_SOURCE: Final = "padrão"

EXIT_OK: Final = 0
EXIT_INVALID_CONFIG: Final = 1
EXIT_USAGE: Final = 2
EXIT_IO_ERROR: Final = 3

_META_KEYS = ("$schema", "schema_version", "id", "label", "description", "notes")
_SELECTION_KEYS = ("profile", "preset")
_LAYER_KEYS = ("budget", "unset_budget", "rules")
_TOP_KEYS: Mapping[str, frozenset[str]] = MappingProxyType({
    LAYER_PROJECT: frozenset((*_META_KEYS, *_SELECTION_KEYS, *_LAYER_KEYS)),
    LAYER_PRESET: frozenset((*_META_KEYS, *_LAYER_KEYS)),
    LAYER_OVERRIDES: frozenset((*_SELECTION_KEYS, *_LAYER_KEYS)),
})
_GROUP_KEYS = ("enabled_groups", "disabled_groups")
_RULE_BOOL_KEYS = ("uv_distortion_check", "cad_source")
_RULE_SCALAR_KEYS = ("uv_distortion_check", "cad_source", "deep_topology_limit", "export_format", "naming_preset")
_RULE_KEYS = frozenset((*_GROUP_KEYS, *_RULE_SCALAR_KEYS))

# ---------------------------------------------------------------------------
# Erros e DTOs
# ---------------------------------------------------------------------------


class ConfigError(ValueError):
    """Configuração inválida; reúne todos os problemas encontrados.

    Attributes:
        source: Origem do problema (caminho do arquivo, ``preset:<nome>``, ``overrides``...).
        errors: Mensagens acionáveis em pt-BR, em ordem determinística.
    """

    def __init__(self, source: str, errors: Iterable[str]) -> None:
        self.source = source
        self.errors: tuple[str, ...] = tuple(errors)
        super().__init__(f"Configuração inválida em {source}: " + "; ".join(self.errors))


class ConfigNotFoundError(ConfigError):
    """Arquivo de configuração explicitamente indicado não existe."""


@dataclass(frozen=True)
class ConfigLayer:
    """Uma camada validada (preset, arquivo do projeto ou overrides).

    Attributes:
        source: Origem (caminho absoluto, ``preset:<nome>`` ou ``overrides``); vazio
            quando nenhum arquivo de projeto foi encontrado.
        profile: Perfil selecionado pela camada (somente projeto/overrides).
        preset: Preset selecionado pela camada (somente projeto/overrides).
        budget: Limites declarados em ``[budget]``.
        rules: Opções de ``[rules]`` já normalizadas (formatos em maiúsculas, grupos em
            tuplas ordenadas).
        kind: Tipo da camada (:data:`LAYER_KINDS`).
        label: Nome legível (presets).
        description: Descrição da camada.
        notes: Justificativas técnicas dos valores.
        unset_budget: Limites herdados removidos antes de aplicar ``budget``.
    """

    source: str = ""
    profile: str | None = None
    preset: str | None = None
    budget: Budget | None = None
    rules: dict[str, Any] = field(default_factory=dict, hash=False)
    kind: str = LAYER_PROJECT
    label: str = ""
    description: str = ""
    notes: tuple[str, ...] = ()
    unset_budget: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        """``True`` quando a camada não altera nada na resolução."""
        has_budget = self.budget is not None and not self.budget.is_empty
        return not (self.profile or self.preset or has_budget or self.rules or self.unset_budget)


#: Configuração de projeto carregada de ``catalog_anchor.toml`` (``source`` vazio quando ausente).
ProjectConfig = ConfigLayer


@dataclass(frozen=True)
class ResolvedConfig:
    """Resultado da resolução de camadas, com proveniência de cada valor.

    Attributes:
        options: Opções finais para os módulos de regras.
        profile: Perfil resolvido ou ``None``.
        preset: Preset aplicado ou ``None``.
        sources: Camadas aplicadas, da menor para a maior precedência.
        provenance: Chave (``budget.max_triangles``, ``enabled_groups``, ``export_format``...)
            → camada que definiu o valor final.
    """

    options: RuleOptions
    profile: TargetProfile | None = None
    preset: str | None = None
    sources: tuple[str, ...] = ()
    provenance: Mapping[str, str] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "provenance", MappingProxyType(dict(sorted(self.provenance.items()))))

    def to_dict(self) -> dict[str, Any]:
        """Serialização JSON determinística."""
        return {
            "profile": self.profile.id if self.profile is not None else None,
            "preset": self.preset,
            "sources": list(self.sources),
            "options": dict(self.options.to_dict()),
            "provenance": dict(self.provenance),
        }


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text_errors(key: str, value: Any, max_length: int, *, allow_empty: bool) -> list[str]:
    if not isinstance(value, str):
        return [f"{key} deve ser texto; recebido: {type(value).__name__}."]
    if not allow_empty and not value.strip():
        return [f"{key} não pode ser vazio."]
    if len(value) > max_length:
        return [f"{key} excede {max_length} caracteres ({len(value)})."]
    return []


def _check_meta(data: Mapping[str, Any], kind: str, errors: list[str]) -> None:
    if "schema_version" in data and (not _is_int(data["schema_version"]) or data["schema_version"] != CONFIG_SCHEMA_VERSION):
        errors.append(f"schema_version deve ser {CONFIG_SCHEMA_VERSION}; recebido: {data['schema_version']!r}.")
    if "$schema" in data and not isinstance(data["$schema"], str):
        errors.append("$schema deve ser texto.")
    if "id" in data and not is_identifier(data["id"]):
        errors.append(f"id deve ser snake_case ASCII iniciado por letra; recebido: {data['id']!r}.")
    if kind == LAYER_PRESET and "id" not in data:
        errors.append("Presets devem declarar id igual ao nome do arquivo.")
    if "label" in data:
        errors += _text_errors("label", data["label"], MAX_LABEL_LENGTH, allow_empty=False)
    if "description" in data:
        errors += _text_errors("description", data["description"], MAX_DESCRIPTION_LENGTH, allow_empty=True)
    if "notes" in data:
        notes = data["notes"]
        if not isinstance(notes, list):
            errors.append("notes deve ser uma lista de textos.")
        else:
            if len(notes) > MAX_NOTES:
                errors.append(f"notes aceita no máximo {MAX_NOTES} itens; recebido: {len(notes)}.")
            for index, note in enumerate(notes):
                errors += _text_errors(f"notes[{index}]", note, MAX_NOTE_LENGTH, allow_empty=False)


def _check_selection(data: Mapping[str, Any], errors: list[str]) -> None:
    if "profile" in data:
        value = data["profile"]
        if not isinstance(value, str) or value.strip().lower() not in PROFILES:
            errors.append(f"profile desconhecido: {value!r} (válidos: {', '.join(sorted(PROFILES))}).")
    if "preset" in data:
        value = data["preset"]
        if not isinstance(value, str) or value.strip().lower() not in PRESET_NAMES:
            errors.append(f"preset desconhecido: {value!r} (válidos: {', '.join(PRESET_NAMES)}).")


def _check_budget(data: Mapping[str, Any], errors: list[str]) -> None:
    budget = data.get("budget")
    if "budget" in data:
        if not isinstance(budget, Mapping):
            errors.append("budget deve ser uma tabela/objeto.")
            budget = None
        else:
            errors += Budget.validation_errors(budget, prefix="budget.")
    if "unset_budget" not in data:
        return
    unset = data["unset_budget"]
    if not isinstance(unset, list) or not all(isinstance(item, str) for item in unset):
        errors.append("unset_budget deve ser uma lista de nomes de campos de orçamento.")
        return
    unknown = sorted(set(unset) - set(BUDGET_FIELD_SPECS))
    if unknown:
        errors.append(
            f"unset_budget contém campos desconhecidos: {', '.join(unknown)} (válidos: {', '.join(Budget.field_names())})."
        )
    if len(set(unset)) != len(unset):
        errors.append("unset_budget contém campos repetidos.")
    if isinstance(budget, Mapping):
        both = sorted(set(unset) & set(budget))
        if both:
            errors.append(f"unset_budget e budget se contradizem nos campos: {', '.join(both)}.")


def _check_groups(key: str, value: Any, errors: list[str]) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        errors.append(f"rules.{key} deve ser uma lista de textos.")
        return None
    unknown = sorted(set(value) - RULE_GROUPS)
    if unknown:
        errors.append(f"rules.{key} contém grupos desconhecidos: {', '.join(unknown)} (válidos: {', '.join(sorted(RULE_GROUPS))}).")
    if len(set(value)) != len(value):
        errors.append(f"rules.{key} contém grupos repetidos.")
    return value


def _check_rules(data: Mapping[str, Any], errors: list[str]) -> None:
    if "rules" not in data:
        return
    rules = data["rules"]
    if not isinstance(rules, Mapping):
        errors.append("rules deve ser uma tabela/objeto.")
        return
    for key in sorted(set(rules) - _RULE_KEYS, key=str):
        errors.append(f"rules.{key} não é uma opção reconhecida (válidas: {', '.join(sorted(_RULE_KEYS))}).")
    groups = {key: _check_groups(key, rules[key], errors) for key in _GROUP_KEYS if key in rules}
    if groups.get("enabled_groups") is not None and groups.get("disabled_groups") is not None:
        both = sorted(set(groups["enabled_groups"]) & set(groups["disabled_groups"]))  # type: ignore[arg-type]
        if both:
            errors.append(f"rules.enabled_groups e rules.disabled_groups se contradizem: {', '.join(both)}.")
    for key in _RULE_BOOL_KEYS:
        if key in rules and not isinstance(rules[key], bool):
            errors.append(f"rules.{key} deve ser booleano; recebido: {rules[key]!r}.")
    if "deep_topology_limit" in rules:
        limit = rules["deep_topology_limit"]
        if not _is_int(limit) or not 0 <= limit <= MAX_INT32:
            errors.append(f"rules.deep_topology_limit deve ser um inteiro em [0, {MAX_INT32}]; recebido: {limit!r}.")
    if "export_format" in rules:
        fmt = rules["export_format"]
        if not isinstance(fmt, str) or fmt.strip().upper() not in KNOWN_EXPORT_FORMATS:
            errors.append(f"rules.export_format inválido: {fmt!r} (válidos: {', '.join(KNOWN_EXPORT_FORMATS)}).")
    if "naming_preset" in rules:
        preset = rules["naming_preset"]
        if not isinstance(preset, str) or preset.strip().lower() not in NAMING_PRESETS:
            errors.append(f"rules.naming_preset inválido: {preset!r} (válidos: {', '.join(NAMING_PRESETS)}).")


def validate_config_data(data: Any, *, kind: str = LAYER_PROJECT) -> list[str]:
    """Valida o conteúdo bruto de uma camada sem construí-la.

    Args:
        data: Conteúdo decodificado do TOML/JSON (ou overrides já estruturados).
        kind: Tipo da camada (:data:`LAYER_PROJECT`, :data:`LAYER_PRESET` ou
            :data:`LAYER_OVERRIDES`); define as chaves permitidas no nível raiz.

    Returns:
        Mensagens em pt-BR em ordem determinística; lista vazia quando válido.

    Raises:
        ValueError: ``kind`` desconhecido (erro de programação, não de configuração).
    """
    if kind not in _TOP_KEYS:
        raise ValueError(f"Tipo de camada desconhecido: {kind!r} (válidos: {', '.join(LAYER_KINDS)}).")
    if not isinstance(data, Mapping):
        return ["O conteúdo deve ser uma tabela/objeto no nível raiz."]
    errors: list[str] = []
    for key in sorted(set(data) - _TOP_KEYS[kind], key=str):
        if kind == LAYER_PRESET and key in _SELECTION_KEYS:
            errors.append(f"Presets não podem declarar {key!r}: perfil e preset são escolhidos pelo projeto ou pela UI.")
        else:
            errors.append(f"Chave desconhecida no nível raiz: {key!r}.")
    _check_meta(data, kind, errors)
    if kind != LAYER_PRESET:  # em presets, profile/preset já foram rejeitados acima
        _check_selection(data, errors)
    _check_budget(data, errors)
    _check_rules(data, errors)
    return errors


def _normalize_rules(rules: Mapping[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key in sorted(rules):
        value = rules[key]
        if key in _GROUP_KEYS:
            value = tuple(sorted(value))
        elif key == "export_format":
            value = value.strip().upper()
        elif key == "naming_preset":
            value = value.strip().lower()
        normalized[key] = value
    return normalized


def parse_config_layer(data: Any, *, source: str, kind: str = LAYER_PROJECT) -> ConfigLayer:
    """Valida e converte dados brutos em :class:`ConfigLayer`.

    Args:
        data: Conteúdo decodificado.
        source: Origem usada nas mensagens e na proveniência.
        kind: Tipo da camada (ver :func:`validate_config_data`).

    Returns:
        Camada imutável e normalizada.

    Raises:
        ConfigError: Com todos os problemas encontrados.
    """
    errors = validate_config_data(data, kind=kind)
    if errors:
        raise ConfigError(source, errors)
    try:
        budget = Budget.from_mapping(data["budget"]) if data.get("budget") else None
    except BudgetError as exc:  # inconsistência já coberta acima; mantém a hierarquia de erro
        raise ConfigError(source, exc.errors) from exc
    return ConfigLayer(
        source=source,
        profile=data["profile"].strip().lower() if "profile" in data else None,
        preset=data["preset"].strip().lower() if "preset" in data else None,
        budget=budget,
        rules=_normalize_rules(data.get("rules", {})),
        kind=kind,
        label=data.get("label", ""),
        description=data.get("description", ""),
        notes=tuple(data.get("notes", ())),
        unset_budget=tuple(data.get("unset_budget", ())),
    )


# ---------------------------------------------------------------------------
# Leitura de arquivos
# ---------------------------------------------------------------------------


def _read_limited(path: Path, source: str) -> str:
    try:
        size = path.stat().st_size
    except FileNotFoundError as exc:
        raise ConfigNotFoundError(source, ["Arquivo de configuração não encontrado."]) from exc
    except OSError as exc:
        raise ConfigError(source, [f"Não foi possível acessar o arquivo: {exc.strerror or exc}."]) from exc
    if size > MAX_CONFIG_FILE_BYTES:
        raise ConfigError(source, [f"Arquivo com {size} bytes excede o limite de {MAX_CONFIG_FILE_BYTES} bytes."])
    try:
        with path.open("rb") as stream:  # leitura limitada: o arquivo pode crescer depois do ``stat``
            raw = stream.read(MAX_CONFIG_FILE_BYTES + 1)
        if len(raw) > MAX_CONFIG_FILE_BYTES:
            raise ConfigError(source, [f"Arquivo excede o limite de {MAX_CONFIG_FILE_BYTES} bytes."])
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(source, [f"O arquivo deve estar em UTF-8 (byte inválido na posição {exc.start})."]) from exc
    except OSError as exc:
        raise ConfigError(source, [f"Não foi possível ler o arquivo: {exc.strerror or exc}."]) from exc


def find_project_config(start: str | Path | None = None, *, max_depth: int = MAX_SEARCH_DEPTH) -> Path | None:
    """Procura ``catalog_anchor.toml`` em ``start`` e nos diretórios ancestrais.

    Args:
        start: Diretório inicial, o próprio arquivo ``.toml`` ou um arquivo qualquer (por
            exemplo o ``.blend`` de ``SceneFacts.source_blend_path``), caso em que a busca
            começa no diretório dele. ``None`` usa o diretório atual; texto vazio (cena ainda
            não salva) não procura nada e retorna ``None``, para que um arquivo do diretório
            de trabalho do Blender não seja adotado por engano.
        max_depth: Quantidade máxima de ancestrais visitados.

    Returns:
        Caminho absoluto do arquivo encontrado ou ``None``. Um ``.toml`` indicado que não
        existe também resulta em ``None``.

    Raises:
        ConfigError: ``start`` não pode ser resolvido pelo sistema de arquivos.
    """
    if isinstance(start, str) and not start.strip():
        return None
    base = Path(start).expanduser() if start is not None else Path.cwd()
    try:
        base = base.resolve()
    except (OSError, RuntimeError) as exc:
        raise ConfigError(str(start), [f"Caminho inicial inválido: {exc}."]) from exc
    if base.suffix.lower() == ".toml":
        return base if base.is_file() else None
    if base.is_file():
        base = base.parent
    for depth, directory in enumerate((base, *base.parents)):
        if depth > max_depth:
            break
        candidate = directory / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return None


def load_config_file(path: str | Path) -> ConfigLayer:
    """Carrega e valida um ``catalog_anchor.toml`` específico.

    Raises:
        ConfigNotFoundError: O arquivo não existe.
        ConfigError: Arquivo grande demais, fora de UTF-8, TOML inválido ou conteúdo inválido.
    """
    resolved = Path(path).expanduser().resolve()
    source = str(resolved)
    text = _read_limited(resolved, source)
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:  # RecursionError: tabelas/arrays aninhados ao extremo
        raise ConfigError(source, [f"TOML inválido: {exc}."]) from exc
    layer = parse_config_layer(data, source=source, kind=LAYER_PROJECT)
    LOGGER.debug("Configuração de projeto carregada de %s.", source)
    return layer


def load_project_config(start: str | Path | None = None) -> ConfigLayer:
    """Carrega a configuração do projeto a partir de um arquivo ou diretório inicial.

    Args:
        start: Ver :func:`find_project_config` (``""``, de cena não salva, não procura nada).

    Returns:
        A camada do projeto ou uma camada vazia (``source == ""``) quando nenhum arquivo
        foi encontrado.

    Raises:
        ConfigNotFoundError: ``start`` aponta explicitamente para um ``.toml`` inexistente.
        ConfigError: O arquivo encontrado é inválido.
    """
    if start is not None and Path(start).suffix.lower() == ".toml" and not Path(start).expanduser().is_file():
        raise ConfigNotFoundError(str(start), ["Arquivo de configuração não encontrado."])
    path = find_project_config(start)
    if path is None:
        LOGGER.debug("Nenhum %s encontrado a partir de %s.", CONFIG_FILENAME, start or Path.cwd())
        return ConfigLayer()
    return load_config_file(path)


def available_presets() -> tuple[str, ...]:
    """Nomes dos presets embutidos, na ordem de exibição."""
    return PRESET_NAMES


def _reject_constant(token: str) -> Any:
    raise ValueError(f"valor {token} não é JSON válido")


def load_preset(name: str, *, presets_dir: str | Path | None = None) -> ConfigLayer:
    """Carrega um preset JSON pelo nome (nunca por caminho arbitrário).

    Args:
        name: Um de :data:`PRESET_NAMES` (sem distinção de maiúsculas).
        presets_dir: Diretório alternativo com os mesmos nomes de arquivo (testes/empacotamento).

    Returns:
        Camada do tipo :data:`LAYER_PRESET` com ``source == "preset:<nome>"``.

    Raises:
        ConfigError: Nome desconhecido, arquivo ausente/ilegível, JSON inválido, ``id``
            divergente do nome ou conteúdo inválido.
    """
    key = name.strip().lower() if isinstance(name, str) else ""
    if key not in PRESET_NAMES:
        raise ConfigError(f"preset:{name}", [f"Preset desconhecido: {name!r} (válidos: {', '.join(PRESET_NAMES)})."])
    source = f"preset:{key}"
    path = Path(presets_dir) if presets_dir is not None else PRESETS_DIR
    text = _read_limited(path / f"{key}.json", source)
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:  # inclui json.JSONDecodeError
        raise ConfigError(source, [f"JSON inválido: {exc}."]) from exc
    layer = parse_config_layer(data, source=source, kind=LAYER_PRESET)
    if data.get("id") != key:
        raise ConfigError(source, [f"O id do preset ({data.get('id')!r}) deve ser igual ao nome do arquivo ({key!r})."])
    return layer


# ---------------------------------------------------------------------------
# Resolução
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, tuple):
        return list(value)
    return value


def _overrides_layer(overrides: Mapping[str, Any] | None) -> ConfigLayer | None:
    """Converte overrides planos da UI/CLI em camada validada.

    Chaves aceitas: ``profile``, ``preset``, ``budget`` (``Budget`` ou mapeamento),
    ``unset_budget``, ``rules`` (mapeamento) e as opções de ``[rules]`` diretamente no
    nível raiz. Valores ``None`` significam "não definido" e são ignorados.
    """
    if overrides is None:
        return None
    if not isinstance(overrides, Mapping):
        raise ConfigError(LAYER_OVERRIDES, [f"overrides deve ser um dicionário; recebido: {type(overrides).__name__}."])
    data = {key: value for key, value in overrides.items() if value is not None}
    if not data:
        return None
    raw: dict[str, Any] = {}
    for key in (*_SELECTION_KEYS, "unset_budget"):
        if key in data:
            raw[key] = _as_list(data.pop(key))
    if "budget" in data:
        budget = data.pop("budget")
        raw["budget"] = budget.to_dict() if isinstance(budget, Budget) else budget
    rules: dict[str, Any] = {}
    if "rules" in data:
        nested = data.pop("rules")
        if not isinstance(nested, Mapping):
            raise ConfigError(LAYER_OVERRIDES, ["rules deve ser um dicionário."])
        rules.update({key: value for key, value in nested.items() if value is not None})
    rules.update(data)
    if rules:
        raw["rules"] = {key: _as_list(value) for key, value in rules.items()}
    return parse_config_layer(raw, source=LAYER_OVERRIDES, kind=LAYER_OVERRIDES)


def _select_profile(
    profile: TargetProfile | str | None,
    project: ConfigLayer | None,
    override_layer: ConfigLayer | None,
) -> TargetProfile | None:
    if isinstance(profile, TargetProfile):
        return profile
    if profile is not None:
        return get_profile(profile)
    for layer in (override_layer, project):
        if layer is not None and layer.profile:
            return get_profile(layer.profile)
    return None


def resolve_profile(
    profile: TargetProfile | str | None = None,
    *,
    project: ConfigLayer | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> TargetProfile | None:
    """Escolhe o perfil: argumento explícito > overrides > projeto.

    Returns:
        O perfil ou ``None`` quando nenhuma fonte o declara.

    Raises:
        UnknownProfileError: ``profile`` explícito desconhecido.
        ConfigError: ``overrides`` inválidos.
    """
    return _select_profile(profile, project, _overrides_layer(overrides))


def resolve_config(
    profile: TargetProfile | str | None = None,
    *,
    preset: str | None = None,
    project: ConfigLayer | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> ResolvedConfig:
    """Resolve as camadas na ordem padrão do perfil < preset < projeto < overrides.

    Args:
        profile: Perfil explícito (objeto ou identificador); prevalece sobre as camadas.
        preset: Preset explícito; prevalece sobre ``overrides['preset']`` e ``project.preset``.
        project: Camada do projeto (``load_project_config``).
        overrides: Overrides planos da UI/CLI (ver ``_overrides_layer``).

    Returns:
        :class:`ResolvedConfig` com as opções finais e a proveniência de cada valor. Quando
        há perfil, o orçamento dele já está incorporado e ``inherit_profile_budget`` é
        ``False``; sem perfil, permanece ``True`` para que a validação herde o do perfil
        usado nela.

    Raises:
        ConfigError: Camada inválida, orçamento combinado inconsistente ou formato não
            suportado pelo perfil.
        UnknownProfileError: ``profile`` explícito desconhecido.
    """
    override_layer = _overrides_layer(overrides)
    target = _select_profile(profile, project, override_layer)
    preset_name = preset or (override_layer.preset if override_layer else None) or (project.preset if project else None)
    preset_layer = load_preset(preset_name) if preset_name else None
    layers = [layer for layer in (preset_layer, project, override_layer) if layer is not None and not layer.is_empty]

    sources: list[str] = []
    provenance: dict[str, str] = {}
    budget_values: dict[str, Any] = {}
    if target is not None:
        sources.append(f"profile:{target.id}")
        provenance["profile"] = next(
            (layer.source for layer in (override_layer, project) if profile is None and layer is not None and layer.profile),
            "argumento",
        )
        if target.budget is not None:
            budget_values.update(target.budget.to_dict())
            provenance.update({f"budget.{key}": f"profile:{target.id}" for key in budget_values})
    if preset_layer is not None:
        provenance["preset"] = "argumento" if preset else next(
            layer.source for layer in (override_layer, project) if layer is not None and layer.preset == preset_name
        )

    groups: set[str] = set(RULE_GROUPS)
    scalars: dict[str, Any] = {}
    for layer in layers:
        sources.append(layer.source)
        for name in layer.unset_budget:
            budget_values.pop(name, None)
            provenance[f"budget.{name}"] = f"{layer.source} (removido)"
        if layer.budget is not None:
            for key, value in layer.budget.to_dict().items():
                budget_values[key] = value
                provenance[f"budget.{key}"] = layer.source
        inconsistent = Budget.validation_errors(budget_values)
        if inconsistent:
            raise ConfigError(layer.source, [f"Orçamento combinado inconsistente após aplicar esta camada: {item}" for item in inconsistent])
        if "enabled_groups" in layer.rules:
            groups = set(layer.rules["enabled_groups"])
            provenance["enabled_groups"] = layer.source
        if "disabled_groups" in layer.rules:
            groups -= set(layer.rules["disabled_groups"])
            provenance["enabled_groups"] = layer.source
        for key in _RULE_SCALAR_KEYS:
            if key in layer.rules:
                scalars[key] = layer.rules[key]
                provenance[key] = layer.source

    fmt = scalars.get("export_format")
    if fmt and target is not None and not target.supports_format(fmt):
        raise ConfigError(provenance.get("export_format", "resolução"), [
            f"O formato {fmt} não é suportado pelo perfil {target.id} ({', '.join(target.supported_formats)})."
        ])
    if not groups:
        LOGGER.warning("Todos os grupos de regras foram desativados; apenas as regras básicas serão aplicadas.")

    options = RuleOptions(
        budget=Budget(**budget_values) if budget_values else None,
        enabled_groups=frozenset(groups),
        uv_distortion_check=bool(scalars.get("uv_distortion_check", False)),
        deep_topology_limit=scalars.get("deep_topology_limit"),
        export_format=fmt,
        cad_source=bool(scalars.get("cad_source", False)),
        naming_preset=scalars.get("naming_preset"),
        inherit_profile_budget=target is None,
    )
    return ResolvedConfig(
        options=options,
        profile=target,
        preset=preset_layer.source.removeprefix("preset:") if preset_layer is not None else None,
        sources=tuple(sources),
        provenance=provenance,
    )


def resolve_rule_options(
    profile: TargetProfile | str | None = None,
    *,
    preset: str | None = None,
    project: ConfigLayer | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> RuleOptions:
    """Resolve :class:`RuleOptions` (padrão do perfil < preset < projeto < overrides).

    Atalho para ``resolve_config(...).options``; ver :func:`resolve_config` para argumentos
    e exceções.
    """
    return resolve_config(profile, preset=preset, project=project, overrides=overrides).options


# ---------------------------------------------------------------------------
# JSON Schema documental e modelo de arquivo
# ---------------------------------------------------------------------------


def _schema_number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else float(value)


def _groups_schema(description: str) -> dict[str, Any]:
    return {
        "type": "array",
        "description": description,
        "items": {"enum": sorted(RULE_GROUPS)},
        "uniqueItems": True,
    }


def config_json_schema() -> dict[str, Any]:
    """Gera o JSON Schema (draft 2020-12) documental de ``catalog_anchor.toml`` e presets.

    O schema é derivado das mesmas constantes usadas em runtime (perfis, presets, grupos,
    faixas de ``BUDGET_FIELD_SPECS``), de modo que o arquivo versionado em ``schemas/``
    nunca diverge da validação real (há teste de igualdade).

    Returns:
        Dicionário JSON-serializável e determinístico.
    """
    budget_properties: dict[str, Any] = {}
    for spec in BUDGET_FIELD_SPECS.values():
        prop: dict[str, Any] = {
            "type": "integer" if spec.integer else "number",
            "description": f"{spec.description} Unidade: {spec.unit}. Faixa: {spec.range_text()}.",
        }
        prop["minimum" if spec.minimum_inclusive else "exclusiveMinimum"] = _schema_number(spec.minimum)
        prop["maximum"] = _schema_number(spec.maximum)
        budget_properties[spec.name] = prop
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": CONFIG_SCHEMA_ID,
        "title": "Catalog Anchor Config v1",
        "description": (
            "Documenta catalog_anchor.toml e os presets JSON. Precedência: padrão do perfil < preset < arquivo do "
            "projeto < overrides (UI/CLI). Em cada camada, unset_budget remove limites herdados antes de aplicar budget; "
            "rules.enabled_groups substitui o conjunto ativo e rules.disabled_groups remove grupos em seguida. Presets "
            "exigem id igual ao nome do arquivo e não podem declarar profile/preset. Restrições cruzadas (densidade "
            "mínima ≤ máxima, formato suportado pelo perfil) e nomes sem distinção de maiúsculas são verificados em "
            "runtime por catalog_anchor.core.config, sem jsonschema."
        ),
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "$schema": {"type": "string", "description": "Caminho/URL deste schema, apenas para editores."},
            "schema_version": {"const": CONFIG_SCHEMA_VERSION, "description": "Versão do formato de configuração."},
            "id": {"type": "string", "pattern": "^[a-z][a-z0-9_]*$", "description": "Identificador do preset."},
            "label": {"type": "string", "minLength": 1, "maxLength": MAX_LABEL_LENGTH},
            "description": {"type": "string", "maxLength": MAX_DESCRIPTION_LENGTH},
            "notes": {
                "type": "array",
                "description": "Justificativas técnicas dos valores escolhidos.",
                "items": {"type": "string", "minLength": 1, "maxLength": MAX_NOTE_LENGTH},
                "maxItems": MAX_NOTES,
            },
            "profile": {"enum": sorted(PROFILES), "description": "Perfil de destino (somente no arquivo do projeto)."},
            "preset": {"enum": list(PRESET_NAMES), "description": "Preset de classe de asset (somente no arquivo do projeto)."},
            "unset_budget": {
                "type": "array",
                "description": "Limites herdados removidos antes de aplicar budget; não podem repetir campos de budget.",
                "items": {"enum": list(Budget.field_names())},
                "uniqueItems": True,
            },
            "budget": {
                "type": "object",
                "description": "Orçamento técnico; campos ausentes herdam das camadas anteriores.",
                "additionalProperties": False,
                "properties": budget_properties,
            },
            "rules": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "enabled_groups": _groups_schema("Substitui o conjunto de grupos de regras ativos."),
                    "disabled_groups": _groups_schema("Grupos desativados após aplicar enabled_groups."),
                    "uv_distortion_check": {"type": "boolean", "description": "Aviso de UV distorcida/trapezoidal (P2-2)."},
                    "cad_source": {"type": "boolean", "description": "Assets vindos de CAD (ativa CAD_SCALE)."},
                    "deep_topology_limit": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": MAX_INT32,
                        "description": "Máximo de faces por objeto nas análises topológicas profundas; 0 desativa.",
                    },
                    "export_format": {
                        "enum": list(KNOWN_EXPORT_FORMATS),
                        "description": "Formato pretendido; precisa ser suportado pelo perfil.",
                    },
                    "naming_preset": {"enum": list(NAMING_PRESETS), "description": "Convenção de nomes externa (P3-10)."},
                },
            },
        },
    }


def render_config_template(*, profile: str | None = None, preset: str | None = None) -> str:
    """Gera um ``catalog_anchor.toml`` inicial, comentado e válido.

    Os limites efetivos de ``profile`` + ``preset`` aparecem comentados como referência.

    Args:
        profile: Perfil a declarar (opcional).
        preset: Preset a declarar (opcional).

    Returns:
        Texto TOML que :func:`load_config_file` aceita sem erros.

    Raises:
        UnknownProfileError: Perfil desconhecido.
        ConfigError: Preset desconhecido.
    """
    target = get_profile(profile) if profile is not None else None
    resolved = resolve_config(target, preset=preset)
    effective = resolved.options.budget.to_dict() if resolved.options.budget is not None else {}
    lines = [
        f"# {CONFIG_FILENAME} — configuração do Catalog Anchor para este projeto.",
        "# Precedência: padrão do perfil < preset < este arquivo < overrides da UI/CLI.",
        f"# Formato documentado em catalog_anchor/schemas/{CONFIG_SCHEMA_FILENAME}.",
        f"schema_version = {CONFIG_SCHEMA_VERSION}",
        f'profile = "{target.id}"' if target else f"# profile = \"unity\"  # válidos: {', '.join(sorted(PROFILES))}",
        f'preset = "{resolved.preset}"' if resolved.preset else f"# preset = \"character\"  # válidos: {', '.join(PRESET_NAMES)}",
        "",
        "# Remove limites herdados do perfil/preset antes de aplicar [budget]:",
        "# unset_budget = [\"max_file_size_mb\"]",
        "",
        "[budget]",
    ]
    for spec in BUDGET_FIELD_SPECS.values():
        value = effective.get(spec.name)
        shown = json.dumps(value) if value is not None else ("<inteiro>" if spec.integer else "<número>")
        lines.append(f"# {spec.name} = {shown}  # {spec.description} Faixa: {spec.range_text()} {spec.unit}.")
    lines += [
        "",
        "[rules]",
        "# enabled_groups substitui o conjunto ativo; disabled_groups remove grupos depois disso. Grupos:",
        *(f"#   {name}: {RULE_GROUP_DESCRIPTIONS[name]}" for name in sorted(RULE_GROUPS)),
        "# enabled_groups = [\"budget\", \"uv\"]",
        "# disabled_groups = [\"cad\"]",
        "# uv_distortion_check = false",
        "# cad_source = false",
        "# deep_topology_limit = 200000",
        f"# export_format = \"GLB\"  # válidos: {', '.join(KNOWN_EXPORT_FORMATS)}",
        f"# naming_preset = \"unreal\"  # válidos: {', '.join(NAMING_PRESETS)}",
        "",
    ]
    return "\n".join(lines)


def write_config_template(
    directory: str | Path,
    *,
    profile: str | None = None,
    preset: str | None = None,
    overwrite: bool = False,
) -> Path:
    """Grava ``catalog_anchor.toml`` em ``directory`` de forma atômica.

    Args:
        directory: Diretório existente do projeto.
        profile: Perfil a declarar.
        preset: Preset a declarar.
        overwrite: Substitui um arquivo existente.

    Returns:
        Caminho absoluto do arquivo gravado.

    Raises:
        NotADirectoryError: ``directory`` não é um diretório existente.
        FileExistsError: O arquivo já existe e ``overwrite`` é ``False``.
        OSError: Falha de escrita (o arquivo anterior permanece intacto).
        UnknownProfileError, ConfigError: Perfil/preset desconhecidos.
    """
    target_dir = Path(directory).expanduser().resolve()
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Diretório do projeto inexistente: {target_dir}")
    path = target_dir / CONFIG_FILENAME
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} já existe; use overwrite=True (CLI: --force) para substituí-lo.")
    text = render_config_template(profile=profile, preset=preset)
    descriptor, temporary = tempfile.mkstemp(prefix=".catalog_anchor.", suffix=".toml.tmp", dir=target_dir)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        with contextlib.suppress(OSError):  # mkstemp cria 0600; arquivos de projeto são legíveis por padrão
            os.chmod(temporary, CONFIG_FILE_MODE)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    LOGGER.info("Modelo de configuração gravado em %s.", path)
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_value(text: str) -> Any:
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return text


def parse_override_assignments(items: Sequence[str]) -> dict[str, Any]:
    """Converte ``CHAVE=VALOR`` da CLI em overrides para :func:`resolve_config`.

    ``budget.<campo>`` vai para o orçamento; ``profile``, ``preset`` e ``unset_budget`` para
    o nível raiz; as demais chaves são opções de ``[rules]``. ``VALOR`` é lido como JSON
    (``true``, ``5000``, ``["cad"]``) e, se não for JSON, como texto.

    Raises:
        ConfigError: Item sem ``=``, chave vazia ou repetida.
    """
    overrides: dict[str, Any] = {}
    budget: dict[str, Any] = {}
    errors: list[str] = []
    seen: set[str] = set()
    for item in items:
        key, separator, value = item.partition("=")
        key = key.strip()
        if not separator or not key:
            errors.append(f"Override inválido: {item!r}; use CHAVE=VALOR (ex.: budget.max_triangles=5000).")
            continue
        if key in seen:
            errors.append(f"Override repetido: {key!r}.")
            continue
        seen.add(key)
        if key.startswith("budget."):
            budget[key.removeprefix("budget.")] = _parse_value(value.strip())
        else:
            overrides[key] = _parse_value(value.strip())
    if errors:
        raise ConfigError("argumentos", errors)
    if budget:
        overrides["budget"] = budget
    return overrides


def _emit(payload: Any, *, as_json: bool, text: str) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) if as_json else text)


def _describe_resolved(resolved: ResolvedConfig) -> str:
    options = resolved.options
    lines = [
        "Configuração válida.",
        f"Perfil: {resolved.profile.id if resolved.profile else '(nenhum)'}",
        f"Preset: {resolved.preset or '(nenhum)'}",
        f"Camadas: {' → '.join(resolved.sources) or '(somente padrões)'}",
        "Orçamento:",
    ]
    budget = options.budget.to_dict() if options.budget is not None else {}
    lines += [f"  {key} = {value}  [{resolved.provenance.get(f'budget.{key}', DEFAULT_SOURCE)}]" for key, value in budget.items()]
    if not budget:
        lines.append("  (sem limites)")
    lines.append(f"Grupos ativos ({len(options.enabled_groups)}/{len(RULE_GROUPS)}): {', '.join(sorted(options.enabled_groups)) or '(nenhum)'}")
    for key in _RULE_SCALAR_KEYS:
        lines.append(f"{key} = {json.dumps(getattr(options, key))}  [{resolved.provenance.get(key, DEFAULT_SOURCE)}]")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m catalog_anchor.core.config",
        description="Valida e resolve a configuração do Catalog Anchor (catalog_anchor.toml + presets).",
        epilog="Códigos de saída: 0 sucesso; 1 configuração inválida ou schema divergente; 2 uso incorreto; 3 erro de E/S.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="Valida o catalog_anchor.toml e mostra as opções resolvidas.")
    check.add_argument("--start", type=Path, default=None, help="Diretório, .toml ou .blend inicial (padrão: diretório atual).")
    check.add_argument("--no-project", action="store_true", help="Ignora catalog_anchor.toml.")
    check.add_argument("--profile", default=None, help=f"Perfil explícito ({', '.join(sorted(PROFILES))}).")
    check.add_argument("--preset", default=None, help=f"Preset explícito ({', '.join(PRESET_NAMES)}).")
    check.add_argument("--set", dest="overrides", action="append", default=[], metavar="CHAVE=VALOR",
                       help="Override (repetível): budget.max_triangles=5000, export_format=GLB, disabled_groups='[\"cad\"]'.")
    check.add_argument("--json", action="store_true", help="Saída JSON.")

    presets = sub.add_parser("presets", help="Lista os presets embutidos.")
    presets.add_argument("--json", action="store_true", help="Saída JSON.")

    schema = sub.add_parser("schema", help="Imprime o JSON Schema documental ou confere o arquivo versionado.")
    schema.add_argument("--check", action="store_true", help=f"Falha (código 1) se {CONFIG_SCHEMA_FILENAME} divergir do gerado.")

    init = sub.add_parser("init", help=f"Cria um {CONFIG_FILENAME} comentado.")
    init.add_argument("directory", type=Path, help="Diretório do projeto.")
    init.add_argument("--profile", default=None, help="Perfil a declarar.")
    init.add_argument("--preset", default=None, help="Preset a declarar.")
    init.add_argument("--force", action="store_true", help="Substitui um arquivo existente.")
    return parser


def schema_text() -> str:
    """Texto canônico do schema (JSON indentado, UTF-8, com quebra de linha final)."""
    return json.dumps(config_json_schema(), ensure_ascii=False, indent=2) + "\n"


def _cmd_check(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        overrides = parse_override_assignments(args.overrides)
    except ConfigError as exc:
        parser.error("; ".join(exc.errors))
    try:
        project = None if args.no_project else load_project_config(args.start)
        resolved = resolve_config(args.profile, preset=args.preset, project=project, overrides=overrides)
    except ConfigError as exc:
        _emit({"ok": False, "source": exc.source, "errors": list(exc.errors)}, as_json=args.json,
              text=f"Configuração inválida em {exc.source}:\n" + "\n".join(f"  - {item}" for item in exc.errors))
        return EXIT_INVALID_CONFIG
    except ModelValidationError as exc:
        _emit({"ok": False, "source": "argumentos", "errors": list(exc.errors)}, as_json=args.json, text=str(exc))
        return EXIT_INVALID_CONFIG
    _emit({"ok": True, **resolved.to_dict()}, as_json=args.json, text=_describe_resolved(resolved))
    return EXIT_OK


def _cmd_presets(args: argparse.Namespace) -> int:
    try:
        layers = [load_preset(name) for name in PRESET_NAMES]
    except ConfigError as exc:
        _emit({"ok": False, "source": exc.source, "errors": list(exc.errors)}, as_json=args.json, text=str(exc))
        return EXIT_INVALID_CONFIG
    payload = [
        {"id": layer.source.removeprefix("preset:"), "label": layer.label, "description": layer.description,
         "budget": layer.budget.to_dict() if layer.budget else {}, "unset_budget": list(layer.unset_budget),
         "rules": {key: list(value) if isinstance(value, tuple) else value for key, value in layer.rules.items()}}
        for layer in layers
    ]
    text = "\n".join(f"{item['id']:<12} {item['label']} — {item['description']}" for item in payload)
    _emit(payload, as_json=args.json, text=text)
    return EXIT_OK


def _cmd_schema(args: argparse.Namespace) -> int:
    expected = schema_text()
    if not args.check:
        sys.stdout.write(expected)
        return EXIT_OK
    try:
        current = SCHEMA_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Não foi possível ler {SCHEMA_PATH}: {exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    if current != expected:
        print(f"{SCHEMA_PATH.name} diverge do schema gerado; regenere com 'schema > {SCHEMA_PATH.name}'.", file=sys.stderr)
        return EXIT_INVALID_CONFIG
    print(f"{SCHEMA_PATH.name} está sincronizado.")
    return EXIT_OK


def _cmd_init(args: argparse.Namespace) -> int:
    try:
        path = write_config_template(args.directory, profile=args.profile, preset=args.preset, overwrite=args.force)
    except (ConfigError, ModelValidationError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_INVALID_CONFIG
    except OSError as exc:
        print(f"Erro de E/S: {exc}", file=sys.stderr)
        return EXIT_IO_ERROR
    print(f"Criado {path}")
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI; retorna o código de saída (ver docstring do módulo).

    Raises:
        SystemExit: Uso incorreto (código :data:`EXIT_USAGE`) ou ``--help``, via argparse.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        return _cmd_check(args, parser)
    if args.command == "presets":
        return _cmd_presets(args)
    if args.command == "schema":
        return _cmd_schema(args)
    return _cmd_init(args)


__all__ = [
    "CONFIG_FILENAME", "CONFIG_SCHEMA_FILENAME", "CONFIG_SCHEMA_ID", "CONFIG_SCHEMA_VERSION", "DEFAULT_SOURCE",
    "EXIT_INVALID_CONFIG", "EXIT_IO_ERROR", "EXIT_OK", "EXIT_USAGE", "KNOWN_EXPORT_FORMATS", "LAYER_KINDS",
    "LAYER_OVERRIDES", "LAYER_PRESET", "LAYER_PROJECT", "MAX_CONFIG_FILE_BYTES", "MAX_SEARCH_DEPTH", "PRESETS_DIR",
    "PRESET_NAMES", "PROFILES", "RULE_GROUP_DESCRIPTIONS", "SCHEMA_PATH", "Budget", "ConfigError", "ConfigLayer",
    "ConfigNotFoundError", "ProjectConfig", "ResolvedConfig", "RuleOptions", "available_presets",
    "config_json_schema", "find_project_config", "load_config_file", "load_preset", "load_project_config", "main",
    "parse_config_layer", "parse_override_assignments", "render_config_template", "resolve_config", "resolve_profile",
    "resolve_rule_options", "schema_text", "validate_config_data", "write_config_template",
]


if __name__ == "__main__":  # pragma: no cover - exercitado via subprocesso nos testes
    for _stream in (sys.stdout, sys.stderr):  # acentos em pt-BR independem do locale do terminal
        _reconfigure = getattr(_stream, "reconfigure", None)
        if callable(_reconfigure):
            _reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
