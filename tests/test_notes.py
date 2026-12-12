from tests.conftest import AUTHOR


def test_create_note(client):
    resp = client.post(
        "/teams/eng/notes",
        json={"title": "standup", "content": "ship it"},
        headers=AUTHOR,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["team_id"] == "eng"
    assert body["author_id"] == "alice"
    assert body["title"] == "standup"
    assert body["version"] == 1
    assert body["size_bytes"] == len("ship it")
    assert body["etag"].endswith(":v1")
    assert body["id"]


def test_create_note_empty_content(client):
    resp = client.post("/teams/eng/notes", json={"title": "t"}, headers=AUTHOR)
    assert resp.status_code == 201
    assert resp.json()["size_bytes"] == 0


def test_create_note_requires_author(client):
    resp = client.post("/teams/eng/notes", json={"title": "t"})
    assert resp.status_code == 401


def test_create_note_rejects_empty_title(client):
    resp = client.post("/teams/eng/notes", json={"title": ""}, headers=AUTHOR)
    assert resp.status_code == 422


def _create(client, team="eng", title="n", content=""):
    resp = client.post(
        f"/teams/{team}/notes",
        json={"title": title, "content": content},
        headers=AUTHOR,
    )
    assert resp.status_code == 201
    return resp.json()


def test_get_note_returns_content(client):
    n = _create(client, content="hello world")
    resp = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    assert resp.status_code == 200
    body = resp.json()
    assert body["content"] == "hello world"
    assert body["version"] == 1


def test_get_note_cross_team_is_404(client):
    n = _create(client, team="eng")
    resp = client.get(f"/teams/design/notes/{n['id']}", headers=AUTHOR)
    assert resp.status_code == 404


def test_get_note_missing_is_404(client):
    resp = client.get("/teams/eng/notes/nope", headers=AUTHOR)
    assert resp.status_code == 404


def test_list_notes_metadata_only(client):
    _create(client, title="alpha", content="x" * 100)
    _create(client, title="beta")
    resp = client.get("/teams/eng/notes", headers=AUTHOR)
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 2
    assert all("content" not in i for i in items)
    assert {i["title"] for i in items} == {"alpha", "beta"}


def test_list_notes_scoped_to_team(client):
    _create(client, team="eng")
    _create(client, team="design")
    resp = client.get("/teams/eng/notes", headers=AUTHOR)
    assert len(resp.json()) == 1


def test_list_notes_filters(client):
    _create(client, title="standup notes")
    _create(client, title="retro")
    resp = client.get("/teams/eng/notes?q=STAND", headers=AUTHOR)
    assert [i["title"] for i in resp.json()] == ["standup notes"]
    resp = client.get("/teams/eng/notes?author_id=alice", headers=AUTHOR)
    assert len(resp.json()) == 2
    resp = client.get("/teams/eng/notes?author_id=bob", headers=AUTHOR)
    assert resp.json() == []


def test_list_notes_pagination(client):
    for i in range(5):
        _create(client, title=f"n{i}")
    r1 = client.get("/teams/eng/notes?limit=2&offset=0", headers=AUTHOR)
    assert len(r1.json()) == 2
    assert r1.headers["X-Total-Count"] == "5"
    r2 = client.get("/teams/eng/notes?limit=2&offset=2", headers=AUTHOR)
    assert len(r2.json()) == 2
    # Pages don't overlap (ordered by updated_at DESC; all same-second
    # timestamps still produce a stable row order via rowid tiebreak? —
    # assert disjoint ids regardless of order).
    assert {n["id"] for n in r1.json()} & {n["id"] for n in r2.json()} == set()
    r3 = client.get("/teams/eng/notes?limit=2&offset=4", headers=AUTHOR)
    assert len(r3.json()) == 1
    assert r3.headers["X-Total-Count"] == "5"


def test_list_notes_total_counts_filters(client):
    _create(client, title="keep me")
    _create(client, title="drop me")
    resp = client.get("/teams/eng/notes?q=keep", headers=AUTHOR)
    assert resp.headers["X-Total-Count"] == "1"


def test_list_notes_pagination_bounds(client):
    assert (
        client.get("/teams/eng/notes?limit=0", headers=AUTHOR).status_code
        == 422
    )
    assert (
        client.get("/teams/eng/notes?limit=1001", headers=AUTHOR).status_code
        == 422
    )
    assert (
        client.get("/teams/eng/notes?offset=-1", headers=AUTHOR).status_code
        == 422
    )


def test_validation_error_shape_is_consistent(client):
    # Every error body uses {"detail": str}; FastAPI's default 422 puts an
    # array in detail — the handler normalizes it.
    r = client.post("/teams/eng/notes", json={"title": ""}, headers=AUTHOR)
    assert r.status_code == 422
    body = r.json()
    assert isinstance(body["detail"], str)
    assert "errors" in body


def test_versions_excludes_uncommitted_orphan_blobs(client):
    # A crashed writer can leave a v{n} dir the row never referenced
    # (publish succeeded, commit didn't). /versions must only list
    # committed history — an orphan is not a revert target.
    from app import store

    n = client.post(
        "/teams/eng/notes", json={"title": "n", "content": "v1"}, headers=AUTHOR
    ).json()
    store.write_blob(n["id"], 99, b"orphaned content")
    r = client.get(f"/teams/eng/notes/{n['id']}/versions", headers=AUTHOR)
    assert r.status_code == 200
    body = r.json()
    assert 99 not in body["versions"]
    assert body["versions"] == [1]


def test_torn_blob_read_returns_404_not_corrupt_data(client, monkeypatch):
    # If delete_blobs' rmtree lands mid-read, read_blob_ref can return a
    # truncated chunk set with no error. size_bytes must catch it — a torn
    # read is reported as gone, never served as valid content.
    from app import store

    n = client.post(
        "/teams/eng/notes",
        json={"title": "n", "content": "hello world"},
        headers=AUTHOR,
    ).json()
    monkeypatch.setattr(store, "read_blob_ref", lambda ref: b"hello")
    r = client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    assert r.status_code == 404
