import pytest
from fastapi.testclient import TestClient

from app import db, store
from app.main import app

AUTHOR = {"X-Author-Id": "alice"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Point the DB and blob store at a per-test tmp dir, then boot the app
    # (the `with` block runs the lifespan, which creates schema + dirs).
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "notes.db")
    monkeypatch.setattr(store, "BLOB_DIR", tmp_path / "blobs")
    with TestClient(app) as c:
        yield c


@pytest.fixture
def blob_dir(tmp_path, monkeypatch):
    # Isolated blob root for store-level unit tests.
    monkeypatch.setattr(store, "BLOB_DIR", tmp_path / "blobs")
    return store.BLOB_DIR
