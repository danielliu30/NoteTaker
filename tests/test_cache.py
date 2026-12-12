from app import store
from app.cache import BlobCache
from tests.conftest import AUTHOR
from tests.test_notes import _create


def test_lru_eviction():
    c = BlobCache(maxsize=2)
    c.put("a", b"1")
    c.put("b", b"2")
    c.get("a")  # touch a so b is oldest
    c.put("c", b"3")
    assert c.get("b") is None
    assert c.get("a") == b"1"
    assert c.get("c") == b"3"


def test_get_note_served_from_cache(client, monkeypatch):
    n = _create(client, content="cached")
    first = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    assert first.json()["content"] == "cached"

    # If the blob were re-read from disk this would raise — proving the
    # second GET came from cache.
    monkeypatch.setattr(
        store,
        "read_blob_ref",
        lambda ref: (_ for _ in ()).throw(AssertionError),
    )
    second = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    assert second.json()["content"] == "cached"


def test_new_version_misses_cache(client):
    n = _create(client, content="v1")
    client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 2, "data": "2", "expected_version": 1},
        headers=AUTHOR,
    )
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "v12"
    assert got["version"] == 2
