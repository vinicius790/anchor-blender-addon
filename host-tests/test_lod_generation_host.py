"""P2-4: geração de LODs contra um ``bpy`` falso (opt-in, dry-run, nomes, undo e reversão em falha).

O dublê modela só o necessário: objetos com malha (contagem de usuários), modifiers, coleções,
``evaluated_get``/``new_from_object`` para o Decimate e ``ops.ed.undo_push``. Os contratos reais
(LOD0 intacto, pivô, material, undo no Blender) são cobertos por ``tests/blender/run_suite_lod_material.py``.
"""

from __future__ import annotations

import pytest

from catalog_anchor.application.lod_generation import (
    LOD_DECIMATE_MODIFIER,
    LodGenerationError,
    apply_lod_generation,
    plan_lods,
    undo_lod_generation,
)
from catalog_anchor.core.lod_plan import LodLevel
from catalog_anchor.core.models import ObjectFact


class _Mesh:
    def __init__(self, bank, name, triangles):
        self._bank, self.name, self.triangles, self._users = bank, name, triangles, 0
        self.materials: list = []
        bank.meshes.append(self)

    @property
    def users(self):
        return self._users

    def copy(self):
        return _Mesh(self._bank, f"{self.name}.001", self.triangles)


class _Modifier:
    def __init__(self, name, kind):
        self.name, self.type, self.ratio, self.decimate_type = name, kind, 1.0, "COLLAPSE"


class _Modifiers(list):
    def new(self, name, type):  # noqa: A002 - mesma assinatura do Blender
        modifier = _Modifier(name, type)
        self.append(modifier)
        return modifier

    def remove(self, modifier):
        list.remove(self, modifier)


class _Object:
    """Objeto do dublê; como no Blender, o nome é único na cena (colisões ganham ``.001``)."""

    def __init__(self, bank, name, mesh, collections=(), *, register=True):
        self._bank, self._name, self.type = bank, name, "MESH"
        self._data = None
        self.data = mesh
        self.modifiers = _Modifiers()
        self.users_collection = list(collections)
        self.material_slots: list = []
        self.location = (0.0, 0.0, 0.0)
        if register:
            self._name = self._unique(name)
            bank.objects[self._name] = self

    def _unique(self, wanted):
        candidate = wanted
        while candidate in self._bank.objects and self._bank.objects[candidate] is not self:
            candidate = f"{candidate}.001"
        return candidate

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, wanted):
        if self._name in self._bank.objects and self._bank.objects[self._name] is self:
            del self._bank.objects[self._name]
        self._name = self._unique(wanted)
        self._bank.objects[self._name] = self

    @property
    def data(self):
        return self._data

    @data.setter
    def data(self, mesh):
        if self._data is not None:
            self._data._users -= 1
        self._data = mesh
        if mesh is not None:
            mesh._users += 1

    def copy(self):
        clone = _Object(self._bank, f"{self.name}.001", self.data, ())
        clone.modifiers = _Modifiers(_Modifier(m.name, m.type) for m in self.modifiers)
        clone.location = self.location
        return clone

    def evaluated_get(self, depsgraph):
        triangles = self.data.triangles
        for modifier in self.modifiers:
            if modifier.type == "DECIMATE":
                triangles = max(1, round(triangles * modifier.ratio))
        return _Mesh(_Bank(), self.data.name, triangles)


class _Bank:
    """Estado do dublê: objetos, malhas e coleção da cena."""

    def __init__(self):
        self.objects: dict[str, _Object] = {}
        self.meshes: list[_Mesh] = []
        self.collection = _Collection()


class _CollectionObjects:
    """``collection.objects`` do Blender: ``link``/``remove`` mantêm ``obj.users_collection`` consistente."""

    def __init__(self, collection):
        self._collection = collection

    def link(self, obj):
        self._collection.members.append(obj)
        obj.users_collection.append(self._collection)

    def remove(self, obj):
        self._collection.members.remove(obj)
        obj.users_collection.remove(self._collection)

    def __iter__(self):
        return iter(self._collection.members)


