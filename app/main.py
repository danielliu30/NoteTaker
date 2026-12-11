import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from app import auth, db, notes
from app.models import (
    ChunkWrite,
    NoteContentResponse,
    NoteCreate,
    NoteResponse,
    TitleUpdate,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create the data dir and schema once at startup.
    db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    yield


app = FastAPI(title="bluestaq notes", lifespan=lifespan)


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


def get_db():
    # One SQLite connection per request; closed when the request ends.
    conn = db.get_connection()
    try:
        yield conn
    finally:
        conn.close()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post(
    "/teams/{team_id}/notes",
    status_code=201,
    response_model=NoteResponse,
)
def create_note(
    team_id: str,
    body: NoteCreate,
    conn: sqlite3.Connection = Depends(get_db),
    author_id: str = Depends(auth.get_author_id),
):
    return notes.create_note(conn, team_id, author_id, body)


@app.get("/teams/{team_id}/notes", response_model=list[NoteResponse])
def list_notes(
    team_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(auth.get_author_id),
    author_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
):
    return notes.list_notes(conn, team_id, author_id, q)


@app.get("/teams/{team_id}/notes/{note_id}", response_model=NoteContentResponse)
def get_note(
    team_id: str,
    note_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(auth.get_author_id),
):
    result = notes.get_note(conn, team_id, note_id)
    if result is None:
        raise HTTPException(status_code=404, detail="note not found")
    meta, data = result
    # errors="replace" keeps a corrupt/partial UTF-8 blob from 500ing;
    # byte-exact reads are available via chunked reads.
    return {**meta, "content": data.decode("utf-8", errors="replace")}


@app.put(
    "/teams/{team_id}/notes/{note_id}/content",
    response_model=NoteResponse,
)
def update_content(
    team_id: str,
    note_id: str,
    body: ChunkWrite,
    conn: sqlite3.Connection = Depends(get_db),
    author: str = Depends(auth.get_author_id),
):
    return notes.update_content(
        conn, team_id, note_id, body.expected_version, body.offset,
        body.data.encode("utf-8"),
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
    author: str = Depends(auth.get_author_id),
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
    author: str = Depends(auth.get_author_id),
):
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
