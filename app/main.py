import asyncio
import hashlib
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app import auth, db, metrics, notes, queue, ratelimit, store
from app.models import (
    ChunkWrite,
    MemberResponse,
    MemberUpsert,
    NoteCreate,
    NoteDetailResponse,
    NoteResponse,
    RevertRequest,
    TitleUpdate,
    VersionContentResponse,
    VersionsResponse,
)


async def _worker_loop() -> None:
    # Poll the durable queue and replay failed writes. Interval is
    # configurable; tests set it high and drive process_pending() manually.
    from app import worker  # deferred: worker imports this module (cycle)

    interval = float(os.environ.get("BLUESATAQ_WORKER_INTERVAL", "0.5"))
    while True:
        await worker.process_pending()
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create the data dir and schema once at startup.
    db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        db.seed_admins(conn)  # bootstrap admins from BLUESATAQ_ADMINS env
    finally:
        conn.close()
    task = asyncio.create_task(_worker_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="bluestaq notes", lifespan=lifespan)


def _custom_openapi():
    # Declare X-Author-Id as an apiKey security scheme so /docs shows an
    # "Authorize" button that injects the header into Try-it-out requests.
    # Applied only to /teams/* ops — /health and /metrics are public.
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=app.title, version=app.version, routes=app.routes
    )
    schema.setdefault("components", {}).setdefault("securitySchemes", {})[
        "AuthorId"
    ] = {
        "type": "apiKey",
        "in": "header",
        "name": "X-Author-Id",
    }
    for path, ops in schema["paths"].items():
        if path.startswith("/teams/"):
            for op in ops.values():
                if isinstance(op, dict):
                    op["security"] = [{"AuthorId": []}]
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi

# The React UI (ui/, or `npm run dev` on :5173) calls this API
# cross-origin, so CORS must be open. This is a dev/demo service.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    # Custom response headers the UI reads (pagination total, note
    # metadata on byte responses). Without expose_headers the browser
    # hides them from fetch().
    expose_headers=[
        "X-Total-Count",
        "X-Note-Version",
        "X-Note-Size",
        "Content-Range",
        "ETag",
        "Retry-After",
    ],
)

# Added last so it runs outermost — reject floods before any routing.
app.middleware("http")(ratelimit.rate_limit_middleware)
# Metrics outermost of all: counts every request including 429s.
app.middleware("http")(metrics.metrics_middleware)


@app.exception_handler(notes.NoteNotFound)
def not_found_handler(request: Request, exc: notes.NoteNotFound):
    return JSONResponse(status_code=404, content={"detail": "note not found"})


@app.exception_handler(notes.VersionConflict)
def conflict_handler(request: Request, exc: notes.VersionConflict):
    # 409 body carries the current version so clients can retry intelligently.
    return JSONResponse(
        status_code=409,
        content={"detail": str(exc), "current_version": exc.current_version},
    )


@app.exception_handler(notes.BadOffset)
def bad_offset_handler(request: Request, exc: notes.BadOffset):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
def validation_handler(request: Request, exc: RequestValidationError):
    # Normalize FastAPI's default {"detail": [{loc,msg,...}]} into the same
    # envelope every other error uses: detail is always a string, field
    # errors ride along in "errors".
    return JSONResponse(
        status_code=422,
        content={"detail": "request validation failed", "errors": exc.errors()},
    )


@app.exception_handler(notes.PayloadTooLarge)
def too_large_handler(request: Request, exc: notes.PayloadTooLarge):
    return JSONResponse(status_code=413, content={"detail": str(exc)})


@app.exception_handler(notes.BadRange)
def bad_range_handler(request: Request, exc: notes.BadRange):
    # 416 with the RFC-required Content-Range: bytes */<size> so clients
    # know the representation's total length.
    return JSONResponse(
        status_code=416,
        content={"detail": str(exc)},
        headers={"Content-Range": f"bytes */{exc.size}"},
    )


