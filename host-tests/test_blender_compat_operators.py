"""Compatibilidade Blender 4.2-5.x (2ª rodada): preparação assistida, props de operador e lote por Collection.

Os dublês imitam comportamentos conferidos no Blender real (5.3): ``select_set(True)`` é ignorado em objetos
ocultos/bloqueados, ``transform_apply`` zera também o quaternion, o Blender reaproveita o último valor das
propriedades que o botão do painel não define (exceto com ``SKIP_SAVE``) e Collections excluídas do View Layer
não deixam selecionar seus objetos.
"""

from __future__ import annotations

import sys
import types
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from catalog_anchor.application.assisted_prep import PrepError, apply_preparation, plan_preparation, undo_preparation


# --------------------------------------------------------------------------- preparação assistida


class _Mesh:
    def __init__(self, name="Mesh"):
        self.users, self.use_fake_user, self.name = 1, False, name

    def copy(self):
        return _Mesh(f"{self.name}.001")


class _LayerObjects:
    def __init__(self, obj, *, listed=True):
        self._obj, self._listed, self.active = obj, listed, None

    def __iter__(self):
        return iter([self._obj])

    def get(self, name):
        return self._obj if self._listed and name == self._obj.name else None


class _PrepObject:
    def __init__(self, **flags):
        self.name, self.type, self.data, self.material_slots = "Prop", "MESH", _Mesh(), []
        self.location, self.rotation_euler, self.scale = (0.0, 0.0, 5.0), (0.1, 0.0, 0.0), (2.0, 2.0, 2.0)
        self.rotation_mode = "QUATERNION"
        self.rotation_quaternion = (0.92, 0.0, 0.0, 0.38)
        self.rotation_axis_angle = (0.5, 0.0, 0.0, 1.0)
        self.bound_box = [(x, y, z) for x in (0, 2) for y in (0, 2) for z in (1, 3)]
        self.matrix_world = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 5], [0, 0, 0, 1]]
        self.selected = False
        self.refuse_selection = False
        for key, value in flags.items():
            setattr(self, key, value)

    def select_get(self):
        return self.selected

    def select_set(self, value):
        if value and self.refuse_selection:  # rna_Object_select_set ignora bases não selecionáveis sem erro
            return
        self.selected = value


def _bpy(obj, *, listed=True):
    calls: list[str] = []

    def transform_apply(**kwargs):
        calls.append("transform_apply")
        obj.scale, obj.rotation_euler = (1.0, 1.0, 1.0), (0.0, 0.0, 0.0)
        obj.rotation_quaternion, obj.rotation_axis_angle = (1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0)

    bpy = SimpleNamespace(
        data=SimpleNamespace(objects={obj.name: obj}),
        context=SimpleNamespace(view_layer=SimpleNamespace(objects=_LayerObjects(obj, listed=listed), update=lambda: None)),
        ops=SimpleNamespace(ed=SimpleNamespace(undo_push=lambda **kw: None), object=SimpleNamespace(transform_apply=transform_apply)),
    )
    bpy.calls = calls
    return bpy


def test_prep_undo_restores_quaternion_and_axis_angle_rotations():
    """``transform_apply`` zera todas as representações de rotação; restaurar só o Euler perdia a rotação do objeto."""
    obj = _PrepObject()
    bpy = _bpy(obj)
    session = apply_preparation(["Prop"], ["apply_transforms"], enabled=True, dry_run=False, bpy_module=bpy)
    assert obj.rotation_quaternion == (1.0, 0.0, 0.0, 0.0) and obj.scale == (1.0, 1.0, 1.0)
    assert undo_preparation(session, bpy_module=bpy) == 1
    assert obj.rotation_quaternion == (0.92, 0.0, 0.0, 0.38)
    assert obj.rotation_axis_angle == (0.5, 0.0, 0.0, 1.0)
    assert obj.rotation_euler == (0.1, 0.0, 0.0) and obj.scale == (2.0, 2.0, 2.0)


@pytest.mark.parametrize(
    ("flags", "listed", "expected"),
    [
        ({"hide_viewport": True}, True, "oculto"),
        ({"hide_get": lambda: True}, True, "oculto"),
        ({"visible_get": lambda: False}, True, "oculto"),
        ({"hide_select": True}, True, "seleção desativada"),
        ({}, False, "View Layer"),
    ],
)
def test_prep_plan_marks_unselectable_objects_as_not_applicable(flags, listed, expected):
    obj = _PrepObject(**flags)
    bpy = _bpy(obj, listed=listed)
    plan = plan_preparation(bpy, ["Prop"], ["apply_transforms", "ground_z0"])
    assert [a.applicable for a in plan] == [False, False] and all(expected in a.reason for a in plan)
    session = apply_preparation(["Prop"], ["apply_transforms"], enabled=True, dry_run=False, bpy_module=bpy)
    assert session.applied == [] and bpy.calls == [] and obj.scale == (2.0, 2.0, 2.0)  # nada foi "aplicado" em silêncio


