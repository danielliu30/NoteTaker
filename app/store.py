import os
import re
import shutil
from pathlib import Path

import zstandard

BLOB_DIR = Path(os.environ.get("BLUESATAQ_DATA_DIR", "data")) / "blobs"

# Content is stored as fixed-size chunk files so large notes never require
# loading/splitting logic in callers — write_blob chunks automatically and
# read_blob_ref reassembles transparently.
CHUNK_SIZE = 64 * 1024

_VERSION_RE = re.compile(r"v(\d+)")
_CHUNK_RE = re.compile(r"c(\d+)\.bin")


def version_dir(note_id: str, version: int) -> Path:
    return BLOB_DIR / note_id / f"v{version}"


def blob_ref(note_id: str, version: int) -> str:
    # Path relative to BLOB_DIR, stored on the note row. The row's blob_ref —
    # not the version number — is the source of truth for where content lives,
    # because metadata-only updates (e.g. title) bump version without a new blob.
    return f"{note_id}/v{version}"


def _chunk_name(index: int) -> str:
    return f"c{index:06d}.bin"


# zstd chosen over zlib: better ratio AND faster on both axes. One-shot
# compress() embeds the content size, so decompress() needs no parameters.
_COMPRESSOR = zstandard.ZstdCompressor()
_DECOMPRESSOR = zstandard.ZstdDecompressor()


def _encode_chunk(chunk: bytes) -> bytes:
    # First byte is a codec flag: 0x01 = zstd, 0x00 = stored raw. Raw is
    # chosen when compression doesn't shrink the chunk (e.g. already-
    # compressed uploads like jpg/mp4/zip), so we never pay expansion.
    comp = _COMPRESSOR.compress(chunk)
    if len(comp) < len(chunk):
        return b"\x01" + comp
    return b"\x00" + chunk


def _decode_chunk(buf: bytes) -> bytes:
    if not buf:
        return b""
    return _DECOMPRESSOR.decompress(buf[1:]) if buf[0] == 1 else buf[1:]


def write_blob(note_id: str, version: int, data: bytes) -> str:
    # Chunks are staged in a temp dir and swapped into place only when
    # complete. This prevents two collision classes:
    #  - a reader seeing a partially-written chunk set, and
    #  - a rewritten v{n} leaving stale chunk files behind (reassembly
    #    reads every c*.bin, so leftovers would corrupt the content).
    # The swap is safe because the row only references v{n} after the CAS
    # update commits — nothing reads this dir before then.
    final = version_dir(note_id, version)
    tmp = final.parent / f".{final.name}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(data), CHUNK_SIZE):
        name = _chunk_name(i // CHUNK_SIZE)
        chunk_tmp = tmp / (name + ".tmp")
        chunk_tmp.write_bytes(_encode_chunk(data[i : i + CHUNK_SIZE]))
        os.replace(chunk_tmp, tmp / name)
    shutil.rmtree(final, ignore_errors=True)
    os.replace(tmp, final)
    return blob_ref(note_id, version)


def read_blob_ref(ref: str) -> bytes:
    d = BLOB_DIR / ref
    parts = [
        _decode_chunk(p.read_bytes())
        for p in sorted(d.iterdir(), key=lambda p: p.name)
        if _CHUNK_RE.fullmatch(p.name)
    ]
    return b"".join(parts)


def read_blob_range(ref: str, offset: int, length: int) -> bytes:
    # MVP: reassemble then slice. Chunk-aware range reads (seek only the
    # overlapping chunks) are a straightforward optimization if profiling
    # ever demands it.
    return read_blob_ref(ref)[offset : offset + length]


def delete_blobs(note_id: str) -> None:
    shutil.rmtree(BLOB_DIR / note_id, ignore_errors=True)


def list_versions(note_id: str) -> list[int]:
    d = BLOB_DIR / note_id
    if not d.is_dir():
        return []
    return sorted(
        int(m.group(1))
        for p in d.iterdir()
        if p.is_dir() and (m := _VERSION_RE.fullmatch(p.name))
    )