@app.exception_handler(notes.VersionNotFound)
def version_not_found_handler(request: Request, exc: notes.VersionNotFound):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# Infra failures on mutating requests are persisted to the durable queue
# and acknowledged with 202 — the worker replays them once the failure
# clears. Reads and worker replays get a plain 500 (nothing to retry).
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


async def _handle_infra_error(request: Request) -> JSONResponse:
    if request.method not in _MUTATING_METHODS or request.headers.get(
        "x-internal-replay"
    ):
        return JSONResponse(
            status_code=500, content={"detail": "internal error"}
        )
    path = request.url.path
    if request.url.query:
        path += f"?{request.url.query}"
    qid = queue.enqueue(
        request.method, path, dict(request.headers), await request.body()
    )
    return JSONResponse(
        status_code=202, content={"status": "queued", "queue_id": qid}
    )


@app.exception_handler(sqlite3.OperationalError)
async def db_error_handler(request: Request, exc: sqlite3.OperationalError):
    return await _handle_infra_error(request)


@app.exception_handler(OSError)
async def os_error_handler(request: Request, exc: OSError):
    return await _handle_infra_error(request)


def _reject_oversized_body(request: Request) -> None:
    # Early bound: reject before the body is buffered into memory. JSON
    # encoding can inflate the payload vs raw bytes, so allow 2x headroom;
    # the precise per-note check still happens in the service layer.
    cl = request.headers.get("content-length")
    if cl and cl.isdigit():
        limit = store.MAX_NOTE_BYTES * 2 + 1024 * 1024
        if int(cl) > limit:
            raise notes.PayloadTooLarge(
                f"request body exceeds limit of {limit} bytes"
            )


def get_db():
    # One SQLite connection per request; closed when the request ends.
    conn = db.get_connection()
    try:
        yield conn
    finally:
        conn.close()


def require_perm(perm: str):
    # Dependency factory: caller must be a member of the path's team with a
    # role granting `perm` (read/write/delete). 403 covers both non-members
    # and members with too low a role — we don't leak which it was.
    def dep(
        team_id: str,
        conn: sqlite3.Connection = Depends(get_db),
        author: str = Depends(auth.get_author_id),
    ) -> str:
        auth.validate_id(team_id, "team_id")
        role = auth.member_role(conn, team_id, author)
        if role is None or perm not in auth.ROLE_PERMS[role]:
            raise HTTPException(status_code=403, detail="forbidden")
        return author

    return dep


def require_admin(
    team_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(auth.get_author_id),
) -> str:
    auth.validate_id(team_id, "team_id")
    if auth.member_role(conn, team_id, author) != "admin":
        raise HTTPException(status_code=403, detail="admin required")
    return author


def require_member(
    team_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(auth.get_author_id),
) -> tuple[str, str]:
    # Returns (author_id, role); 403 for non-members. Used where the check
    # depends on note ownership, not just the caller's role.
    auth.validate_id(team_id, "team_id")
    role = auth.member_role(conn, team_id, author)
    if role is None:
        raise HTTPException(status_code=403, detail="forbidden")
    return author, role


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    # Browsers auto-request this; 204 keeps it out of error metrics
    # without shipping an icon asset.
    return Response(status_code=204)


@app.get("/health")
def health():
    # Real check, not a static 200: verify the DB answers and the data
    # dirs are writable — the things every request depends on.
    checks = {}
    try:
        conn = db.get_connection()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"fail: {type(e).__name__}"
    for name, path in (("blobs", store.BLOB_DIR), ("queue", queue.QUEUE_DIR)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".healthprobe"
            probe.write_text("ok")
            probe.unlink()
            checks[name] = "ok"
        except Exception as e:
            checks[name] = f"fail: {type(e).__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"status": "ok" if ok else "degraded", "checks": checks},
    )


@app.get("/metrics")
def metrics_snapshot():
    return metrics.snapshot()


