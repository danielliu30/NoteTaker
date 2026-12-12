"""End-to-end journeys: realistic multi-step flows exercising every
endpoint the way a client would, including failure and recovery paths."""

from tests.conftest import AUTHOR

H = AUTHOR


def test_full_note_lifecycle(client):
    # 1. admin bootstraps a member
    client.put("/teams/eng/members/carol", json={"role": "editor"}, headers=H)
    carol = {"X-Author-Id": "carol"}

    # 2. carol captures a note (manual entry)
    r = client.post(
        "/teams/eng/notes",
        json={"title": "project ideas", "content": "initial draft"},
        headers=carol,
    )
    assert r.status_code == 201
    note = r.json()
    nid = note["id"]

    # 3. alice (admin) finds it via list + title search
    items = client.get("/teams/eng/notes?q=project", headers=H).json()
    assert [i["id"] for i in items] == [nid]

    # 4. carol edits content in chunks (append)
    v = note["version"]
    for chunk in (" more", " detail"):
        r = client.put(
            f"/teams/eng/notes/{nid}/content",
            json={
                "offset": _size(client, nid),
                "data": chunk,
                "expected_version": v,
            },
            headers=carol,
        )
        assert r.status_code == 200
        v = r.json()["version"]

    # 5. stale write rejected, client recovers with fresh version
    r = client.put(
        f"/teams/eng/notes/{nid}/content",
        json={"offset": 0, "data": "BAD", "expected_version": 1},
        headers=carol,
    )
    assert r.status_code == 409
    r = client.put(
        f"/teams/eng/notes/{nid}/content",
        json={"offset": 0, "data": "GOOD ", "expected_version": v},
        headers=carol,
    )
    assert r.status_code == 200

    # 6. history + revert
    versions = client.get(f"/teams/eng/notes/{nid}/versions", headers=H).json()
    assert versions["current_version"] == v + 1
    r = client.post(
        f"/teams/eng/notes/{nid}/revert",
        json={"target_version": 1, "expected_version": v + 1},
        headers=carol,
    )
    assert r.status_code == 200
    assert (
        client.get(f"/teams/eng/notes/{nid}", headers=H).json()["content"]
        == "initial draft"
    )

    # 7. bob (editor) cannot delete carol's note; admin can
    bob = {"X-Author-Id": "bob"}
    cur = client.get(f"/teams/eng/notes/{nid}", headers=H).json()["version"]
    assert (
        client.delete(
            f"/teams/eng/notes/{nid}?version={cur}", headers=bob
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/teams/eng/notes/{nid}?version={cur}", headers=H
        ).status_code
        == 204
    )
    assert client.get(f"/teams/eng/notes/{nid}", headers=H).status_code == 404


def _size(client, nid):
    return client.get(f"/teams/eng/notes/{nid}", headers=H).json()["size_bytes"]


def test_file_note_journey(client, tmp_path):
    # upload a binary file, read it back raw, chunk-read it, delete it
    payload = bytes(range(256)) * 300  # ~76KB -> multiple chunks
    f = tmp_path / "report.bin"
    f.write_bytes(payload)

    r = client.post(
        "/teams/eng/notes/upload",
        data={"title": "q3 report"},
        files={"file": ("report.bin", payload, "application/octet-stream")},
        headers=H,
    )
    assert r.status_code == 201
    nid = r.json()["id"]

    # raw download is byte-identical
    got = client.get(f"/teams/eng/notes/{nid}?raw=1", headers=H)
    assert got.content == payload

    # chunked read across the 64KiB internal boundary
    mid = 65536 - 10
    part = client.get(
        f"/teams/eng/notes/{nid}?offset={mid}&length=100", headers=H
    )
    assert part.content == payload[mid : mid + 100]
    assert part.headers["x-note-version"] == "1"

    # overwrite a slice via binary PUT
    r = client.put(
        f"/teams/eng/notes/{nid}/content?offset=0&expected_version=1",
        content=b"\x00" * 100,
        headers={**H, "Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 200
    got = client.get(f"/teams/eng/notes/{nid}?raw=1", headers=H)
    assert got.content[:100] == b"\x00" * 100
    assert got.content[100:] == payload[100:]

    # cleanup
    assert (
        client.delete(
            f"/teams/eng/notes/{nid}?version=2", headers=H
        ).status_code
        == 204
    )


def test_retry_queue_journey(client, monkeypatch):
    # infra failure -> 202 queued -> worker replay -> note exists exactly once
    import asyncio
    import sqlite3

    from app import notes, worker

    real = notes.create_note
    state = {"failed": False}

    def flaky(*a, **k):
        if not state["failed"]:
            state["failed"] = True
            raise sqlite3.OperationalError("locked")
        return real(*a, **k)

    monkeypatch.setattr(notes, "create_note", flaky)
    r = client.post(
        "/teams/eng/notes", json={"title": "queued note"}, headers=H
    )
    assert r.status_code == 202
    assert client.get("/teams/eng/notes", headers=H).json() == []

    # replay twice: second is a no-op (queue drained); note exists once
    asyncio.run(worker.process_pending())
    asyncio.run(worker.process_pending())
    items = client.get("/teams/eng/notes", headers=H).json()
    assert len(items) == 1
    assert items[0]["title"] == "queued note"


def test_cross_team_isolation_journey(client):
    # alice admins both teams; notes never leak across the boundary
    client.put("/teams/design/members/dave", json={"role": "editor"}, headers=H)
    n1 = client.post(
        "/teams/eng/notes", json={"title": "eng only"}, headers=H
    ).json()
    n2 = client.post(
        "/teams/design/notes", json={"title": "design only"}, headers=H
    ).json()

    dave = {"X-Author-Id": "dave"}
    # dave is editor on design only
    assert (
        client.get("/teams/design/notes", headers=dave).json()[0]["id"]
        == n2["id"]
    )
    assert (
        client.get(f"/teams/eng/notes/{n1['id']}", headers=dave).status_code
        == 403
    )
    assert client.get("/teams/eng/notes", headers=dave).status_code == 403
