"""Compatibilidade Blender 4.2-5.x: seleção, modo, pasta de saída, preparação e ciclo register/unregister.

Tudo roda com dublês de ``bpy``: o comportamento imitado (``select_set(True)`` ignorado em objetos
ocultos, exportador glTF forçando o modo Objeto etc.) foi conferido no código-fonte do Blender.
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest

import catalog_anchor
from catalog_anchor.adapters.blender import scene_collector
from catalog_anchor.adapters.blender.selection import (
    ModeSwitchError,
    SelectionError,
    ensure_dependencies_selectable,
    object_mode_guard,
    temporary_selection,
)
from catalog_anchor.application.assisted_prep import apply_preparation, plan_preparation, undo_preparation
from catalog_anchor.application.integration import IntegrationError, resolve_output_directory


# --------------------------------------------------------------------------- dublês


class FakeObject:
    def __init__(self, name, kind="MESH", *, hidden=False, mode="OBJECT"):
        self.name, self.type, self.hidden, self.mode, self.selected = name, kind, hidden, mode, False

    def select_set(self, state):
        if state and self.hidden:  # rna_Object_select_set -> base_select ignora bases não selecionáveis
            return
        self.selected = state

    def select_get(self):
        return self.selected


class FakeLayerObjects:
    def __init__(self, objects):
        self._objects = {obj.name: obj for obj in objects}
        self.active = None

    def keys(self):
        return self._objects.keys()

    def __iter__(self):
        return iter(self._objects.values())


class FakeContext:
    def __init__(self, objects):
        self.view_layer = SimpleNamespace(objects=FakeLayerObjects(objects), update=lambda: None)
        self.scene = SimpleNamespace(objects=list(objects))
        self.window_manager = SimpleNamespace(catalog_anchor_last_report_html="")

    @property
    def selected_objects(self):
        return [obj for obj in self.view_layer.objects if obj.selected]


def _bpy_with_mode_ops(context, calls, *, refuse=None):
    def mode_set(mode):
        if refuse == mode:
            raise RuntimeError("Operator bpy.ops.object.mode_set.poll() failed, context is incorrect")
        active = context.view_layer.objects.active
        calls.append((mode, active.name if active else None, tuple(sorted(o.name for o in context.selected_objects))))
        if active is not None:
            active.mode = mode

    return SimpleNamespace(ops=SimpleNamespace(object=SimpleNamespace(mode_set=mode_set)))


def _scene(*extra):
    cube = FakeObject("Cube")
    other = FakeObject("Other")
    return FakeContext([cube, other, *extra]), cube, other


# --------------------------------------------------------------------------- temporary_selection


def test_temporary_selection_restores_selection_and_active_even_on_failure():
    context, cube, other = _scene()
    other.selected = True
    context.view_layer.objects.active = other
    with pytest.raises(RuntimeError, match="boom"):
        with temporary_selection(context, [cube]) as unselectable:
            assert unselectable == () and cube.selected and not other.selected
            assert context.view_layer.objects.active is cube
            raise RuntimeError("boom")
    assert other.selected and not cube.selected and context.view_layer.objects.active is other


def test_temporary_selection_refuses_hidden_objects_instead_of_dropping_them_silently():
    hidden = FakeObject("UCX_Cube_00", hidden=True)
    context, cube, other = _scene(hidden)
    other.selected = True
    with pytest.raises(SelectionError, match="UCX_Cube_00"):
        with temporary_selection(context, [cube, hidden]):
            pytest.fail("o escopo não deveria ser aceito")
    assert other.selected and not cube.selected  # estado do usuário intacto após a recusa

    with temporary_selection(context, [cube, hidden], require_selectable=False) as unselectable:
        assert unselectable == ("UCX_Cube_00",) and cube.selected and not hidden.selected


def test_temporary_selection_rejects_objects_outside_the_view_layer_and_tolerates_removed_ones():
    context, cube, other = _scene()
    with pytest.raises(SelectionError, match="Ghost"):
        with temporary_selection(context, [FakeObject("Ghost")]):
            pass
    other.selected = True

    def removed_name(self):
        raise ReferenceError("StructRNA of type Object has been removed")

    class Removed(FakeObject):
        name = property(removed_name)

    stale = FakeObject("stale")
    stale.selected = True
    stale.__class__ = Removed  # referência já inválida em previous_selected (objeto removido)
    context.view_layer.objects._objects["stale"] = stale
    with temporary_selection(context, [cube]):
        pass
    assert other.selected


def test_ensure_dependencies_selectable_blocks_only_dependencies():
    assert ensure_dependencies_selectable(("Hidden",), ("UCX_Cube_00",)) == ("Hidden",)
    with pytest.raises(SelectionError, match="UCX_Cube_00"):
        ensure_dependencies_selectable(("Hidden", "UCX_Cube_00"), ("UCX_Cube_00",))


# --------------------------------------------------------------------------- object_mode_guard


def test_object_mode_guard_leaves_edit_mode_and_restores_it_after_selection_is_back():
    context, cube, other = _scene()
    cube.mode = "EDIT"
    cube.selected = True
    context.view_layer.objects.active = cube
    calls: list = []
    bpy = _bpy_with_mode_ops(context, calls)
    with object_mode_guard(context, bpy_module=bpy) as previous:
        assert previous == "EDIT" and cube.mode == "OBJECT"
        with temporary_selection(context, [other]):
            assert context.view_layer.objects.active is other
    # O modo anterior volta com o objeto ativo e a seleção originais já restaurados.
    assert calls == [("OBJECT", "Cube", ("Cube",)), ("EDIT", "Cube", ("Cube",))]
    assert cube.mode == "EDIT" and context.view_layer.objects.active is cube


def test_object_mode_guard_is_a_noop_in_object_mode_and_restores_when_the_body_fails():
    context, cube, _ = _scene()
    context.view_layer.objects.active = cube
    calls: list = []
    bpy = _bpy_with_mode_ops(context, calls)
    with object_mode_guard(context, bpy_module=bpy) as previous:
        assert previous == "OBJECT"
    assert calls == []

    cube.mode = "SCULPT"
    with pytest.raises(ValueError, match="falha"):
        with object_mode_guard(context, bpy_module=bpy):
            raise ValueError("falha no corpo")
    assert [call[0] for call in calls] == ["OBJECT", "SCULPT"] and cube.mode == "SCULPT"


def test_object_mode_guard_reports_a_refused_mode_switch_without_touching_the_scene():
    context, cube, _ = _scene()
    cube.mode = "EDIT"
    context.view_layer.objects.active = cube
    bpy = _bpy_with_mode_ops(context, [], refuse="OBJECT")
    with pytest.raises(ModeSwitchError, match="OBJECT"):
        with object_mode_guard(context, bpy_module=bpy):
            pytest.fail("não deveria executar o corpo")
    assert cube.mode == "EDIT"


# --------------------------------------------------------------------------- pasta de saída


def test_output_directory_rejects_blend_relative_path_without_saved_blend(tmp_path):
    abspath = lambda value: str(tmp_path / value[2:])  # noqa: E731
    with pytest.raises(IntegrationError, match="salvo"):
        resolve_output_directory("//exports/", abspath=abspath, blend_filepath="")
    with pytest.raises(IntegrationError, match="pasta de saída"):
        resolve_output_directory("   ", abspath=abspath, blend_filepath="x.blend")
    with pytest.raises(IntegrationError, match="absoluto"):
        resolve_output_directory("exports", abspath=abspath, blend_filepath="x.blend")
    assert resolve_output_directory("//exports/", abspath=abspath, blend_filepath="x.blend") == str(tmp_path / "exports/")
    assert resolve_output_directory(str(tmp_path), blend_filepath="") == str(tmp_path)


# --------------------------------------------------------------------------- preparação assistida


class _PrepMesh:
    def __init__(self, users=1, fake_user=False, name="Mesh"):
        self.users, self.use_fake_user, self.name = users, fake_user, name

    def copy(self):
        return _PrepMesh(name=f"{self.name}.001", users=0)


class _PrepLayerObjects:
    def __init__(self, obj):
        self._obj, self.active = obj, None

    def __iter__(self):
        return iter([self._obj])


def _prep_bpy(obj, *, refresh=None):
    view_layer = SimpleNamespace(objects=_PrepLayerObjects(obj), update=refresh or (lambda: None))
    return SimpleNamespace(
        data=SimpleNamespace(objects={obj.name: obj}),
        context=SimpleNamespace(view_layer=view_layer),
        ops=SimpleNamespace(ed=SimpleNamespace(undo_push=lambda **kw: None), object=SimpleNamespace()),
    )


class _PrepObject:
    BOX = [(x, y, z) for x in (0, 2) for y in (0, 2) for z in (1, 3)]

    def __init__(self, data):
        self.name, self.type, self.data, self.material_slots = "Prop", "MESH", data, []
        self.location, self.rotation_euler, self.scale = (0.0, 0.0, 5.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)
        self.bound_box, self.selected, self.world_z = self.BOX, False, 5.0

    @property
    def matrix_world(self):
        return [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, self.world_z], [0, 0, 0, 1]]

    def select_get(self):
        return self.selected

    def select_set(self, value):
        self.selected = value


def test_prep_refuses_data_steps_on_shared_meshes_but_allows_moving_the_object():
    shared = _PrepObject(_PrepMesh(users=2))
    bpy = _prep_bpy(shared)
    actions = {a.step: a for a in plan_preparation(bpy, ["Prop"], ["merge_by_distance", "apply_transforms", "ground_z0"])}
    assert not actions["merge_by_distance"].applicable and "compartilhada" in actions["merge_by_distance"].reason
    assert not actions["apply_transforms"].applicable
    assert actions["ground_z0"].applicable  # só move o objeto, não a malha

    with_fake_user = _PrepObject(_PrepMesh(users=2, fake_user=True))
    plan = plan_preparation(_prep_bpy(with_fake_user), ["Prop"], ["merge_by_distance"])
    assert plan[0].applicable  # o fake user não conta como segundo objeto


def test_prep_ground_uses_a_refreshed_world_matrix_after_earlier_steps():
    obj = _PrepObject(_PrepMesh())
    # Um passo anterior (origem/transformações) moveu o objeto; matrix_world só atualiza após view_layer.update().
    bpy = _prep_bpy(obj, refresh=lambda: setattr(obj, "world_z", 7.0))
    bpy.ops.object.origin_set = lambda **kw: None
    session = apply_preparation(["Prop"], ["origin_to_geometry", "ground_z0"], enabled=True, dry_run=False, bpy_module=bpy)
    assert [a.step for a in session.applied] == ["origin_to_geometry", "ground_z0"]
    assert obj.location == (0.0, 0.0, -3.0)  # base em Z=8 (7 + 1): desce 8, não os 6 da matriz defasada


def test_prep_undo_survives_an_invalidated_mesh_backup():
    obj = _PrepObject(_PrepMesh())
    bpy = _prep_bpy(obj)
    session = apply_preparation(["Prop"], ["ground_z0"], enabled=True, dry_run=False, bpy_module=bpy)
    assert obj.location != (0.0, 0.0, 5.0)

    class Invalid:
        data = property(lambda self: self.__dict__["data"], lambda self, value: (_ for _ in ()).throw(ReferenceError("removed")))

    obj.__class__ = type("Stale", (_PrepObject, Invalid), {})
    assert undo_preparation(session, bpy_module=bpy) == 1  # transformações restauradas mesmo sem a malha
    assert obj.location == (0.0, 0.0, 5.0)


# --------------------------------------------------------------------------- coletor


def test_udim_texture_exists_when_any_tile_is_present(tmp_path):
    (tmp_path / "wood.1002.png").write_bytes(b"x")
    assert scene_collector._texture_file_exists(str(tmp_path / "wood.<UDIM>.png"), tiled=True)
    assert not scene_collector._texture_file_exists(str(tmp_path / "metal.<UDIM>.png"), tiled=True)
    assert scene_collector._texture_file_exists(str(tmp_path / "wood.1002.png"), tiled=False)
    assert not scene_collector._texture_file_exists(str(tmp_path / "wood.<UDIM>.png"), tiled=False)


def test_uv_coordinates_use_the_attribute_api_when_available_and_fall_back_to_data():
    class Coll:
        def __init__(self, values):
            self.values = values

        def foreach_get(self, attribute, buffer):
            assert attribute == self.attribute
            buffer[:] = self.values

    new_style = SimpleNamespace(name="UVMap", uv=Coll([0.0, 1.0, 2.0, 3.0]), data=None)
    new_style.uv.attribute = "vector"
    assert scene_collector._layer_uv_flat(new_style, 2) == [0.0, 1.0, 2.0, 3.0]

    legacy = SimpleNamespace(name="UVMap", data=Coll([4.0, 5.0, 6.0, 7.0]))
    legacy.data.attribute = "uv"
    assert scene_collector._layer_uv_flat(legacy, 2) == [4.0, 5.0, 6.0, 7.0]

    broken = SimpleNamespace(name="UVMap", uv=SimpleNamespace(foreach_get=lambda *a: (_ for _ in ()).throw(TypeError("x"))), data=legacy.data)
    assert scene_collector._layer_uv_flat(broken, 2) == [4.0, 5.0, 6.0, 7.0]


# --------------------------------------------------------------------------- register / unregister


def _register_bpy(registered, fail_on=None):
    class WindowManager:
        pass

    def register_class(cls):
        if cls.__name__ == fail_on:
            raise RuntimeError("registration error")
        registered.append(cls.__name__)

    def unregister_class(cls):
        if cls.__name__ not in registered:
            raise RuntimeError("not registered")
        registered.remove(cls.__name__)

    return SimpleNamespace(
        utils=SimpleNamespace(register_class=register_class, unregister_class=unregister_class),
        types=SimpleNamespace(WindowManager=WindowManager),
        props=SimpleNamespace(StringProperty=lambda **kw: "prop"),
    )


def test_register_rolls_back_partial_registration_and_unregister_drops_operator_state(monkeypatch):
    class First: ...

    class Second: ...

    registered: list[str] = []
    bpy = _register_bpy(registered, fail_on="Second")
    monkeypatch.setattr(catalog_anchor, "bpy", bpy)
    monkeypatch.setattr(catalog_anchor, "_classes", lambda: (First, Second))
    with pytest.raises(RuntimeError, match="registration error"):
        catalog_anchor.register()
    assert registered == []  # nada ficou órfão: reativar a extensão não falha com "already registered"
    assert not hasattr(bpy.types.WindowManager, "catalog_anchor_last_report_html")

    bpy2 = _register_bpy(registered)
    monkeypatch.setattr(catalog_anchor, "bpy", bpy2)
    resets: list[bool] = []
    fake_prepare = types.ModuleType("catalog_anchor.operators.prepare_op")
    fake_prepare.reset_session = lambda: resets.append(True)
    monkeypatch.setitem(sys.modules, "catalog_anchor.operators.prepare_op", fake_prepare)
    from catalog_anchor.integrations import radial_menu

    radial_calls: list[str] = []
    monkeypatch.setattr(radial_menu, "register", lambda: radial_calls.append("register"))
    monkeypatch.setattr(radial_menu, "unregister", lambda: radial_calls.append("unregister"))
    catalog_anchor.register()
    assert registered == ["First", "Second"] and bpy2.types.WindowManager.catalog_anchor_last_report_html == "prop"
    assert radial_calls == ["register"]  # menu radial (P6-7) ligado ao registro da extensão
    catalog_anchor.unregister()
    catalog_anchor.unregister()  # idempotente
    assert registered == [] and resets and not hasattr(bpy2.types.WindowManager, "catalog_anchor_last_report_html")
    assert radial_calls == ["register", "unregister", "unregister"]


# --------------------------------------------------------------------------- operadores com bpy falso


class _Text:
    def __init__(self):
        self.content = ""

    def clear(self):
        self.content = ""

    def write(self, value):
        self.content += value


class _Texts(dict):
    def new(self, name):
        self[name] = _Text()
        return self[name]


def _purge_ui_modules():
    for name in [n for n in sys.modules if n.startswith(("catalog_anchor.operators", "catalog_anchor.ui"))]:
        del sys.modules[name]


def _install_fake_bpy(monkeypatch, context, mode_calls, tmp_path, *, filepath=""):
    bpy = types.ModuleType("bpy")

    class _Props:
        def __getattr__(self, kind):
            return lambda **kw: (kind, kw)

    bpy.props = _Props()
    bpy.types = SimpleNamespace(Operator=object, Panel=object, WindowManager=type("WM", (), {}))
    bpy.path = SimpleNamespace(abspath=lambda value: str(tmp_path / value[2:]) if value.startswith("//") else value)
    bpy.data = SimpleNamespace(filepath=filepath, texts=_Texts())
    bpy.context = SimpleNamespace(window_manager=context.window_manager)
    bpy.ops = _bpy_with_mode_ops(context, mode_calls).ops
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    _purge_ui_modules()
    return bpy


def _export_operator(export_op, directory, *, include_related=True):
    op = export_op.CATALOG_OT_export_selection()
    for name, value in dict(
        target="GODOT", export_format="AUTO", directory=directory, basename="asset", include_related=include_related,
        export_animations=False, require_valid=True, overwrite=False, preset="NONE", exporter="AUTO",
        budget_max_triangles=0, budget_max_materials=0, budget_max_texture_px=0, material_sidecar=False,
        verify_gltf=True, khronos=False, report_html=False,
    ).items():
        setattr(op, name, value)
    reports: list[tuple[str, str]] = []
    op.report = lambda kinds, message: reports.append((next(iter(kinds)), message))
    return op, reports


def _stub_scope(monkeypatch, export_op, context, *, auto_included=()):
    names = tuple(obj.name for obj in context.scene.objects)
    monkeypatch.setattr(export_op, "collect_scene_facts", lambda ctx, objects=None, **kw: SimpleNamespace(
        objects=[SimpleNamespace(name=o.name) for o in (objects if objects is not None else ctx.scene.objects)]))
    monkeypatch.setattr(export_op, "resolve_export_scope", lambda facts, requested, include_related=True: SimpleNamespace(
        objects=[SimpleNamespace(name=n) for n in names], requested_names=tuple(requested), auto_included_names=tuple(auto_included)))


def test_export_operator_refuses_blend_relative_directory_for_an_unsaved_blend(monkeypatch, tmp_path):
    context, cube, _ = _scene()
    cube.selected = True
    context.view_layer.objects.active = cube
    _install_fake_bpy(monkeypatch, context, [], tmp_path, filepath="")
    try:
        from catalog_anchor.operators import export_op

        _stub_scope(monkeypatch, export_op, context)
        monkeypatch.setattr(export_op, "run_export", lambda *a, **k: pytest.fail("não deve exportar para o diretório de trabalho"))
        op, reports = _export_operator(export_op, "//catalog_anchor_exports/")
        assert op.execute(context) == {"CANCELLED"}
        assert reports and reports[0][0] == "ERROR" and "salvo" in reports[0][1]
    finally:
        _purge_ui_modules()


def test_export_operator_runs_in_object_mode_and_gives_the_user_mode_back(monkeypatch, tmp_path):
    context, cube, other = _scene()
    cube.mode = "EDIT"
    cube.selected = True
    context.view_layer.objects.active = cube
    mode_calls: list = []
    _install_fake_bpy(monkeypatch, context, mode_calls, tmp_path, filepath=str(tmp_path / "scene.blend"))
    try:
        from catalog_anchor.operators import export_op

        _stub_scope(monkeypatch, export_op, context)
        seen = {}

        def fake_run_export(facts, settings, **kwargs):
            seen.update(mode=cube.mode, output_dir=kwargs["output_dir"], selected=sorted(o.name for o in context.selected_objects))
            result = SimpleNamespace(success=True, message="ok", status=SimpleNamespace(value="success"), output_files=["a.glb"])
            return SimpleNamespace(result=result, report_path=None, to_dict=lambda: {"success": True})

        monkeypatch.setattr(export_op, "run_export", fake_run_export)
        op, reports = _export_operator(export_op, "//out/")
        assert op.execute(context) == {"FINISHED"}
        assert seen["mode"] == "OBJECT" and seen["output_dir"] == str(tmp_path / "out/")
        assert [call[0] for call in mode_calls] == ["OBJECT", "EDIT"] and cube.mode == "EDIT"
        assert [o.name for o in context.selected_objects] == ["Cube"] and context.view_layer.objects.active is cube
    finally:
        _purge_ui_modules()


def test_export_operator_blocks_when_a_required_helper_is_hidden(monkeypatch, tmp_path):
    hidden = FakeObject("UCX_Cube_00", hidden=True)
    context, cube, _ = _scene(hidden)
    cube.selected = True
    context.view_layer.objects.active = cube
    _install_fake_bpy(monkeypatch, context, [], tmp_path, filepath=str(tmp_path / "scene.blend"))
    try:
        from catalog_anchor.operators import export_op

        _stub_scope(monkeypatch, export_op, context, auto_included=("UCX_Cube_00",))
        monkeypatch.setattr(export_op, "run_export", lambda *a, **k: pytest.fail("não deve exportar sem a colisão"))
        op, reports = _export_operator(export_op, str(tmp_path / "out"))
        assert op.execute(context) == {"CANCELLED"}
        assert reports[0][0] == "ERROR" and "UCX_Cube_00" in reports[0][1]
        assert [o.name for o in context.selected_objects] == ["Cube"]  # seleção do usuário restaurada
    finally:
        _purge_ui_modules()


def test_prepare_operator_orders_steps_canonically_and_resets_session(monkeypatch, tmp_path):
    context, _, _ = _scene()
    _install_fake_bpy(monkeypatch, context, [], tmp_path)
    try:
        from catalog_anchor.application.assisted_prep import PREP_STEPS
        from catalog_anchor.operators import prepare_op

        # sorted() alfabético rodaria apply_transforms antes de origin_to_geometry/ground_z0 e a limpeza de malha por último.
        assert prepare_op.ordered_steps({"ground_z0", "merge_by_distance", "apply_transforms", "origin_to_geometry"}) == [
            step for step in PREP_STEPS if step in {"ground_z0", "merge_by_distance", "apply_transforms", "origin_to_geometry"}
        ]
        assert prepare_op.ordered_steps({"merge_by_distance", "ground_z0"}) == ["merge_by_distance", "ground_z0"]
        prepare_op._LAST_SESSION = object()
        prepare_op.reset_session()
        assert prepare_op._LAST_SESSION is None
    finally:
        _purge_ui_modules()
