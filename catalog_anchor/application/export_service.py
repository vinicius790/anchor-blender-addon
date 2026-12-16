"""Orquestra exportação com staging, verificação e publicação segura.

Códigos de issue emitidos aqui (estáveis)
    ``FORMAT_OUTSIDE_PROFILE`` (W, formato fora do perfil), ``ANIMATIONS_NOT_EXPORTED`` (W, armature com animação
    desativada), ``KHRONOS_VALIDATOR_UNAVAILABLE`` (W, sem validador externo: o manifesto não marca conformidade) e
    ``MATERIAL_SIDECAR_SKIPPED`` (W, alvo sem engine de materiais suportada).
"""

from __future__ import annotations

import hashlib
import inspect
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Callable, Mapping

from ..core.manifest import ExportTarget, apply_external_verification, build_export_manifest_v31, manifest_output_name
from ..core.models import RuleOptions
from ..core.paths import confined_output_path, find_executable, sanitize_basename
from ..core.profiles import TargetProfile, get_profile
from ..core.report import Issue, IssueLevel, ValidationReport
from ..core.results import ExportArtifact, ExportResult, ExportStatus
from ..core.rules import SceneFacts, validate_scene_facts
from ..exporters.fbx import export_fbx
from ..exporters.gltf import export_gltf, validate_gltf_file
from ..exporters.manifest_writer import write_manifest
from ..exporters.registry import Exporter as RegisteredExporter, get_exporter
from .material_sidecar import export_material_sidecar

Exporter = Callable[..., ExportArtifact]


_EXTENSIONS = {
    "FBX": ".fbx", "GLB": ".glb", "GLTF": ".gltf", "OBJ": ".obj",
    "USD": ".usd", "USDA": ".usda", "USDC": ".usdc", "USDZ": ".usdz",
}
_SIDECAR_ENGINES = ("unreal", "unity", "godot")
_GLTF_FORMATS = ("GLB", "GLTF")
KHRONOS_TOOL = "gltf-validator"


def _extension(fmt: str) -> str:
    try:
        return _EXTENSIONS[fmt.upper()]
    except KeyError:
        raise ValueError(f"Formato de exportação desconhecido: {fmt}. Válidos: {', '.join(_EXTENSIONS)}.") from None


