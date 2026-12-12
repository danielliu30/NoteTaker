"""Size-limit enforcement: notes are bounded so a large upload can't OOM
the worker. The bound defaults to RAM/8 (clamped 16MiB–1GiB) and is
overridable via BLUESATAQ_MAX_NOTE_BYTES; tests monkeypatch the constant.
"""

import pytest

from app import store

AUTHOR = {"X-Author-Id": "alice"}


@pytest.fixture
def tiny_limit(monkeypatch):
    monkeypatch.setattr(store, "MAX_NOTE_BYTES", 1024)


def test_create_over_limit_413(client, tiny_limit):
    r = client.post(
        "/teams/eng/notes",
        json={"title": "big", "content": "x" * 2048},
        headers=AUTHOR,
    )
    assert r.status_code == 413
    assert "maximum size" in r.json()["detail"]


def test_create_at_limit_ok(client, tiny_limit):
    r = client.post(
        "/teams/eng/notes",
        json={"title": "ok", "content": "x" * 1024},
        headers=AUTHOR,
    )
    assert r.status_code == 201


def test_upload_over_limit_413(client, tiny_limit):
    r = client.post(
        "/teams/eng/notes/upload",
        data={"title": "big.bin"},
        files={"file": ("big.bin", b"x" * 2048, "application/octet-stream")},
        headers=AUTHOR,
    )
    assert r.status_code == 413


def test_write_past_limit_413(client, tiny_limit):
    n = client.post(
        "/teams/eng/notes",
        json={"title": "n", "content": "x" * 512},
        headers=AUTHOR,
    ).json()
    # append 600 bytes at offset 512 -> 1112 > 1024 limit
    r = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        content=b"y" * 600,
        params={"offset": 512, "expected_version": 1},
        headers={**AUTHOR, "Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 413
    # note must be untouched
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["version"] == 1 and got["size_bytes"] == 512


def test_truncate_over_limit_413(client, tiny_limit):
    n = client.post(
        "/teams/eng/notes",
        json={"title": "n", "content": "x" * 100},
        headers=AUTHOR,
    ).json()
    r = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={
            "offset": 0,
            "data": "y" * 2000,
            "expected_version": 1,
            "truncate": True,
        },
        headers=AUTHOR,
    )
    assert r.status_code == 413


def test_revert_never_exceeds_limit(client, monkeypatch):
    # Shrink the limit AFTER content exists: revert target is within the
    # old limit but over the new one — must still succeed? No: revert
    # writes existing (already-accepted) content forward; the size check
    # applies to new_data which equals old accepted content. If the limit
    # shrank below it, rejecting is correct and safe.
    monkeypatch.setattr(store, "MAX_NOTE_BYTES", 2048)
    n = client.post(
        "/teams/eng/notes",
        json={"title": "n", "content": "a" * 1500},
        headers=AUTHOR,
    ).json()
    client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={
            "offset": 0,
            "data": "b" * 1500,
            "expected_version": 1,
            "truncate": True,
        },
        headers=AUTHOR,
    )
    monkeypatch.setattr(store, "MAX_NOTE_BYTES", 1000)
    r = client.post(
        f"/teams/eng/notes/{n['id']}/revert",
        json={"target_version": 1, "expected_version": 2},
        headers=AUTHOR,
    )
    # 1500 > 1000 -> 413 is the consistent answer
    assert r.status_code == 413