class _Collection:
    def __init__(self):
        self.members: list[_Object] = []
        self.objects = _CollectionObjects(self)


class _ObjectsData:
    def __init__(self, bank):
        self._bank = bank

    def get(self, name):
        return self._bank.objects.get(name)

    def keys(self):
        return list(self._bank.objects)

    def remove(self, obj, do_unlink=True):
        del self._bank.objects[obj.name]
        for collection in list(obj.users_collection):
            collection.objects.remove(obj)
        obj.data = None  # remover o objeto solta a malha, como no Blender (o undo depende da contagem)


class _MeshesData:
    def __init__(self, bank, fail_on_decimate=None):
        self._bank, self._fail_on = bank, fail_on_decimate
        self._decimations = 0

    def new_from_object(self, evaluated, *, depsgraph=None, preserve_all_data_layers=False):
        self._decimations += 1
        if self._fail_on == self._decimations:
            raise RuntimeError("falha simulada na decimação")
        return _Mesh(self._bank, evaluated.name, evaluated.triangles)

    def remove(self, mesh):
        if mesh in self._bank.meshes:
            self._bank.meshes.remove(mesh)


class _Depsgraph:
    def update(self):
        return None


class FakeBpy:
    """``bpy`` mínimo para :mod:`catalog_anchor.application.lod_generation`."""

    def __init__(self, *, fail_on_decimate=None):
        self.bank = _Bank()
        self.data = _DataNamespace(self.bank, fail_on_decimate)
        self.context = _Context()
        self.ops = _Ops()

    def add_mesh_object(self, name, triangles, *, collection=True):
        mesh = _Mesh(self.bank, name, triangles)
        obj = _Object(self.bank, name, mesh)
        if collection:
            self.bank.collection.objects.link(obj)
        return obj


class _DataNamespace:
    def __init__(self, bank, fail_on_decimate):
        self.objects = _ObjectsData(bank)
        self.meshes = _MeshesData(bank, fail_on_decimate)


class _Context:
    def evaluated_depsgraph_get(self):
        return _Depsgraph()


class _Ops:
    def __init__(self):
        self.ed = _Ed()


class _Ed:
    def __init__(self):
        self.messages: list[str] = []

    def undo_push(self, message=""):
        self.messages.append(message)


def _facts(*names, triangles=1000, kind="MESH"):
    return tuple(ObjectFact(name=name, object_type=kind, triangle_count=triangles) for name in names)


def _mesh_count(bpy_api):
    return len(bpy_api.bank.meshes)


def test_apply_refuses_real_execution_without_opt_in_and_changes_nothing():
    bpy_api = FakeBpy()
    bpy_api.add_mesh_object("SM_A", 1000)
    objects_before = dict(bpy_api.bank.objects)
    with pytest.raises(LodGenerationError, match="opt-in"):
        apply_lod_generation(["SM_A"], enabled=False, dry_run=False, base_facts=_facts("SM_A"), bpy_module=bpy_api)
    assert bpy_api.bank.objects == objects_before


def test_dry_run_returns_the_plan_without_creating_anything():
    bpy_api = FakeBpy()
    bpy_api.add_mesh_object("SM_A", 1000)
    meshes_before = _mesh_count(bpy_api)
    session = apply_lod_generation(["SM_A"], base_facts=_facts("SM_A"), bpy_module=bpy_api)
    assert session.dry_run and session.created == []
    assert [item.lod_name for item in session.applicable] == ["SM_A_LOD1", "SM_A_LOD2"]
    assert [item.expected_triangles for item in session.applicable] == [500, 200]
    assert set(bpy_api.bank.objects) == {"SM_A"} and _mesh_count(bpy_api) == meshes_before
    assert bpy_api.ops.ed.messages == []


