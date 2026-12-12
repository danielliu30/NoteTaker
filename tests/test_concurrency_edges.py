"""Concurrency edge cases: races that must resolve to exactly one winner
or a clean, consistent failure — never corruption or double-apply."""

import threading

from tests.conftest import AUTHOR
from tests.test_notes import _create


def _race(client, fn, n=2):
    results = []
    lock = threading.Lock()

    def run(arg):
        r = fn(arg)
        with lock:
            results.append(r)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_identical_creates_dedupe(client):
    # Same payload -> same idempotency key -> exactly one note stored.
    def create(_):
        return client.post(
            "/teams/eng/notes",
            json={"title": "dup", "content": "same"},
            headers=AUTHOR,
        )

    results = _race(client, create)
    ids = {r.json()["id"] for r in results}
    assert len(ids) == 1
    assert sorted(r.status_code for r in results) == [200, 201]
    assert len(client.get("/teams/eng/notes", headers=AUTHOR).json()) == 1


def test_concurrent_different_creates_both_succeed(client):
    def create(i):
        return client.post(
            "/teams/eng/notes",
            json={"title": f"n{i}", "content": f"c{i}"},
            headers=AUTHOR,
        )

    results = _race(client, create)
    assert all(r.status_code == 201 for r in results)
    assert len({r.json()["id"] for r in results}) == 2


def test_concurrent_write_vs_delete_one_wins(client):
    n = _create(client, content="base")
    note_id = n["id"]

    def write(_):
        return client.put(
            f"/teams/eng/notes/{note_id}/content",
            json={"offset": 4, "data": "X", "expected_version": 1},
            headers=AUTHOR,
        ).status_code

    def delete(_):
        return client.delete(
            f"/teams/eng/notes/{note_id}?version=1", headers=AUTHOR
        ).status_code

    results = _race(client, lambda i: write(i) if i == 0 else delete(i))
    # write wins -> [200, 409]; delete wins -> [204, 404]
    assert sorted(results) in ([200, 409], [204, 404])

    # whichever won, final state must be consistent
    got = client.get(f"/teams/eng/notes/{note_id}", headers=AUTHOR)
    if 204 in results:
        assert got.status_code == 404
    else:
        assert got.status_code == 200
        assert got.json()["content"] == "baseX"


def test_concurrent_title_and_content_writes_no_lost_update(client):
    n = _create(client, content="body")
    note_id = n["id"]

    def title(_):
        return client.patch(
            f"/teams/eng/notes/{note_id}",
            json={"title": "new", "expected_version": 1},
            headers=AUTHOR,
        ).status_code

    def content(_):
        return client.put(
            f"/teams/eng/notes/{note_id}/content",
            json={"offset": 4, "data": "!", "expected_version": 1},
            headers=AUTHOR,
        ).status_code

    results = _race(client, lambda i: title(i) if i == 0 else content(i))
    # Both mutate the same version counter -> exactly one CAS wins.
    assert sorted(results) == [200, 409]

    got = client.get(f"/teams/eng/notes/{note_id}", headers=AUTHOR).json()
    # Loser got 409; retry it against the new version and both land.
    if got["title"] == "new":
        r = client.put(
            f"/teams/eng/notes/{note_id}/content",
            json={"offset": 4, "data": "!", "expected_version": got["version"]},
            headers=AUTHOR,
        )
        assert r.status_code == 200
    else:
        r = client.patch(
            f"/teams/eng/notes/{note_id}",
            json={"title": "new", "expected_version": got["version"]},
            headers=AUTHOR,
        )
        assert r.status_code == 200
    final = client.get(f"/teams/eng/notes/{note_id}", headers=AUTHOR).json()
    assert final["title"] == "new"
    assert final["content"] == "body!"


def test_concurrent_reverts_single_winner(client):
    n = _create(client, content="one")
    client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 3, "data": "two", "expected_version": 1},
        headers=AUTHOR,
    )

    def revert(_):
        return client.post(
            f"/teams/eng/notes/{n['id']}/revert",
            json={"target_version": 1, "expected_version": 2},
            headers=AUTHOR,
        ).status_code

    results = _race(client, revert)
    assert sorted(results) == [200, 409]


def test_concurrent_chunked_writes_serialize(client):
    # Two writers appending different chunks at the same offset/version:
    # one wins, the other must 409 — never interleaved content.
    n = _create(client, content="")
    note_id = n["id"]

    def write(data):
        return client.put(
            f"/teams/eng/notes/{note_id}/content",
            json={"offset": 0, "data": data, "expected_version": 1},
            headers=AUTHOR,
        ).status_code

    results = _race(client, lambda i: write("AAAA" if i == 0 else "BBBB"))
    assert sorted(results) == [200, 409]
    content = client.get(f"/teams/eng/notes/{note_id}", headers=AUTHOR).json()[
        "content"
    ]
    assert content in ("AAAA", "BBBB")  # never "AAAABBBB" or mixed
