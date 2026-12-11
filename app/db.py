import os
import sqlite3
from pathlib import Path

DATA_DIR = Path(os.environ.get("BLUESATAQ_DATA_DIR", "data"))
DB_PATH = DATA_DIR / "notes.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL,
    author_id TEXT NOT NULL,
    title TEXT NOT NULL,
    blob_ref TEXT NOT NULL,
    version INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    idempotency_key TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_notes_idem
    ON notes(team_id, idempotency_key);
CREATE INDEX IF NOT EXISTS idx_notes_team ON notes(team_id);
CREATE INDEX IF NOT EXISTS idx_notes_team_author ON notes(team_id, author_id);
CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated_at DESC);
"""


# Single-file SQLite store. WAL lets readers proceed while a writer commits;
# foreign_keys is on for future referential integrity. Both pragmas are
# per-connection, so they must be set on every connection we open.
def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row  # rows behave like dicts
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
