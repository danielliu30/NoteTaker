import sqlite3

from app import db


def test_get_connection_enables_wal_and_foreign_keys(tmp_path, monkeypatch):
    db_path = tmp_path / "notes.db"
    conn = db.get_connection(db_path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.close()


def test_init_schema_creates_table_and_indexes(tmp_path):
    conn = sqlite3.connect(tmp_path / "notes.db")
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','index')"
        )
    }
    assert "notes" in names
    assert {
        "idx_notes_team",
        "idx_notes_team_author",
        "idx_notes_updated",
    } <= names
    conn.close()


def test_init_schema_is_idempotent(tmp_path):
    conn = sqlite3.connect(tmp_path / "notes.db")
    db.init_schema(conn)
    db.init_schema(conn)  # second call must not raise
    conn.close()