def _jsonable(value: Any) -> Any:
    """Converte conjuntos/tuplas das opções de exportadores em listas JSON."""
    if isinstance(value, (set, frozenset)):
        return sorted(str(item) for item in value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return value


def _find_khronos(spec: str | bool | None) -> str | None:
    """Localiza o Khronos glTF Validator (``True`` = ``GLTF_VALIDATOR_BIN`` ou ``gltf_validator`` no PATH).

    Um executável com o mesmo nome plantado no diretório atual não é aceito (ver
    :func:`find_executable`); para usar um binário local informe o caminho explícito.
    """
    if not spec:
        return None
    name = os.environ.get("GLTF_VALIDATOR_BIN", "gltf_validator") if spec is True else str(spec)
    return find_executable(name)


def _scrub_stage_paths(text: str, path: Path) -> str:
    """Troca o caminho da pasta temporária por marcadores estáveis.

    O validador ecoa o caminho do arquivo (``"uri"``) na saída. O detalhe vai para o manifesto: sem esta troca ele
    gravaria o usuário/estrutura de pastas da máquina e um nome aleatório por exportação (manifesto não determinístico).
    """
    replacements: list[tuple[str, str]] = []
    for base, label in ((path, path.name), (path.parent, "<staging>")):
        for form in (str(base), base.as_posix()):
            replacements.append((form.replace("\\", "\\\\"), label))  # forma escapada em JSON (``C:\\x``)
            replacements.append((form, label))
        if base.is_absolute():
            replacements.append((base.as_uri(), label))
    for original, label in sorted(set(replacements), key=lambda item: len(item[0]), reverse=True):
        if original:
            text = text.replace(original, label)
    return text


def _run_khronos(binary: str, path: Path) -> tuple[bool, str, dict[str, Any]]:
    """Executa o Khronos Validator (sem rede, sem shell, com timeout) e devolve ``(passou, versão, detalhes)``.

    Raises:
        RuntimeError: O validador não pôde ser iniciado ou excedeu o tempo limite (a exportação
            falha de forma acionável em vez de publicar sem a verificação pedida).
    """
    try:
        version = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=15, check=False, stdin=subprocess.DEVNULL,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        version = "unknown"
    try:
        completed = subprocess.run(
            [binary, "-o", str(path)], capture_output=True, text=True, timeout=180, check=False, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("O Khronos glTF Validator excedeu 180s e foi encerrado; o arquivo não foi publicado.") from exc
    except OSError as exc:
        raise RuntimeError(f"Não foi possível executar o Khronos glTF Validator ({Path(binary).name}): {exc}") from exc
    stdout = _scrub_stage_paths(completed.stdout.strip(), path)[:4000]
    stderr = _scrub_stage_paths(completed.stderr.strip(), path)[:1000]
    return completed.returncode == 0, version, {"returncode": completed.returncode, "stdout": stdout, "stderr": stderr}


def _invoke_exporter(exporter: Exporter, filepath: Path, **options: Any) -> ExportArtifact:
    """Invoca um exporter sem quebrar callbacks customizados legados.

    Opções só são filtradas quando a assinatura é inspecionável. Exceções
    lançadas dentro do exporter nunca são capturadas nem reinterpretadas.
    """
    try:
        signature = inspect.signature(exporter)
    except (TypeError, ValueError):
        return exporter(filepath, **options)
    accepts_kwargs = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )
    if accepts_kwargs:
        return exporter(filepath, **options)
    supported = {key: value for key, value in options.items() if key in signature.parameters}
    return exporter(filepath, **supported)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _failed_result(
    target: str,
    profile: TargetProfile,
    report: ValidationReport,
    code: str,
    message: str,
    status: ExportStatus = ExportStatus.FAILED,
) -> ExportResult:
    issue = Issue(IssueLevel.ERROR, code, message, "<export>")
    return ExportResult(
        success=False,
        status=status,
        target=target,
        profile=profile.id,
        errors=[issue],
        warnings=list(report.warnings),
        validation_report=report,
        message=message,
    )


def _rollback_publication(published: list[Path], backups: dict[Path, Path]) -> list[Path]:
    """Desfaz uma publicação parcial: remove o que foi publicado e restaura os originais.

    Idempotente: as estruturas de controle são esvaziadas conforme os itens são desfeitos, de
    modo que uma segunda chamada nunca apaga um original já restaurado.

    Returns:
        Backups que não puderam ser restaurados (devem ser preservados para recuperação manual).
    """
    while published:
        destination = published.pop()
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass  # o ``os.replace`` da restauração abaixo sobrescreve o arquivo novo, se houver backup
    unrestored: list[Path] = []
    for destination in list(backups):
        backup = backups[destination]
        if not backup.exists():
            del backups[destination]
            continue
        try:
            os.replace(backup, destination)
        except OSError:
            unrestored.append(backup)
        else:
            del backups[destination]
    return unrestored


def execute_export(
    scene: SceneFacts,
    *,
    target: ExportTarget | str,
    output_dir: str | Path,
    basename: str,
    selected_only: bool = True,
    require_valid: bool = True,
    overwrite: bool = False,
    export_format: str | None = None,
    export_animations: bool = False,
    profile: TargetProfile | None = None,
    exporter: Exporter | None = None,
    source_blend: str = "",
    addon_version: str = "1.2.0",
    rule_options: RuleOptions | None = None,
    exporter_id: str | None = None,
    export_options: Mapping[str, Any] | None = None,
    material_sidecar: bool = False,
    verify_gltf: bool = False,
    khronos_validator: str | bool | None = None,
) -> ExportResult:
    """Exporta para uma pasta temporária e publica apenas artefatos verificados.

    Além dos parâmetros clássicos:

    Args:
        rule_options: ``RuleOptions`` resolvidas (``core.config``) aplicadas à validação.
        exporter_id: Exportador do registro (``fbx``, ``gltf``, ``obj``, ``usd``, ``gltfpack``...);
            sem ele, o formato escolhe ``fbx`` ou ``gltf``. ``exporter`` (callable) tem precedência.
        export_options: ``operator_options`` do exportador, validadas pelo registro.
        material_sidecar: Grava ``<base>.<engine>.materials.json`` (unreal/unity/godot) junto aos
            artefatos e o registra no manifesto.
        verify_gltf: Reexecuta ``validate_gltf_file`` sobre o GLB/glTF produzido (falha bloqueia).
        khronos_validator: ``True`` (binário padrão) ou caminho do Khronos glTF Validator; o resultado
            vai para o manifesto 3.1. Binário ausente gera aviso, nunca sucesso falso.

    O manifesto é sempre o 3.1 (``build_export_manifest_v31``).
    """
    target_name = str(getattr(target, "value", target)).lower()
    selected_profile = profile or get_profile(target_name)
    try:
        safe_basename = sanitize_basename(basename)
        registered: RegisteredExporter | None = get_exporter(exporter_id) if exporter_id is not None else None
        if export_format:
            fmt = export_format.upper()
        elif registered is not None:
            fmt = registered.extensions[0].lstrip(".").upper()
        else:
            fmt = selected_profile.default_format.upper()
        extra_options: dict[str, Any] = {}
        if export_options:
            registered = registered or get_exporter("fbx" if fmt == "FBX" else "gltf")
            extra_options = registered.validate_options(export_options)
        if exporter_id is None and not selected_profile.supports_format(fmt):
            raise ValueError(f"Formato {fmt} não é suportado pelo perfil {selected_profile.id}.")
        root = Path(output_dir).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        ext = _extension(fmt)
        final_asset = confined_output_path(root, f"{safe_basename}{ext}")
        final_manifest = confined_output_path(root, manifest_output_name(safe_basename, target_name))
    except (OSError, ValueError, KeyError) as exc:
        return _failed_result(target_name, selected_profile, ValidationReport(), "EXPORT_PATH_INVALID", str(exc), ExportStatus.BLOCKED)

    report = validate_scene_facts(scene, selection_only=selected_only, profile=selected_profile, options=rule_options)
    if exporter_id is not None and not selected_profile.supports_format(fmt):
        report.add(Issue(IssueLevel.WARNING, "FORMAT_OUTSIDE_PROFILE", f"O formato {fmt} não faz parte dos formatos do perfil {selected_profile.id}; as regras do perfil não cobrem este formato.", "<export>"))
    selected_objects = [obj for obj in scene.objects if (obj.is_selected if selected_only else True)]
    if not selected_objects:
        return _failed_result(target_name, selected_profile, report, "EXPORT_EMPTY_SCOPE", "Nenhum objeto no escopo da exportação.", ExportStatus.BLOCKED)
    if not export_animations and any(obj.object_type.upper() == "ARMATURE" and (obj.is_selected if selected_only else True) for obj in scene.objects):
        animation_warning = Issue(IssueLevel.WARNING, "ANIMATIONS_NOT_EXPORTED", "A cena contém armature, mas a exportação de animações está desativada.", "<export>")
        report.add(animation_warning)

    if require_valid and not report.ok:
        return ExportResult(
            success=False,
            status=ExportStatus.BLOCKED,
            target=target_name,
            profile=selected_profile.id,
            errors=list(report.errors),
            warnings=list(report.warnings),
            validation_report=report,
            message="Exportação bloqueada por erros de validação. Corrija o relatório ou desative o bloqueio conscientemente.",
        )

    if not overwrite and (final_asset.exists() or final_manifest.exists()):
        return _failed_result(target_name, selected_profile, report, "EXPORT_OUTPUT_EXISTS", "Já existe um arquivo de saída. Ative a opção de sobrescrita para substituí-lo.", ExportStatus.BLOCKED)

    temp_root: Path | None = None
    keep_stage = False
    published: list[Path] = []
    backups: dict[Path, Path] = {}
    try:
        temp_root = Path(tempfile.mkdtemp(prefix=".catalog-anchor-stage-", dir=root)).resolve()
        stage_asset = temp_root / final_asset.name
        selected_exporter = exporter
        if selected_exporter is None:
            if registered is not None:
                selected_exporter = registered.export_fn
            else:
                selected_exporter = export_fbx if fmt == "FBX" else export_gltf
        axis_forward = axis_up = ""
        if fmt in ("FBX", "GLB", "GLTF"):
            axis_forward, axis_up = selected_profile.axes_for_format(fmt)
        if fmt == "FBX":
            artifact = _invoke_exporter(
                selected_exporter,
                stage_asset,
                selected_only=selected_only,
                operator_options={"axis_forward": axis_forward, "axis_up": axis_up, "bake_anim": bool(export_animations), **extra_options},
                export_animations=bool(export_animations),
            )
        elif fmt in _GLTF_FORMATS and (registered is None or registered.id == "gltf"):
            artifact = _invoke_exporter(
                selected_exporter, stage_asset, selected_only=selected_only,
                export_format="GLB" if fmt == "GLB" else "GLTF_SEPARATE",
                export_animations=bool(export_animations),
                **({"operator_options": extra_options} if extra_options else {}),
            )
        else:
            artifact = _invoke_exporter(selected_exporter, stage_asset, selected_only=selected_only, operator_options=extra_options)
        artifact_path = Path(artifact.path).resolve()
        try:
            artifact_path.relative_to(temp_root)
        except ValueError as exc:
            raise RuntimeError("O exportador retornou arquivo fora da área temporária segura.") from exc
        if not artifact_path.is_file() or artifact_path.stat().st_size <= 0:
            raise RuntimeError("O exportador não produziu um arquivo real e não vazio.")
        if artifact_path.name != final_asset.name:
            raise RuntimeError(f"O exportador produziu nome inesperado: {artifact_path.name}; esperado: {final_asset.name}.")
        if artifact.format.lower() != fmt.lower():
            raise RuntimeError(f"Formato retornado pelo exportador ({artifact.format}) diverge do solicitado ({fmt}).")

        file_paths = [artifact_path]
        for value in artifact.auxiliary_files:
            extra = Path(value).resolve()
            try:
                extra.relative_to(temp_root)
            except ValueError as exc:
                raise RuntimeError(f"Arquivo auxiliar fora da área temporária: {extra}") from exc
            if not extra.is_file():
                raise RuntimeError(f"Arquivo auxiliar desapareceu antes da publicação: {extra}")
            file_paths.append(extra)

        gltf_family = fmt in _GLTF_FORMATS
        if verify_gltf and gltf_family:
            validate_gltf_file(artifact_path)
        khronos_result: tuple[bool, str, dict[str, Any]] | None = None
        if khronos_validator and gltf_family:
            binary = _find_khronos(khronos_validator)
            if binary is None:
                report.add(Issue(IssueLevel.WARNING, "KHRONOS_VALIDATOR_UNAVAILABLE", "Khronos glTF Validator não encontrado; informe o caminho ou defina GLTF_VALIDATOR_BIN. O manifesto não marcará conformidade externa.", "<export>"))
            else:
                khronos_result = _run_khronos(binary, artifact_path)
                if not khronos_result[0]:
                    raise RuntimeError(f"O Khronos glTF Validator reprovou o arquivo exportado (código {khronos_result[2]['returncode']}): {khronos_result[2]['stdout'][:400]}")
        if material_sidecar:
            if target_name in _SIDECAR_ENGINES:
                names = frozenset(name for obj in selected_objects for name in obj.material_names)
                sidecar = export_material_sidecar(scene, target_name, temp_root, safe_basename, material_names=names)
                file_paths.append(sidecar.path.resolve())
            else:
                report.add(Issue(IssueLevel.WARNING, "MATERIAL_SIDECAR_SKIPPED", f"Sidecar de materiais indisponível para o alvo {target_name}; engines suportadas: {', '.join(_SIDECAR_ENGINES)}.", "<export>"))

        # O manifesto descreve apenas os nomes finais que serão publicados.
        artifact_records = []
        relative_paths: dict[Path, Path] = {}
        for source in file_paths:
            relative = source.relative_to(temp_root)
            relative_paths[source] = relative
            artifact_records.append({
                "path": relative.as_posix(),
                "format": fmt.lower() if source == artifact_path else source.suffix.lstrip(".").lower(),
                "size_bytes": source.stat().st_size,
                "sha256": _hash(source),
            })
        if fmt == "FBX":
            manifest_options: dict[str, Any] = {
                "use_selection": selected_only, "apply_scale_options": "FBX_SCALE_ALL", "apply_unit_scale": True,
                "axis_forward": axis_forward, "axis_up": axis_up, "use_mesh_modifiers": True, "use_custom_props": True,
                "bake_anim": bool(export_animations), "object_types": ["MESH", "EMPTY", "ARMATURE"], **extra_options,
            }
        elif gltf_family:
            manifest_options = {
                "use_selection": selected_only, "export_format": "GLB" if fmt == "GLB" else "GLTF_SEPARATE",
                "export_yup": True, "export_animations": bool(export_animations), "export_cameras": False,
                "export_lights": False, "export_extras": True, **extra_options,
            }
        else:
            manifest_options = {"use_selection": selected_only, **extra_options}
        manifest = build_export_manifest_v31(
            scene,
            blend_path=source_blend or None,
            target=target_name,
            source_blend=source_blend,
            asset_basename=safe_basename,
            selection_only=selected_only,
            profile=selected_profile,
            export_status="verified",
            output_files=artifact_records,
            addon_version=addon_version,
            export_format=fmt,
            verification_level="local_structural",
            external_validator="not_run",
            export_options=_jsonable(manifest_options),
        )
        if khronos_result is not None:
            manifest = apply_external_verification(manifest, "gltf_validator", KHRONOS_TOOL, khronos_result[1], khronos_result[0], khronos_result[2])
        stage_manifest = temp_root / final_manifest.name
        write_manifest(stage_manifest, manifest)

        publish_pairs = [
            (source, confined_output_path(root, relative_paths[source].as_posix()))
            for source in file_paths
        ]
        publish_pairs.append((stage_manifest, final_manifest))
        backup_dir = temp_root / ".backups"
        backup_dir.mkdir()
        # Qualquer falha daqui em diante é desfeita uma única vez por ``_rollback_publication`` no
        # tratador externo (desfazer duas vezes apagaria os originais já restaurados).
        for source, destination in publish_pairs:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if not overwrite:
                    raise FileExistsError(f"Arquivo já existe: {destination.relative_to(root).as_posix()}")
                relative_destination = destination.relative_to(root)
                backup = backup_dir / relative_destination
                backup.parent.mkdir(parents=True, exist_ok=True)
                os.replace(destination, backup)
                backups[destination] = backup
            os.replace(source, destination)
            published.append(destination)

        final_artifact = ExportArtifact(
            path=str(final_asset),
            format=fmt.lower(),
            size_bytes=final_asset.stat().st_size,
            sha256=_hash(final_asset),
            auxiliary_files=tuple(
                str(confined_output_path(root, relative_paths[Path(item).resolve()].as_posix()))
                for item in artifact.auxiliary_files
            ),
            exporter=artifact.exporter,
        )
        warnings = list(report.warnings)
        errors = list(report.errors) if not require_valid else []
        status = ExportStatus.SUCCESS_WITH_WARNINGS if warnings or errors else ExportStatus.SUCCESS
        return ExportResult(
            success=True,
            status=status,
            target=target_name,
            profile=selected_profile.id,
            output_files=[str(destination) for _, destination in publish_pairs if destination != final_manifest],
            manifest_path=str(final_manifest),
            artifacts=[final_artifact],
            errors=errors,
            warnings=warnings,
            validation_report=report,
            message="Exportação concluída e arquivos verificados.",
        )
    except BaseException as exc:
        unrestored = _rollback_publication(published, backups)
        if unrestored:
            keep_stage = True
        if not isinstance(exc, Exception):  # KeyboardInterrupt/SystemExit: desfaz e propaga
            raise
        message = f"Exportação não concluída: {exc}"
        if unrestored and temp_root is not None:
            message += (
                f" Não foi possível restaurar {len(unrestored)} arquivo(s) anterior(es); as cópias originais "
                f"foram preservadas em {temp_root / '.backups'} — recupere-as manualmente."
            )
        return _failed_result(target_name, selected_profile, report, "EXPORT_EXECUTION_FAILED", message)
    finally:
        if temp_root and temp_root.exists() and not keep_stage:
            shutil.rmtree(temp_root, ignore_errors=True)
