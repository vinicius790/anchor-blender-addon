"""Suíte real do sondador de ``.blend`` malformado (item P8-5), executada dentro do Blender.

Execute com: blender --background --factory-startup --python tests/blender/suite_blend_probe.py

Cada caso sonda um arquivo num subprocesso do próprio Blender (``bpy.app.binary_path``) e confere o estado
classificado. A saída esperada no final é ``CATALOG_ANCHOR_BLEND_PROBE_OK`` e código de saída zero; qualquer falha
imprime ``FAIL:`` com o caso e sai com código 1. A cena desta suíte não é alterada pela sondagem: os nomes dos
objetos são comparados antes e depois.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from catalog_anchor.core import blend_probe as probe  # noqa: E402

FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    """Registra uma falha sem interromper os demais casos."""
    if not condition:
        FAILURES.append(message)
        print(f"FAIL: {message}")


def _scene_names() -> tuple[str, ...]:
    return tuple(sorted(obj.name for obj in bpy.data.objects))


def build_valid_blend(path: Path) -> None:
    """Salva um ``.blend`` válido (uma malha e uma câmera) sem compressão."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    bpy.ops.object.camera_add(location=(0.0, -4.0, 1.0))
    bpy.ops.wm.save_as_mainfile(filepath=str(path), compress=False)


def run_cases(workdir: Path) -> None:
    valid = workdir / "valid.blend"
    build_valid_blend(valid)
    names_before = _scene_names()
    blender = bpy.app.binary_path
    version = ".".join(str(part) for part in bpy.app.version)

    result = probe.probe_blend(valid, blender=blender, timeout_s=240)
    check(result.status == probe.STATUS_OK, f"arquivo válido deveria abrir: {result.status} {result.reason}")
    check(result.counts.get("objects", 0) >= 2, f"contagem de objetos incorreta: {dict(result.counts)}")
    check(result.blender_version == version, f"versão do Blender no resultado: {result.blender_version} != {version}")
    check(str(workdir) not in str(result.to_dict()), "o resultado vazou o caminho absoluto do arquivo")

    garbage = workdir / "garbage_header.blend"
    garbage.write_bytes(b"BLENDER-v305" + bytes(range(16)))
    result = probe.probe_blend(garbage, blender=blender, timeout_s=240)
    check(result.status == probe.STATUS_MALFORMED, f"cabeçalho corrompido: {result.status}")
    check(bool(result.reason), "motivo vazio para arquivo corrompido")
    check(str(workdir) not in result.reason and "\\" not in result.reason,
          f"motivo expõe caminho do sistema: {result.reason!r}")

    truncated = workdir / "truncated.blend"
    truncated.write_bytes(valid.read_bytes()[: max(64, valid.stat().st_size // 3)])
    result = probe.probe_blend(truncated, blender=blender, timeout_s=240)
    check(result.status in {probe.STATUS_MALFORMED, probe.STATUS_CRASHED, probe.STATUS_WORKER_ERROR},
          f"arquivo truncado não foi classificado como falha: {result.status}")
    check(not result.ok, "arquivo truncado não pode ser tratado como ok")
    print(f"INFO: truncado -> {result.status}: {result.reason[:120]}")

    random_bytes = workdir / "random.blend"
    random_bytes.write_bytes(bytes(index * 7 % 256 for index in range(300)))
    result = probe.probe_blend(random_bytes, blender=blender, timeout_s=240)
    check(result.status == probe.STATUS_MALFORMED, f"bytes aleatórios: {result.status}")

    empty = workdir / "empty.blend"
    empty.write_bytes(b"")
    result = probe.probe_blend(empty, blender=blender, timeout_s=240)
    check(result.status == probe.STATUS_MALFORMED and "vazio" in result.reason, f"arquivo vazio: {result.status}")

    result = probe.probe_blend(valid, blender=blender, timeout_s=0.001)
    check(result.status == probe.STATUS_TIMEOUT, f"timeout de 1 ms deveria estourar: {result.status}")

    result = probe.probe_blend(valid, blender=workdir / "sem_blender.exe", timeout_s=30)
    check(result.status == probe.STATUS_BLENDER_NOT_FOUND, f"executável inexistente: {result.status}")

    check(_scene_names() == names_before, "a sondagem alterou a cena do processo que chamou")


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="cab_probe_"))
    try:
        run_cases(workdir)
    except Exception as exc:  # noqa: BLE001 - a suíte reporta qualquer erro inesperado com contexto
        FAILURES.append(f"exceção inesperada: {type(exc).__name__}: {exc}")
        print(f"FAIL: exceção inesperada: {type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if FAILURES:
        print(f"CATALOG_ANCHOR_BLEND_PROBE_FAILED ({len(FAILURES)} falha(s))")
        return 1
    print("CATALOG_ANCHOR_BLEND_PROBE_OK")
    return 0


if __name__ == "__main__":
    EXIT = main()
    if EXIT:
        sys.exit(EXIT)
