from tests.conftest import AUTHOR
from tests.test_notes import _create


def _put(client, note_id, version, offset, data):
    return client.put(
        f"/teams/eng/notes/{note_id}/content",
        json={"offset": offset, "data": data, "expected_version": version},
        headers=AUTHOR,
    )


def _revert(client, note_id, target, expected):
    return client.post(
        f"/teams/eng/notes/{note_id}/revert",
        json={"target_version": target, "expected_version": expected},
        headers=AUTHOR,
    )


def _content(client, note_id):
    return client.get(f"/teams/eng/notes/{note_id}", headers=AUTHOR).json()


def _version_content(client, note_id, version):
    return client.get(
        f"/teams/eng/notes/{note_id}/versions/{version}/content",
        headers=AUTHOR,
    )


def test_version_content_previews_history(client):
    n = _create(client, content="version one")
    _put(client, n["id"], 1, 11, " two")  # v2
    r1 = _version_content(client, n["id"], 1)
    assert r1.status_code == 200
    assert r1.json()["content"] == "version one"
    assert r1.json()["version"] == 1
    r2 = _version_content(client, n["id"], 2)
    assert r2.json()["content"] == "version one two"
    # Note itself is untouched by previewing.
    assert _content(client, n["id"])["version"] == 2


def test_version_content_resolves_metadata_only_versions(client):
    # Title bumps share the blob — asking for that version returns the
    # content version that actually holds the bytes.
    n = _create(client, content="body")
    client.patch(
        f"/teams/eng/notes/{n['id']}",
        json={"title": "renamed", "expected_version": 1},
        headers=AUTHOR,
    )
    r = _version_content(client, n["id"], 2)
    assert r.status_code == 200
    assert r.json()["version"] == 1  # no v2 blob exists
    assert r.json()["content"] == "body"


def test_version_content_errors(client):
    n = _create(client, content="x")
    # v0 predates all content -> nothing to resolve -> 400.
    assert _version_content(client, n["id"], 0).status_code == 400
    assert _version_content(client, "nope", 1).status_code == 404
    assert (
        client.get("/teams/eng/notes/nope/versions/1/content").status_code
        == 401
    )


def test_revert_restores_old_content_as_new_version(client):
    n = _create(client, content="version one")
    _put(client, n["id"], 1, 11, " two")  # v2: "version one two"
    resp = _revert(client, n["id"], target=1, expected=2)
    assert resp.status_code == 200
    assert resp.json()["version"] == 3
    assert _content(client, n["id"])["content"] == "version one"


def test_revert_preserves_history(client):
    n = _create(client, content="aaa")
    _put(client, n["id"], 1, 3, "bbb")  # v2
    _revert(client, n["id"], 1, 2)  # v3 = "aaa"
    # v2 content is still reachable by reverting forward to it? v2 blob
    # still exists; revert target resolves content versions <= target.
    versions = client.get(
        f"/teams/eng/notes/{n['id']}/versions", headers=AUTHOR
    ).json()
    assert versions["versions"] == [1, 2, 3]
    assert versions["current_version"] == 3


def test_revert_target_resolves_to_latest_content_version(client):
    n = _create(client, content="v1-content")
    # title bump -> v2 (no new blob), content write -> v3
    client.patch(
        f"/teams/eng/notes/{n['id']}",
        json={"title": "renamed", "expected_version": 1},
        headers=AUTHOR,
    )
    _put(client, n["id"], 2, 10, "-v3")
    # target=2 has no blob of its own; resolves to content v1
    resp = _revert(client, n["id"], target=2, expected=3)
    assert resp.status_code == 200
    assert _content(client, n["id"])["content"] == "v1-content"


def test_revert_stale_expected_version_409(client):
    n = _create(client, content="x")
    _put(client, n["id"], 1, 1, "y")
    resp = _revert(client, n["id"], target=1, expected=1)  # stale
    assert resp.status_code == 409
    assert resp.json()["current_version"] == 2


def test_revert_target_not_older_400(client):
    n = _create(client, content="x")
    resp = _revert(client, n["id"], target=1, expected=1)
    assert resp.status_code == 400


def test_revert_missing_note_404(client):
    resp = _revert(client, "nope", target=1, expected=1)
    assert resp.status_code == 404


def test_revert_cross_team_404(client):
    n = _create(client, team="eng")
    resp = client.post(
        "/teams/design/notes/" + n["id"] + "/revert",
        json={"target_version": 1, "expected_version": 1},
        headers=AUTHOR,
    )
    assert resp.status_code == 404
