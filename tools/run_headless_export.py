#!/usr/bin/env python3
"""Exporta um arquivo Blender em modo background e imprime resultado JSON.

Exemplo:
  blender --background cena.blend --python tools/run_headless_export.py -- \
    --target godot --scope scene --output-dir //exports --basename ambiente
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def target_choices() -> tuple[str, ...]:
    """Perfis de destino do registro (``godot``, ``mobile``, ``unity``, ``unreal``, ``web``, ``web_product``)."""
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from catalog_anchor.core.profiles import available_profiles

    return tuple(available_profiles())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=target_choices(), required=True)
    parser.add_argument("--scope", choices=("scene", "selection"), default="scene")
    parser.add_argument("--output-dir", required=True, help="Pasta absoluta ou caminho Blender // relativo ao .blend")
    parser.add_argument("--basename", default="catalog_anchor_export")
    parser.add_argument("--format", choices=("FBX", "GLB", "GLTF"), default=None)
    parser.add_argument("--allow-invalid", action="store_true", help="Não bloqueia erros de preflight; eles permanecem no resultado")
    parser.add_argument("--overwrite", action="store_true", help="Permite substituir arquivos existentes")
    parser.add_argument("--export-animations", action="store_true", help="Inclui animações (opção opt-in)")
    parser.add_argument("--preset", default=None, help="Preset de configuração embutido (ex.: mobile)")
    parser.add_argument("--config", default=None, help="catalog_anchor.toml explícito (padrão: busca a partir do .blend)")
    parser.add_argument("--set", dest="overrides", action="append", default=[], metavar="CHAVE=VALOR",
                        help="Override de regras/orçamento, ex.: budget.max_triangles=5000 (repetível)")
    parser.add_argument("--exporter", default=None, help="Exportador do registro (fbx, gltf, obj, usd, gltfpack)")
    parser.add_argument("--export-option", dest="export_options", action="append", default=[], metavar="CHAVE=VALOR",
                        help="Opção do exportador (repetível)")
    parser.add_argument("--material-sidecar", action="store_true", help="Grava <base>.<engine>.materials.json")
    parser.add_argument("--verify-gltf", action="store_true", help="Revalida o GLB/glTF exportado")
    parser.add_argument("--khronos", nargs="?", const=True, default=None, metavar="BIN",
                        help="Executa o Khronos glTF Validator (binário opcional; padrão GLTF_VALIDATOR_BIN)")
    parser.add_argument("--report-html", action="store_true", help="Grava o relatório HTML navegável")
    parser.add_argument("--report-pdf", action="store_true", help="Grava o relatório PDF de BOM (<base>.<alvo>.bom.pdf)")
    parser.add_argument("--pre-export-snapshot", choices=("version", "timestamp", "store"), default=None,
                        help="Opt-in: grava o snapshot do .blend salvo antes do export (_vNNN, timestamp ou store deduplicado)")
    parser.add_argument("--locale", default="pt_BR", choices=("pt_BR", "en_US"), help="Idioma do relatório HTML e PDF")
    parser.add_argument("--prep-steps", nargs="+", default=None, metavar="PASSO",
                        help="Mostra o preview (dry-run) da preparação assistida e não altera a cena")
    parser.add_argument("--list-options", action="store_true", help="Lista perfis, presets e exportadores e sai (sem Blender)")
    return parser


def blender_user_args(arguments: list[str]) -> list[str]:
    """Remove argumentos do Blender e retorna somente os que vêm após `--`."""
    if "--" in arguments:
        return arguments[arguments.index("--") + 1 :]
    return arguments


def build_settings(args: argparse.Namespace):
    """Converte os argumentos em ``ExportSettings`` (sem Blender; erros viram ``ValueError``)."""
    from catalog_anchor.application.integration import ExportSettings
    from catalog_anchor.core.config import parse_override_assignments

    return ExportSettings(
        target=args.target,
        preset=args.preset,
        config_path=args.config,
        overrides=parse_override_assignments(args.overrides),
        export_format=args.format,
        exporter_id=args.exporter,
        export_options=parse_override_assignments(args.export_options),
        material_sidecar=args.material_sidecar,
        verify_gltf=args.verify_gltf,
        khronos_validator=args.khronos,
        report_html=args.report_html,
        locale=args.locale,
        pre_export_snapshot=args.pre_export_snapshot,
        report_pdf=args.report_pdf,
    )


def _emit(payload: dict) -> None:
    print("CATALOG_ANCHOR_RESULT=" + json.dumps(payload, ensure_ascii=False, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = blender_user_args(sys.argv[1:])
    args = build_parser().parse_args(argv)
    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    if args.list_options:
        from catalog_anchor.application.integration import ui_choices

        _emit({"success": True, "options": {key: list(value) for key, value in ui_choices().items()}})
        return 0
    try:
        settings = build_settings(args)
        import bpy

        from catalog_anchor.adapters.blender.scene_collector import collect_options_for_rules, collect_scene_facts
        from catalog_anchor.application.integration import resolve_output_directory, resolve_settings, run_export
        from catalog_anchor.core.profiles import get_profile

        # Resolve antes de coletar a cena: ``//`` num .blend não salvo viraria um caminho relativo ao cwd do Blender.
        output_dir = resolve_output_directory(args.output_dir, abspath=bpy.path.abspath, blend_filepath=bpy.data.filepath)
        settings = settings if settings.config_path or not bpy.data.filepath else _with_project_dir(settings, bpy.data.filepath)
        # UV/convexidade só são coletadas quando a configuração efetiva tem regra que as consome.
        config = resolve_settings(settings)
        collect_options = collect_options_for_rules(config.options, config.profile or get_profile(settings.target))
        if args.scope == "selection":
            objects = tuple(bpy.context.selected_objects)
            if not objects:
                raise RuntimeError("--scope selection foi solicitado, mas não há objetos selecionados no arquivo .blend.")
            facts = collect_scene_facts(bpy.context, objects=objects, options=collect_options)
            selected_only = True
        else:
            facts = collect_scene_facts(bpy.context, options=collect_options)
            selected_only = False

        prep_preview = None
        if args.prep_steps:
            from catalog_anchor.application.assisted_prep import apply_preparation

            names = [obj.name for obj in (bpy.context.selected_objects if selected_only else bpy.context.scene.objects)]
            session = apply_preparation(names, args.prep_steps, dry_run=True)
            prep_preview = [
                {"object": a.object_name, "step": a.step, "description": a.description, "applicable": a.applicable, "reason": a.reason}
                for a in session.actions
            ]
        run = run_export(
            facts,
            settings,
            output_dir=output_dir,
            basename=args.basename,
            selected_only=selected_only,
            require_valid=not args.allow_invalid,
            overwrite=args.overwrite,
            export_animations=args.export_animations,
            source_blend=bpy.data.filepath,
        )
        payload = run.to_dict()
        if prep_preview is not None:
            payload["prep_preview"] = prep_preview
        _emit(payload)
        return 0 if run.result.success else 2
    except Exception as exc:
        _emit({"success": False, "error": str(exc)})
        return 2


def _with_project_dir(settings, blend_path: str):
    """Procura o ``catalog_anchor.toml`` a partir da pasta do .blend."""
    import dataclasses

    return dataclasses.replace(settings, project_dir=str(Path(blend_path).parent))


if __name__ == "__main__":
    raise SystemExit(main())