@app.get("/metrics/ui", response_class=HTMLResponse)
def metrics_ui():
    # Self-contained dashboard (no deps) — fetches /metrics and draws
    # per-route bar graphs. JSON stays at /metrics for programmatic use.
    return HTMLResponse(
        (Path(__file__).parent / "metrics.html").read_text(encoding="utf-8")
    )


def _idem_key(request: Request, *payload_parts) -> str:
    # Explicit Idempotency-Key header wins; otherwise a deterministic hash
    # of the operation + payload, so retries/replays dedupe automatically.
    # Client-supplied keys are length-bounded — they're stored verbatim in
    # the notes table, so an unbounded header is a storage-abuse vector.
    # Overlong keys are hashed rather than rejected: still deterministic.
    key = request.headers.get("idempotency-key")
    if key:
        return (
            key
            if len(key) <= 200
            else "h" + hashlib.sha256(key.encode()).hexdigest()
        )
    return notes.idem_key(*payload_parts)


@app.post("/teams/{team_id}/notes")
def create_note(
    team_id: str,
    request: Request,
    body: NoteCreate,
    conn: sqlite3.Connection = Depends(get_db),
    author_id: str = Depends(require_perm("write")),
):
    _reject_oversized_body(request)
    data = body.content.encode("utf-8")
    key = _idem_key(request, "create", team_id, body.title, data)
    row, created = notes.create_note(
        conn, team_id, author_id, body.title, data, key
    )
    # 201 for a fresh note, 200 when the idempotency key matched an
    # existing one (replay/dedupe).
    return JSONResponse(status_code=201 if created else 200, content=row)


@app.post("/teams/{team_id}/notes/upload")
def upload_note(
    team_id: str,
    request: Request,
    title: str = Form(...),
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("write")),
):
    # File-format capture: the uploaded bytes become the note body verbatim
    # (any format — text, markdown, images, audio for later transcription).
    # Content is chunked internally by the blob store.
    _reject_oversized_body(request)
    data = file.file.read()
    key = _idem_key(request, "upload", team_id, title, data)
    row, created = notes.create_note(conn, team_id, author, title, data, key)
    return JSONResponse(status_code=201 if created else 200, content=row)


@app.get("/teams/{team_id}/notes", response_model=list[NoteResponse])
def list_notes(
    team_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("read")),
    author_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    rows, total = notes.list_notes(
        conn, team_id, author_id, q, limit=limit, offset=offset
    )
    # Total lets clients paginate without a second request; the list
    # body stays a plain array for backward compatibility.
    return JSONResponse(content=rows, headers={"X-Total-Count": str(total)})


def _chunk_response(data: bytes, meta: dict, start: int, end: int) -> Response:
    # Raw-bytes response for partial reads. X-Note-Version/Size let clients
    # detect staleness without parsing the body; Content-Range is RFC 7233.
    return Response(
        content=data[start:end],
        media_type="application/octet-stream",
        headers={
            "X-Note-Version": str(meta["version"]),
            "X-Note-Size": str(len(data)),
            "Content-Range": f"bytes {start}-{end - 1}/{len(data)}",
            "ETag": f'"{meta["etag"]}"',
        },
    )


@app.get(
    "/teams/{team_id}/notes/{note_id}",
    response_model=NoteDetailResponse,
)
def get_note(
    team_id: str,
    note_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("read")),
    offset: int | None = Query(default=None, ge=0),
    length: int | None = Query(default=None, gt=0),
    raw: bool = Query(default=False),
):
    result = notes.get_note(conn, team_id, note_id)
    if result is None:
        raise HTTPException(status_code=404, detail="note not found")
    meta, data = result

    # Chunked read: ?offset=&length= params take precedence, then a
    # Range: bytes=... header. No chunk params -> full JSON response.
    if offset is not None:
        if offset >= len(data):
            raise notes.BadOffset(
                f"offset {offset} beyond end of note ({len(data)} bytes)"
            )
        end = len(data) if length is None else min(offset + length, len(data))
        return _chunk_response(data, meta, offset, end)
    rng = notes.parse_range_header(request.headers.get("range"), len(data))
    if rng is not None:
        return _chunk_response(data, meta, *rng)
    if raw:
        # Full-content binary download (e.g. a file-format note).
        headers = {
            "X-Note-Version": str(meta["version"]),
            "X-Note-Size": str(len(data)),
            "ETag": f'"{meta["etag"]}"',
        }
        if data:
            headers["Content-Range"] = f"bytes 0-{len(data) - 1}/{len(data)}"
        return Response(
            content=data, media_type="application/octet-stream", headers=headers
        )

    # errors="replace" keeps a corrupt/partial UTF-8 blob from 500ing;
    # byte-exact reads are available via chunked reads.
    return {**meta, "content": data.decode("utf-8", errors="replace")}


