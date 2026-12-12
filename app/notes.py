import hashlib
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from app import store
from app.cache import blob_cache


class NoteNotFound(Exception):
    pass


class VersionConflict(Exception):
    def __init__(self, current_version: int):
        self.current_version = current_version
        super().__init__(
            f"version conflict, current version is {current_version}"
        )


class BadOffset(Exception):
    pass


class PayloadTooLarge(Exception):
    pass


class VersionNotFound(Exception):
    pass


class BadRange(Exception):
    def __init__(self, size: int, detail: str):
        self.size = size
        super().__init__(detail)


# Serializes read-modify-write sequences in this process so two writers can't
# interleave blob writes for the same note. The CAS UPDATE below is still the
# real guard — this lock just keeps the common single-process case clean and
# prevents orphaned v{n}.bin collisions.
_WRITE_LOCK = threading.Lock()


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


def idem_key(*parts) -> str:
    # Deterministic idempotency key: same inputs -> same key, so a retried
    # request (manual retry or queue replay) maps to the same note instead
    # of double-storing. Callers may override with an Idempotency-Key header.
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def _check_size(data: bytes) -> None:
    # Read at call time so tests/config can adjust the bound.
    if len(data) > store.MAX_NOTE_BYTES:
        raise PayloadTooLarge(
            f"note exceeds maximum size of {store.MAX_NOTE_BYTES} bytes"
        )


