"""Blob storage interface — dispatches to a backend module.

BLUESATAQ_BLOB_BACKEND selects the implementation:
  fs  (default) — chunked files under data/blobs/  -> app/store_fs.py
  s3            — object storage (MinIO/S3)        -> app/store_s3.py

Both backends expose the same functions: stage_blob, publish_blob,
discard_blob, write_blob, read_blob_ref, read_blob_range, delete_blobs,
list_versions. Callers only see blob_ref strings ("{note_id}/v{n}"),
which are opaque — fs treats them as paths, s3 as key prefixes.
"""

import importlib
import os
import re
from pathlib import Path

import zstandard

BLOB_DIR = Path(os.environ.get("BLUESATAQ_DATA_DIR", "data")) / "blobs"

# Content is stored as fixed-size chunk files/objects so large notes never
# require loading/splitting logic in callers — write_blob chunks
# automatically and read_blob_ref reassembles transparently.
CHUNK_SIZE = 64 * 1024

_VERSION_RE = re.compile(r"v(\d+)")
_CHUNK_RE = re.compile(r"c(\d+)\.bin")


def _total_memory_bytes() -> int | None:
    # Best-effort physical RAM detection, stdlib only.
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        pass
    if os.name == "nt":
        try:
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemStatus()
            status.dwLength = ctypes.sizeof(_MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(
                ctypes.byref(status)
            ):
                return status.ullTotalPhys
        except Exception:
            pass
    return None


def _default_max_note_bytes() -> int:
    # Every read/write path reassembles the whole blob in memory (often
    # 2-3x: read + concatenation + staged chunks), so the ceiling is a
    # fraction of RAM — 1/8 leaves headroom for concurrent notes and the
    # rest of the process. Clamped so tiny machines still get a usable
    # bound and huge machines don't allow absurd single notes. Env var
    # BLUESATAQ_MAX_NOTE_BYTES overrides entirely.
    ram = _total_memory_bytes()
    if ram is None:
        return 64 * 1024 * 1024
    return max(16 * 1024 * 1024, min(ram // 8, 1024 * 1024 * 1024))


# Hard ceiling on note size — this bound IS the memory bound. Sized
# dynamically from machine RAM (see above); override with env.
MAX_NOTE_BYTES = int(
    os.environ.get("BLUESATAQ_MAX_NOTE_BYTES", _default_max_note_bytes())
)


def version_dir(note_id: str, version: int) -> Path:
    return BLOB_DIR / note_id / f"v{version}"


def blob_ref(note_id: str, version: int) -> str:
    # Opaque content locator stored on the note row. The row's blob_ref —
    # not the version number — is the source of truth for where content
    # lives, because metadata-only updates (e.g. title) bump version
    # without a new blob. fs backend treats it as a path under BLOB_DIR;
    # s3 backend treats it as an object-key prefix.
    return f"{note_id}/v{version}"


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


def _chunk_name(index: int) -> str:
    return f"c{index:06d}.bin"


_IMPL = None


def _backend():
    # Lazy so the s3 backend (and its `minio` dependency) is only imported
    # when actually selected.
    global _IMPL
    if _IMPL is None:
        name = os.environ.get("BLUESATAQ_BLOB_BACKEND", "fs")
        _IMPL = importlib.import_module(f"app.store_{name}")
    return _IMPL


def stage_blob(note_id: str, version: int, data: bytes):
    return _backend().stage_blob(note_id, version, data)


def publish_blob(staged, note_id: str, version: int) -> str:
    return _backend().publish_blob(staged, note_id, version)


def discard_blob(staged) -> None:
    _backend().discard_blob(staged)


def write_blob(note_id: str, version: int, data: bytes) -> str:
    return _backend().write_blob(note_id, version, data)


def read_blob_ref(ref: str) -> bytes:
    return _backend().read_blob_ref(ref)


def read_blob_range(ref: str, offset: int, length: int) -> bytes:
    return _backend().read_blob_range(ref, offset, length)


def delete_blobs(note_id: str) -> None:
    _backend().delete_blobs(note_id)


def list_versions(note_id: str) -> list[int]:
    return _backend().list_versions(note_id)
