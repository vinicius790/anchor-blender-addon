"""Testes dos invariantes locais para glTF separado e caminhos de recursos."""

import json
from pathlib import Path

import pytest

from catalog_anchor.exporters.gltf import ExportError, validate_gltf_file


def _write_gltf(path: Path, *, buffers=None, buffer_views=None, images=None, accessors=None):
    document = {
        "asset": {"version": "2.0", "generator": "Catalog Anchor host fixture"},
        "buffers": buffers or [],
        "bufferViews": buffer_views or [],
        "images": images or [],
        "accessors": accessors or [],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_gltf_accepts_data_buffer_and_collects_relative_images(tmp_path):
    textures = tmp_path / "textures"
    textures.mkdir()
    image = textures / "albedo.png"
    image.write_bytes(b"fixture-image-bytes")
    path = _write_gltf(
        tmp_path / "asset.gltf",
        buffers=[{"uri": "data:application/octet-stream;base64,QUJD", "byteLength": 3}],
        buffer_views=[{"buffer": 0, "byteOffset": 0, "byteLength": 3}],
        images=[{"uri": "textures/albedo.png"}],
        accessors=[{"bufferView": 0, "componentType": 5121, "count": 3, "type": "SCALAR"}],
    )
    assert validate_gltf_file(path) == (image.resolve(),)


def test_gltf_rejects_external_path_traversal(tmp_path):
    path = _write_gltf(tmp_path / "asset.gltf", images=[{"uri": "../../outside.png"}])
    with pytest.raises(ExportError, match="escapa da pasta"):
        validate_gltf_file(path)


def test_gltf_rejects_buffer_view_outside_source_buffer(tmp_path):
    path = _write_gltf(
        tmp_path / "asset.gltf",
        buffers=[{"uri": "data:application/octet-stream;base64,QUJD", "byteLength": 3}],
        buffer_views=[{"buffer": 0, "byteOffset": 2, "byteLength": 2}],
    )
    with pytest.raises(ExportError, match="ultrapassa o buffer"):
        validate_gltf_file(path)


def test_gltf_rejects_missing_external_resource(tmp_path):
    path = _write_gltf(tmp_path / "asset.gltf", images=[{"uri": "textures/not-found.png"}])
    with pytest.raises(ExportError, match="não encontrado"):
        validate_gltf_file(path)


# --------------------------------------------------------------------------- robustez contra entrada hostil


def _glb(path: Path, json_document: bytes, *, bin_declared: int = 0, bin_payload: bytes = b"") -> Path:
    """GLB mínimo; ``bin_declared`` > ``len(bin_payload)`` não é gravado (usa arquivo esparso/truncado de propósito)."""
    json_chunk = json_document + b" " * (-len(json_document) % 4)
    body = len(json_chunk).to_bytes(4, "little") + b"JSON" + json_chunk
    if bin_declared:
        body += bin_declared.to_bytes(4, "little") + b"BIN\x00" + bin_payload
    path.write_bytes(b"glTF" + (2).to_bytes(4, "little") + (12 + len(body)).to_bytes(4, "little") + body)
    return path


def test_gltf_hostile_uris_become_export_errors(tmp_path):
    for uri in ("textures/%ff.png", "textures/a%00b.png"):
        path = _write_gltf(tmp_path / "asset.gltf", images=[{"uri": uri}])
        with pytest.raises(ExportError, match="inválida"):
            validate_gltf_file(path)


def test_gltf_non_list_accessors_and_nan_are_export_errors(tmp_path):
    path = tmp_path / "asset.gltf"
    path.write_text(json.dumps({"asset": {"version": "2.0"}, "accessors": 5}), encoding="utf-8")
    with pytest.raises(ExportError, match="accessors"):
        validate_gltf_file(path)
    path.write_text('{"asset": {"version": "2.0"}, "extras": NaN}', encoding="utf-8")
    with pytest.raises(ExportError, match="inválido"):
        validate_gltf_file(path)


def test_gltf_deeply_nested_document_is_an_export_error(tmp_path):
    path = tmp_path / "asset.gltf"
    path.write_text('{"asset": {"version": "2.0"}, "extras": ' + "[" * 100_000 + "]" * 100_000 + "}", encoding="utf-8")
    with pytest.raises(ExportError):
        validate_gltf_file(path)


def test_glb_json_chunk_over_limit_is_rejected_without_reading_it(tmp_path, monkeypatch):
    import catalog_anchor.exporters.gltf as gltf_module

    monkeypatch.setattr(gltf_module, "MAX_JSON_BYTES", 64)
    path = _glb(tmp_path / "big.glb", json.dumps({"asset": {"version": "2.0"}, "extras": "x" * 200}).encode("utf-8"))
    with pytest.raises(ExportError, match="excede o limite"):
        validate_gltf_file(path)


def test_glb_bin_chunk_is_skipped_not_loaded(tmp_path, monkeypatch):
    """O chunk BIN só tem o tamanho conferido; ler gigabytes de BIN para validar a estrutura esgotaria a memória."""
    document = json.dumps({"asset": {"version": "2.0"}, "buffers": [{"byteLength": 8}]}).encode("utf-8")
    path = _glb(tmp_path / "ok.glb", document, bin_declared=8, bin_payload=b"\x00" * 8)
    reads: list[int] = []
    real_open = Path.open

    def tracking_open(self, *args, **kwargs):
        stream = real_open(self, *args, **kwargs)
        if self == path and "b" in (args[0] if args else kwargs.get("mode", "r")):
            original = stream.read

            class Spy:
                def __getattr__(self, name):
                    return getattr(stream, name)

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return stream.__exit__(*exc)

                def read(self, size=-1):
                    reads.append(size)
                    return original(size)

            return Spy()
        return stream

    monkeypatch.setattr(Path, "open", tracking_open)
    assert validate_gltf_file(path) == ()
    # cabeçalho (12) + cabeçalho de chunk JSON (8) + JSON + cabeçalho de chunk BIN (8); nunca o payload BIN (8 bytes)
    assert max(reads) == len(document) + (-len(document) % 4)
    assert reads.count(8) == 2
