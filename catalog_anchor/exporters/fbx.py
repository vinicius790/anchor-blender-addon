"""Exportador FBX real via operador oficial do Blender, sem fallback falso."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ..core.results import ExportArtifact


class ExportError(RuntimeError):
    """Falha explícita na exportação ou validação FBX."""


FBX_BINARY_MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"


def validate_fbx_file(path: str | Path) -> Path:
    output = Path(path)
    if not output.is_file() or output.stat().st_size < 128:
        raise ExportError(f"Arquivo FBX ausente ou pequeno demais: {output}")
    with output.open("rb") as stream:
        header = stream.read(32)
    if not header.startswith(FBX_BINARY_MAGIC):
        # FBX ASCII é permitido, mas o marcador precisa ser inequívoco.
        try:
            with output.open("rb") as stream:
                prefix = stream.read(128).decode("utf-8", errors="strict").lstrip("\ufeff\r\n \t")
        except UnicodeDecodeError as exc:
            raise ExportError("Cabeçalho FBX não corresponde ao formato binário nem ASCII.") from exc
        if not prefix.startswith("; FBX"):
            raise ExportError("Cabeçalho FBX inválido.")
    return output


def _resolve_operator(bpy_module: Any) -> Any | None:
    """``bpy.ops.export_scene.fbx``, ou ``None`` quando o add-on oficial de FBX está desabilitado.

    No ``bpy`` real ``getattr(bpy.ops.export_scene, "fbx", None)`` nunca é ``None`` (devolve um invólucro que só
    falha, com ``could not be found``, ao ser chamado); por isso a presença é conferida em ``dir()``.
    """
    submodule = getattr(bpy_module.ops, "export_scene", None)
    if submodule is None or "fbx" not in dir(submodule):
        return None
    return getattr(submodule, "fbx", None)


def export_fbx(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    bpy_module: Any | None = None,
    operator_options: dict[str, Any] | None = None,
) -> ExportArtifact:
    path = Path(filepath).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if bpy_module is None:
        try:
            import bpy as bpy_module  # type: ignore[no-redef]
        except ImportError as exc:
            raise ExportError("Exportação FBX real exige execução dentro do Blender (bpy indisponível).") from exc

    operator = _resolve_operator(bpy_module)
    if operator is None:
        raise ExportError(
            "Exportador FBX indisponível nesta instalação do Blender. "
            "Habilite/instale a extensão oficial de importação/exportação FBX da sua versão."
        )

    options: dict[str, Any] = {
        "filepath": str(path),
        "use_selection": bool(selected_only),
        "use_active_collection": False,
        "apply_scale_options": "FBX_SCALE_ALL",
        "axis_forward": "-Z",
        "axis_up": "Y",
        "use_mesh_modifiers": True,
        "use_mesh_modifiers_render": True,
        "use_custom_props": True,
        "use_metadata": True,
        "use_visible": False,
        "object_types": {"MESH", "EMPTY", "ARMATURE"},
        "apply_unit_scale": True,
        "bake_anim": False,
        "use_triangles": False,
        "add_leaf_bones": False,
    }
    options.update(operator_options or {})
    try:
        status = operator(**options)
    except Exception as exc:
        raise ExportError(f"Operador FBX lançou exceção: {exc}") from exc
    if not isinstance(status, (set, frozenset, list, tuple)) or "FINISHED" not in status:
        raise ExportError(f"Operador FBX não concluiu a exportação; status={status!r}.")

    output = validate_fbx_file(path)
    digest = hashlib.sha256()
    with output.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return ExportArtifact(
        path=str(output),
        format="fbx",
        size_bytes=output.stat().st_size,
        sha256=digest.hexdigest(),
        exporter="bpy.ops.export_scene.fbx",
    )
