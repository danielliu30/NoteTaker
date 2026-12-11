import os
import re
import shutil
from pathlib import Path

BLOB_DIR = Path(os.environ.get("BLUESATAQ_DATA_DIR", "data")) / "blobs"


# Note content lives in immutable, versioned files: blobs/{note_id}/v{n}.bin.
# A write never mutates an existing version — it creates v{n+1} and the DB row
# is then atomically re-pointed at it. This is what makes optimistic
# concurrency safe: a reader fetching v{n} is never corrupted by a concurrent
# writer, and a stale writer cannot overwrite committed content.


def blob_path(note_id: str, version: int) -> Path:
    return BLOB_DIR / note_id / f"v{version}.bin"


def write_blob(note_id: str, version: int, data: bytes) -> Path:
    path = blob_path(note_id, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)  # atomic: readers never see a partial blob
    return path


def read_blob(note_id: str, version: int) -> bytes:
    return blob_path(note_id, version).read_bytes()


def read_blob_range(note_id: str, version: int, offset: int, length: int) -> bytes:
    with open(blob_path(note_id, version), "rb") as f:
        f.seek(offset)
        return f.read(length)


def delete_blobs(note_id: str) -> None:
    shutil.rmtree(BLOB_DIR / note_id, ignore_errors=True)


def list_versions(note_id: str) -> list[int]:
    d = BLOB_DIR / note_id
    if not d.is_dir():
        return []
    return sorted(
        int(m.group(1))
        for p in d.iterdir()
        if (m := re.fullmatch(r"v(\d+)\.bin", p.name))
    )
