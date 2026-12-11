import asyncio
import json
import sqlite3
from pathlib import Path

from app import notes, queue, worker
from tests.conftest import AUTHOR


def _make_all_eligible():
    # Backoff would otherwise delay retries; tests force eligibility.
    for p in Path(queue.QUEUE_DIR).glob("*.json"):
        meta = json.loads(p.read_text())
        meta["next_attempt"] = 0
        p.write_text(json.dumps(meta))


def test_failed_write_is_queued_then_replayed(client, monkeypatch):
    calls = []
    real_create = notes.create_note

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_create(*args, **kwargs)

    monkeypatch.setattr(notes, "create_note", flaky)
    resp = client.post(
        "/teams/eng/notes",
        json={"title": "retry me", "content": "data"},
        headers=AUTHOR,
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "queued"
    # not yet applied
    assert client.get("/teams/eng/notes", headers=AUTHOR).json() == []

    monkeypatch.setattr(notes, "create_note", real_create)
    assert asyncio.run(worker.process_pending()) == 1

    items = client.get("/teams/eng/notes", headers=AUTHOR).json()
    assert len(items) == 1
    assert items[0]["title"] == "retry me"


def test_persistent_failure_goes_to_dead_letter(client, monkeypatch):
    def always_fail(*args, **kwargs):
        raise sqlite3.OperationalError("db down")

    monkeypatch.setattr(notes, "create_note", always_fail)
    resp = client.post(
        "/teams/eng/notes", json={"title": "t"}, headers=AUTHOR
    )
    assert resp.status_code == 202

    # Each process_pending replays once; the replay hits the same patched
    # failure -> 500 -> reschedule. After MAX_ATTEMPTS it's dead-lettered.
    for _ in range(queue.MAX_ATTEMPTS):
        _make_all_eligible()
        asyncio.run(worker.process_pending())

    assert queue.pending() == []
    assert list(queue.DEAD_DIR.glob("*.json"))


def test_reads_are_not_queued_on_failure(client, monkeypatch):
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("db down")

    monkeypatch.setattr(notes, "list_notes", fail)
    resp = client.get("/teams/eng/notes", headers=AUTHOR)
    assert resp.status_code == 500
    assert queue.pending() == []
