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


def get_note(conn, team_id: str, note_id: str):
    # Returns (metadata_dict, content_bytes) or None if not found in team.
    row = get_row(conn, team_id, note_id)
    if row is None:
        return None
    data = store.read_blob(note_id, row["version"])
    return row_to_dict(row), data


def list_notes(conn, team_id: str, author_id: str | None, q: str | None) -> list[dict]:
    # Metadata only — never touches blob storage, so listing stays cheap
    # regardless of note size. instr() gives case-insensitive substring
    # search without LIKE wildcard-escaping headaches.
    sql = "SELECT * FROM notes WHERE team_id = ?"
    params: list = [team_id]
    if author_id:
        sql += " AND author_id = ?"
        params.append(author_id)
    if q:
        sql += " AND instr(lower(title), lower(?)) > 0"
        params.append(q)
    sql += " ORDER BY updated_at DESC"
    return [row_to_dict(r) for r in conn.execute(sql, params)]