@app.put(
    "/teams/{team_id}/notes/{note_id}/content",
    response_model=NoteResponse,
)
async def update_content(
    team_id: str,
    note_id: str,
    request: Request,
    offset: int | None = Query(default=None, ge=0),
    expected_version: int | None = Query(default=None, ge=1),
    truncate: bool = Query(default=False),
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("write")),
):
    # Accepted input formats for note content:
    #  - application/json: {offset, data, expected_version} — `data` is a
    #    string, stored as UTF-8 bytes
    #  - application/octet-stream: raw bytes body + ?offset=&expected_version=
    # Anything else -> 415. (Body is parsed manually because FastAPI can't
    # accept both a JSON model and a raw octet-stream body on one endpoint.)
    _reject_oversized_body(request)
    content_type = request.headers.get("content-type", "")
    if "application/octet-stream" in content_type:
        if expected_version is None or (offset is None and not truncate):
            raise HTTPException(
                status_code=400,
                detail="binary writes require ?expected_version= and "
                "?offset= (unless ?truncate=true)",
            )
        return notes.update_content(
            conn,
            team_id,
            note_id,
            expected_version,
            offset or 0,
            await request.body(),
            truncate=truncate,
        )
    if "application/json" not in content_type:
        raise HTTPException(
            status_code=415,
            detail="content-type must be application/json or application/octet-stream",
        )
    try:
        body = ChunkWrite.model_validate(await request.json())
    except Exception:
        raise HTTPException(status_code=422, detail="invalid chunk write body")
    return notes.update_content(
        conn,
        team_id,
        note_id,
        body.expected_version,
        body.offset if body.offset is not None else 0,
        body.data.encode("utf-8"),
        truncate=body.truncate or truncate,
    )


@app.patch(
    "/teams/{team_id}/notes/{note_id}",
    response_model=NoteResponse,
)
def update_title(
    team_id: str,
    note_id: str,
    body: TitleUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("write")),
):
    return notes.update_title(
        conn, team_id, note_id, body.expected_version, body.title
    )


@app.delete("/teams/{team_id}/notes/{note_id}", status_code=204)
def delete_note(
    team_id: str,
    note_id: str,
    request: Request,
    version: int | None = Query(default=None),
    conn: sqlite3.Connection = Depends(get_db),
    member: tuple[str, str] = Depends(require_member),
):
    # Only the note's author or a team admin may delete. Role "delete" is
    # not a separate permission — ownership decides for non-admins.
    author, role = member
    row = notes.get_row(conn, team_id, note_id)
    if row is None:
        raise notes.NoteNotFound()
    if row["author_id"] != author and role != "admin":
        raise HTTPException(
            status_code=403, detail="only author or admin may delete"
        )
    # Version may come via If-Match header (preferred, REST-idiomatic) or
    # ?version= query param. One of them is required.
    expected = notes.parse_if_match(request.headers.get("if-match"))
    if expected is None:
        expected = version
    if expected is None:
        raise HTTPException(
            status_code=400,
            detail="version required: send If-Match header or ?version=",
        )
    notes.delete_note(conn, team_id, note_id, expected)
    return Response(status_code=204)


