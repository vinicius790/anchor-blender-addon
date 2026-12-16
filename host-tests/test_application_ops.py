"""Testes dos serviços de aplicação (cópias temporárias, sidecar, preparação, snapshot)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from catalog_anchor.application.assisted_prep import PrepError, apply_preparation, plan_preparation, undo_preparation
from catalog_anchor.application.material_sidecar import export_material_sidecar
from catalog_anchor.application.pre_export_snapshot import SnapshotError, create_pre_export_snapshot
from catalog_anchor.application.temp_copy_export import (
    TempCopyExportError, export_from_temporary_copies, pivot_offset,
)
from catalog_anchor.core.models import MaterialFact, SceneFacts

BOX = [(x, y, z) for x in (0, 2) for y in (0, 2) for z in (1, 3)]


class Mesh:
    def __init__(self, name="Mesh"):
        self.name, self.users, self.moved = name, 1, []

    def copy(self):
        return Mesh(self.name + ".001")

    def transform(self, matrix):
        self.moved.append(matrix)


class Obj:
    def __init__(self, name, data=None, kind="MESH"):
        self.name, self.type, self.data = name, kind, data
        self.location, self.rotation_euler, self.scale = (0.0, 0.0, 5.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)
        self.bound_box, self.mode, self.selected = BOX, "OBJECT", False
        self.matrix_world = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 5], [0, 0, 0, 1]]
        self.material_slots = [SimpleNamespace(material=None), SimpleNamespace(material="m")]

    def copy(self):
        return Obj(self.name + ".copy", self.data, self.type)

    def select_get(self):
        return self.selected

    def select_set(self, value):
        self.selected = value


class Store(dict):
    def __init__(self, bpy):
        super().__init__()
        self.bpy = bpy

    def remove(self, item, do_unlink=True):
        self.pop(getattr(item, "name", None), None)
        self.bpy.removed.append(item.name)


def make_bpy():
    bpy = SimpleNamespace(removed=[], calls=[])
    cube = Obj("Cube", Mesh())
    other = Obj("Other", Mesh("O"))
    other.selected = True
    objs = {"Cube": cube, "Other": other}
    layer = SimpleNamespace(objects=SimpleNamespace(active=other, __iter__=None))
    layer.objects = _Layer(objs, other)
    bpy.data = SimpleNamespace(objects=_Objects(objs, bpy), meshes=Store(bpy), collections=_Cols(bpy))
    bpy.context = SimpleNamespace(
        view_layer=layer, scene=SimpleNamespace(collection=SimpleNamespace(children=SimpleNamespace(link=lambda c: None)))
    )
    mode = lambda **kw: bpy.calls.append(("mode", kw["mode"]))  # noqa: E731
    bpy.ops = SimpleNamespace(
        object=SimpleNamespace(
            mode_set=mode,
            origin_set=lambda **kw: bpy.calls.append(("origin", kw)),
            transform_apply=lambda **kw: bpy.calls.append(("apply", kw)),
            shade_smooth_by_angle=lambda **kw: bpy.calls.append(("smooth", kw)),
        ),
        ed=SimpleNamespace(undo_push=lambda **kw: bpy.calls.append(("undo", kw["message"]))),
    )
    return bpy


class _Layer:
    def __init__(self, objs, active):
        self._objs, self.active = objs, active

    def __iter__(self):
        return iter(self._objs.values())


class _Objects(dict):
    def __init__(self, objs, bpy):
        super().__init__(objs)
        self.bpy = bpy

    def remove(self, item, do_unlink=True):
        self.pop(item.name, None)
        self.bpy.removed.append(item.name)


class _Cols:
    def __init__(self, bpy):
        self.bpy, self.created = bpy, []

    def new(self, name):
        col = SimpleNamespace(name=name, objects=SimpleNamespace(link=lambda o: self.bpy.data.objects.__setitem__(o.name, o)))
        self.created.append(col)
        return col

    def remove(self, col):
        self.bpy.removed.append(col.name)


class _Layer2(_Layer):
    pass


def _setup():
    bpy = make_bpy()
    bpy.context.view_layer.objects = _Layer(bpy.data.objects, bpy.data.objects["Other"])
    return bpy


def test_pivot_offset_modes():
    assert pivot_offset(BOX, "BOUNDING_BOX_CENTER") == (1.0, 1.0, 2.0)
    assert pivot_offset(BOX, "BOTTOM_CENTER") == (1.0, 1.0, 1.0)
    assert pivot_offset(BOX, "KEEP") == (0.0, 0.0, 0.0)
    with pytest.raises(TempCopyExportError):
        pivot_offset(BOX, "X")


def test_temp_copies_export_cleans_and_restores():
    bpy = _setup()
    seen = {}

    def export(copies):
        seen["names"] = [c.name for c in copies]
        seen["selected"] = [o.name for o in bpy.context.view_layer.objects if o.selected]
        seen["loc"] = copies[0].location
        return "ok"

    result = export_from_temporary_copies(
        ["Cube"], export, pivot_mode="BOTTOM_CENTER", bpy_module=bpy, translation_matrix=lambda off: off
    )
    assert result.value == "ok" and seen["names"] == ["Cube.copy"] and seen["selected"] == ["Cube.copy"]
    assert seen["loc"] == (1.0, 1.0, 6.0)
    assert "Cube.copy" in bpy.removed and "CatalogAnchor_TempExport" in bpy.removed
    assert set(bpy.data.objects) == {"Cube", "Other"}
    assert bpy.data.objects["Cube"].location == (0.0, 0.0, 5.0)
    assert bpy.data.objects["Other"].selected and not bpy.data.objects["Cube"].selected
    assert bpy.context.view_layer.active is bpy.data.objects["Other"] if False else bpy.context.view_layer.objects.active.name == "Other"


def test_temp_copies_cleanup_on_error_and_missing_object():
    bpy = _setup()
    with pytest.raises(RuntimeError, match="boom"):
        export_from_temporary_copies(["Cube"], lambda c: (_ for _ in ()).throw(RuntimeError("boom")), bpy_module=bpy)
    assert "CatalogAnchor_TempExport" in bpy.removed and set(bpy.data.objects) == {"Cube", "Other"}
    with pytest.raises(TempCopyExportError, match="Nope"):
        export_from_temporary_copies(["Nope"], lambda c: 1, bpy_module=bpy)
    with pytest.raises(TempCopyExportError):
        export_from_temporary_copies([], lambda c: 1, bpy_module=bpy)


def test_material_sidecar_constant_and_not_evaluated(tmp_path):
    scene = SceneFacts(materials=(
        MaterialFact(name="A", users=("Cube",), use_nodes=True, principled_pbr={
            "principled_found": True, "roughness": 0.4, "metallic": {"is_linked": True, "default_value": 0.0}}),
    ))
    result = export_material_sidecar(scene, "unity", tmp_path, "asset")
    text = result.path.read_text(encoding="utf-8")
    assert result.path.parent == tmp_path.resolve() and result.path.name.endswith(".materials.json")
    assert result.material_count == 1 and result.not_evaluated_materials == 1 and result.warning_count >= 1
    assert "not_evaluated" in text


def test_snapshot_versions_dedup_timestamp(tmp_path):
    blend = tmp_path / "scene.blend"
    blend.write_bytes(b"BLENDER-1")
    first = create_pre_export_snapshot(blend)
    assert first.path.name == "scene_v001.blend" and not first.reused
    again = create_pre_export_snapshot(blend)
    assert again.reused and again.path == first.path
    blend.write_bytes(b"BLENDER-2")
    second = create_pre_export_snapshot(blend)
    assert second.path.name == "scene_v002.blend" and second.sha256 != first.sha256
    assert second.manifest_fields()["pre_export_snapshot"]["sha256"] == second.sha256
    stamped = create_pre_export_snapshot(
        blend, mode="timestamp", now=lambda: datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
    assert stamped.path.name == "scene_20260102-030405.blend"
    assert not list((tmp_path / "_snapshots").glob(".*.tmp"))
    with pytest.raises(SnapshotError):
        create_pre_export_snapshot(tmp_path / "missing.blend")
    with pytest.raises(SnapshotError):
        create_pre_export_snapshot("")
    with pytest.raises(SnapshotError):
        create_pre_export_snapshot(blend, mode="x")


def test_prep_dry_run_requires_optin_and_undo():
    bpy = _setup()
    cube = bpy.data.objects["Cube"]
    original_data = cube.data
    dry = apply_preparation(["Cube", "Ghost"], ["remove_empty_slots", "ground_z0"], bpy_module=bpy)
    assert dry.dry_run and not dry.applied and cube.location == (0.0, 0.0, 5.0)
    assert any(not a.applicable for a in dry.actions if a.object_name == "Ghost")
    with pytest.raises(PrepError, match="opt-in"):
        apply_preparation(["Cube"], ["ground_z0"], dry_run=False, bpy_module=bpy)
    cube.data.materials = SimpleNamespace(pop=lambda index: cube.material_slots.pop(index))
    session = apply_preparation(
        ["Cube"], ["remove_empty_slots", "ground_z0", "origin_to_geometry", "apply_transforms", "smooth_by_angle"],
        enabled=True, dry_run=False, bpy_module=bpy)
    assert [a.step for a in session.applied][0] == "remove_empty_slots"
    assert len(cube.material_slots) == 1 and cube.location == (0.0, 0.0, -1.0)
    assert {c[0] for c in bpy.calls} >= {"undo", "origin", "apply", "smooth"}
    assert bpy.context.view_layer.objects.active.name == "Other"
    assert undo_preparation(session, bpy_module=bpy) == 1
    assert cube.location == (0.0, 0.0, 5.0) and cube.data is not original_data
    assert undo_preparation(session, bpy_module=bpy) == 0


def test_prep_rejects_unknown_step_and_rolls_back():
    bpy = _setup()
    with pytest.raises(PrepError, match="desconhecidos"):
        plan_preparation(bpy, ["Cube"], ["nope"])
    cube = bpy.data.objects["Cube"]
    bpy.ops.object.origin_set = lambda **kw: (_ for _ in ()).throw(RuntimeError("ctx"))
    with pytest.raises(PrepError, match="revertida"):
        apply_preparation(["Cube"], ["ground_z0", "origin_to_geometry"], enabled=True, dry_run=False, bpy_module=bpy)
    assert cube.location == (0.0, 0.0, 5.0)


def test_temp_copies_link_failure_still_removes_collection_and_restores_state():
    """``collections.new`` + ``children.link`` ficavam fora do ``try``: falhar no ``link`` vazava a coleção."""
    bpy = _setup()
    other = bpy.data.objects["Other"]
    other.mode = "EDIT"

    def broken_link(collection):
        raise RuntimeError("link falhou")

    bpy.context.scene.collection.children.link = broken_link
    with pytest.raises(RuntimeError, match="link falhou"):
        export_from_temporary_copies(["Cube"], lambda copies: 1, bpy_module=bpy)
    assert "CatalogAnchor_TempExport" in bpy.removed
    assert set(bpy.data.objects) == {"Cube", "Other"}
    assert other.selected and bpy.context.view_layer.objects.active is other
    assert ("mode", "EDIT") in bpy.calls  # o modo original foi restaurado
