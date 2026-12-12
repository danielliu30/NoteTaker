import sqlite3

from app import db
from tests.conftest import AUTHOR


def test_admin_can_add_member(client):
    resp = client.put(
        "/teams/eng/members/carol", json={"role": "editor"}, headers=AUTHOR
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "editor"

    # carol can now write
    resp = client.post(
        "/teams/eng/notes",
        json={"title": "hi"},
        headers={"X-Author-Id": "carol"},
    )
    assert resp.status_code == 201


def test_upsert_changes_role(client):
    client.put(
        "/teams/eng/members/carol", json={"role": "viewer"}, headers=AUTHOR
    )
    resp = client.put(
        "/teams/eng/members/carol", json={"role": "admin"}, headers=AUTHOR
    )
    assert resp.json()["role"] == "admin"


def test_non_admin_cannot_manage_members(client):
    bob = {"X-Author-Id": "bob"}  # editor
    assert (
        client.put(
            "/teams/eng/members/eve", json={"role": "viewer"}, headers=bob
        ).status_code
        == 403
    )
    assert client.get("/teams/eng/members", headers=bob).status_code == 403


def test_list_members(client):
    resp = client.get("/teams/eng/members", headers=AUTHOR)
    assert resp.status_code == 200
    members = {m["member_id"]: m["role"] for m in resp.json()}
    assert members["alice"] == "admin"
    assert members["bob"] == "editor"


def test_remove_member(client):
    client.put(
        "/teams/eng/members/carol", json={"role": "viewer"}, headers=AUTHOR
    )
    resp = client.delete("/teams/eng/members/carol", headers=AUTHOR)
    assert resp.status_code == 204
    assert (
        client.delete("/teams/eng/members/carol", headers=AUTHOR).status_code
        == 404
    )


def test_cannot_demote_last_admin(client):
    resp = client.put(
        "/teams/eng/members/alice", json={"role": "viewer"}, headers=AUTHOR
    )
    assert resp.status_code == 400


def test_seed_admins_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BLUESATAQ_ADMINS", "teamx:zoe, teamy:yan")
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    db.seed_admins(conn)
    rows = conn.execute(
        "SELECT team_id, member_id, role FROM memberships ORDER BY team_id"
    ).fetchall()
    assert [(r["team_id"], r["member_id"], r["role"]) for r in rows] == [
        ("teamx", "zoe", "admin"),
        ("teamy", "yan", "admin"),
    ]
    conn.close()
