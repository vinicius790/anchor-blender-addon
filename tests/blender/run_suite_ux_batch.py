"""Suíte Blender real para P4-1 (lote com progresso), P4-2 (aviso), P4-3 (relatório), P4-6 (i18n) e P4-7 (marcas).

Execute com::

    blender --background --factory-startup --python tests/blender/run_suite_ux_batch.py

Exercita, no Blender instalado:

* lote por Collection em **subprocesso Blender sobre cópia da cena** (``start_batch`` + polling até o fim):
  resultado parcial com uma Collection que falha de verdade na validação, cena original intacta, cópia e
  pasta temporária removidas, nova tentativa só das falhas, e cancelamento antes do fim;
* aviso ao fim: texto por resultado e WAV de aviso lido de volta com ``wave``;
* relatório navegável: ``load_report_viewer`` lê o JSON do Text Editor e ``go_to_object`` seleciona e ativa;
* marcação de material com problema: frame criado, nós intactos e remoção só das marcas;
* i18n: traduções registradas no ``bpy.app.translations`` para cada idioma, por idioma da preferência;
* ciclo de registro do add-on (desregistrar e registrar de novo).

Imprime ``CATALOG_ANCHOR_BLENDER_UX_BATCH_OK`` e sai com código 0 somente se tudo passar; qualquer falha
imprime o traceback e sai com código 1.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # a suíte não deve criar __pycache__ dentro do projeto

import json
import shutil
import tempfile
import time
import traceback
import wave
from pathlib import Path

import bmesh
import bpy

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import catalog_anchor  # noqa: E402
from catalog_anchor import i18n  # noqa: E402
from catalog_anchor.application import notify  # noqa: E402
from catalog_anchor.application.batch_service import BatchSettings  # noqa: E402
from catalog_anchor.operators import batch_op, material_marks_op  # noqa: E402

TEMP_ROOT = Path(tempfile.mkdtemp(prefix="ca_ux_"))
#: Limite de espera de cada lote (cada um sobe um Blender novo).
BATCH_TIMEOUT_SECONDS = 240.0


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def reset_scene():
    """Esvazia a cena atual (objetos, malhas, Collections, materiais e textos) sem recarregar o add-on."""
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for mesh in list(bpy.data.meshes):
        bpy.data.meshes.remove(mesh)
    for material in list(bpy.data.materials):
        bpy.data.materials.remove(material)
    for collection in list(bpy.data.collections):
        bpy.data.collections.remove(collection)
    for text in list(bpy.data.texts):
        bpy.data.texts.remove(text)
    for child in list(bpy.context.scene.collection.children):
        bpy.context.scene.collection.children.unlink(child)


def new_collection(name):
    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
    return collection


def make_object(name, collection, kind="cube"):
    """``cube``: malha válida com UV. ``no_faces``: malha só com vértices (erro MESH_EMPTY_FACES)."""
    mesh = bpy.data.meshes.new(f"{name}_mesh")
    if kind == "cube":
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        bm.to_mesh(mesh)
        bm.free()
        mesh.uv_layers.new(name="UVMap")
    else:
        mesh.from_pydata([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)], [], [])
        mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    return obj


def scene_snapshot():
    """Estado observável da cena que um lote não pode alterar."""
    view_layer = bpy.context.view_layer
    scene_objects = list(bpy.context.scene.objects)
    return {
        "objects": sorted(obj.name for obj in bpy.data.objects),
        "collections": sorted(col.name for col in bpy.data.collections),
        "children": [child.name for child in bpy.context.scene.collection.children],
        "selected": sorted(obj.name for obj in scene_objects if obj.select_get(view_layer=view_layer)),
        "active": view_layer.objects.active.name if view_layer.objects.active else None,
        "mode": bpy.context.mode,
        "transforms": {obj.name: tuple(round(v, 6) for v in obj.location) for obj in bpy.data.objects},
    }


def run_to_end(job, timeout=BATCH_TIMEOUT_SECONDS):
    """Espera o lote (como o monitor modal faria a cada batida de timer) e devolve o payload final."""
    deadline = time.monotonic() + timeout
    while not job.poll():
        if time.monotonic() > deadline:
            job.request_cancel()
            raise AssertionError(f"lote não terminou em {timeout} s; status: {job.status_path.read_text(encoding='utf-8')[-500:]}")
        time.sleep(0.05)
    return job.finish()


def glb_files(folder, stem):
    return sorted(Path(folder).glob(f"{stem}*.glb"))


def feature_batch_partial_with_real_failure_keeps_scene_intact():
    reset_scene()
    good = new_collection("Good")
    make_object("SM_Good", good)
    bad = new_collection("Bad")
    make_object("SM_Bad", bad, kind="no_faces")
    before = scene_snapshot()
    out_dir = TEMP_ROOT / "partial"
    settings = BatchSettings(target="GODOT", export_format="GLB", report_html=False, verify_gltf=False)
    job = batch_op.start_batch(bpy.context, settings=settings, output_dir=str(out_dir), notify_mode=notify.MODE_NONE)
    work_dir = job.work_dir
    payload = run_to_end(job)
    check(payload["outcome"] == "partial", f"esperado parcial, veio {payload['outcome']!r}: {payload}")
    check(payload["units"] == {"Good": "succeeded", "Bad": "failed"}, f"estados inesperados: {payload['units']}")
    check(payload["retry_candidates"] == ["Bad"], f"nova tentativa deveria repetir só Bad: {payload['retry_candidates']}")
    check(payload["exit_code"] == 0, f"subprocesso deveria sair com 0: {payload['exit_code']}")
    check(payload["worker_log"] == "", "sem falha do subprocesso o log não deve ser mantido")
    check(len(glb_files(out_dir, "Good")) >= 1, f"o GLB de Good não foi gravado em {out_dir}")
    check(glb_files(out_dir, "Bad") == [], "Bad não deveria ter arquivo exportado")
    check(scene_snapshot() == before, "a cena original mudou durante o lote")
    check(not work_dir.exists(), f"pasta temporária do lote deveria ter sido removida: {work_dir}")
    print(f"  lote parcial: {payload['succeeded']} ok, {payload['failed']} falha; cena intacta")
    return payload


def feature_batch_retry_repeats_only_the_failed_collection():
    out_dir = TEMP_ROOT / "retry"
    settings = BatchSettings(target="GODOT", export_format="GLB", report_html=False, verify_gltf=False)
    job = batch_op.start_batch(
        bpy.context, settings=settings, output_dir=str(out_dir), names=("Bad",), notify_mode=notify.MODE_NONE,
    )
    payload = run_to_end(job)
    check(payload["units"] == {"Bad": "failed"}, f"a nova tentativa deveria tratar só Bad: {payload['units']}")
    check(payload["outcome"] == "failed" and payload["retry_candidates"] == ["Bad"], payload)
    print("  nova tentativa: só a Collection que falhou foi repetida")


def feature_batch_cancel_stops_the_subprocess_and_keeps_the_scene():
    reset_scene()
    make_object("SM_Good", new_collection("Good"))
    make_object("SM_Bad", new_collection("Bad"), kind="no_faces")
    before = scene_snapshot()
    out_dir = TEMP_ROOT / "cancel"
    settings = BatchSettings(target="GODOT", export_format="GLB", report_html=False, verify_gltf=False)
    job = batch_op.start_batch(bpy.context, settings=settings, output_dir=str(out_dir), notify_mode=notify.MODE_NONE)
    job.request_cancel()  # ESC/botão: o subprocesso ainda está subindo o Blender
    payload = run_to_end(job)
    check(payload["outcome"] == "cancelled", f"esperado cancelado, veio {payload['outcome']!r}")
    check(set(payload["units"].values()) <= {"cancelled"}, f"nenhuma Collection deveria concluir: {payload['units']}")
    check(sorted(payload["retry_candidates"]) == ["Bad", "Good"], f"cancelados devem poder ser repetidos: {payload['retry_candidates']}")
    check(scene_snapshot() == before, "a cena original mudou com o cancelamento")
    check(not job.work_dir.exists(), "cancelamento deveria remover a pasta temporária")
    print("  cancelamento: subprocesso encerrado, Collections marcadas como canceladas, cena intacta")


def feature_finish_notice_and_chime_file():
    partial = notify.finish_notice("partial", total=2, succeeded=1, skipped=0, locale="en_US")
    check(partial.level == "WARNING" and "1/2" in partial.text and not partial.success, partial)
    done = notify.finish_notice("succeeded", total=2, succeeded=2, skipped=0, locale="pt_BR")
    check(done.level == "INFO" and done.success and "2/2" in done.text, done)
    folder = TEMP_ROOT / "sounds"
    for success in (True, False):
        path = notify.write_chime_file(folder, success)
        with wave.open(str(path), "rb") as handle:
            check(handle.getnchannels() == 1 and handle.getsampwidth() == 2, "WAV deve ser mono de 16 bits")
            check(handle.getframerate() == notify.SAMPLE_RATE and handle.getnframes() > 1000, "WAV do aviso vazio ou com taxa errada")
    print("  aviso: texto por resultado e WAV de aviso gravado e lido de volta")


def feature_report_viewer_lists_issues_and_goes_to_object():
    reset_scene()
    good = new_collection("Good")
    obj = make_object("SM_Good", good)
    report = {
        "issues": [
            {"level": "error", "code": "MESH_EMPTY_FACES", "message": "Mesh sem faces", "path": "SM_Good"},
            {"level": "warning", "code": "UV_MISSING", "message": "Sem UV", "path": "Fantasma"},
        ],
    }
    text = bpy.data.texts.new("CatalogAnchor_LastReport")
    text.write(json.dumps(report))
    result = bpy.ops.catalog_anchor.load_report_viewer()
    check(result == {"FINISHED"}, f"carga do relatório falhou: {result}")
    items = bpy.context.window_manager.catalog_anchor_issues
    check(len(items) == 2, f"esperadas 2 issues na lista: {len(items)}")
    check(items[0].object_name == "SM_Good" and items[1].object_name == "", "vínculo issue -> objeto incorreto")
    check(bpy.ops.catalog_anchor.go_to_object(name="SM_Good") == {"FINISHED"}, "go_to_object deveria funcionar")
    view_layer = bpy.context.view_layer
    check(view_layer.objects.active is obj and obj.select_get(), "o objeto da issue deveria ficar ativo e selecionado")
    try:  # o Blender levanta RuntimeError quando um operador chamado por bpy.ops reporta ERROR
        bpy.ops.catalog_anchor.go_to_object(name="SM_Inexistente")
    except RuntimeError as exc:
        check("não encontrado" in str(exc) or "not found" in str(exc), f"mensagem inesperada: {exc}")
    else:
        raise AssertionError("objeto inexistente deveria falhar com mensagem acionável")
    print("  relatório: 2 issues carregadas, 'ir ao objeto' seleciona e ativa; inexistente falha com aviso")


def feature_material_marks_are_reversible_and_only_add_frames():
    reset_scene()
    good = new_collection("Good")
    obj = make_object("SM_Mat", good)
    material = bpy.data.materials.new("MatNoiseOnly")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.new("ShaderNodeTexNoise")  # nó sem equivalente em glTF: MATERIAL_NODE_NOT_EXPORTABLE (aviso)
    obj.data.materials.append(material)
    user_nodes = sorted(node.name for node in nodes)
    result = bpy.ops.catalog_anchor.mark_problem_materials()
    check(result == {"FINISHED"}, f"marcação falhou: {result}")
    marks = [node for node in nodes if node.get(material_marks_op.MARK_PROPERTY) is not None]
    check(len(marks) == 1 and marks[0].type == "FRAME", f"esperado um frame de marcação: {[n.name for n in marks]}")
    check(sorted(node.name for node in nodes if node.get(material_marks_op.MARK_PROPERTY) is None) == user_nodes,
          "os nós do usuário mudaram após a marcação")
    bpy.ops.catalog_anchor.mark_problem_materials()  # idempotente: não empilha marcas
    check(len([node for node in nodes if node.get(material_marks_op.MARK_PROPERTY) is not None]) == 1, "remarcar empilhou frames")
    check(bpy.ops.catalog_anchor.clear_material_marks() == {"FINISHED"}, "limpeza falhou")
    check(sorted(node.name for node in nodes) == user_nodes, "limpeza deixou ou removeu nós do usuário")
    print("  marcas: um frame por material, idempotente, e a limpeza remove só o frame")


def feature_i18n_is_applied_by_blender_per_language():
    checked = {}
    for locale in ("ja_JP", "zh_HANS", "es", "fr_FR", "de_DE"):
        bpy.context.preferences.view.language = locale
        check(i18n.current_locale() == locale, f"idioma {locale} não foi reconhecido pelo add-on")
        table = i18n.CATALOG
        sample = [msgid for msgid, translations in table.items() if translations[locale] != msgid][:40]
        untranslated = [m for m in sample if bpy.app.translations.pgettext_iface(m) == m]
        check(not untranslated, f"{locale}: Blender devolveu o texto-fonte para {untranslated[:2]}")
        # Blender prioriza a tradução própria para textos idênticos aos dele (ex.: "Batch Export" em ja_JP),
        # por isso a conferência exata é uma maioria, não a totalidade.
        exact = sum(1 for m in sample if bpy.app.translations.pgettext_iface(m) == table[m][locale])
        check(exact >= 0.8 * len(sample), f"{locale}: só {exact}/{len(sample)} textos com a tradução do add-on")
        checked[locale] = f"{exact}/{len(sample)}"
    bpy.context.preferences.view.language = "en_US"
    check(i18n.current_locale() == "en_US", "idioma de volta ao inglês falhou")
    print(f"  i18n: Blender aplicou traduções (exatas/testadas): {', '.join(f'{k} {v}' for k, v in checked.items())}")


def operator_registered(name):
    """``True`` se ``bpy.ops.catalog_anchor.<name>`` tem tipo registrado (``hasattr`` não serve: sempre existe)."""
    try:
        getattr(bpy.ops.catalog_anchor, name).get_rna_type()
    except (AttributeError, KeyError, RuntimeError):
        return False
    return True


def feature_addon_can_be_unregistered_and_registered_again():
    check(operator_registered("batch_export_start") and operator_registered("go_to_object"), "operadores não registrados")
    catalog_anchor.unregister()
    check(not operator_registered("batch_export_start") and not operator_registered("go_to_object"),
          "operadores deveriam sair após desregistrar")
    catalog_anchor.register()
    check(operator_registered("batch_export_start") and operator_registered("go_to_object"),
          "operadores do lote e do relatório deveriam voltar após registrar de novo")
    print("  ciclo: desregistrar e registrar de novo restaura os operadores")


def run_feature(function):
    try:
        function()
        return True
    except Exception:
        print(f"FALHA em {function.__name__}:")
        traceback.print_exc()
        return False


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    catalog_anchor.register()
    features = (
        feature_batch_partial_with_real_failure_keeps_scene_intact,
        feature_batch_retry_repeats_only_the_failed_collection,
        feature_batch_cancel_stops_the_subprocess_and_keeps_the_scene,
        feature_finish_notice_and_chime_file,
        feature_report_viewer_lists_issues_and_goes_to_object,
        feature_material_marks_are_reversible_and_only_add_frames,
        feature_i18n_is_applied_by_blender_per_language,
        feature_addon_can_be_unregistered_and_registered_again,
    )
    results = [run_feature(function) for function in features]
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)
    if all(results):
        print("CATALOG_ANCHOR_BLENDER_UX_BATCH_OK", flush=True)
        sys.exit(0)
    print(f"Falhas: {results.count(False)} de {len(results)}", flush=True)
    sys.exit(1)


if __name__ == "__main__":
    main()
