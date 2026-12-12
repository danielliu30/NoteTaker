from tests.conftest import AUTHOR
from tests.test_notes import _create


def _put(client, note_id, version, offset, data):
    return client.put(
        f"/teams/eng/notes/{note_id}/content",
        json={"offset": offset, "data": data, "expected_version": version},
        headers=AUTHOR,
    )


def test_chunked_append_reconstructs_content(client):
    n = _create(client, content="")
    pieces = ["Hello, ", "world", "!"]
    version = 1
    offset = 0
    for i, p in enumerate(pieces):
        resp = _put(client, n["id"], version, offset, p)
        assert resp.status_code == 200
        version = resp.json()["version"]
        offset += len(p.encode())
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "Hello, world!"
    assert got["version"] == 4


def test_chunked_read_returns_slice_and_headers(client):
    n = _create(client, content="hello world")
    resp = client.get(
        f"/teams/eng/notes/{n['id']}?offset=6&length=5", headers=AUTHOR
    )
    assert resp.status_code == 200
    assert resp.content == b"world"
    assert resp.headers["x-note-version"] == "1"
    assert resp.headers["x-note-size"] == "11"
    assert resp.headers["content-range"] == "bytes 6-10/11"


def test_chunked_read_length_clamped_to_end(client):
    n = _create(client, content="hello")
    resp = client.get(
        f"/teams/eng/notes/{n['id']}?offset=3&length=100", headers=AUTHOR
    )
    assert resp.content == b"lo"
    assert resp.headers["content-range"] == "bytes 3-4/5"


def test_chunked_read_offset_past_end_400(client):
    n = _create(client, content="hi")
    resp = client.get(
        f"/teams/eng/notes/{n['id']}?offset=5", headers=AUTHOR
    )
    assert resp.status_code == 400


def test_range_header_read(client):
    n = _create(client, content="hello world")
    resp = client.get(
        f"/teams/eng/notes/{n['id']}",
        headers={**AUTHOR, "Range": "bytes=0-4"},
    )
    assert resp.content == b"hello"
    assert resp.headers["content-range"] == "bytes 0-4/11"


def test_range_header_suffix_reads_last_bytes(client):
    # RFC 7233 suffix form: bytes=-N means the LAST N bytes, not the first.
    n = _create(client, content="hello world")
    resp = client.get(
        f"/teams/eng/notes/{n['id']}",
        headers={**AUTHOR, "Range": "bytes=-5"},
    )
    assert resp.content == b"world"
    assert resp.headers["content-range"] == "bytes 6-10/11"


def test_write_offset_beyond_size_rejected(client):
    n = _create(client, content="abc")
    resp = _put(client, n["id"], 1, offset=10, data="x")
    assert resp.status_code == 400


def test_write_at_size_appends(client):
    n = _create(client, content="abc")
    resp = _put(client, n["id"], 1, offset=3, data="def")
    assert resp.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "abcdef"


def test_overwrite_partial_span(client):
    n = _create(client, content="hello world")
    # data replaces exactly len(data) bytes at offset: "wo" -> "XX",
    # giving "hello XXrld" (same length).
    resp = _put(client, n["id"], 1, offset=6, data="XX")
    assert resp.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "hello XXrld"
    assert got["size_bytes"] == 11


def test_truncate_replaces_whole_content(client):
    n = _create(client, content="a much longer original note body")
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={
            "offset": 0,
            "data": "short",
            "expected_version": 1,
            "truncate": True,
        },
        headers=AUTHOR,
    )
    assert resp.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).json()
    assert got["content"] == "short"  # no trailing garbage from old content
    assert got["size_bytes"] == 5


def test_truncate_binary(client):
    n = _create(client, content="x" * 1000)
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content?expected_version=1&truncate=true",
        content=b"tiny",
        headers={**AUTHOR, "Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 200
    got = client.get(f"/teams/eng/notes/{n['id']}?raw=1", headers=AUTHOR)
    assert got.content == b"tiny"


def test_chunked_write_requires_current_version(client):
    n = _create(client, content="abc")
    _put(client, n["id"], 1, 3, "d")
    resp = _put(client, n["id"], 1, 4, "e")  # stale
    assert resp.status_code == 409


def test_malformed_range_header_416(client):
    n = _create(client, content="hello world")
    for bad in ("bytes=abc-def", "bytes=5-3", "bytes=99-100", "bytes=-0"):
        resp = client.get(
            f"/teams/eng/notes/{n['id']}",
            headers={**AUTHOR, "Range": bad},
        )
        assert resp.status_code == 416, bad
        assert resp.headers["content-range"] == "bytes */11"


def test_non_bytes_range_unit_ignored(client):
    # RFC 7233: servers may ignore range units they don't understand —
    # a non-bytes unit falls through to the full-content response.
    n = _create(client, content="hello world")
    resp = client.get(
        f"/teams/eng/notes/{n['id']}",
        headers={**AUTHOR, "Range": "items=0-4"},
    )
    assert resp.status_code == 200
    assert resp.json()["content"] == "hello world"
