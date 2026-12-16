"""P4-5: snapshot pré-export do .blend (versões _vNNN, timestamp e store deduplicado), sem Blender."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from catalog_anchor.application.pre_export_snapshot import (
    MODE_TIMESTAMP,
    MODE_VERSION,
    SnapshotError,
    create_pre_export_snapshot,
    list_snapshot_versions,
    load_snapshot_index,
    restore_snapshot,
)


def _saver(content: bytes):
    """Simula ``save_as_mainfile(copy=True)``: grava ``content`` no caminho pedido."""
    def save(target: Path) -> None:
        target.write_bytes(content)
    return save


def _clock(*stamps: str):
    values = [datetime.strptime(s, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc) for s in stamps]
    iterator = iter(values)
    return lambda: next(iterator)


def _source(tmp_path: Path, name: str = "crate.blend", content: bytes = b"BLENDER-v1") -> Path:
    path = tmp_path / "projeto" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_version_mode_numbers_versions_and_reuses_identical_content(tmp_path):
    source = _source(tmp_path)
    first = create_pre_export_snapshot(source, save_copy=_saver(b"A"))
    assert first.path.name == "crate_v001.blend"
    assert first.path.parent == source.parent / "_snapshots"
    assert first.sha256 == hashlib.sha256(b"A").hexdigest()
    assert not first.reused
    second = create_pre_export_snapshot(source, save_copy=_saver(b"B"))
    assert second.path.name == "crate_v002.blend" and not second.reused
    again = create_pre_export_snapshot(source, save_copy=_saver(b"B"))
    assert again.reused and again.path == second.path, "mesmo conteúdo que a versão mais recente não gera versão nova"
    assert sorted(p.name for p in (source.parent / "_snapshots").iterdir()) == ["crate_v001.blend", "crate_v002.blend"]


def test_deduplication_can_be_turned_off_and_then_creates_a_new_version(tmp_path):
    source = _source(tmp_path)
    create_pre_export_snapshot(source, save_copy=_saver(b"X"))
    forced = create_pre_export_snapshot(source, save_copy=_saver(b"X"), deduplicate=False)
    assert forced.path.name == "crate_v002.blend" and not forced.reused


def test_version_scan_survives_glob_characters_in_the_file_name(tmp_path):
    # ``[`` e ``]`` são curingas de glob; o Windows proíbe ``*`` e ``?`` em nomes, então o caso útil é este.
    source = _source(tmp_path, name="cena[1].blend")
    create_pre_export_snapshot(source, save_copy=_saver(b"1"))
    second = create_pre_export_snapshot(source, save_copy=_saver(b"2"))
    assert second.path.name == "cena[1]_v002.blend", "a numeração não pode reiniciar em _v001"


def test_timestamp_mode_uses_utc_stamp_and_never_overwrites_same_second(tmp_path):
    source = _source(tmp_path)
    clock = _clock("20261215-120000", "20261215-120000")
    first = create_pre_export_snapshot(source, mode=MODE_TIMESTAMP, save_copy=_saver(b"1"), now=clock)
    second = create_pre_export_snapshot(source, mode=MODE_TIMESTAMP, save_copy=_saver(b"2"), now=clock)
    assert first.path.name == "crate_20261215-120000.blend"
    assert second.path.name == "crate_20261215-120000-2.blend"
    assert first.path.read_bytes() == b"1" and second.path.read_bytes() == b"2"


def test_store_mode_writes_each_content_once_and_keeps_an_index(tmp_path):
    source = _source(tmp_path)
    store = tmp_path / "snaps"
    one = create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"ALPHA"))
    assert one.store and one.version == 1 and one.path.parent == store / "store"
    assert one.path.name == f"{one.sha256}.blend"
    repeat = create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"ALPHA"))
    assert repeat.reused and repeat.version == 1
    beta = create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"BETA"))
    assert beta.version == 2 and beta.path.is_file()
    back = create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"ALPHA"))
    assert back.version == 3 and not back.reused, "voltar ao conteúdo antigo é nova versão, mas o blob é reaproveitado"
    blobs = sorted((store / "store").iterdir())
    assert len(blobs) == 2, "o store grava cada conteúdo uma única vez"
    index = json.loads((store / "crate.snapshots.json").read_text(encoding="utf-8"))
    assert index["format"] == "catalog-anchor.snapshot-index" and index["stem"] == "crate"
    assert [entry["number"] for entry in index["versions"]] == [1, 2, 3]
    assert [entry["label"] for entry in index["versions"]] == ["v001", "v002", "v003"]


def test_store_restore_returns_the_exact_bytes_and_rejects_unknown_versions(tmp_path):
    source = _source(tmp_path)
    store = tmp_path / "snaps"
    create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"ONE"))
    create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"TWO"))
    restored = restore_snapshot(store, "crate", 1, tmp_path / "out" / "volta.blend")
    assert restored.read_bytes() == b"ONE"
    assert [entry["number"] for entry in list_snapshot_versions(store, "crate")] == [1, 2]
    with pytest.raises(SnapshotError, match="Versões disponíveis: 1, 2"):
        restore_snapshot(store, "crate", 9, tmp_path / "x.blend")


def test_corrupted_store_blob_is_detected_before_restoring(tmp_path):
    source = _source(tmp_path)
    store = tmp_path / "snaps"
    created = create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"GOOD"))
    created.path.write_bytes(b"tampered")
    with pytest.raises(SnapshotError, match="não corresponde ao hash"):
        restore_snapshot(store, "crate", 1, tmp_path / "nao.blend")
    assert not (tmp_path / "nao.blend").exists()


def test_store_refuses_an_existing_corrupted_blob_instead_of_reusing_it(tmp_path):
    source = _source(tmp_path)
    store = tmp_path / "snaps"
    created = create_pre_export_snapshot(source, store, store=True, save_copy=_saver(b"DATA"))
    created.path.write_bytes(b"corrupt")
    with pytest.raises(SnapshotError, match="corrompido"):
        create_pre_export_snapshot(source, store, store=True, deduplicate=False, save_copy=_saver(b"DATA"))


def test_index_errors_are_actionable(tmp_path):
    store = tmp_path / "snaps"
    store.mkdir()
    (store / "crate.snapshots.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SnapshotError, match="ilegível"):
        load_snapshot_index(store, "crate")
    (store / "crate.snapshots.json").write_text(json.dumps({"format": "outro"}), encoding="utf-8")
    with pytest.raises(SnapshotError, match="não é o índice"):
        load_snapshot_index(store, "crate")
    (store / "crate.snapshots.json").write_text(json.dumps({
        "format": "catalog-anchor.snapshot-index", "version": 1, "stem": "crate", "versions": [{"number": 1, "sha256": "x"}],
    }), encoding="utf-8")
    with pytest.raises(SnapshotError, match="Hash inválido"):
        list_snapshot_versions(store, "crate")


def test_invalid_mode_missing_source_and_unsaved_scene_are_refused(tmp_path):
    source = _source(tmp_path)
    with pytest.raises(SnapshotError, match="Modo de snapshot 'mensal' inválido"):
        create_pre_export_snapshot(source, mode="mensal", save_copy=_saver(b"x"))
    with pytest.raises(SnapshotError, match="ainda não foi salvo"):
        create_pre_export_snapshot("")
    with pytest.raises(SnapshotError, match="não encontrado"):
        create_pre_export_snapshot(tmp_path / "inexistente.blend")


def test_manifest_fields_describe_both_layouts(tmp_path):
    source = _source(tmp_path)
    plain = create_pre_export_snapshot(source, save_copy=_saver(b"P"))
    block = plain.manifest_fields()["pre_export_snapshot"]
    assert block == {"path": "crate_v001.blend", "sha256": plain.sha256, "size_bytes": 1, "reused": False, "layout": "files"}
    stored = create_pre_export_snapshot(source, tmp_path / "s", store=True, save_copy=_saver(b"Q"))
    fields = stored.manifest_fields()["pre_export_snapshot"]
    assert fields["layout"] == "store" and fields["version"] == 1
    assert fields["path"] == f"store/{stored.sha256}.blend" and fields["index"] == "crate.snapshots.json"
