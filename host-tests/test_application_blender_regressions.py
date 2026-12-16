"""Regressões encontradas ao rodar ``tests/blender/run_suite_features.py`` no Blender real.

Os dublês aqui imitam os comportamentos do Blender que os dublês simples de
``test_application_ops.py`` não modelam: nomes únicos (``.001``), ``None`` residual em
``view_layer.objects`` após remover um objeto, dados que não são malhas, hierarquia de
objetos e troca de ``obj.data`` com contagem de usuários.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catalog_anchor.application.assisted_prep import (
    BACKUP_SUFFIX, DISCARDED_SUFFIX, apply_preparation, undo_preparation,
)
from catalog_anchor.application.temp_copy_export import (
    PARKED_NAME_SUFFIX, TempCopyExportError, export_from_temporary_copies,
)

BOX = [(x, y, z) for x in (0, 2) for y in (0, 2) for z in (1, 3)]
IDENTITY = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


class Registry(dict):
    """Coleção de datablocks com nomes únicos, como ``bpy.data.<tipo>``."""

    def unique(self, name, owner=None):
        candidate, serial = name, 0
        while candidate in self and self[candidate] is not owner:
            serial += 1
            candidate = f"{name}.{serial:03d}"
        return candidate

    def remove(self, block, do_unlink=True):
        self.pop(block.name, None)


class Block:
    def __init__(self, registry, name):
        self._registry, self._name = registry, None
        self.users = 0
        self.name = name

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        if self._name is not None:
            self._registry.pop(self._name, None)
        self._name = self._registry.unique(value, owner=self)
        self._registry[self._name] = self

    def copy(self):
        clone = type(self)(self._registry, self.name)
        clone.__dict__.update({k: v for k, v in self.__dict__.items() if k not in ("_name", "users", "_registry")})
        return clone


class FakeMesh(Block):
    def __init__(self, registry, name):
        super().__init__(registry, name)
        self.moved = []

    def transform(self, matrix):
        self.moved.append(matrix)

    def update(self):
        pass


class FakeObject(Block):
    def __init__(self, registry, name, data=None, kind="MESH", parent=None):
        super().__init__(registry, name)
        self.type, self.parent, self.selected, self.mode = kind, parent, False, "OBJECT"
        self.location, self.rotation_euler, self.scale = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)
        self.bound_box, self.matrix_world = BOX, [row[:] for row in IDENTITY]
        self.material_slots, self.children = [], ()
        self.matrix_parent_inverse = SimpleNamespace(copy=lambda: "pinv")
        self._data = None
        self.data = data

    @property
    def data(self):
        return self._data

    @data.setter
    def data(self, value):
        if self._data is not None:
            self._data.users -= 1
        self._data = value
        if value is not None:
            value.users += 1

    def select_get(self):
        return self.selected

    def select_set(self, value):
        self.selected = value

    def copy(self):
        clone = FakeObject(self._registry, self.name, self._data, self.type, self.parent)
        clone.location = self.location
        return clone


class ViewLayerObjects:
    """Como no Blender, objetos removidos viram ``None`` até ``view_layer.update()``."""

    def __init__(self):
        self.items, self.active = [], None

    def __iter__(self):
        return iter(self.items)


class FakeBpy:
    def __init__(self):
        self.log = []
        self.data = SimpleNamespace(
            objects=Registry(), meshes=Registry(), curves=Registry(), collections=Registry(),
        )
        self.layer_objects = ViewLayerObjects()
        self.data.objects.remove = self._remove_object
        self.data.collections.new = self._new_collection
        self.data.batch_remove = None  # preenchido por ``with_batch_remove``
        self.context = SimpleNamespace(
            view_layer=SimpleNamespace(objects=self.layer_objects, update=self._update),
            scene=SimpleNamespace(collection=SimpleNamespace(children=SimpleNamespace(link=lambda c: None))),
        )
        self.ops = SimpleNamespace(object=SimpleNamespace(mode_set=lambda **kw: self.log.append(("mode", kw["mode"]))))

    def _remove_object(self, obj, do_unlink=True):
        self.data.objects.pop(obj.name, None)
        obj.data = None
        self.layer_objects.items = [None if item is obj else item for item in self.layer_objects.items]

    def _update(self):
        self.layer_objects.items = [item for item in self.layer_objects.items if item is not None]

    def _new_collection(self, name):
        collection = Block(self.data.collections, name)
        collection.objects = SimpleNamespace(link=self.layer_objects.items.append)
        return collection

    def add(self, name, data=None, kind="MESH", parent=None):
        obj = FakeObject(self.data.objects, name, data, kind, parent)
        self.layer_objects.items.append(obj)
        return obj

    def with_batch_remove(self):
        def batch_remove(ids):
            for block in ids:
                for registry in (self.data.meshes, self.data.curves):
                    if registry.get(block.name) is block:
                        registry.pop(block.name)
                        self.log.append(("batch_remove", block.name))
        self.data.batch_remove = batch_remove
        return self


def _scene():
    bpy = FakeBpy().with_batch_remove()
    mesh = FakeMesh(bpy.data.meshes, "SM_Hero")
    hero = bpy.add("SM_Hero", mesh)
    return bpy, hero


# --------------------------------------------------------------------------- cópias temporárias


def test_temp_copies_survive_removed_objects_left_as_none_and_restore_selection():
    bpy, hero = _scene()
    other = bpy.add("Other", FakeMesh(bpy.data.meshes, "Other"))
    other.selected = True
    bpy.context.view_layer.objects.active = other
    export_from_temporary_copies(["SM_Hero"], lambda copies: None, bpy_module=bpy)
    assert other.selected and not hero.selected
    assert bpy.context.view_layer.objects.active is other
    assert set(bpy.data.objects) == {"SM_Hero", "Other"}


def test_temp_copies_remove_non_mesh_data_through_batch_remove():
    bpy, _ = _scene()
    curve = Block(bpy.data.curves, "Cable")
    bpy.add("Cable", curve, kind="CURVE")
    export_from_temporary_copies(["Cable"], lambda copies: None, bpy_module=bpy)
    assert set(bpy.data.curves) == {"Cable"}  # a cópia dos dados da curva não vaza
    assert any(entry[0] == "batch_remove" for entry in bpy.log)


def test_temp_copies_reparent_clones_to_cloned_parent_not_to_the_original():
    bpy, hero = _scene()
    socket = bpy.add("SOCKET_Hand", None, kind="EMPTY", parent=hero)
    seen = {}

    def export(copies):
        by_source = {c.name.split(".")[0]: c for c in copies}
        seen["parent"] = by_source["SOCKET_Hand"].parent
        seen["clone"] = by_source["SM_Hero"]
        seen["original"] = hero

    export_from_temporary_copies(["SM_Hero", "SOCKET_Hand"], export, bpy_module=bpy)
    assert seen["parent"] is seen["clone"] and seen["parent"] is not seen["original"]
    assert socket.parent is hero  # a hierarquia original não é tocada


def test_temp_copies_keep_names_gives_clones_the_original_names_and_restores_them():
    bpy, hero = _scene()
    seen = {}

    def export(copies):
        seen["clone"] = copies[0]
        seen["object_name"], seen["data_name"] = copies[0].name, copies[0].data.name
        seen["parked"] = hero.name
        seen["data_parked"] = hero.data.name

    export_from_temporary_copies(["SM_Hero"], export, bpy_module=bpy, keep_names=True)
    assert seen["object_name"] == "SM_Hero" and seen["data_name"] == "SM_Hero"
    assert seen["parked"] == "SM_Hero" + PARKED_NAME_SUFFIX and seen["data_parked"] == "SM_Hero" + PARKED_NAME_SUFFIX
    assert hero.name == "SM_Hero" and hero.data.name == "SM_Hero"  # nomes originais de volta
    assert set(bpy.data.meshes) == {"SM_Hero"} and set(bpy.data.objects) == {"SM_Hero"}


def test_temp_copies_keep_names_restores_names_when_export_fails():
    bpy, hero = _scene()

    def export(copies):
        raise RuntimeError("falha do exportador")

    with pytest.raises(RuntimeError, match="falha do exportador"):
        export_from_temporary_copies(["SM_Hero"], export, bpy_module=bpy, keep_names=True)
    assert hero.name == "SM_Hero" and hero.data.name == "SM_Hero"
    assert set(bpy.data.objects) == {"SM_Hero"} and set(bpy.data.meshes) == {"SM_Hero"}


def test_temp_copies_cleanup_steps_are_independent_and_reported():
    bpy, hero = _scene()
    other = bpy.add("Other", FakeMesh(bpy.data.meshes, "Other"))
    other.selected = True
    original_remove = bpy.data.objects.remove

    def failing_remove(obj, do_unlink=True):
        if obj is not hero and obj is not other:
            raise RuntimeError("remoção recusada")
        original_remove(obj, do_unlink)

    bpy.data.objects.remove = failing_remove
    with pytest.raises(TempCopyExportError, match="Limpeza incompleta"):
        export_from_temporary_copies(["SM_Hero"], lambda copies: None, bpy_module=bpy)
    # A falha na remoção da cópia não impediu a remoção da coleção nem a restauração da seleção.
    assert "CatalogAnchor_TempExport" not in bpy.data.collections
    assert other.selected and not hero.selected


def test_temp_copies_data_removal_failure_does_not_skip_collection_and_names():
    bpy, hero = _scene()
    bpy.data.batch_remove = lambda ids: (_ for _ in ()).throw(RuntimeError("batch_remove falhou"))
    with pytest.raises(TempCopyExportError, match="Limpeza incompleta"):
        export_from_temporary_copies(["SM_Hero"], lambda copies: None, bpy_module=bpy, keep_names=True)
    # A malha da cópia ficou órfã (erro reportado), mas a coleção sumiu e o objeto original voltou ao nome.
    assert "CatalogAnchor_TempExport" not in bpy.data.collections
    assert hero.name == "SM_Hero" and set(bpy.data.objects) == {"SM_Hero"}


def test_temp_copies_do_not_hide_the_export_error_with_cleanup_problems():
    bpy, _ = _scene()
    bpy.data.objects.remove = lambda obj, do_unlink=True: (_ for _ in ()).throw(RuntimeError("cleanup"))

    def export(copies):
        raise ValueError("erro real")

    with pytest.raises(ValueError, match="erro real"):
        export_from_temporary_copies(["SM_Hero"], export, bpy_module=bpy)


# --------------------------------------------------------------------------- preparação assistida


def _prep_scene():
    bpy = FakeBpy().with_batch_remove()
    bpy.data.meshes.remove = lambda block, do_unlink=True: (bpy.data.meshes.pop(block.name, None), bpy.log.append(("mesh_remove", block.name)))
    mesh = FakeMesh(bpy.data.meshes, "SM_Prep")
    obj = bpy.add("SM_Prep", mesh)
    obj.location = (0.0, 0.0, 5.0)
    bpy.ops.ed = SimpleNamespace(undo_push=lambda **kw: None)
    return bpy, obj, mesh


class FakeBmesh:
    """``bmesh`` mínimo: registra o que ``remove_loose`` apaga."""

    def __init__(self, bm):
        self._bm = bm
        self.deleted = []
        self.ops = SimpleNamespace(delete=self._delete)

    def _delete(self, bm, geom, context):
        self.deleted.append((context, list(geom)))

    def new(self):
        return self._bm


class FakeBm:
    def __init__(self, verts, edges, faces):
        self.verts, self.edges, self.faces = verts, edges, faces

    def from_mesh(self, mesh):
        pass

    def to_mesh(self, mesh):
        pass

    def free(self):
        pass


def test_prep_undo_gives_the_backup_the_original_name_and_discards_the_edited_mesh():
    bpy, obj, mesh = _prep_scene()
    session = apply_preparation(["SM_Prep"], ["ground_z0"], enabled=True, dry_run=False, bpy_module=bpy)
    backup = session._backups["SM_Prep"]["data"]
    assert backup.name == "SM_Prep" + BACKUP_SUFFIX  # órfão identificável enquanto não há undo
    assert undo_preparation(session, bpy_module=bpy) == 1
    assert obj.data is backup and backup.name == "SM_Prep"  # sem NAME_DATA_MISMATCH após o undo
    assert mesh.name == "SM_Prep" + DISCARDED_SUFFIX and mesh.users == 0
    assert ("mesh_remove", mesh.name) in bpy.log  # a malha editada não vaza como órfã
    assert obj.location == (0.0, 0.0, 5.0)


def test_prep_undo_keeps_the_edited_mesh_when_another_object_still_uses_it():
    bpy, obj, mesh = _prep_scene()
    session = apply_preparation(["SM_Prep"], ["ground_z0"], enabled=True, dry_run=False, bpy_module=bpy)
    other = bpy.add("Other", mesh)  # outro usuário da malha editada
    undo_preparation(session, bpy_module=bpy)
    assert other.data is mesh and mesh.users == 1
    assert not any(entry[0] == "mesh_remove" for entry in bpy.log)


def test_prep_undo_restores_direct_children_after_origin_changes():
    bpy, obj, _ = _prep_scene()
    child = bpy.add("SOCKET_Top", None, kind="EMPTY", parent=obj)
    child.location = (0.5, 0.5, 0.5)
    child.matrix_parent_inverse = SimpleNamespace(copy=lambda: "inverse-original")
    obj.children = (child,)
    session = apply_preparation(["SM_Prep"], ["ground_z0"], enabled=True, dry_run=False, bpy_module=bpy)
    child.location, child.matrix_parent_inverse = (9.0, 9.0, 9.0), "alterada"  # origin_set/transform_apply compensam filhos
    undo_preparation(session, bpy_module=bpy)
    assert child.location == (0.5, 0.5, 0.5) and child.matrix_parent_inverse == "inverse-original"


def test_prep_remove_loose_deletes_loose_edges_then_isolated_vertices():
    v_a, v_b, v_c, v_iso = (SimpleNamespace(link_edges=(1,)), SimpleNamespace(link_edges=(1, 2)),
                            SimpleNamespace(link_edges=(2,)), SimpleNamespace(link_edges=()))
    loose_edge = SimpleNamespace(link_faces=())
    face_edge = SimpleNamespace(link_faces=(object(),))
    bm = FakeBm([v_a, v_b, v_c, v_iso], [loose_edge, face_edge], [object()])
    fake = FakeBmesh(bm)
    bpy, _, _ = _prep_scene()
    apply_preparation(["SM_Prep"], ["remove_loose"], enabled=True, dry_run=False, bpy_module=bpy, bmesh_module=fake)
    assert fake.deleted[0] == ("EDGES", [loose_edge])  # arestas soltas primeiro...
    assert fake.deleted[1][0] == "VERTS" and v_iso in fake.deleted[1][1]  # ...depois vértices isolados


def test_prep_remove_loose_keeps_edge_only_meshes():
    """Malhas só de arestas (sem faces) são conteúdo (cabos/wireframe): só vértices isolados saem."""
    v_a, v_b, v_iso = SimpleNamespace(link_edges=(1,)), SimpleNamespace(link_edges=(1,)), SimpleNamespace(link_edges=())
    bm = FakeBm([v_a, v_b, v_iso], [SimpleNamespace(link_faces=())], [])
    fake = FakeBmesh(bm)
    bpy, _, _ = _prep_scene()
    apply_preparation(["SM_Prep"], ["remove_loose"], enabled=True, dry_run=False, bpy_module=bpy, bmesh_module=fake)
    assert [context for context, _ in fake.deleted] == ["VERTS"]


# --------------------------------------------------------------------------- versão do .blend comprimido (Blender 5)


def _zstd_blend_prefix(header=b"BLENDER17-01v0503", literal_type=0, literals=1140):
    """Início de um ``.blend`` Zstandard como o Blender 5 grava: 1º bloco comprimido com literais brutos."""
    frame_header = bytes([0xA0]) + (67137).to_bytes(4, "little")  # single segment, tamanho de conteúdo de 4 bytes
    block = ((1782 << 3) | (2 << 1) | 1).to_bytes(3, "little")  # último bloco, Compressed_Block
    first = (literals & 0xF) << 4 | (1 << 2) | literal_type  # Size_Format=1: 2 bytes (12 bits)
    literal_header = bytes([first, literals >> 4])
    return b"\x28\xb5\x2f\xfd" + frame_header + block + literal_header + header + b"\x00" * 40


def test_read_blend_version_reads_blender5_zstd_files_without_a_zstd_library(tmp_path, monkeypatch):
    """Regressão (Blender real): ``compression.zstd`` não existe no Python 3.13 do Blender; a versão virava ``None``."""
    import sys
    from catalog_anchor.core.manifest import read_blend_version

    monkeypatch.setitem(sys.modules, "compression", None)  # ``from compression import zstd`` -> ImportError
    packed = tmp_path / "packed.blend"
    packed.write_bytes(_zstd_blend_prefix())
    assert read_blend_version(packed) == "5.3"
    legacy = tmp_path / "legacy.blend"
    legacy.write_bytes(_zstd_blend_prefix(header=b"BLENDER-v405"))
    assert read_blend_version(legacy) == "4.5"


def test_read_blend_version_does_not_guess_when_a_real_zstd_decoder_would_be_needed(tmp_path, monkeypatch):
    import sys
    from catalog_anchor.core.manifest import read_blend_version

    monkeypatch.setitem(sys.modules, "compression", None)
    huffman = tmp_path / "huffman.blend"
    huffman.write_bytes(_zstd_blend_prefix(literal_type=2))  # literais Huffman: sem decodificador => desconhecido
    short = tmp_path / "short.blend"
    short.write_bytes(_zstd_blend_prefix(literals=10))  # saída inicial mistura sequências
    truncated = tmp_path / "truncated.blend"
    truncated.write_bytes(_zstd_blend_prefix()[:9])
    not_a_header = tmp_path / "not_a_header.blend"
    not_a_header.write_bytes(_zstd_blend_prefix(header=b"NOTBLENDER-HEADER"))
    for path in (huffman, short, truncated, not_a_header):
        assert read_blend_version(path) is None, path.name
