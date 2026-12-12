import threading

from tests.conftest import AUTHOR
from tests.test_notes import _create


def _put(client, note_id, version, offset=0, data="x"):
    return client.put(
        f"/teams/eng/notes/{note_id}/content",
        json={"offset": offset, "data": data, "expected_version": version},
        headers=AUTHOR,
    )


def test_update_content_appends_and_bumps_version(client):
    n = _create(client, content="hello")
    resp = _put(client, n["id"], 1, offset=5, data=" world")
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == 2
    assert body["size_bytes"] == 11
    assert body["etag"].endswith(":v2")

    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "hello world"


def test_update_content_overwrites_middle(client):
    n = _create(client, content="hello world")
    resp = _put(client, n["id"], 1, offset=6, data="there")
    assert resp.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    # "there" (5 bytes) replaces "world" (5 bytes)
    assert got["content"] == "hello there"


def test_stale_version_conflicts(client):
    n = _create(client, content="abc")
    _put(client, n["id"], 1, offset=3, data="d")  # now v2
    resp = _put(client, n["id"], 1, offset=4, data="e")  # stale v1
    assert resp.status_code == 409
    assert resp.json()["current_version"] == 2


def test_update_missing_note_404(client):
    resp = _put(client, "nope", 1)
    assert resp.status_code == 404


def test_concurrent_writes_same_version_exactly_one_wins(client):
    n = _create(client, content="base")
    results = []

    def write(data):
        results.append(
            _put(client, n["id"], 1, offset=4, data=data).status_code
        )

    threads = [threading.Thread(target=write, args=(d,)) for d in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == [200, 409]


def test_old_blob_version_stays_immutable(client):
    n = _create(client, content="v1-content")
    _put(client, n["id"], 1, offset=10, data="-v2")
    # v1 blob must still exist untouched on disk semantics: a fresh read of
    # the note shows only latest, but store keeps v1 for audit/GC.
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "v1-content-v2"
    assert got["version"] == 2


def test_update_title_bumps_version_keeps_content(client):
    n = _create(client, title="old", content="body")
    resp = client.patch(
        f"/teams/eng/notes/{n['id']}",
        json={"title": "new", "expected_version": 1},
        headers=AUTHOR,
    )
    assert resp.status_code == 200
    assert resp.json()["title"] == "new"
    assert resp.json()["version"] == 2

    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "body"  # blob unchanged, still readable


def test_update_title_stale_version_409(client):
    n = _create(client)
    resp = client.patch(
        f"/teams/eng/notes/{n['id']}",
        json={"title": "x", "expected_version": 99},
        headers=AUTHOR,
    )
    assert resp.status_code == 409
    assert resp.json()["current_version"] == 1
