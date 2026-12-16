"""P2-15: sidecar JSON de materiais (``constant`` vs ``not_evaluated``) por engine."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..core.materials import (
    EVALUATION_CONSTANT,
    EVALUATION_NOT_EVALUATED,
    build_engine_material_document,
    engine_material_filename,
    write_engine_material_json,
)
from ..core.models import SceneFacts


@dataclass(frozen=True)
class MaterialSidecarResult:
    """Sidecar gravado.

    Attributes:
        path: Caminho absoluto do JSON.
        engine: Engine alvo.
        material_count: Materiais exportados.
        constant_materials: Materiais totalmente constantes.
        not_evaluated_materials: Materiais com sockets ligados (grafo não avaliado).
        warning_count: Avisos por material no documento.
    """

    path: Path
    engine: str
    material_count: int
    constant_materials: int
    not_evaluated_materials: int
    warning_count: int


def export_material_sidecar(
    scene: SceneFacts,
    engine: str,
    output_dir: str | Path,
    basename: str,
    *,
    material_names: frozenset[str] | None = None,
) -> MaterialSidecarResult:
    """Grava ``<basename>.<engine>.materials.json`` confinado em ``output_dir``.

    Args:
        scene: Fatos da cena (``scene.materials``).
        engine: ``unreal``, ``unity`` ou ``godot``.
        output_dir: Pasta de destino (criada se necessário).
        basename: Nome-base seguro do ativo.
        material_names: Restringe a estes materiais (``None`` = todos).

    Raises:
        MaterialReportError: Engine/basename inválidos ou destino fora da pasta.
        MaterialExportError: Falha de E/S.
    """
    materials = [m for m in scene.materials if material_names is None or m.name in material_names]
    root = Path(output_dir).expanduser().resolve()
    filename = engine_material_filename(basename, engine)
    path = write_engine_material_json(
        materials, engine, filename, root_dir=root, blender_version=scene.blender_version
    )
    document = build_engine_material_document(materials, engine, blender_version=scene.blender_version)
    entries = document.get("materials", [])
    return MaterialSidecarResult(
        path=path,
        engine=engine,
        material_count=len(materials),
        constant_materials=sum(1 for m in entries if m.get("evaluation") == EVALUATION_CONSTANT),
        not_evaluated_materials=sum(1 for m in entries if m.get("evaluation") == EVALUATION_NOT_EVALUATED),
        warning_count=sum(len(m.get("warnings", ())) for m in entries),
    )


__all__ = ["MaterialSidecarResult", "export_material_sidecar"]
