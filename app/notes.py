import uuid
from datetime import datetime, timezone

from app import store
from app.models import NoteCreate


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def etag(note_id: str, version: int) -> str:
    # ETag encodes the version so clients can do If-Match concurrency checks
    # without a second lookup. Format: "{note_id}:v{version}".
    return f"{note_id}:v{version}"


def row_to_dict(row) -> dict:
    d = dict(row)
    d["etag"] = etag(d["id"], d["version"])
    return d


def get_row(conn, team_id: str, note_id: str):
    return conn.execute(
        "SELECT * FROM notes WHERE id = ? AND team_id = ?", (note_id, team_id)
    ).fetchone()


def create_note(conn, team_id: str, author_id: str, body: NoteCreate) -> dict:
    note_id = uuid.uuid4().hex
    data = body.content.encode("utf-8")
    # Write the v1 blob before inserting the row so the row never points at
    # a blob that doesn't exist.
    store.write_blob(note_id, 1, data)
    now = _now()
    conn.execute(
        """INSERT INTO notes
           (id, team_id, author_id, title, blob_ref, version, size_bytes,
            created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)""",
        (
            note_id,
            team_id,
            author_id,
            body.title,
            f"blobs/{note_id}/v1.bin",
            len(data),
            now,
            now,
        ),
    )
    conn.commit()
    return row_to_dict(get_row(conn, team_id, note_id))
