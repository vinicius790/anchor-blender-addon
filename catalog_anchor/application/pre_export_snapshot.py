"""P4-5: snapshot/versão pré-export do ``.blend`` com hash, em arquivos ``_vNNN``/timestamp ou em store deduplicado.

Opt-in: nada é gravado sem pedido explícito (painel, operadores, CLI ``--pre-export-snapshot`` ou chamada direta).

Dois layouts, ambos com SHA-256 no retorno e no manifesto:

* ``store=False`` (padrão): ``<pasta>/<stem>_vNNN.blend`` ou ``<pasta>/<stem>_AAAAMMDD-HHMMSS.blend``. Dedup
  só evita criar uma versão nova quando o conteúdo é idêntico ao da versão mais recente.
* ``store=True``: blobs endereçados por conteúdo em ``<pasta>/store/<sha256>.blend`` (gravados uma única vez,
  mesmo que várias versões tenham o mesmo conteúdo) e um índice ``<pasta>/<stem>.snapshots.json`` com o
  histórico de versões. :func:`restore_snapshot` devolve qualquer versão verificando o hash.

Sem ``bpy``: o estado atual da cena é gravado pelo chamador através de ``save_copy``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

MODE_VERSION = "version"
MODE_TIMESTAMP = "timestamp"
MODES = (MODE_VERSION, MODE_TIMESTAMP)
STORE_DIRECTORY = "store"
INDEX_FORMAT = "catalog-anchor.snapshot-index"
INDEX_VERSION = 1
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1 << 20


class SnapshotError(OSError):
    """Falha acionável ao criar, ler ou restaurar um snapshot."""


@dataclass(frozen=True)
class SnapshotInfo:
    """Snapshot criado (ou reutilizado por deduplicação).

    Attributes:
        path: Arquivo ``.blend`` da versão (no store, o blob endereçado por conteúdo).
        sha256: Hash SHA-256 do conteúdo.
        size_bytes: Tamanho em bytes.
        reused: ``True`` quando nenhuma versão nova foi criada (conteúdo idêntico ao da versão mais recente).
        version: Número da versão no índice (somente no modo store).
        index_path: Índice JSON do histórico (somente no modo store).
        store: Indica o layout endereçado por conteúdo.
    """

    path: Path
    sha256: str
    size_bytes: int
    reused: bool = False
    version: int | None = None
    index_path: Path | None = None
    store: bool = False

    def manifest_fields(self) -> dict[str, Any]:
        """Campos serializáveis para o bloco ``artifacts.pre_export_snapshot`` do manifesto."""
        fields: dict[str, Any] = {
            "path": self.path.name,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "reused": self.reused,
            "layout": "store" if self.store else "files",
        }
        if self.store:
            fields["version"] = self.version
            fields["index"] = self.index_path.name if self.index_path else None
            fields["path"] = f"{STORE_DIRECTORY}/{self.path.name}"
        return {"pre_export_snapshot": fields}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _now_utc(now: Callable[[], datetime] | None) -> datetime:
    value = now() if now else datetime.now(timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _index_path(folder: Path, stem: str) -> Path:
    return folder / f"{stem}.snapshots.json"


def load_snapshot_index(snapshot_dir: str | Path, stem: str) -> dict[str, Any]:
    """Lê o índice de versões do store; devolve um índice vazio quando ainda não existe.

    Raises:
        SnapshotError: Índice corrompido, de outro formato ou de outro stem.
    """
    path = _index_path(Path(snapshot_dir).expanduser(), stem)
    empty: dict[str, Any] = {"format": INDEX_FORMAT, "version": INDEX_VERSION, "stem": stem, "versions": []}
    if not path.is_file():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"Índice de snapshots ilegível em '{path}': {exc}. Restaure ou apague o arquivo.") from exc
    if not isinstance(data, dict) or data.get("format") != INDEX_FORMAT or data.get("stem") != stem:
        raise SnapshotError(f"'{path.name}' não é o índice de snapshots de '{stem}'.")
    if not isinstance(data.get("versions"), list):
        raise SnapshotError(f"Índice de snapshots inválido em '{path}': 'versions' deve ser uma lista.")
    return data


def _validated_entry(entry: Any, path: Path) -> dict[str, Any]:
    if not isinstance(entry, dict) or not isinstance(entry.get("number"), int) or isinstance(entry.get("number"), bool):
        raise SnapshotError(f"Entrada de versão inválida no índice '{path}'.")
    if not isinstance(entry.get("sha256"), str) or not _SHA256_RE.fullmatch(entry["sha256"]):
        raise SnapshotError(f"Hash inválido na versão {entry.get('number')} de '{path}'.")
    return entry


def list_snapshot_versions(snapshot_dir: str | Path, stem: str) -> list[dict[str, Any]]:
    """Versões registradas no store, em ordem crescente de número.

    Raises:
        SnapshotError: Índice inválido.
    """
    index = load_snapshot_index(snapshot_dir, stem)
    path = _index_path(Path(snapshot_dir).expanduser(), stem)
    versions = [_validated_entry(entry, path) for entry in index["versions"]]
    return sorted(versions, key=lambda entry: entry["number"])


def restore_snapshot(snapshot_dir: str | Path, stem: str, version: int, destination: str | Path) -> Path:
    """Copia a versão ``version`` do store para ``destination``, verificando o SHA-256 antes.

    Raises:
        SnapshotError: Versão inexistente, blob ausente ou com conteúdo diferente do registrado.
    """
    folder = Path(snapshot_dir).expanduser()
    entries = {entry["number"]: entry for entry in list_snapshot_versions(folder, stem)}
    if version not in entries:
        known = ", ".join(str(number) for number in sorted(entries)) or "nenhuma"
        raise SnapshotError(f"Versão {version} não existe para '{stem}'. Versões disponíveis: {known}.")
    blob = folder / STORE_DIRECTORY / f"{entries[version]['sha256']}.blend"
    if not blob.is_file():
        raise SnapshotError(f"Blob do snapshot ausente: '{blob}'. O store foi alterado manualmente?")
    if _sha256(blob) != entries[version]["sha256"]:
        raise SnapshotError(f"O blob '{blob.name}' não corresponde ao hash registrado; não será restaurado.")
    target = Path(destination).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(blob, target)
    return target


def _next_store_version(versions: list[dict[str, Any]]) -> int:
    return (max((entry["number"] for entry in versions), default=0)) + 1


def _create_store_snapshot(
    source: Path,
    folder: Path,
    stem: str,
    *,
    mode: str,
    deduplicate: bool,
    save_copy: Callable[[Path], None] | None,
    now: Callable[[], datetime] | None,
) -> SnapshotInfo:
    store_dir = folder / STORE_DIRECTORY
    store_dir.mkdir(parents=True, exist_ok=True)
    index_path = _index_path(folder, stem)
    index = load_snapshot_index(folder, stem)
    versions = [_validated_entry(entry, index_path) for entry in index["versions"]]
    staging: Path | None = None
    try:
        handle, staging_name = tempfile.mkstemp(prefix=".snapshot-", suffix=".tmp", dir=folder)
        os.close(handle)
        staging = Path(staging_name)
        if save_copy is not None:
            save_copy(staging)
        else:
            shutil.copy2(source, staging)
        if not staging.is_file() or staging.stat().st_size == 0:
            raise SnapshotError(f"A cópia do snapshot não foi gerada em '{staging}'.")
        digest = _sha256(staging)
        size = staging.stat().st_size
        blob = store_dir / f"{digest}.blend"
        if versions and deduplicate and versions[-1]["sha256"] == digest:
            latest = versions[-1]
            return SnapshotInfo(blob, digest, size, reused=True, version=latest["number"], index_path=index_path, store=True)
        if blob.exists():
            if _sha256(blob) != digest:
                raise SnapshotError(f"O blob '{blob.name}' existente está corrompido; remova-o e repita o snapshot.")
            staging.unlink(missing_ok=True)
        else:
            staging.replace(blob)
        staging = None
        number = _next_store_version(versions)
        label = f"v{number:03d}" if mode == MODE_VERSION else _now_utc(now).strftime("%Y%m%d-%H%M%S")
        versions.append({
            "number": number,
            "label": label,
            "sha256": digest,
            "size_bytes": size,
            "created_utc": _now_utc(now).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        document = {"format": INDEX_FORMAT, "version": INDEX_VERSION, "stem": stem, "versions": versions}
        _atomic_write_text(index_path, json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        return SnapshotInfo(blob, digest, size, version=number, index_path=index_path, store=True)
    except OSError as exc:
        if isinstance(exc, SnapshotError):
            raise
        raise SnapshotError(f"Não foi possível criar o snapshot no store '{store_dir}': {exc.strerror or exc}.") from exc
    finally:
        if staging is not None:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass


def create_pre_export_snapshot(
    blend_path: str | Path,
    snapshot_dir: str | Path | None = None,
    *,
    mode: str = MODE_VERSION,
    deduplicate: bool = True,
    save_copy: Callable[[Path], None] | None = None,
    now: Callable[[], datetime] | None = None,
    store: bool = False,
) -> SnapshotInfo:
    """Cria o snapshot pré-export do ``.blend``.

    Args:
        blend_path: ``.blend`` de origem (define o nome e a pasta padrão ``<pasta>/_snapshots``).
        snapshot_dir: Pasta de destino.
        mode: ``"version"`` (``_vNNN``) ou ``"timestamp"`` (``_AAAAMMDD-HHMMSS``).
        deduplicate: Não cria versão nova quando o conteúdo é igual ao da versão mais recente.
        save_copy: Grava o estado atual da cena no caminho dado (ex.: ``save_as_mainfile(copy=True)``);
            sem ele copia o arquivo em disco.
        now: Relógio injetável (UTC).
        store: Usa o layout endereçado por conteúdo com índice (ver o módulo).

    Returns:
        :class:`SnapshotInfo` com o caminho, o hash e se a versão foi reutilizada.

    Raises:
        SnapshotError: Arquivo inexistente/não salvo, modo inválido ou falha de E/S.
    """
    if mode not in MODES:
        raise SnapshotError(f"Modo de snapshot '{mode}' inválido. Use '{MODE_VERSION}' ou '{MODE_TIMESTAMP}'.")
    if not str(blend_path):
        raise SnapshotError("O .blend ainda não foi salvo: salve o arquivo antes de criar o snapshot pré-export.")
    source = Path(blend_path).expanduser()
    if save_copy is None and not source.is_file():
        raise SnapshotError(f"Arquivo .blend não encontrado: '{source}'. Salve a cena antes do snapshot.")
    folder = Path(snapshot_dir).expanduser() if snapshot_dir else source.parent / "_snapshots"
    stem = source.stem
    if store:
        return _create_store_snapshot(source, folder, stem, mode=mode, deduplicate=deduplicate, save_copy=save_copy, now=now)
    staging: Path | None = None
    digest = ""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # Varredura por regex sobre os nomes reais: ``glob`` interpretaria ``[``, ``*`` e ``?`` do nome do
        # .blend como curingas, perderia as versões existentes e reiniciaria a numeração em ``_v001``
        # (sobrescrevendo o snapshot anterior).
        pattern = re.compile(rf"^{re.escape(stem)}_v(\d+)\.blend$")
        existing = sorted(
            (int(m.group(1)), p) for p in folder.iterdir() if p.is_file() and (m := pattern.match(p.name))
        )
        if mode == MODE_VERSION:
            target = folder / f"{stem}_v{(existing[-1][0] + 1 if existing else 1):03d}.blend"
        else:
            stamp = _now_utc(now).strftime("%Y%m%d-%H%M%S")
            target = folder / f"{stem}_{stamp}.blend"
            serial = 1
            while target.exists():  # dois snapshots no mesmo segundo não podem se sobrescrever
                serial += 1
                target = folder / f"{stem}_{stamp}-{serial}.blend"
        staging = target.with_name(f".{target.name}.tmp")
        if save_copy is not None:
            save_copy(staging)
        else:
            shutil.copy2(source, staging)
        if not staging.is_file():
            raise SnapshotError(f"A cópia do snapshot não foi gerada em '{staging}'.")
        digest = _sha256(staging)
        if deduplicate and mode == MODE_VERSION and existing and _sha256(existing[-1][1]) == digest:
            last = existing[-1][1]
            return SnapshotInfo(last, digest, last.stat().st_size, reused=True)
        if target.exists():  # outra instância criou a mesma versão durante a cópia
            raise SnapshotError(f"O snapshot '{target.name}' já existe; repita a operação para obter a próxima versão.")
        staging.replace(target)
        staging = None
    except OSError as exc:
        if isinstance(exc, SnapshotError):
            raise
        raise SnapshotError(f"Não foi possível criar o snapshot em '{folder}': {exc.strerror or exc}.") from exc
    finally:
        if staging is not None:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
    return SnapshotInfo(target, digest, target.stat().st_size)


__all__ = [
    "INDEX_FORMAT", "MODE_TIMESTAMP", "MODE_VERSION", "MODES", "STORE_DIRECTORY", "SnapshotError", "SnapshotInfo",
    "create_pre_export_snapshot", "list_snapshot_versions", "load_snapshot_index", "restore_snapshot",
]
