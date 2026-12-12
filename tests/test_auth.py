from tests.conftest import AUTHOR
from tests.test_notes import _create


def test_all_endpoints_require_author_header(client):
    n = _create(client)
    checks = [
        client.get(f"/teams/eng/notes/{n['id']}"),
        client.get("/teams/eng/notes"),
        client.put(
            f"/teams/eng/notes/{n['id']}/content",
            json={"offset": 0, "data": "x", "expected_version": 1},
        ),
        client.patch(
            f"/teams/eng/notes/{n['id']}",
            json={"title": "x", "expected_version": 1},
        ),
        client.delete(f"/teams/eng/notes/{n['id']}?version=1"),
    ]
    for resp in checks:
        assert resp.status_code == 401


def test_different_author_can_write(client):
    # MVP: any team member may edit any team note — authN only, no authZ.
    n = _create(client)
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 0, "data": "z", "expected_version": 1},
        headers={"X-Author-Id": "bob"},
    )
    assert resp.status_code == 200


def test_health_needs_no_auth(client):
    assert client.get("/health").status_code == 200


def test_invalid_author_id_rejected(client):
    r = client.get("/teams/eng/notes", headers={"X-Author-Id": "bad id!"})
    assert r.status_code == 400


def test_oversized_author_id_rejected(client):
    r = client.get("/teams/eng/notes", headers={"X-Author-Id": "a" * 100})
    assert r.status_code == 400


def test_invalid_team_id_rejected(client):
    r = client.get("/teams/bad%20team/notes", headers=AUTHOR)
    assert r.status_code == 400
