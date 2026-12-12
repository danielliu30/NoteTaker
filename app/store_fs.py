"""Filesystem blob backend — the default. See app/store.py for the
interface contract; chunk codec and sizing live there too."""

import os
import shutil
import uuid
from pathlib import Path

from app import store


def stage_blob(note_id: str, version: int, data: bytes) -> Path:
    # Write chunks into a UNIQUE temp dir. The caller publishes via
    # publish_blob only after winning the version CAS — this is what makes
    # writes safe across processes: _WRITE_LOCK only serializes threads in
    # one process, but two workers can race the same v{n}. With unique
    # staging dirs, a CAS loser simply discards its tmp and can never
    # clobber the winner's published v{n}.
    final = store.version_dir(note_id, version)
    tmp = final.parent / f".{final.name}.tmp-{uuid.uuid4().hex}"
    tmp.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(data), store.CHUNK_SIZE):
        name = store._chunk_name(i // store.CHUNK_SIZE)
        chunk_tmp = tmp / (name + ".tmp")
        chunk_tmp.write_bytes(
            store._encode_chunk(data[i : i + store.CHUNK_SIZE])
        )
        os.replace(chunk_tmp, tmp / name)
    return tmp


def publish_blob(tmp: Path, note_id: str, version: int) -> str:
    # Swap the staged dir into v{n}. Only ever called by the process that
    # won the CAS, so no two writers race this rename. rmtree first keeps
    # rewritten versions free of stale chunk files (reassembly reads every
    # c*.bin). The row references v{n} only after the subsequent commit,
    # and the dir already exists by then — readers never see a gap.
    final = store.version_dir(note_id, version)
    shutil.rmtree(final, ignore_errors=True)
    os.replace(tmp, final)
    return store.blob_ref(note_id, version)


def discard_blob(tmp: Path) -> None:
    shutil.rmtree(tmp, ignore_errors=True)


def write_blob(note_id: str, version: int, data: bytes) -> str:
    # Convenience for callers with no CAS to lose (note creation — the
    # note_id is a fresh uuid, so v1 can't collide).
    return publish_blob(stage_blob(note_id, version, data), note_id, version)


def read_blob_ref(ref: str) -> bytes:
    d = store.BLOB_DIR / ref
    parts = [
        store._decode_chunk(p.read_bytes())
        for p in sorted(d.iterdir(), key=lambda p: p.name)
        if store._CHUNK_RE.fullmatch(p.name)
    ]
    return b"".join(parts)


def read_blob_range(ref: str, offset: int, length: int) -> bytes:
    # MVP: reassemble then slice. Chunk-aware range reads (seek only the
    # overlapping chunks) are a straightforward optimization if profiling
    # ever demands it.
    return read_blob_ref(ref)[offset : offset + length]


def delete_blobs(note_id: str) -> None:
    shutil.rmtree(store.BLOB_DIR / note_id, ignore_errors=True)


def list_versions(note_id: str) -> list[int]:
    d = store.BLOB_DIR / note_id
    if not d.is_dir():
        return []
    return sorted(
        int(m.group(1))
        for p in d.iterdir()
        if p.is_dir() and (m := store._VERSION_RE.fullmatch(p.name))
    )
