"""Exportador glTF/GLB via Blender com validação estrutural defensiva.

A validação local é um preflight, não substitui o Khronos glTF Validator.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes, urlsplit

from ..core.results import ExportArtifact


class ExportError(RuntimeError):
    """Falha explícita na exportação ou validação glTF."""


#: Teto do documento JSON (chunk JSON de um GLB ou arquivo ``.gltf``): protege contra arquivos hostis que
#: fariam o validador carregar gigabytes na memória. Buffers binários nunca são carregados.
MAX_JSON_BYTES = 256 * 1024 * 1024


def _reject_constant(value: str) -> Any:
    raise ValueError(f"constante não permitida em JSON glTF: {value}")


def _parse_json(raw: bytes | str, what: str) -> Any:
    """``json.loads`` estrito (sem ``NaN``/``Infinity``) com erros mapeados para :class:`ExportError`."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        return json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # JSONDecodeError é ValueError
        raise ExportError(f"{what} inválido: {exc}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _decode_data_uri(uri: str) -> bytes:
    header, separator, payload = uri.partition(",")
    if not separator or not header.lower().startswith("data:"):
        raise ExportError("Data URI glTF malformada.")
    try:
        if header.lower().endswith(";base64"):
            return base64.b64decode(payload, validate=True)
        return unquote_to_bytes(payload)
    except (ValueError, binascii.Error) as exc:
        raise ExportError("Data URI glTF possui conteúdo inválido.") from exc


def _external_resource(uri: str, root: Path) -> tuple[Path, bytes | None]:
    parsed = urlsplit(uri)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ExportError(f"URI externa não portátil ou não suportada no pacote glTF: {uri}")
    if not parsed.path:
        raise ExportError(f"URI de recurso glTF vazia: {uri}")
    try:
        decoded = unquote_to_bytes(parsed.path).decode("utf-8", errors="strict")
        if "\x00" in decoded:
            raise ValueError("byte nulo")
        candidate = (root / decoded).resolve()
    except (UnicodeDecodeError, ValueError, OSError, RuntimeError) as exc:  # %00, UTF-8 inválido, laço de symlink
        raise ExportError(f"URI de recurso glTF inválida: {uri!r}") from exc
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ExportError(f"URI externa escapa da pasta de exportação: {uri}") from exc
    try:
        found = candidate.is_file()
    except OSError:
        found = False
    if not found:
        raise ExportError(f"Recurso referenciado pelo glTF não encontrado: {uri}")
    return candidate, None


def _read_glb(path: Path) -> tuple[dict[str, Any], int | None]:
    actual_size = path.stat().st_size
    if actual_size < 20:
        raise ExportError("GLB muito pequeno para conter cabeçalho e chunk JSON.")
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"glTF":
            raise ExportError("Cabeçalho GLB inválido: magic 'glTF' não encontrado.")
        version = int.from_bytes(header[4:8], "little")
        declared_length = int.from_bytes(header[8:12], "little")
        if version != 2 or declared_length != actual_size:
            raise ExportError(f"Cabeçalho GLB inconsistente (version={version}, declared={declared_length}, actual={actual_size}).")

        document: dict[str, Any] | None = None
        binary_length: int | None = None
        chunk_index = 0
        bytes_read = 12
        while bytes_read < declared_length:
            chunk_header = stream.read(8)
            if len(chunk_header) != 8:
                raise ExportError("Cabeçalho de chunk GLB incompleto.")
            chunk_length = int.from_bytes(chunk_header[:4], "little")
            chunk_type = chunk_header[4:8]
            bytes_read += 8
            if chunk_length % 4 != 0 or bytes_read + chunk_length > declared_length:
                raise ExportError("Tamanho/alinhamento de chunk GLB inválido.")
            if chunk_index == 0:
                if chunk_type != b"JSON":
                    raise ExportError("O primeiro chunk GLB deve ser JSON.")
                if chunk_length > MAX_JSON_BYTES:
                    raise ExportError(f"Chunk JSON do GLB com {chunk_length} bytes excede o limite de {MAX_JSON_BYTES}.")
                chunk_data = stream.read(chunk_length)
                if len(chunk_data) != chunk_length:
                    raise ExportError("Chunk GLB truncado.")
                value = _parse_json(chunk_data.rstrip(b"\x00 \t\r\n"), "Chunk JSON principal do GLB")
                if not isinstance(value, dict):
                    raise ExportError("Documento JSON GLB deve ser um objeto.")
                document = value
            else:
                # Chunks binários/de extensão nunca são lidos: só os limites são conferidos (``seek``), pois um
                # BIN declarado com gigabytes não deve ser carregado na memória apenas para validar a estrutura.
                if chunk_type == b"BIN\x00":
                    if binary_length is not None:
                        raise ExportError("GLB possui mais de um chunk BIN.")
                    binary_length = chunk_length
                stream.seek(chunk_length, os.SEEK_CUR)
            bytes_read += chunk_length
            chunk_index += 1

        if bytes_read != declared_length or document is None:
            raise ExportError("Estrutura de chunks GLB inconsistente ou sem JSON.")
    return document, binary_length


def _read_gltf(path: Path) -> tuple[dict[str, Any], int | None]:
    try:
        size = path.stat().st_size
        if size > MAX_JSON_BYTES:
            raise ExportError(f"Arquivo .gltf com {size} bytes excede o limite de {MAX_JSON_BYTES}.")
        with path.open("rb") as stream:  # leitura limitada: o arquivo pode crescer depois do ``stat``
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise ExportError(f"Arquivo .gltf excede o limite de {MAX_JSON_BYTES} bytes.")
    except OSError as exc:
        raise ExportError(f"Não foi possível ler o arquivo .gltf: {exc.strerror or exc}") from exc
    document = _parse_json(raw, "Arquivo .gltf (JSON)")
    if not isinstance(document, dict):
        raise ExportError("Documento glTF deve ser um objeto JSON.")
    return document, None


def _index(value: Any, length: int, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value >= length:
        raise ExportError(f"Índice inválido em {label}: {value!r} (tamanho={length}).")
    return value


def validate_gltf_file(path: str | Path) -> tuple[Path, ...]:
    """Valida glTF 2.0, buffers e recursos relativos; retorna dependências.

    Para conformidade integral do padrão, execute também o Khronos glTF
    Validator (`tools/validate_gltf.py`).
    """
    output = Path(path).expanduser().resolve()
    if not output.is_file() or output.stat().st_size < 20:
        raise ExportError(f"Arquivo glTF/GLB ausente ou pequeno demais: {output}")

    try:
        if output.suffix.lower() == ".glb":
            document, binary_length = _read_glb(output)
        elif output.suffix.lower() == ".gltf":
            document, binary_length = _read_gltf(output)
        else:
            raise ExportError(f"Extensão não reconhecida para glTF: {output.suffix}")
    except OSError as exc:
        raise ExportError(f"Não foi possível ler '{output.name}': {exc.strerror or exc}") from exc

    asset = document.get("asset")
    if not isinstance(asset, dict) or str(asset.get("version", "")) != "2.0":
        raise ExportError("Documento não declara asset.version = '2.0'.")

    root = output.parent.resolve()
    auxiliary: set[Path] = set()
    buffers = document.get("buffers", [])
    if not isinstance(buffers, list):
        raise ExportError("'buffers' deve ser uma lista.")
    buffer_lengths: list[int] = []
    validated_uris: set[int] = set()  # ``id`` dos objetos cujo data URI já foi decodificado (evita decodificar duas vezes)
    for index, buffer in enumerate(buffers):
        if not isinstance(buffer, dict):
            raise ExportError(f"buffers[{index}] deve ser um objeto.")
        validated_uris.add(id(buffer))
        length = buffer.get("byteLength")
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise ExportError(f"buffers[{index}].byteLength inválido.")
        uri = buffer.get("uri")
        if uri is None:
            if output.suffix.lower() != ".glb" or index != 0 or binary_length is None:
                raise ExportError(f"buffers[{index}] sem URI requer chunk BIN GLB correspondente.")
            if binary_length < length:
                raise ExportError(f"Chunk BIN possui {binary_length} bytes, mas o buffer declara {length}.")
            buffer_lengths.append(binary_length)
        elif not isinstance(uri, str):
            raise ExportError(f"buffers[{index}].uri deve ser string.")
        elif uri.startswith("data:"):
            data = _decode_data_uri(uri)
            if len(data) < length:
                raise ExportError(f"Data URI de buffers[{index}] é menor que byteLength.")
            buffer_lengths.append(len(data))
        else:
            resource, _ = _external_resource(uri, root)
            if resource.stat().st_size < length:
                raise ExportError(f"Recurso '{uri}' é menor que buffers[{index}].byteLength.")
            auxiliary.add(resource)
            buffer_lengths.append(resource.stat().st_size)

    buffer_views = document.get("bufferViews", [])
    if not isinstance(buffer_views, list):
        raise ExportError("'bufferViews' deve ser uma lista.")
    for index, view in enumerate(buffer_views):
        if not isinstance(view, dict):
            raise ExportError(f"bufferViews[{index}] deve ser um objeto.")
        buffer_index = _index(view.get("buffer"), len(buffer_lengths), f"bufferViews[{index}].buffer")
        offset = view.get("byteOffset", 0)
        length = view.get("byteLength")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ExportError(f"bufferViews[{index}].byteOffset inválido.")
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise ExportError(f"bufferViews[{index}].byteLength inválido.")
        if offset + length > buffer_lengths[buffer_index]:
            raise ExportError(f"bufferViews[{index}] ultrapassa o buffer de origem.")

    images = document.get("images", [])
    if not isinstance(images, list):
        raise ExportError("'images' deve ser uma lista.")
    for index, image in enumerate(images):
        if not isinstance(image, dict):
            raise ExportError(f"images[{index}] deve ser um objeto.")
        validated_uris.add(id(image))
        uri = image.get("uri")
        view = image.get("bufferView")
        if uri is None and view is None:
            raise ExportError(f"images[{index}] precisa de uri ou bufferView.")
        if uri is not None:
            if not isinstance(uri, str):
                raise ExportError(f"images[{index}].uri deve ser string.")
            if uri.startswith("data:"):
                _decode_data_uri(uri)
            else:
                resource, _ = _external_resource(uri, root)
                auxiliary.add(resource)
        if view is not None:
            _index(view, len(buffer_views), f"images[{index}].bufferView")

    accessors = document.get("accessors", [])
    if not isinstance(accessors, list):
        raise ExportError("'accessors' deve ser uma lista.")
    for index, accessor in enumerate(accessors):
        if not isinstance(accessor, dict):
            raise ExportError(f"accessors[{index}] deve ser um objeto.")
        if "bufferView" in accessor:
            _index(accessor["bufferView"], len(buffer_views), f"accessors[{index}].bufferView")
        if not isinstance(accessor.get("count"), int) or isinstance(accessor["count"], bool) or accessor["count"] < 0:
            raise ExportError(f"accessors[{index}].count inválido.")
        if accessor.get("type") not in {"SCALAR", "VEC2", "VEC3", "VEC4", "MAT2", "MAT3", "MAT4"}:
            raise ExportError(f"accessors[{index}].type inválido.")
        if accessor.get("componentType") not in {5120, 5121, 5122, 5123, 5125, 5126}:
            raise ExportError(f"accessors[{index}].componentType inválido.")

    # Verifica URIs que outras propriedades glTF podem introduzir, sem duplicar arquivos.
    # Iterativo: um documento aninhado ao limite do parser não pode estourar a pilha do Python.
    pending: list[Any] = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            uri_value = value.get("uri")
            if isinstance(uri_value, str) and uri_value.startswith("data:") and id(value) not in validated_uris:
                _decode_data_uri(uri_value)
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return tuple(sorted(auxiliary))


def _resolve_operator(bpy_module: Any) -> Any | None:
    """``bpy.ops.export_scene.gltf``, ou ``None`` quando o add-on oficial de glTF está desabilitado.

    No ``bpy`` real ``getattr(bpy.ops.export_scene, "gltf", None)`` nunca é ``None`` (devolve um invólucro que só
    falha, com ``could not be found``, ao ser chamado); por isso a presença é conferida em ``dir()``.
    """
    submodule = getattr(bpy_module.ops, "export_scene", None)
    if submodule is None or "gltf" not in dir(submodule):
        return None
    return getattr(submodule, "gltf", None)


def export_gltf(
    filepath: str | Path,
    *,
    selected_only: bool = True,
    export_format: str | None = None,
    bpy_module: Any | None = None,
    operator_options: dict[str, Any] | None = None,
    export_animations: bool = False,
) -> ExportArtifact:
    """Executa o exportador oficial e exige FINISHED + validação local."""
    path = Path(filepath).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fmt = (export_format or ("GLB" if path.suffix.lower() == ".glb" else "GLTF_SEPARATE")).upper()
    if fmt not in {"GLB", "GLTF_SEPARATE"}:
        raise ValueError(f"Formato glTF não suportado: {fmt}")
    if (fmt == "GLB" and path.suffix.lower() != ".glb") or (fmt == "GLTF_SEPARATE" and path.suffix.lower() != ".gltf"):
        raise ValueError(f"A extensão do caminho ({path.suffix}) não corresponde a {fmt}.")
    if bpy_module is None:
        try:
            import bpy as bpy_module  # type: ignore[no-redef]
        except ImportError as exc:
            raise ExportError("Exportação glTF real exige execução dentro do Blender (bpy indisponível).") from exc

    operator = _resolve_operator(bpy_module)
    if operator is None:
        raise ExportError(
            "Exportador glTF indisponível nesta instalação do Blender. "
            "Habilite/instale a extensão oficial de importação/exportação glTF da sua versão."
        )

    options: dict[str, Any] = {
        "filepath": str(path),
        "export_format": fmt,
        "use_selection": bool(selected_only),
        "export_yup": True,
        "export_animations": bool(export_animations),
        "export_cameras": False,
        "export_lights": False,
        "export_extras": True,
        "export_materials": "EXPORT",
    }
    options.update(operator_options or {})
    try:
        status = operator(**options)
    except Exception as exc:
        raise ExportError(f"Operador glTF lançou exceção: {exc}") from exc
    if not isinstance(status, (set, frozenset, list, tuple)) or "FINISHED" not in status:
        raise ExportError(f"Operador glTF não concluiu a exportação; status={status!r}.")

    auxiliary = validate_gltf_file(path)
    return ExportArtifact(
        path=str(path),
        format="glb" if fmt == "GLB" else "gltf",
        size_bytes=path.stat().st_size,
        sha256=_sha256(path),
        auxiliary_files=tuple(str(item) for item in auxiliary),
        exporter="bpy.ops.export_scene.gltf",
    )
