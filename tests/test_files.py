from app import store
from tests.conftest import AUTHOR
from tests.test_notes import _create


def test_upload_text_file(client):
    resp = client.post(
        "/teams/eng/notes/upload",
        data={"title": "readme"},
        files={"file": ("notes.txt", b"file body here", "text/plain")},
        headers=AUTHOR,
    )
    assert resp.status_code == 201
    n = resp.json()
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "file body here"


def test_upload_binary_file_roundtrip(client):
    payload = bytes(range(256)) * 4  # binary, not valid UTF-8
    resp = client.post(
        "/teams/eng/notes/upload",
        data={"title": "blob"},
        files={"file": ("data.bin", payload, "application/octet-stream")},
        headers=AUTHOR,
    )
    assert resp.status_code == 201
    n = resp.json()
    got = client.get(
        f"/teams/eng/notes/{n['id']}?raw=1", headers=AUTHOR
    )
    assert got.content == payload
    assert got.headers["x-note-size"] == str(len(payload))


def test_raw_get_returns_full_bytes(client):
    n = _create(client, content="hello")
    resp = client.get(f"/teams/eng/notes/{n['id']}?raw=1", headers=AUTHOR)
    assert resp.content == b"hello"
    assert resp.headers["content-range"] == "bytes 0-4/5"


def test_binary_chunked_write(client):
    n = _create(client, content="")
    # append 100KB in two octet-stream writes — store chunks internally
    payload = b"y" * (store.CHUNK_SIZE + 100)
    first = client.put(
        f"/teams/eng/notes/{n['id']}/content?offset=0&expected_version=1",
        content=payload[: store.CHUNK_SIZE],
        headers={**AUTHOR, "Content-Type": "application/octet-stream"},
    )
    assert first.status_code == 200
    second = client.put(
        f"/teams/eng/notes/{n['id']}/content?offset={store.CHUNK_SIZE}&expected_version=2",
        content=payload[store.CHUNK_SIZE :],
        headers={**AUTHOR, "Content-Type": "application/octet-stream"},
    )
    assert second.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}?raw=1", headers=AUTHOR)
    assert got.content == payload


def test_binary_write_requires_params(client):
    n = _create(client)
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        content=b"data",
        headers={**AUTHOR, "Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 400


def test_unsupported_content_type_415(client):
    n = _create(client)
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        content=b"plain text body",
        headers={**AUTHOR, "Content-Type": "text/plain"},
    )
    assert resp.status_code == 415


def test_json_write_still_works(client):
    n = _create(client, content="ab")
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 2, "data": "cd", "expected_version": 1},
        headers=AUTHOR,
    )
    assert resp.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "abcd"
