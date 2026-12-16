"""Opções de exportação contra o RNA real dos operadores do Blender (P1-12).

Execute com:

    blender --background --factory-startup --python tests/blender/run_suite_export_options.py

Para cada exportador do registro com operador do Blender (FBX, glTF, OBJ e USD) a suíte:

* lê a lista exata de propriedades do operador (``bpy.ops.<categoria>.<nome>.get_rna_type()``);
* confere que cada opção declarada em ``catalog_anchor.exporters.registry`` existe no operador, com o mesmo
  tipo, que os valores ``choices`` são itens reais do enum e que o padrão declarado é um item válido;
* confere que as faixas ``minimum``/``maximum`` declaradas cabem nos limites rígidos (``hard_min``/``hard_max``) do RNA;
* confere que as opções reservadas (``reserved_options``) existem no operador, senão a reserva não protege nada.

Divergências conhecidas ficam em ``fixtures/golden/export_options_known_gaps.json`` e são reportadas como
``KNOWN_GAP`` sem reprovar a suíte. Qualquer divergência nova reprova; uma entrada que deixou de ser observada
também reprova, para que a lista não envelheça.

Se a variável ``CATALOG_ANCHOR_OPTIONS_DUMP`` apontar para um caminho, grava também o JSON completo de cada
operador (todas as propriedades, enums e limites) com a versão do Blender, para anexar como artefato de CI
por versão. A saída final é ``CATALOG_ANCHOR_BLENDER_EXPORT_OPTIONS_OK`` ou ``..._FAILED`` com código 1.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import bpy  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from catalog_anchor.exporters.registry import REGISTRY  # noqa: E402

MARKER_OK = "CATALOG_ANCHOR_BLENDER_EXPORT_OPTIONS_OK"
MARKER_FAILED = "CATALOG_ANCHOR_BLENDER_EXPORT_OPTIONS_FAILED"
KNOWN_GAPS_PATH = PROJECT_ROOT / "fixtures" / "golden" / "export_options_known_gaps.json"
#: Exportador do registro -> operador ``bpy.ops`` (categoria, nome). ``gltfpack`` é externo e não tem operador.
OPERATORS: dict[str, tuple[str, str]] = {
    "fbx": ("export_scene", "fbx"),
    "gltf": ("export_scene", "gltf"),
    "obj": ("wm", "obj_export"),
    "usd": ("wm", "usd_export"),
}
DUMP_ENV = "CATALOG_ANCHOR_OPTIONS_DUMP"

#: Divergência: ``(identificador "exportador.opção:código", mensagem)``.
Problem = tuple[str, str]


def operator_for(exporter_id: str) -> Any:
    """Operador ``bpy.ops`` do exportador; falha explícita se a instalação não o expõe."""
    category, name = OPERATORS[exporter_id]
    submodule = getattr(bpy.ops, category)
    if name not in dir(submodule):
        raise RuntimeError(f"Operador bpy.ops.{category}.{name} indisponível (exportador {exporter_id!r}).")
    return getattr(submodule, name)


def rna_properties(operator: Any) -> dict[str, Any]:
    """Propriedades RNA do operador como dicionário JSON-serializável (sem ``rna_type``)."""
    described: dict[str, Any] = {}
    for prop in operator.get_rna_type().properties:
        if prop.identifier == "rna_type":
            continue
        is_flag = bool(getattr(prop, "is_enum_flag", False))
        entry: dict[str, Any] = {"type": prop.type, "is_enum_flag": is_flag}
        if prop.type == "ENUM":
            entry["items"] = [item.identifier for item in prop.enum_items]
            entry["default"] = sorted(prop.default_flag) if is_flag else prop.default
        elif prop.type in {"INT", "FLOAT"}:
            entry["hard_min"] = float(prop.hard_min)
            entry["hard_max"] = float(prop.hard_max)
            entry["default"] = prop.default
        elif prop.type == "BOOLEAN":
            entry["default"] = bool(prop.default)
        described[prop.identifier] = entry
    return described


def check_exporter(exporter_id: str, properties: dict[str, Any]) -> list[Problem]:
    """Divergências entre as opções declaradas no registro e as propriedades RNA do operador."""
    problems: list[Problem] = []
    exporter = REGISTRY.get(exporter_id)

    def report(option: str, code: str, message: str) -> None:
        problems.append((f"{exporter_id}.{option}:{code}", f"{exporter_id}.{option}: {message}"))

    for option in exporter.options:
        prop = properties.get(option.name)
        if prop is None:
            report(option.name, "missing", "não existe no operador do Blender")
            continue
        if option.kind == "bool" and prop["type"] != "BOOLEAN":
            report(option.name, "type", f"declarada bool, RNA é {prop['type']}")
        elif option.kind in {"int", "float"} and prop["type"] not in {"INT", "FLOAT"}:
            report(option.name, "type", f"declarada {option.kind}, RNA é {prop['type']}")
        elif option.kind == "str" and prop["type"] != "STRING":
            report(option.name, "type", f"declarada str, RNA é {prop['type']}")
        elif option.kind in {"enum", "enum_set"}:
            if prop["type"] != "ENUM":
                report(option.name, "type", f"declarada {option.kind}, RNA é {prop['type']}")
                continue
            missing = [choice for choice in option.choices if choice not in prop["items"]]
            if missing:
                report(option.name, "choices", f"escolhas {missing} não são itens do enum {prop['items']}")
            if option.kind == "enum" and isinstance(option.default, str) and option.default not in prop["items"]:
                report(option.name, "default", f"padrão {option.default!r} não é item do enum")
            if option.kind == "enum_set" and not prop["is_enum_flag"]:
                report(option.name, "type", "declarada enum_set, mas o RNA não é enum de múltipla escolha")
        if option.kind in {"int", "float"} and prop["type"] in {"INT", "FLOAT"}:
            if option.minimum is not None and option.minimum < prop["hard_min"]:
                report(option.name, "minimum", f"mínimo {option.minimum} abaixo do hard_min do RNA {prop['hard_min']}")
            if option.maximum is not None and option.maximum > prop["hard_max"]:
                report(option.name, "maximum", f"máximo {option.maximum} acima do hard_max do RNA {prop['hard_max']}")
    for reserved in sorted(exporter.reserved_options):
        if reserved not in properties:
            report(reserved, "reserved", "opção reservada não existe no operador (a reserva não protege nada)")
    return problems


def load_known_gaps(path: Path = KNOWN_GAPS_PATH) -> dict[str, str]:
    """Divergências conhecidas: ``identificador -> ação esperada do dono``."""
    document = json.loads(path.read_text(encoding="utf-8"))
    return {entry["id"]: entry["owner_action"] for entry in document["gaps"]}


def main() -> int:
    known = load_known_gaps()
    observed_known: set[str] = set()
    failures: list[str] = []
    dump: dict[str, Any] = {"blender": bpy.app.version_string, "operators": {}}
    for exporter_id, (category, name) in OPERATORS.items():
        try:
            operator = operator_for(exporter_id)
            properties = rna_properties(operator)
            dump["operators"][f"bpy.ops.{category}.{name}"] = {"exporter": exporter_id, "properties": properties}
            problems = check_exporter(exporter_id, properties)
        except Exception as exc:  # noqa: BLE001 - a suíte registra todas as falhas
            problems = [(f"{exporter_id}:error", f"{exporter_id}: {type(exc).__name__}: {exc}")]
        new_problems = []
        for identifier, message in problems:
            if identifier in known:
                observed_known.add(identifier)
                print(f"KNOWN_GAP {identifier}: {message}", flush=True)
            else:
                new_problems.append(message)
        if new_problems:
            failures.append(exporter_id)
            print(f"FAIL {exporter_id}", flush=True)
            for message in new_problems:
                print(f"  - {message}", flush=True)
        else:
            tolerated = len(problems)
            print(f"PASS {exporter_id}: {len(REGISTRY.get(exporter_id).options)} opção(ões) declaradas conferidas contra "
                  f"{len(properties)} propriedade(s) do operador; lacunas conhecidas: {tolerated}", flush=True)
    stale = sorted(set(known) - observed_known)
    for identifier in stale:
        failures.append(f"known_gap:{identifier}")
        print(f"FAIL known_gap {identifier}: lacuna não observada; remova-a de {KNOWN_GAPS_PATH.name}", flush=True)
    dump_path = os.environ.get(DUMP_ENV, "").strip()
    if dump_path:
        target = Path(dump_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(dump, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        print(f"INFO dump RNA gravado em {target}", flush=True)
    if failures:
        print(f"{MARKER_FAILED} {', '.join(failures)}", flush=True)
        return 1
    print(f"{MARKER_OK} (lacunas conhecidas: {len(observed_known)})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
