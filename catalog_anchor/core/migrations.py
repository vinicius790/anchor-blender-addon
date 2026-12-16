"""Migra manifestos v1/v2 para a estrutura atual, sem alterar os arquivos-fonte."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

from .profiles import get_profile


def _stable_id(target: str, basename: str, name: str) -> str:
    return hashlib.sha256(f"{target}|{basename}|{name}".encode("utf-8")).hexdigest()[:24]


def migrate_manifest_v1_to_v2(source: dict[str, Any]) -> dict[str, Any]:
    """Converte o contrato v1 histórico para v2 sem preencher dados desconhecidos."""
    if source.get("schema") != "catalog_anchor.export_manifest/v1":
        raise ValueError("A migração aceita apenas catalog_anchor.export_manifest/v1.")
    target = str(source.get("target", "")).lower()
    profile = get_profile(target)
    basename = str(source.get("asset_basename") or "export")
    fmt = "FBX" if str(source.get("format", "")).lower() == "fbx" else "GLTF"
    meshes = []
    collisions = []
    for item in source.get("meshes", []):
        name = str(item.get("name", ""))
        kind = str(item.get("kind", "unknown"))
        meshes.append({
            "name": name, "kind": kind, "lod_index": item.get("lod_index"),
            "materials": list(item.get("materials", [])), "collections": list(item.get("collections", [])),
            "parent": None,
            "location_local": list(item["location_local"]) if item.get("location_local") is not None else None,
            "rotation_local_euler_deg": list(item["rotation_local_euler_deg"]) if item.get("rotation_local_euler_deg") is not None else None,
            "scale_local": list(item["scale_local"]) if item.get("scale_local") is not None else None,
            "dimensions": None, "location_world": None, "rotation_world_euler_deg": None,
            "scale_world": None, "data_name": None, "asset_id": _stable_id(target, basename, name),
        })
        if kind.startswith("collision_"):
            collisions.append({"name": name, "target_mesh": None, "kind": kind, "dimensions": None, "location_local": None, "rotation_local_euler_deg": None})
    sockets = [{
        "name": str(item.get("name", "")), "parent": item.get("parent"),
        "location_local": list(item["location"]) if item.get("location") is not None else None,
        "rotation_local_euler_deg": list(item["rotation_euler_deg"]) if item.get("rotation_euler_deg") is not None else None,
        "location_world": None, "rotation_world_euler_deg": None,
    } for item in source.get("sockets", [])]
    materials = [{
        "name": str(item.get("name", "")), "used_by": list(item.get("used_by", [])),
        "diffuse_color": None, "use_nodes": None, "principled_pbr": {},
    } for item in source.get("materials", [])]
    units = source.get("units", {})
    return {
        "schema": "catalog_anchor.export_manifest/v2", "schema_version": 2,
        "asset": {"id": _stable_id(target, basename, basename), "name": basename,
                  "source_blend": Path(str(source.get("source_blend", ""))).name, "source_scene": ""},
        "export": {"status": "prepared", "target": target, "profile": profile.id, "format": fmt,
                   "options": {"migrated_from": 1}, "addon_version": "legacy-v1", "blender_version": "", "output_files": []},
        "coordinate_system": {"unit_system": str(units.get("system", "UNKNOWN")), "unit_scale": float(units.get("scale", 1.0)),
                              "unit_name": profile.unit_name, "scene_forward_axis": str(units.get("forward", "")),
                              "scene_up_axis": str(units.get("up", "")), "target_forward_axis": profile.axes_for_format(fmt)[0],
                              "target_up_axis": profile.axes_for_format(fmt)[1]},
        "meshes": meshes, "collisions": collisions, "sockets": sockets, "materials": materials,
        "textures": [], "collections": [],
        "capabilities": {"supports_sockets": profile.supports_sockets, "supports_collisions": profile.supports_collisions, "supports_lods": profile.supports_lods},
        "notes": ["Manifesto migrado de v1 para v2; dados inexistentes na origem permanecem null ou vazios."],
    }


def migrate_manifest_v2_to_v3(source: dict[str, Any]) -> dict[str, Any]:
    """Adiciona métricas e proveniência de verificação sem inventar fatos."""
    if source.get("schema") != "catalog_anchor.export_manifest/v2":
        raise ValueError("A migração aceita apenas catalog_anchor.export_manifest/v2.")
    payload = copy.deepcopy(source)
    target = str(payload.get("export", {}).get("target", "")).lower()
    profile = get_profile(target)
    fmt = str(payload.get("export", {}).get("format", profile.default_format)).upper()
    legacy_options = payload.get("export", {}).get("options", {})
    default_forward, default_up = profile.axes_for_format(fmt)
    if fmt in {"GLB", "GLTF", "GLTF_SEPARATE"}:
        # glTF 2.0 normatiza mão direita, Y-up, unidades em metros.
        file_forward, file_up = "+Z", "+Y"
        file_handedness, file_units = "right", "meter"
    else:
        # Em FBX a opção antiga pode ter sido customizada. Sem evidência, não inferir.
        file_forward = str(legacy_options.get("axis_forward") or default_forward)
        file_up = str(legacy_options.get("axis_up") or default_up)
        file_handedness = str(legacy_options.get("file_handedness") or "unknown")
        file_units = str(legacy_options.get("file_units") or "unknown")
    payload["schema"] = "catalog_anchor.export_manifest/v3"
    payload["schema_version"] = 3
    for mesh in payload.get("meshes", []):
        for key in ("vertex_count", "edge_count", "polygon_count", "triangle_count", "non_manifold_edge_count", "degenerate_face_count", "material_slot_count"):
            mesh.setdefault(key, None)
        mesh.setdefault("empty_material_slots", 0)
        mesh.setdefault("modifier_names", [])
        mesh.setdefault("shape_key_count", 0)
    for collision in payload.get("collisions", []):
        collision.setdefault("vertex_count", None)
        collision.setdefault("triangle_count", None)
    for material in payload.get("materials", []):
        material.setdefault("image_names", [])
        material.setdefault("node_types", [])
    for texture in payload.get("textures", []):
        texture.setdefault("generated", False)
        texture.setdefault("tiled", False)
    for entry in payload.get("export", {}).get("output_files", []):
        entry.setdefault("sha256", None)
    payload.setdefault("helpers", [])
    payload.setdefault("capabilities", {}).setdefault("supports_animations", profile.supports_animations)
    payload.setdefault("profile_info", {"label": profile.label, "engine_dependencies": list(profile.engine_dependencies), "notes": list(profile.notes)})
    payload.setdefault("scene", {"frame_start": None, "frame_end": None, "fps": None})
    export = payload.setdefault("export", {})
    export.setdefault("verification", {"level": "not_exported", "external_validator": "not_run"})
    coordinate = payload.setdefault("coordinate_system", {})
    coordinate["target_forward_axis"] = file_forward
    coordinate["target_up_axis"] = file_up
    coordinate["file_forward_axis"] = file_forward
    coordinate["file_up_axis"] = file_up
    coordinate["file_handedness"] = file_handedness
    coordinate["file_units"] = file_units
    return payload


def migrate_manifest_to_latest(source: dict[str, Any]) -> dict[str, Any]:
    """Aceita somente schemas Catalog Anchor conhecidos e retorna v3."""
    schema = source.get("schema")
    if schema == "catalog_anchor.export_manifest/v1":
        source = migrate_manifest_v1_to_v2(source)
        schema = source.get("schema")
    if schema == "catalog_anchor.export_manifest/v2":
        return migrate_manifest_v2_to_v3(source)
    if schema == "catalog_anchor.export_manifest/v3":
        return copy.deepcopy(source)
    raise ValueError(f"Schema de manifesto desconhecido: {schema!r}")


SCHEMA_V3 = "catalog_anchor.export_manifest/v3"
SCHEMA_V31 = "catalog_anchor.export_manifest/v3.1"


def _material_v31_fields(entry: dict[str, Any]) -> dict[str, Any]:
    """Deriva ``values``/``evaluation``/``warnings`` de uma entrada de material v3."""
    from .materials import EVALUATION_NOT_EVALUATED, MaterialReportError, build_material_report

    try:
        reported = build_material_report([entry])[0]
    except (MaterialReportError, ValueError, TypeError) as exc:
        # Nunca inventa valores: o material migrado fica explicitamente "não avaliado".
        return {"values": {}, "evaluation": EVALUATION_NOT_EVALUATED, "warnings": [f"MIGRATION_V31: {exc}"]}
    return {key: reported[key] for key in ("values", "evaluation", "warnings")}


def migrate_manifest_v3_to_v31(
    source: dict[str, Any],
    *,
    custom_props: dict[str, dict[str, Any]] | None = None,
    blend_sha256: str | None = None,
    blend_version: str | None = None,
) -> dict[str, Any]:
    """Migra um manifesto v3 para v3.1 sem inventar verificações.

    Acrescenta ``custom_props``, ``source_blend_sha256``/``source_blend_version`` (``null``
    quando desconhecidos), os campos ``values``/``evaluation``/``warnings`` de cada
    material (a partir de ``principled_pbr``) e os indicadores de verificação
    (``khronos_validated`` e ``engine_import_verified`` ficam ``null`` = não executado).

    Args:
        source: Manifesto ``catalog_anchor.export_manifest/v3`` (não é modificado).
        custom_props: Propriedades customizadas por objeto, quando conhecidas.
        blend_sha256: SHA-256 (hex minúsculo) do ``.blend`` de origem, quando conhecido.
        blend_version: Versão do Blender que gravou o ``.blend`` (``"4.5"``), quando conhecida.

    Returns:
        Novo manifesto v3.1 (``schema_version`` continua 3: revisão compatível por adição).

    Raises:
        ValueError: ``source`` não é um manifesto v3.
    """
    if source.get("schema") != SCHEMA_V3:
        raise ValueError(f"A migração aceita apenas {SCHEMA_V3}; recebido: {source.get('schema')!r}.")
    payload = copy.deepcopy(source)
    payload["schema"] = SCHEMA_V31
    payload["schema_version"] = 3
    asset = payload.setdefault("asset", {})
    asset.setdefault("source_blend_sha256", blend_sha256)
    asset.setdefault("source_blend_version", blend_version)
    if blend_sha256 is not None:
        asset["source_blend_sha256"] = blend_sha256
    if blend_version is not None:
        asset["source_blend_version"] = blend_version
    payload.setdefault("custom_props", copy.deepcopy(custom_props) if custom_props else {})
    for material in payload.get("materials", []):
        for key, value in _material_v31_fields(material).items():
            material.setdefault(key, value)
    verification = payload.setdefault("export", {}).setdefault(
        "verification", {"level": "not_exported", "external_validator": "not_run"}
    )
    verification.setdefault("khronos_validated", None)
    verification.setdefault("engine_import_verified", None)
    verification.setdefault("external", [])
    return payload


def migrate_manifest_to_v31(source: dict[str, Any]) -> dict[str, Any]:
    """Aceita v1, v2, v3 ou v3.1 e retorna um manifesto v3.1 (cópia).

    Raises:
        ValueError: Schema desconhecido.
    """
    if source.get("schema") == SCHEMA_V31:
        return copy.deepcopy(source)
    return migrate_manifest_v3_to_v31(migrate_manifest_to_latest(source))