@app.get(
    "/teams/{team_id}/notes/{note_id}/versions",
    response_model=VersionsResponse,
)
def note_versions(
    team_id: str,
    note_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("read")),
):
    row = notes.get_row(conn, team_id, note_id)
    if row is None:
        raise notes.NoteNotFound()
    # Only versions the row has actually committed are real history. A
    # crashed writer can leave an orphaned v{n} dir (publish succeeded,
    # commit didn't) — listing it would offer a revert target that was
    # never committed content.
    return {
        "versions": [
            v for v in notes.content_versions(note_id) if v <= row["version"]
        ],
        "current_version": row["version"],
    }


@app.get(
    "/teams/{team_id}/notes/{note_id}/versions/{version}/content",
    response_model=VersionContentResponse,
)
def note_version_content(
    team_id: str,
    note_id: str,
    version: int,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("read")),
):
    # Read-only preview of a past version — "what did v3 actually say?"
    # before deciding to revert to it.
    return notes.get_version_content(conn, team_id, note_id, version)


@app.post(
    "/teams/{team_id}/notes/{note_id}/revert",
    response_model=NoteResponse,
)
def revert_note(
    team_id: str,
    note_id: str,
    body: RevertRequest,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_perm("write")),
):
    return notes.revert_note(
        conn, team_id, note_id, body.target_version, body.expected_version
    )


# --- Membership management (admin-only) ---------------------------------


def _member_row(row) -> dict:
    return {
        "team_id": row["team_id"],
        "member_id": row["member_id"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


@app.put(
    "/teams/{team_id}/members/{member_id}",
    response_model=MemberResponse,
)
def upsert_member(
    team_id: str,
    member_id: str,
    body: MemberUpsert,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_admin),
):
    auth.validate_id(member_id, "member_id")
    # Add or change a member's role. Last-admin protection: an admin can't
    # demote/remove themselves if they're the only admin. BEGIN IMMEDIATE
    # takes the write lock up front so the admin-count check and the write
    # are one serialized transaction — otherwise two admins demoting each
    # other concurrently could both pass the check and leave zero admins.
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = auth.member_role(conn, team_id, member_id)
        if (
            existing == "admin"
            and body.role != "admin"
            and _admin_count(conn, team_id) <= 1
        ):
            raise HTTPException(
                status_code=400, detail="cannot demote last admin"
            )
        conn.execute(
            """INSERT INTO memberships (team_id, member_id, role, created_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(team_id, member_id)
               DO UPDATE SET role = excluded.role""",
            (team_id, member_id, body.role, _now_iso()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    row = conn.execute(
        "SELECT * FROM memberships WHERE team_id = ? AND member_id = ?",
        (team_id, member_id),
    ).fetchone()
    return _member_row(row)


@app.get("/teams/{team_id}/members", response_model=list[MemberResponse])
def list_members(
    team_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_admin),
):
    rows = conn.execute(
        "SELECT * FROM memberships WHERE team_id = ? ORDER BY member_id",
        (team_id,),
    ).fetchall()
    return [_member_row(r) for r in rows]


@app.delete("/teams/{team_id}/members/{member_id}", status_code=204)
def remove_member(
    team_id: str,
    member_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(require_admin),
):
    auth.validate_id(member_id, "member_id")
    # Same serialized transaction as upsert: check + delete must be atomic
    # or concurrent removals could strand the team with no admin.
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Block removing the last admin — whether it's yourself or the
        # other admin removing you (a race two admins could otherwise run
        # to zero admins). Inside BEGIN IMMEDIATE so the count is stable.
        if (
            auth.member_role(conn, team_id, member_id) == "admin"
            and _admin_count(conn, team_id) <= 1
        ):
            raise HTTPException(
                status_code=400, detail="cannot remove last admin"
            )
        cur = conn.execute(
            "DELETE FROM memberships WHERE team_id = ? AND member_id = ?",
            (team_id, member_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="member not found")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return Response(status_code=204)


def _admin_count(conn, team_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM memberships WHERE team_id = ? AND role = 'admin'",
        (team_id,),
    ).fetchone()[0]


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
