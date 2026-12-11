import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from app import auth, db, notes
from app.models import NoteCreate, NoteResponse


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