def create_note(
    conn, team_id: str, author_id: str, title: str, data: bytes, key: str
) -> tuple[dict, bool]:
    # Returns (note_dict, created). A replayed create with the same
    # idempotency key returns the existing note instead of duplicating it.
    _check_size(data)
    existing = conn.execute(
        "SELECT * FROM notes WHERE team_id = ? AND idempotency_key = ?",
        (team_id, key),
    ).fetchone()
    if existing is not None:
        return row_to_dict(existing), False

    note_id = uuid.uuid4().hex
    # Write the v1 blob before inserting the row so the row never points at
    # a blob that doesn't exist. write_blob chunks large content internally.
    ref = store.write_blob(note_id, 1, data)
    now = _now()
    try:
        # IntegrityError can raise at execute() (immediate unique check) or
        # commit() — cover both. Loser of a same-key race returns the
        # winner's row; our blob write is orphaned, so clean it up.
        conn.execute(
            """INSERT INTO notes
               (id, team_id, author_id, title, blob_ref, version, size_bytes,
                idempotency_key, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
            (
                note_id,
                team_id,
                author_id,
                title,
                ref,
                len(data),
                key,
                now,
                now,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        store.delete_blobs(note_id)
        existing = conn.execute(
            "SELECT * FROM notes WHERE team_id = ? AND idempotency_key = ?",
            (team_id, key),
        ).fetchone()
        if existing is None:
            raise  # unexpected constraint violation — don't mask it
        return row_to_dict(existing), False
    return row_to_dict(get_row(conn, team_id, note_id)), True


def get_note(conn, team_id: str, note_id: str):
    # Returns (metadata_dict, content_bytes) or None if not found in team.
    row = get_row(conn, team_id, note_id)
    if row is None:
        return None
    ref = row["blob_ref"]
    data = blob_cache.get(ref)
    fresh = data is None
    if fresh:
        try:
            data = store.read_blob_ref(ref)
        except FileNotFoundError:
            # Row committed but blob deleted by a racing delete — treat as gone.
            return None
    # A blob being deleted mid-read can reassemble a TRUNCATED chunk set
    # (rmtree removes files while iterdir is listing) — no exception, just
    # missing chunks. size_bytes on the row is the integrity check: verify
    # BEFORE caching so a torn read is never stored or served.
    if len(data) != row["size_bytes"]:
        return None
    if fresh:
        blob_cache.put(ref, data)
    return row_to_dict(row), data


def list_notes(
    conn,
    team_id: str,
    author_id: str | None,
    q: str | None,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[dict], int]:
    # Metadata only — never touches blob storage, so listing stays cheap
    # regardless of note size. instr() gives case-insensitive substring
    # search without LIKE wildcard-escaping headaches. Returns
    # (page, total) so callers can paginate.
    where = "team_id = ?"
    params: list = [team_id]
    if author_id:
        where += " AND author_id = ?"
        params.append(author_id)
    if q:
        where += " AND instr(lower(title), lower(?)) > 0"
        params.append(q)
    total = conn.execute(
        f"SELECT COUNT(*) FROM notes WHERE {where}", params
    ).fetchone()[0]
    sql = f"SELECT * FROM notes WHERE {where} ORDER BY updated_at DESC"
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [limit, offset]
    return [row_to_dict(r) for r in conn.execute(sql, params)], total


def _cas_update(
    conn,
    team_id: str,
    note_id: str,
    expected_version: int,
    assignments: str,
    params: list,
) -> bool:
    # The UPDATE lands only if the row is still at expected_version.
    # Returns False on rowcount == 0 (someone else committed first).
    # Does NOT commit — blob-publishing callers commit after the rename
    # so the published dir exists before the row can reference it.
    cur = conn.execute(
        f"UPDATE notes SET {assignments}, version = version + 1, "
        "updated_at = ? WHERE id = ? AND team_id = ? AND version = ?",
        (*params, _now(), note_id, team_id, expected_version),
    )
    return cur.rowcount > 0


def _cas_failed(conn, team_id: str, note_id: str) -> None:
    # Loser of the CAS: roll back and report the real current version.
    conn.rollback()
    row = get_row(conn, team_id, note_id)
    if row is None:
        raise NoteNotFound()
    raise VersionConflict(row["version"])


def _bump(
    conn,
    team_id: str,
    note_id: str,
    expected_version: int,
    assignments: str,
    params: list,
) -> dict:
    if not _cas_update(
        conn, team_id, note_id, expected_version, assignments, params
    ):
        _cas_failed(conn, team_id, note_id)
    conn.commit()
    return row_to_dict(get_row(conn, team_id, note_id))


def _check_version(row, expected_version: int) -> None:
    if row is None:
        raise NoteNotFound()
    if row["version"] != expected_version:
        raise VersionConflict(row["version"])


def update_content(
    conn,
    team_id: str,
    note_id: str,
    expected_version: int,
    offset: int,
    data: bytes,
    truncate: bool = False,
) -> dict:
    # Chunk semantics: `data` replaces the bytes starting at `offset`.
    # offset == size appends; offset < size overwrites; offset > size is a
    # gap and rejected. Gaps are rejected because sparse content has no
    # sensible meaning for notes. truncate=True discards the old content
    # entirely — the only way to shrink a note.
    with _WRITE_LOCK:
        row = get_row(conn, team_id, note_id)
        _check_version(row, expected_version)
        if truncate:
            new_data = data
        else:
            current = store.read_blob_ref(row["blob_ref"])
            if offset > len(current):
                raise BadOffset(
                    f"offset {offset} beyond end of note ({len(current)} bytes)"
                )
            new_data = current[:offset] + data + current[offset + len(data) :]
        _check_size(new_data)
        n = row["version"] + 1
        # Stage -> CAS (uncommitted) -> publish -> commit. Only the CAS
        # winner renames into v{n}, so a racing writer in ANOTHER process
        # can't overwrite this version's blob (the in-process _WRITE_LOCK
        # doesn't cover cross-process races).
        tmp = store.stage_blob(note_id, n, new_data)
        try:
            if not _cas_update(
                conn,
                team_id,
                note_id,
                expected_version,
                "blob_ref = ?, size_bytes = ?",
                [store.blob_ref(note_id, n), len(new_data)],
            ):
                _cas_failed(conn, team_id, note_id)
            store.publish_blob(tmp, note_id, n)
            conn.commit()
        except Exception:
            conn.rollback()
            store.discard_blob(tmp)
            raise
        return row_to_dict(get_row(conn, team_id, note_id))


def update_title(
    conn, team_id: str, note_id: str, expected_version: int, title: str
) -> dict:
    # Title-only edit: bumps version for optimistic concurrency but reuses
    # the existing blob — blob_ref on the row stays valid.
    with _WRITE_LOCK:
        row = get_row(conn, team_id, note_id)
        _check_version(row, expected_version)
        return _bump(
            conn, team_id, note_id, expected_version, "title = ?", [title]
        )


def content_versions(note_id: str) -> list[int]:
    # Versions that actually have blob content. Metadata-only updates
    # (title) bump `version` without writing a blob, so the set of content
    # versions is a subset of the row's version counter.
    return store.list_versions(note_id)


def _resolve_content_version(note_id: str, target_version: int) -> int:
    # "State as of version N" = the newest content version <= N.
    candidates = [v for v in content_versions(note_id) if v <= target_version]
    if not candidates:
        raise VersionNotFound(
            f"no content at or before version {target_version}"
        )
    return max(candidates)


def get_version_content(
    conn, team_id: str, note_id: str, target_version: int
) -> dict:
    # Read-only preview of a historical version — same "state as of
    # version N" resolution as revert (title-only bumps share a blob).
    # Historical blobs are immutable, but a delete racing this read can
    # still tear the chunk set; there's no per-version size on the row
    # to verify against, so a mid-delete read may return partial content
    # or FileNotFoundError -> 404. Acceptable for a preview.
    row = get_row(conn, team_id, note_id)
    if row is None:
        raise NoteNotFound("note not found")
    src_version = _resolve_content_version(note_id, target_version)
    try:
        data = store.read_blob_ref(store.blob_ref(note_id, src_version))
    except FileNotFoundError:
        raise NoteNotFound("note not found")
    return {
        "id": note_id,
        "requested_version": target_version,
        "version": src_version,  # content version actually served
        "size_bytes": len(data),
        "content": data.decode("utf-8", errors="replace"),
    }


def revert_note(
    conn, team_id: str, note_id: str, target_version: int, expected_version: int
) -> dict:
    # Undo = copy an old version's content forward as a NEW version. History
    # is append-only (immutable blobs), so "undo" never destroys the
    # revisions being reverted away from — you can always revert again.
    with _WRITE_LOCK:
        row = get_row(conn, team_id, note_id)
        _check_version(row, expected_version)
        if target_version >= row["version"]:
            raise BadOffset("target_version must be older than current version")
        src_version = _resolve_content_version(note_id, target_version)
        data = store.read_blob_ref(store.blob_ref(note_id, src_version))
        _check_size(data)
        n = row["version"] + 1
        tmp = store.stage_blob(note_id, n, data)
        try:
            if not _cas_update(
                conn,
                team_id,
                note_id,
                expected_version,
                "blob_ref = ?, size_bytes = ?",
                [store.blob_ref(note_id, n), len(data)],
            ):
                _cas_failed(conn, team_id, note_id)
            store.publish_blob(tmp, note_id, n)
            conn.commit()
        except Exception:
            conn.rollback()
            store.discard_blob(tmp)
            raise
        return row_to_dict(get_row(conn, team_id, note_id))


def delete_note(
    conn, team_id: str, note_id: str, expected_version: int
) -> None:
    # Same CAS pattern as updates: the DELETE only lands if the caller's
    # version is still current, so a stale client can't delete a note that
    # has moved on. Blobs are removed after the row commit; a reader that
    # already fetched the row may see a 404 on the blob read — acceptable,
    # documented in README.
    with _WRITE_LOCK:
        row = get_row(conn, team_id, note_id)
        _check_version(row, expected_version)
        cur = conn.execute(
            "DELETE FROM notes WHERE id = ? AND team_id = ? AND version = ?",
            (note_id, team_id, expected_version),
        )
        if cur.rowcount == 0:
            fresh = get_row(conn, team_id, note_id)
            if fresh is None:
                raise NoteNotFound()
            raise VersionConflict(fresh["version"])
        conn.commit()
        store.delete_blobs(note_id)


def parse_range_header(value: str | None, size: int):
    # Minimal "bytes=start-end" / "bytes=start-" / "bytes=-N" support.
    # Returns (start, end_exclusive), None if the header is absent or uses
    # a non-bytes unit (server may ignore those per RFC 7233), and raises
    # BadRange for malformed or unsatisfiable byte ranges — serving the
    # full body instead would be silently wrong.
    if not value or not value.startswith("bytes="):
        return None
    spec = value[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        raise BadRange(size, "malformed Range header")
    start_s, _, end_s = spec.partition("-")
    try:
        if not start_s:
            # Suffix form "bytes=-N" (RFC 7233): the LAST N bytes.
            n = int(end_s)
            if n <= 0:
                raise ValueError
            return max(0, size - n), size
        start = int(start_s)
        end = int(end_s) + 1 if end_s else size
    except ValueError:
        raise BadRange(size, "malformed Range header")
    if start >= size or end <= start:
        raise BadRange(size, "range not satisfiable")
    return start, min(end, size)


def parse_if_match(value: str | None) -> int | None:
    # Accepts our etag ("{id}:v{n}"), a bare version ("3"), or quoted/weak
    # forms. Returns the version int or None if absent/unparseable.
    if not value:
        return None
    v = value.strip()
    if v.startswith("W/"):
        v = v[2:].strip()
    v = v.strip('"')
    if ":" in v:
        v = v.rsplit(":", 1)[1]
    v = v.lstrip("vV")
    try:
        return int(v)
    except ValueError:
        return None