def test_prep_visible_selectable_object_is_still_applicable():
    obj = _PrepObject(hide_viewport=False, hide_select=False, hide_get=lambda: False, visible_get=lambda: True)
    plan = plan_preparation(_bpy(obj), ["Prop"], ["apply_transforms"])
    assert plan[0].applicable and plan[0].reason == ""


def test_prep_apply_fails_loudly_when_blender_silently_refuses_the_selection():
    obj = _PrepObject(refuse_selection=True)  # o planejamento não viu o motivo (ex.: modo local view)
    bpy = _bpy(obj)
    with pytest.raises(PrepError, match="não pôde ser selecionado"):
        apply_preparation(["Prop"], ["apply_transforms"], enabled=True, dry_run=False, bpy_module=bpy)
    assert bpy.calls == [] and obj.scale == (2.0, 2.0, 2.0)  # nenhum operador agiu sobre a seleção errada


# --------------------------------------------------------------------------- propriedades dos operadores


def _install_bpy(monkeypatch):
    bpy = types.ModuleType("bpy")

    class _Props:
        def __getattr__(self, kind):
            return lambda **kw: (kind, kw)

    bpy.props = _Props()
    bpy.types = SimpleNamespace(Operator=object, Panel=object, WindowManager=type("WM", (), {}))
    bpy.path = SimpleNamespace(abspath=lambda value: value)
    bpy.data = SimpleNamespace(filepath="", texts={})
    bpy.context = SimpleNamespace()
    bpy.ops = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    _purge_ui_modules()
    return bpy


def _purge_ui_modules():
    for name in [n for n in sys.modules if n.startswith(("catalog_anchor.operators", "catalog_anchor.ui"))]:
        del sys.modules[name]


def test_per_click_operator_flags_are_not_remembered_between_uses(monkeypatch):
    """O Blender reaproveita o último valor das props que o botão não define: sem SKIP_SAVE a confirmação da
    preparação já voltaria marcada e 'Deep Topology Scan' tornaria profundo todo 'Validate Scene' seguinte."""
    _install_bpy(monkeypatch)
    try:
        from catalog_anchor.operators import prepare_op, validate_op

        prepare = prepare_op.CATALOG_OT_prepare_assets.__annotations__
        validate = validate_op.CATALOG_OT_validate_scene.__annotations__
        for annotation in (prepare["confirm_apply"], *(validate[name] for name in ("selection_only", "include_related", "deep_topology"))):
            assert "SKIP_SAVE" in annotation[1]["options"]
    finally:
        _purge_ui_modules()


# --------------------------------------------------------------------------- lote por Collection


class _Obj:
    def __init__(self, name, kind="MESH"):
        self.name, self.type, self.selected = name, kind, False

    def select_set(self, state):
        self.selected = state

    def select_get(self):
        return self.selected


class _Collection:
    def __init__(self, name, objects=(), children=()):
        self.name, self.objects, self.children = name, list(objects), list(children)


class _LayerObjectsMap:
    def __init__(self, objects):
        self._objects, self.active = {obj.name: obj for obj in objects}, None

    def keys(self):
        return self._objects.keys()

    def __iter__(self):
        return iter(self._objects.values())


class _Context:
    def __init__(self, in_layer, scene_objects, root_collections):
        self.view_layer = SimpleNamespace(objects=_LayerObjectsMap(in_layer), update=lambda: None)
        self.scene = SimpleNamespace(objects=list(scene_objects), collection=SimpleNamespace(children=root_collections))
        self.window_manager = SimpleNamespace(catalog_anchor_last_report_html="")

    @property
    def selected_objects(self):
        return [obj for obj in self.view_layer.objects if obj.selected]


@contextmanager
def _no_selection(context, objects, require_selectable=False):
    """Substitui ``temporary_selection`` (sem seleção real no fake): nada fica não selecionável."""
    yield []


