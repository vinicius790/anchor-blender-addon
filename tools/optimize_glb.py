#!/usr/bin/env python3
"""Otimiza GLB/glTF com o ``gltfpack`` externo (opcional), sem destruir o original.

O ``gltfpack`` (projeto meshoptimizer) nunca é embutido nem baixado: informe-o com
``--gltfpack``, ``CATALOG_ANCHOR_GLTFPACK``/``GLTFPACK_BIN`` ou deixe-o no ``PATH``.
Cada arquivo é processado em uma pasta de staging, verificado estruturalmente
(contêiner GLB, extensões obrigatórias, nós/materiais nomeados, texturas KTX2) e só
então promovido ao destino por troca atômica. A substituição no lugar (``--in-place``)
preserva o original em ``<nome>.original.glb``; ``--restore`` o devolve.

Exemplos:
  python tools/optimize_glb.py modelo.glb                       # -> modelo.optimized.glb
  python tools/optimize_glb.py exports/ --profile web --json
  python tools/optimize_glb.py modelo.glb --in-place --compression meshopt --textures etc1s
  python tools/optimize_glb.py --restore modelo.original.glb modelo.glb
  python tools/optimize_glb.py --detect

Códigos de saída:
  0  sucesso (ou gltfpack ausente com --optional; ou --detect/--dry-run concluídos)
  1  ao menos um arquivo falhou na otimização, verificação ou gravação
  2  uso inválido: argumentos/opções incompatíveis ou entradas inexistentes
  3  gltfpack indisponível (não encontrado, inválido ou sem as opções necessárias)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from catalog_anchor.exporters.gltfpack import (  # noqa: E402
    DEFAULT_TIMEOUT_S,
    GltfpackError,
    GltfpackInputError,
    GltfpackOptionError,
    GltfpackOptions,
    GltfpackTool,
    GltfpackUnavailableError,
    OPTIMIZATION_POLICIES,
    build_command,
    default_destination,
    optimize_glb,
    policy_for_target,
    require_gltfpack,
    restore_original,
)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3

_GENERATED = re.compile(r"\.(?:optimized|original(?:-\d+)?)\.glb$", re.IGNORECASE)
_INPUT_SUFFIXES = (".glb", ".gltf")
_COMPRESSION_CHOICES = {"none": "none", "meshopt": "meshopt", "meshopt-extra": "meshopt_extra"}


def build_parser() -> argparse.ArgumentParser:
    """Cria o analisador de argumentos da CLI."""
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n", 1)[0],
        epilog="Códigos de saída: 0 sucesso; 1 falha em arquivo; 2 uso inválido; 3 gltfpack indisponível.",
    )
    parser.add_argument("paths", nargs="*", help="Arquivos .glb/.gltf ou pastas (busca recursiva por .glb/.gltf)")
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument("--output", type=Path, help="Destino .glb (somente com uma entrada)")
    destination.add_argument("--output-dir", type=Path, help="Pasta de saída (mantém o nome do arquivo de entrada)")
    destination.add_argument("--in-place", action="store_true", help="Substitui o .glb de origem, preservando <nome>.original.glb")
    parser.add_argument("--overwrite", action="store_true", help="Permite substituir um destino existente")
    parser.add_argument("--profile", choices=sorted(OPTIMIZATION_POLICIES), help="Aplica a política de otimização do perfil")
    parser.add_argument("--compression", choices=sorted(_COMPRESSION_CHOICES), help="Compressão de malha (meshopt)")
    parser.add_argument("--textures", choices=("none", "etc1s", "uastc"), help="Compressão de texturas KTX2/Basis")
    parser.add_argument("--texture-quality", type=int, help="Qualidade das texturas (1-10)")
    parser.add_argument("--texture-scale", type=float, help="Escala das texturas (0-1]")
    parser.add_argument("--texture-max-size", type=int, help="Lado máximo das texturas em pixels")
    parser.add_argument("--texture-pot", action="store_const", const=True, default=None, help="Texturas em potência de dois")
    parser.add_argument("--texture-threads", type=int, help="Threads de compressão de texturas")
    parser.add_argument("--no-quantize", action="store_const", const=False, dest="quantize", default=None, help="Desativa a quantização (-noq)")
    parser.add_argument("--position-bits", type=int, help="Bits de posição (1-16)")
    parser.add_argument("--texcoord-bits", type=int, help="Bits de UV (1-16)")
    parser.add_argument("--normal-bits", type=int, help="Bits de normal (1-16)")
    parser.add_argument("--color-bits", type=int, help="Bits de cor (1-16)")
    parser.add_argument("--no-keep-nodes", action="store_const", const=False, dest="keep_nodes", default=None, help="Permite fundir nós nomeados")
    parser.add_argument("--no-keep-materials", action="store_const", const=False, dest="keep_materials", default=None, help="Permite fundir materiais")
    parser.add_argument("--no-keep-extras", action="store_const", const=False, dest="keep_extras", default=None, help="Descarta extras")
    parser.add_argument("--simplify-ratio", type=float, help="Simplifica a malha para esta razão de triângulos (0-1)")
    parser.add_argument("--simplify-error", type=float, help="Erro máximo da simplificação (0-1]")
    parser.add_argument("--instancing", action="store_const", const=True, dest="mesh_instancing", default=None, help="Usa EXT_mesh_gpu_instancing")
    parser.add_argument("--animation-fps", type=int, help="Reamostra animações (Hz)")
    parser.add_argument("--gltfpack", help="Caminho do executável gltfpack")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Tempo máximo por arquivo, em segundos")
    parser.add_argument("--require-smaller", action="store_true", help="Falha quando a saída não é menor que a entrada")
    parser.add_argument("--no-verify-names", action="store_true", help="Não exige a preservação de nós/materiais nomeados")
    parser.add_argument("--optional", action="store_true", help="Sai com 0 (SKIPPED) quando o gltfpack não está instalado")
    parser.add_argument("--dry-run", action="store_true", help="Mostra os comandos sem executar nem exigir o gltfpack")
    parser.add_argument("--detect", action="store_true", help="Detecta o gltfpack e imprime versão e opções")
    parser.add_argument("--restore", action="store_true", help="Restaura: paths = BACKUP ALVO (mantém o backup com --keep-backup)")
    parser.add_argument("--keep-backup", action="store_true", help="Com --restore, mantém o arquivo de backup")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Imprime o resultado em JSON no stdout")
    return parser


def discover_inputs(values: Sequence[str]) -> list[Path]:
    """Expande arquivos e pastas em entradas ``.glb``/``.gltf`` (ordenadas, únicas).

    Raises:
        FileNotFoundError: Caminho inexistente ou extensão não suportada.
    """
    found: dict[Path, None] = {}
    for value in values:
        path = Path(value).expanduser().resolve()
        if path.is_file() and path.suffix.lower() in _INPUT_SUFFIXES:
            found.setdefault(path, None)
        elif path.is_dir():
            for item in sorted(path.rglob("*")):
                if item.is_file() and item.suffix.lower() in _INPUT_SUFFIXES and not _GENERATED.search(item.name):
                    found.setdefault(item.resolve(), None)
        else:
            raise FileNotFoundError(f"Caminho não encontrado ou extensão não suportada: {path}")
    return list(found)


def options_from_args(args: argparse.Namespace) -> tuple[GltfpackOptions, frozenset[str] | None]:
    """Combina a política do perfil (se houver) com as opções explícitas da CLI.

    Returns:
        ``(opções, extensões_permitidas)``; o segundo valor é ``None`` sem ``--profile``.

    Raises:
        GltfpackOptionError: Valores inválidos ou incompatíveis.
    """
    values: dict[str, Any] = {}
    allowed: frozenset[str] | None = None
    if args.profile:
        policy = policy_for_target(args.profile)
        values = {key: value for key, value in policy.options.to_dict().items() if key != "command_flags"}
        allowed = policy.allowed_required_extensions
    overrides = {
        "compression": _COMPRESSION_CHOICES.get(args.compression) if args.compression else None,
        "texture_compression": args.textures,
        "texture_quality": args.texture_quality,
        "texture_scale": args.texture_scale,
        "texture_max_size": args.texture_max_size,
        "texture_pot": args.texture_pot,
        "texture_threads": args.texture_threads,
        "quantize": args.quantize,
        "position_bits": args.position_bits,
        "texcoord_bits": args.texcoord_bits,
        "normal_bits": args.normal_bits,
        "color_bits": args.color_bits,
        "keep_nodes": args.keep_nodes,
        "keep_materials": args.keep_materials,
        "keep_extras": args.keep_extras,
        "simplify_ratio": args.simplify_ratio,
        "simplify_error": args.simplify_error,
        "mesh_instancing": args.mesh_instancing,
        "animation_fps": args.animation_fps,
    }
    values.update({key: value for key, value in overrides.items() if value is not None})
    return GltfpackOptions.from_mapping(values), allowed


def _destination_for(source: Path, args: argparse.Namespace, single: bool) -> Path | None:
    if args.in_place:
        return None
    if args.output is not None:
        return args.output.expanduser().resolve() if single else None
    if args.output_dir is not None:
        return (args.output_dir.expanduser().resolve() / f"{source.stem}.glb")
    return default_destination(source)


def _emit(payload: dict[str, Any], as_json: bool, lines: Sequence[str]) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for line in lines:
            print(line)


def _validate_usage(args: argparse.Namespace, inputs: Sequence[Path]) -> str | None:
    if args.output is not None and len(inputs) != 1:
        return "--output exige exatamente uma entrada; use --output-dir para várias."
    if args.in_place and any(item.suffix.lower() != ".glb" for item in inputs):
        return "--in-place exige entradas .glb."
    if args.output_dir is not None and not args.in_place:
        # ``a/x.glb`` e ``b/x.glb`` (ou ``x.gltf`` e ``x.glb``) cairiam no mesmo ``x.glb``: com --overwrite o
        # resultado de uma entrada apagaria o da outra sem aviso.
        seen: dict[str, Path] = {}
        for item in inputs:
            key = os.path.normcase(str(_destination_for(item, args, single=False)))
            if key in seen:
                return f"{seen[key]} e {item} gerariam o mesmo arquivo de saída em --output-dir; separe-as em execuções distintas."
            seen[key] = item
    return None


def _run_restore(args: argparse.Namespace) -> int:
    if len(args.paths) != 2:
        print("ERRO: --restore exige dois caminhos: BACKUP e ALVO.", file=sys.stderr)
        return EXIT_USAGE
    backup, target = args.paths
    try:
        restored = restore_original(backup, target, keep_backup=args.keep_backup)
    except GltfpackError as exc:
        print(f"FALHA: {exc}", file=sys.stderr)
        return EXIT_FAILED
    _emit({"success": True, "restored": str(restored)}, args.as_json, [f"RESTAURADO: {restored}"])
    return EXIT_OK


def _run_detect(args: argparse.Namespace) -> int:
    try:
        tool = require_gltfpack(args.gltfpack)
    except GltfpackUnavailableError as exc:
        if args.optional:
            _emit({"success": True, "skipped": True, "reason": str(exc)}, args.as_json, [f"SKIPPED: {exc}"])
            return EXIT_OK
        print(f"ERRO: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    payload = {"success": True, "tool": {**tool.to_dict(), "path": tool.path}}
    _emit(payload, args.as_json, [f"gltfpack {tool.version or '(versão desconhecida)'}: {tool.path}", f"opções: {' '.join(sorted(tool.flags))}"])
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI; retorna o código de saída documentado."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.restore:
        return _run_restore(args)
    if args.detect:
        return _run_detect(args)
    if not args.paths:
        parser.print_usage(sys.stderr)
        print("ERRO: informe ao menos um arquivo ou pasta.", file=sys.stderr)
        return EXIT_USAGE
    try:
        options, allowed = options_from_args(args)
        inputs = discover_inputs(args.paths)
        if not inputs:
            raise FileNotFoundError("Nenhum arquivo .glb/.gltf encontrado.")
    except (GltfpackOptionError, OSError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return EXIT_USAGE
    usage_error = _validate_usage(args, inputs)
    if usage_error:
        print(f"ERRO: {usage_error}", file=sys.stderr)
        return EXIT_USAGE

    if args.dry_run:
        commands = [build_command("gltfpack", "<entrada>", "<saida>", options)]
        payload = {"success": True, "dry_run": True, "inputs": [str(item) for item in inputs], "options": options.to_dict(), "commands": commands}
        _emit(payload, args.as_json, [f"{item}: {' '.join(commands[0])}" for item in inputs])
        return EXIT_OK

    tool: GltfpackTool
    try:
        tool = require_gltfpack(args.gltfpack)
    except GltfpackUnavailableError as exc:
        if args.optional:
            _emit({"success": True, "skipped": True, "reason": str(exc)}, args.as_json, [f"SKIPPED: {exc}"])
            return EXIT_OK
        print(f"ERRO: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE

    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    lines: list[str] = []
    single = len(inputs) == 1
    for source in inputs:
        try:
            result = optimize_glb(
                source,
                _destination_for(source, args, single),
                options=options,
                tool=tool,
                in_place=args.in_place,
                overwrite=args.overwrite,
                allowed_required_extensions=allowed,
                require_smaller=args.require_smaller,
                verify_names=not args.no_verify_names,
                timeout=args.timeout,
            )
        except GltfpackUnavailableError as exc:
            print(f"ERRO: {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
        except GltfpackOptionError as exc:
            print(f"ERRO: {exc}", file=sys.stderr)
            return EXIT_USAGE
        except GltfpackError as exc:
            kind = "ENTRADA" if isinstance(exc, GltfpackInputError) else "FALHA"
            code = getattr(exc, "code", "GLTFPACK_ERROR")
            failures.append({"file": str(source), "code": code, "message": str(exc)})
            print(f"{kind}: {source.name}: {exc}", file=sys.stderr)
            continue
        results.append(result.to_dict())
        lines.append(f"OK: {source.name} -> {Path(result.destination or '').name} ({result.size_ratio:.1%} do tamanho original)")
        for issue in result.issues:
            print(f"AVISO [{issue.code}]: {source.name}: {issue.message}", file=sys.stderr)
    payload = {"success": not failures, "tool": tool.to_dict(), "results": results, "failures": failures}
    _emit(payload, args.as_json, lines)
    return EXIT_FAILED if failures else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
