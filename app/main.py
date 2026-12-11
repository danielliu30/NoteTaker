import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query

from app import auth, db, notes
from app.models import (
    NoteContentResponse,
    NoteCreate,
    NoteResponse,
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
