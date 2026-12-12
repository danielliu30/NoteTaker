import pytest
from fastapi.testclient import TestClient

from app import db, queue, store
from app.main import app

AUTHOR = {"X-Author-Id": "alice"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Point the DB and blob store at a per-test tmp dir, then boot the app
    # (the `with` block runs the lifespan, which creates schema + dirs).
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "notes.db")
    monkeypatch.setattr(store, "BLOB_DIR", tmp_path / "blobs")
    monkeypatch.setattr(queue, "QUEUE_DIR", tmp_path / "queue")
    monkeypatch.setattr(queue, "DEAD_DIR", tmp_path / "queue" / "dead")
    # Keep the background worker asleep; tests drive process_pending()
    # manually so retries are deterministic.
    monkeypatch.setenv("BLUESATAQ_WORKER_INTERVAL", "3600")
    # Rate limit off by default — test_ratelimit.py enables it explicitly.
    monkeypatch.setenv("BLUESATAQ_RATE_LIMIT", "0")
    with TestClient(app) as c:
        # Seed memberships: alice admin on eng+design, bob editor on eng.
        conn = db.get_connection()
        try:
            for team, member, role in [
                ("eng", "alice", "admin"),
                ("design", "alice", "admin"),
                ("eng", "bob", "editor"),
            ]:
                conn.execute(
                    "INSERT OR IGNORE INTO memberships "
                    "(team_id, member_id, role, created_at) "
                    "VALUES (?, ?, ?, '2026-01-01')",
                    (team, member, role),
                )
            conn.commit()
        finally:
            conn.close()
        yield c


@pytest.fixture
def blob_dir(tmp_path, monkeypatch):
    # Isolated blob root for store-level unit tests.
    monkeypatch.setattr(store, "BLOB_DIR", tmp_path / "blobs")
    return store.BLOB_DIR
