import os
import re
import shutil
import uuid
from pathlib import Path

import zstandard

BLOB_DIR = Path(os.environ.get("BLUESATAQ_DATA_DIR", "data")) / "blobs"

# Content is stored as fixed-size chunk files so large notes never require
# loading/splitting logic in callers — write_blob chunks automatically and
# read_blob_ref reassembles transparently.
CHUNK_SIZE = 64 * 1024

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
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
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


def stage_blob(note_id: str, version: int, data: bytes) -> Path:
    # Write chunks into a UNIQUE temp dir. The caller publishes via
    # publish_blob only after winning the version CAS — this is what makes
    # writes safe across processes: _WRITE_LOCK only serializes threads in
    # one process, but two workers can race the same v{n}. With unique
    # staging dirs, a CAS loser simply discards its tmp and can never
    # clobber the winner's published v{n}.
    final = version_dir(note_id, version)
    tmp = final.parent / f".{final.name}.tmp-{uuid.uuid4().hex}"
    tmp.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(data), CHUNK_SIZE):
        name = _chunk_name(i // CHUNK_SIZE)
        chunk_tmp = tmp / (name + ".tmp")
        chunk_tmp.write_bytes(_encode_chunk(data[i : i + CHUNK_SIZE]))
        os.replace(chunk_tmp, tmp / name)
    return tmp


def publish_blob(tmp: Path, note_id: str, version: int) -> str:
    # Swap the staged dir into v{n}. Only ever called by the process that
    # won the CAS, so no two writers race this rename. rmtree first keeps
    # rewritten versions free of stale chunk files (reassembly reads every
    # c*.bin). The row references v{n} only after the subsequent commit,
    # and the dir already exists by then — readers never see a gap.
    final = version_dir(note_id, version)
    shutil.rmtree(final, ignore_errors=True)
    os.replace(tmp, final)
    return blob_ref(note_id, version)


def discard_blob(tmp: Path) -> None:
    shutil.rmtree(tmp, ignore_errors=True)


def write_blob(note_id: str, version: int, data: bytes) -> str:
    # Convenience for callers with no CAS to lose (note creation — the
    # note_id is a fresh uuid, so v1 can't collide).
    return publish_blob(stage_blob(note_id, version, data), note_id, version)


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