def test_batch_skips_objects_in_view_layer_excluded_collections_instead_of_failing_the_whole_collection(monkeypatch):
    wip_mesh, kept, other = _Obj("SM_A_WIP"), _Obj("SM_A"), _Obj("SM_B")
    wip = _Collection("A_wip", [wip_mesh])
    a = _Collection("A", [kept], [wip])
    only_wip = _Collection("OnlyWip", [_Obj("SM_Hidden")])
    b = _Collection("B", [other])
    scene_objects = [kept, wip_mesh, other, *only_wip.objects]
    context = _Context([kept, other], scene_objects, [a, only_wip, b])  # A_wip e OnlyWip estão excluídas do View Layer
    _install_bpy(monkeypatch)
    try:
        from catalog_anchor.operators import batch_units, export_op

        # O lote por Collection roda em batch_units (caminho único do síncrono e do lote com progresso).
        exported: list[tuple[str, ...]] = []
        monkeypatch.setattr(batch_units, "collect_scene_facts", lambda ctx, objects=None, **kw: SimpleNamespace(
            objects=[SimpleNamespace(name=o.name) for o in (objects if objects is not None else ctx.scene.objects)]))
        monkeypatch.setattr(batch_units, "resolve_export_scope", lambda facts, requested, include_related=True: SimpleNamespace(
            objects=[SimpleNamespace(name=n) for n in sorted(requested)], requested_names=tuple(sorted(requested)), auto_included_names=()))
        monkeypatch.setattr(batch_units, "collect_options_for", lambda op, **kw: None)
        monkeypatch.setattr(batch_units, "settings_for", lambda op, **kw: None)
        monkeypatch.setattr(batch_units, "remember_report", lambda run: None)

        def fake_run_export(facts, settings, **kwargs):
            exported.append(tuple(sorted(o.name for o in facts.objects)))
            return SimpleNamespace(result=SimpleNamespace(success=True), report_path=None, to_dict=lambda: {"success": True})

        monkeypatch.setattr(batch_units, "run_export", fake_run_export)
        monkeypatch.setattr(batch_units, "temporary_selection", _no_selection)
        op = export_op.CATALOG_OT_export_collections()
        # Propriedades do operador (no Blender viriam das anotações com valor padrão).
        for name, value in dict(
            target="GODOT", include_related=True, require_valid=True, overwrite=False, export_animations=False,
            export_format="AUTO", preset="NONE", exporter="AUTO", budget_max_triangles=0, budget_max_materials=0,
            budget_max_texture_px=0, material_sidecar=False, verify_gltf=True, khronos=False, report_html=True,
        ).items():
            setattr(op, name, value)
        results: list[dict] = []
        skipped: list[dict] = []
        op._export_all(context, tuple(context.scene.collection.children), "out", results, skipped)

        assert exported == [("SM_A",), ("SM_B",)]  # o WIP excluído ficou de fora; "A" não falhou por causa dele
        assert [r["scope"]["collection"] for r in results] == ["A", "B"] and all(r["success"] for r in results)
        assert results[0]["scope"]["excluded_objects"] == ["SM_A_WIP"] and results[1]["scope"]["excluded_objects"] == []
        assert skipped == [{"collection": "OnlyWip", "reason": "excluded_from_view_layer"}]
    finally:
        _purge_ui_modules()


# --------------------------------------------------------------------------- exportadores oficiais desabilitados


def test_fbx_and_gltf_report_a_disabled_official_addon_instead_of_a_cryptic_call_error(tmp_path):
    """No bpy real ``bpy.ops.export_scene.<x>`` sempre existe como invólucro; só ``dir()`` mostra os operadores reais."""
    from catalog_anchor.exporters import FbxExportError, GltfExportError, export_fbx, export_gltf

    class DisabledAddonOps:
        def __getattr__(self, name):
            def call(**kwargs):
                raise AttributeError(f'Calling operator "bpy.ops.export_scene.{name}" error, could not be found')

            return call

        def __dir__(self):
            return ["obj"]

    bpy = SimpleNamespace(ops=SimpleNamespace(export_scene=DisabledAddonOps()))
    with pytest.raises(FbxExportError, match="indisponível"):
        export_fbx(tmp_path / "a.fbx", bpy_module=bpy)
    with pytest.raises(GltfExportError, match="indisponível"):
        export_gltf(tmp_path / "a.glb", bpy_module=bpy)


# --------------------------------------------------------------------------- pacote instalado como extensão do Blender


def test_package_works_when_blender_loads_it_as_a_renamed_extension_package():
    """Extensões 4.2+ ficam em ``bl_ext.<repositório>.catalog_anchor``: nenhum import pode citar ``catalog_anchor`` absoluto.

    Falha vista só no Blender com a extensão instalada: ``validate_scene_facts`` importava os módulos de regras por
    ``catalog_anchor.core.rules_geometry`` e levantava ``ModuleNotFoundError`` em toda validação/exportação.
    """
    import importlib
    import importlib.util
    from pathlib import Path

    package_dir = Path(__file__).resolve().parents[1] / "catalog_anchor"
    alias = "bl_ext_fake_repo"
    parent = types.ModuleType(alias)
    parent.__path__ = []  # type: ignore[attr-defined]
    sys.modules[alias] = parent
    try:
        spec = importlib.util.spec_from_file_location(
            f"{alias}.catalog_anchor", package_dir / "__init__.py", submodule_search_locations=[str(package_dir)],
        )
        package = importlib.util.module_from_spec(spec)
        sys.modules[f"{alias}.catalog_anchor"] = package
        spec.loader.exec_module(package)
        rules = importlib.import_module(f"{alias}.catalog_anchor.core.rules")
        models = importlib.import_module(f"{alias}.catalog_anchor.core.models")

        geometry = rules._load_rule_module("catalog_anchor.core.rules_geometry")
        assert geometry is not None and geometry.__name__ == f"{alias}.catalog_anchor.core.rules_geometry"
        assert rules._load_rule_module("catalog_anchor.core._modulo_inexistente_xyz") is None
        scene = models.SceneFacts(objects=(models.ObjectFact(name="SM_Crate", object_type="MESH"),))
        report = rules.validate_scene_facts(scene)  # levantava ModuleNotFoundError: No module named 'catalog_anchor'
        assert report.checked == 1
    finally:
        for name in [n for n in sys.modules if n == alias or n.startswith(f"{alias}.")]:
            del sys.modules[name]
