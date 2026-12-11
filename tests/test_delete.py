from app import store
from tests.conftest import AUTHOR
from tests.test_notes import _create


def test_delete_note_removes_it(client):
    n = _create(client, content="bye")
    resp = client.delete(
        f"/teams/eng/notes/{n['id']}?version=1", headers=AUTHOR
    )
    assert resp.status_code == 204
    assert (
        client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR).status_code
        == 404
    )
    assert store.list_versions(n["id"]) == []


def test_delete_with_if_match_header(client):
    n = _create(client)
    resp = client.delete(
        f"/teams/eng/notes/{n['id']}",
        headers={**AUTHOR, "If-Match": n["etag"]},
    )
    assert resp.status_code == 204


def test_delete_stale_version_409(client):
    n = _create(client)
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 0, "data": "x", "expected_version": 1},
        headers=AUTHOR,
    )
    assert resp.status_code == 200  # now v2
    resp = client.delete(
        f"/teams/eng/notes/{n['id']}?version=1", headers=AUTHOR
    )
    assert resp.status_code == 409
    assert resp.json()["current_version"] == 2


def test_delete_requires_version(client):
    n = _create(client)
    resp = client.delete(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    assert resp.status_code == 400


def test_delete_cross_team_404(client):
    n = _create(client, team="eng")
    resp = client.delete(
        f"/teams/design/notes/{n['id']}?version=1", headers=AUTHOR
    )
    assert resp.status_code == 404


def test_delete_then_recreate_same_title(client):
    n = _create(client, title="t")
    client.delete(f"/teams/eng/notes/{n['id']}?version=1", headers=AUTHOR)
    n2 = _create(client, title="t")
    assert n2["id"] != n["id"]
