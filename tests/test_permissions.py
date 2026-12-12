from tests.conftest import AUTHOR
from tests.test_notes import _create

CAROL = {"X-Author-Id": "carol"}  # not a member of eng


def test_non_member_gets_403_on_reads(client):
    n = _create(client)
    assert (
        client.get(f"/teams/eng/notes/{n['id']}", headers=CAROL).status_code
        == 403
    )
    assert client.get("/teams/eng/notes", headers=CAROL).status_code == 403


def test_non_member_gets_403_on_writes(client):
    resp = client.post("/teams/eng/notes", json={"title": "t"}, headers=CAROL)
    assert resp.status_code == 403


def test_non_member_other_team_is_403(client):
    # alice is admin of design but the note lives in eng — carol isn't anywhere
    resp = client.get("/teams/eng/notes", headers=CAROL)
    assert resp.status_code == 403


def test_viewer_can_read_not_write(client):
    # add carol as viewer via admin endpoint
    r = client.put(
        "/teams/eng/members/carol",
        json={"role": "viewer"},
        headers=AUTHOR,
    )
    assert r.status_code == 200

    n = _create(client)
    assert (
        client.get(f"/teams/eng/notes/{n['id']}", headers=CAROL).status_code
        == 200
    )
    assert client.get("/teams/eng/notes", headers=CAROL).status_code == 200

    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 0, "data": "x", "expected_version": 1},
        headers=CAROL,
    )
    assert resp.status_code == 403
    resp = client.post("/teams/eng/notes", json={"title": "no"}, headers=CAROL)
    assert resp.status_code == 403


def test_editor_can_write_not_delete(client):
    n = _create(client)
    # bob is seeded as editor on eng
    resp = client.put(
        f"/teams/eng/notes/{n['id']}/content",
        json={"offset": 0, "data": "x", "expected_version": 1},
        headers={"X-Author-Id": "bob"},
    )
    assert resp.status_code == 200
    resp = client.delete(
        f"/teams/eng/notes/{n['id']}?version=2",
        headers={"X-Author-Id": "bob"},
    )
    assert resp.status_code == 403


def test_admin_can_delete(client):
    n = _create(client)
    resp = client.delete(
        f"/teams/eng/notes/{n['id']}?version=1", headers=AUTHOR
    )
    assert resp.status_code == 204


def _make_editor(client, member="carol"):
    client.put(
        f"/teams/eng/members/{member}",
        json={"role": "editor"},
        headers=AUTHOR,
    )
    return {"X-Author-Id": member}


def test_author_can_delete_own_note(client):
    carol = _make_editor(client)
    resp = client.post(
        "/teams/eng/notes", json={"title": "mine"}, headers=carol
    )
    n = resp.json()
    resp = client.delete(f"/teams/eng/notes/{n['id']}?version=1", headers=carol)
    assert resp.status_code == 204


def test_editor_cannot_delete_others_note(client):
    carol = _make_editor(client)
    n = _create(client)  # alice's note
    resp = client.delete(f"/teams/eng/notes/{n['id']}?version=1", headers=carol)
    assert resp.status_code == 403


def test_admin_can_delete_any_note(client):
    carol = _make_editor(client)
    n = _create(client, title="alice note")
    resp = client.delete(f"/teams/eng/notes/{n['id']}?version=1", headers=carol)
    assert resp.status_code == 403
    # promote carol to admin -> can delete
    client.put(
        "/teams/eng/members/carol", json={"role": "admin"}, headers=AUTHOR
    )
    resp = client.delete(f"/teams/eng/notes/{n['id']}?version=1", headers=carol)
    assert resp.status_code == 204
