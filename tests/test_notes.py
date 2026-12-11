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
    resp = client.post(
        "/teams/eng/notes", json={"title": "t"}, headers=AUTHOR
    )
    assert resp.status_code == 201
    assert resp.json()["size_bytes"] == 0


def test_create_note_requires_author(client):
    resp = client.post("/teams/eng/notes", json={"title": "t"})
    assert resp.status_code == 401


def test_create_note_rejects_empty_title(client):
    resp = client.post(
        "/teams/eng/notes", json={"title": ""}, headers=AUTHOR
    )
    assert resp.status_code == 422
