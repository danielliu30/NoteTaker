"""Live-server smoke test: boots uvicorn on a scratch data dir, exercises
every endpoint once over real HTTP, prints PASS/FAIL per check.

Usage: .venv/Scripts/python scripts/smoke.py
"""

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PORT = 8471
BASE = f"http://127.0.0.1:{PORT}"
H = {"X-Author-Id": "alice"}

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> int:
    global PORT, BASE
    PORT = free_port()
    BASE = f"http://127.0.0.1:{PORT}"
    data_dir = tempfile.mkdtemp(prefix="bluestaq-smoke-")
    env = {
        **os.environ,
        "BLUESATAQ_DATA_DIR": data_dir,
        "BLUESATAQ_ADMINS": "eng:alice,eng:bob",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_health(proc)
        run_checks()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


def _wait_health(proc, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("uvicorn exited during startup")
        try:
            urllib.request.urlopen(f"{BASE}/health", timeout=1)
            return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("uvicorn did not become healthy")


def run_checks():
    c = httpx.Client(base_url=BASE, timeout=10)

    # health (no auth)
    r = c.get("/health")
    check("GET /health", r.status_code == 200 and r.json()["status"] == "ok")

    # auth required everywhere
    r = c.get("/teams/eng/notes")
    check("GET /notes no-auth -> 401", r.status_code == 401)

    # non-member -> 403
    r = c.get("/teams/eng/notes", headers={"X-Author-Id": "mallory"})
    check("GET /notes non-member -> 403", r.status_code == 403)

    # create
    r = c.post(
        "/teams/eng/notes",
        json={"title": "smoke", "content": "hello"},
        headers=H,
    )
    check("POST /notes -> 201", r.status_code == 201)
    note = r.json()
    nid, v = note["id"], note["version"]
    check(
        "create fields",
        note["team_id"] == "eng" and note["author_id"] == "alice",
    )

    # idempotent replay -> 200 same id
    r2 = c.post(
        "/teams/eng/notes",
        json={"title": "smoke", "content": "hello"},
        headers=H,
    )
    check(
        "POST /notes dedupe -> 200 same id",
        r2.status_code == 200 and r2.json()["id"] == nid,
    )

    # read full + chunked + range + raw
    r = c.get(f"/teams/eng/notes/{nid}", headers=H)
    check("GET /notes/{id} content", r.json()["content"] == "hello")
    r = c.get(f"/teams/eng/notes/{nid}?offset=1&length=3", headers=H)
    check(
        "GET chunk", r.content == b"ell" and r.headers["x-note-version"] == "1"
    )
    r = c.get(f"/teams/eng/notes/{nid}", headers={**H, "Range": "bytes=0-1"})
    check("GET Range", r.content == b"he")
    r = c.get(f"/teams/eng/notes/{nid}?raw=1", headers=H)
    check("GET raw", r.content == b"hello")

    # list + filters
    c.post(
        "/teams/eng/notes", json={"title": "other", "content": "x"}, headers=H
    )
    r = c.get("/teams/eng/notes?q=smok", headers=H)
    check("GET /notes?q= filter", len(r.json()) == 1)
    r = c.get("/teams/eng/notes?author_id=nobody", headers=H)
    check("GET /notes?author_id= filter", r.json() == [])

    # content write (JSON chunk) + stale -> 409
    r = c.put(
        f"/teams/eng/notes/{nid}/content",
        json={"offset": 5, "data": " world", "expected_version": v},
        headers=H,
    )
    check(
        "PUT content -> 200 v2",
        r.status_code == 200 and r.json()["version"] == 2,
    )
    r = c.put(
        f"/teams/eng/notes/{nid}/content",
        json={"offset": 0, "data": "x", "expected_version": 1},
        headers=H,
    )
    check(
        "PUT stale -> 409",
        r.status_code == 409 and r.json()["current_version"] == 2,
    )

    # binary write
    r = c.put(
        f"/teams/eng/notes/{nid}/content?offset=11&expected_version=2",
        content=b"!",
        headers={**H, "Content-Type": "application/octet-stream"},
    )
    check("PUT binary -> 200", r.status_code == 200)

    # title patch
    r = c.patch(
        f"/teams/eng/notes/{nid}",
        json={"title": "smoke v2", "expected_version": 3},
        headers=H,
    )
    check(
        "PATCH title", r.status_code == 200 and r.json()["title"] == "smoke v2"
    )

    # versions + revert
    r = c.get(f"/teams/eng/notes/{nid}/versions", headers=H)
    check("GET versions", r.status_code == 200 and 1 in r.json()["versions"])
    r = c.post(
        f"/teams/eng/notes/{nid}/revert",
        json={"target_version": 1, "expected_version": 4},
        headers=H,
    )
    check("POST revert", r.status_code == 200)
    check(
        "revert content",
        c.get(f"/teams/eng/notes/{nid}", headers=H).json()["content"]
        == "hello",
    )

    # upload (file format)
    r = c.post(
        "/teams/eng/notes/upload",
        data={"title": "file note"},
        files={"file": ("a.bin", b"\x00\x01\x02" * 100)},
        headers=H,
    )
    check("POST upload -> 201", r.status_code == 201)
    unid = r.json()["id"]
    check(
        "upload raw roundtrip",
        c.get(f"/teams/eng/notes/{unid}?raw=1", headers=H).content
        == b"\x00\x01\x02" * 100,
    )

    # members: bob (env admin) adds carol as viewer; viewer can't write
    r = c.put(
        "/teams/eng/members/carol",
        json={"role": "viewer"},
        headers={"X-Author-Id": "bob"},
    )
    check("PUT member (admin)", r.status_code == 200)
    carol = {"X-Author-Id": "carol"}
    r = c.post("/teams/eng/notes", json={"title": "no"}, headers=carol)
    check("viewer write -> 403", r.status_code == 403)
    check(
        "viewer read -> 200",
        c.get("/teams/eng/notes", headers=carol).status_code == 200,
    )
    r = c.get("/teams/eng/members", headers=carol)
    check("viewer list members -> 403", r.status_code == 403)

    # author-vs-admin delete: carol can't delete alice's note
    r = c.delete(f"/teams/eng/notes/{nid}?version=5", headers=carol)
    check("viewer delete -> 403", r.status_code == 403)
    r = c.delete(f"/teams/eng/notes/{nid}?version=5", headers=H)
    check("admin delete -> 204", r.status_code == 204)
    check(
        "deleted -> 404",
        c.get(f"/teams/eng/notes/{nid}", headers=H).status_code == 404,
    )

    # delete without version -> 400
    r = c.delete(f"/teams/eng/notes/{unid}", headers=H)
    check("DELETE no version -> 400", r.status_code == 400)


if __name__ == "__main__":
    sys.exit(main())
