import os
import sqlite3
import time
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

-- Team membership: who may do what inside a team. Roles are ordered
-- viewer < editor < admin (see auth.ROLE_PERMS).
CREATE TABLE IF NOT EXISTS memberships (
    team_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'editor', 'admin')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (team_id, member_id)
);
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


def seed_admins(conn: sqlite3.Connection) -> None:
    # Bootstrap admins from BLUESATAQ_ADMINS="team:member,team2:member2".
    # Needed because membership management itself requires an admin —
    # someone has to be first. Idempotent via INSERT OR IGNORE.
    spec = os.environ.get("BLUESATAQ_ADMINS", "")
    now = str(time.time())
    for pair in spec.split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        team_id, member_id = pair.split(":", 1)
        conn.execute(
            """INSERT OR IGNORE INTO memberships
               (team_id, member_id, role, created_at) VALUES (?, ?, 'admin', ?)""",
            (team_id.strip(), member_id.strip(), now),
        )
    conn.commit()
