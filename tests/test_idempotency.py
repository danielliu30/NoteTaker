from tests.conftest import AUTHOR


def _post(client, title="t", content="c", headers=None):
    return client.post(
        "/teams/eng/notes",
        json={"title": title, "content": content},
        headers=headers or AUTHOR,
    )


def test_identical_create_dedupes(client):
    r1 = _post(client, title="ideas", content="same")
    r2 = _post(client, title="ideas", content="same")
    assert r1.status_code == 201
    assert r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]


def test_same_title_different_content_is_new_note(client):
    r1 = _post(client, title="ideas", content="one")
    r2 = _post(client, title="ideas", content="two")
    assert r1.json()["id"] != r2.json()["id"]


def test_explicit_idempotency_key_wins(client):
    h = {**AUTHOR, "Idempotency-Key": "client-key-1"}
    r1 = _post(client, title="a", content="first", headers=h)
    r2 = _post(client, title="different", content="payload", headers=h)
    # same explicit key -> dedupe to the first note even though payload differs
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]
    assert r2.json()["title"] == "a"


def test_dedupe_is_scoped_to_team(client):
    r1 = client.post(
        "/teams/eng/notes",
        json={"title": "t", "content": "c"},
        headers=AUTHOR,
    )
    r2 = client.post(
        "/teams/design/notes",
        json={"title": "t", "content": "c"},
        headers=AUTHOR,
    )
    assert r1.json()["id"] != r2.json()["id"]


def test_upload_dedupes_on_identical_file(client):
    payload = b"file-bytes"
    r1 = client.post(
        "/teams/eng/notes/upload",
        data={"title": "f"},
        files={"file": ("a.bin", payload)},
        headers=AUTHOR,
    )
    r2 = client.post(
        "/teams/eng/notes/upload",
        data={"title": "f"},
        files={"file": ("b.bin", payload)},
        headers=AUTHOR,
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]


def test_overlong_idempotency_key_is_hashed(client):
    # Client keys are stored verbatim — bound them. Overlong keys hash to
    # a deterministic value, so dedupe still works.
    key = "k" * 500
    r1 = client.post(
        "/teams/eng/notes",
        json={"title": "t1"},
        headers={**AUTHOR, "Idempotency-Key": key},
    )
    r2 = client.post(
        "/teams/eng/notes",
        json={"title": "t1"},
        headers={**AUTHOR, "Idempotency-Key": key},
    )
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    # stored key must be bounded
    assert len(r1.json()["idempotency_key"]) <= 100