def test_apply_creates_decimated_copies_with_their_own_mesh_and_keeps_lod0():
    bpy_api = FakeBpy()
    base = bpy_api.add_mesh_object("SM_A", 1000)
    base_mesh = base.data
    session = apply_lod_generation(
        ["SM_A"], enabled=True, dry_run=False, base_facts=_facts("SM_A"), bpy_module=bpy_api,
    )
    assert session.created == ["SM_A_LOD1", "SM_A_LOD2"]
    assert bpy_api.ops.ed.messages == ["Catalog Anchor: geração de LODs"]
    assert base.data is base_mesh and base_mesh.triangles == 1000 and base.data.users == 1
    lod1, lod2 = bpy_api.bank.objects["SM_A_LOD1"], bpy_api.bank.objects["SM_A_LOD2"]
    assert (lod1.data.triangles, lod2.data.triangles) == (500, 200)
    assert lod1.data is not base_mesh and lod1.data.name == "SM_A_LOD1"
    assert len(lod1.modifiers) == 0 and len(lod2.modifiers) == 0
    assert lod1.users_collection == [bpy_api.bank.collection]


def test_existing_names_are_never_overwritten_and_are_reported_as_blocked():
    bpy_api = FakeBpy()
    bpy_api.add_mesh_object("SM_B", 1000)
    taken = bpy_api.add_mesh_object("SM_B_LOD1", 42)
    session = apply_lod_generation(
        ["SM_B"], enabled=True, dry_run=False, base_facts=_facts("SM_B"), bpy_module=bpy_api,
    )
    assert session.created == ["SM_B_LOD2"]
    assert bpy_api.bank.objects["SM_B_LOD1"] is taken and taken.data.triangles == 42
    blocked = {item.lod_name: item.reason for item in session.blocked}
    assert "já existe" in blocked["SM_B_LOD1"]


def test_undo_removes_created_objects_and_their_meshes():
    bpy_api = FakeBpy()
    bpy_api.add_mesh_object("SM_U", 1000)
    objects_before, meshes_before = set(bpy_api.bank.objects), _mesh_count(bpy_api)
    session = apply_lod_generation(["SM_U"], enabled=True, dry_run=False, base_facts=_facts("SM_U"), bpy_module=bpy_api)
    assert set(bpy_api.bank.objects) == objects_before | {"SM_U_LOD1", "SM_U_LOD2"}
    assert undo_lod_generation(session, bpy_module=bpy_api) == 2
    assert set(bpy_api.bank.objects) == objects_before
    assert _mesh_count(bpy_api) == meshes_before
    assert undo_lod_generation(session, bpy_module=bpy_api) == 0  # idempotente


def test_failure_in_the_middle_rolls_back_what_was_created():
    bpy_api = FakeBpy(fail_on_decimate=2)
    bpy_api.add_mesh_object("SM_F", 1000)
    objects_before, meshes_before = set(bpy_api.bank.objects), _mesh_count(bpy_api)
    with pytest.raises(LodGenerationError, match="revertida"):
        apply_lod_generation(["SM_F"], enabled=True, dry_run=False, base_facts=_facts("SM_F"), bpy_module=bpy_api)
    assert set(bpy_api.bank.objects) == objects_before
    assert _mesh_count(bpy_api) == meshes_before


def test_missing_objects_and_empty_requests_are_reported_clearly():
    bpy_api = FakeBpy()
    items = plan_lods(["SM_Ausente"], [LodLevel(1, 0.5)], base_facts=(), bpy_module=bpy_api)
    assert len(items) == 1 and not items[0].applicable and "inexistente" in items[0].reason
    with pytest.raises(LodGenerationError, match="Nenhum objeto"):
        plan_lods([], bpy_module=bpy_api)


def test_provided_facts_drive_the_plan_instead_of_collecting_from_the_scene():
    bpy_api = FakeBpy()
    bpy_api.add_mesh_object("SM_C", 1000)
    items = plan_lods(["SM_C"], [LodLevel(1, 0.25)], base_facts=_facts("SM_C", triangles=400), bpy_module=bpy_api)
    assert items[0].source_triangles == 400 and items[0].expected_triangles == 100
    assert LOD_DECIMATE_MODIFIER == "CA_LOD_DECIMATE"
