"""Multi-process live smoke: boots uvicorn with --workers 3 on a scratch
data dir, exercises the API over real HTTP (incl. /metrics and /health),
then races concurrent writes across the worker processes to prove the
version-CAS holds with no corruption.

Usage: .venv/Scripts/python scripts/smoke_mp.py
"""

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PORT = 8472
BASE = f"http://127.0.0.1:{PORT}"
H = {"X-Author-Id": "alice"}
HB = {"X-Author-Id": "bob"}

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


def _wait_health(proc, timeout=20):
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


def main() -> int:
    global PORT, BASE
    PORT = free_port()
    BASE = f"http://127.0.0.1:{PORT}"
    data_dir = tempfile.mkdtemp(prefix="bluestaq-smoke-mp-")
    env = {
        **os.environ,
        "BLUESATAQ_DATA_DIR": data_dir,
        "BLUESATAQ_ADMINS": "eng:alice,eng:bob",
        "BLUESATAQ_WORKER_INTERVAL": "3600",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--port",
            str(PORT),
            "--workers",
            "3",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_health(proc)
        run_checks(data_dir)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


def run_checks(data_dir):
    c = httpx.Client(base_url=BASE, timeout=15)

    # --- health + metrics endpoints ---
    r = c.get("/health")
    check(
        "GET /health ok",
        r.status_code == 200
        and r.json()["status"] == "ok"
        and all(v == "ok" for v in r.json()["checks"].values()),
        str(r.json()),
    )

    # basic CRUD so metrics has data
    r = c.post(
        "/teams/eng/notes", json={"title": "mp", "content": "v1"}, headers=H
    )
    check("create note", r.status_code == 201)
    nid = r.json()["id"]

    # pagination headers (also generates GET /notes traffic for metrics)
    for i in range(3):
        c.post("/teams/eng/notes", json={"title": f"p{i}"}, headers=H)
    r = c.get("/teams/eng/notes?limit=2&offset=0", headers=H)
    check(
        "pagination limit/offset + X-Total-Count",
        len(r.json()) == 2 and r.headers.get("x-total-count") == "4",
        f"total={r.headers.get('x-total-count')}",
    )

    # version preview endpoint
    c.put(
        f"/teams/eng/notes/{nid}/content",
        json={"offset": 2, "data": "-edited", "expected_version": 1},
        headers=H,
    )
    r = c.get(f"/teams/eng/notes/{nid}/versions/1/content", headers=H)
    check(
        "version preview",
        r.status_code == 200
        and r.json()["content"] == "v1"
        and r.json()["version"] == 1,
    )

    # metrics: per-process counters, so a single /metrics call only sees
    # the worker that answered it — check the route exists with traffic.
    r = c.get("/metrics")
    routes = r.json()["routes"]
    check(
        "GET /metrics",
        r.status_code == 200 and "GET /teams/{team_id}/notes" in routes,
        f"routes={len(routes)}",
    )

    # --- multi-process write race: 12 writers x 3 workers, same version ---
    note = c.post(
        "/teams/eng/notes",
        json={"title": "race", "content": "start"},
        headers=HB,
    ).json()
    rid, rv = note["id"], note["version"]
    payloads = [f"writer-{i}-" + "x" * 500 for i in range(12)]
    codes = []
    lock = threading.Lock()

    def writer(i):
        r = c.put(
            f"/teams/eng/notes/{rid}/content",
            json={
                "offset": 0,
                "data": payloads[i],
                "expected_version": rv,
                "truncate": True,
            },
            headers=HB,
        )
        with lock:
            codes.append(r.status_code)

    threads = [
        threading.Thread(target=writer, args=(i,)) for i in range(len(payloads))
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    check(
        "race: exactly one winner",
        codes.count(200) == 1 and all(x in (200, 409) for x in codes),
        f"codes={sorted(codes)}",
    )

    final = c.get(f"/teams/eng/notes/{rid}", headers=HB).json()
    check(
        "race: final content is one intact payload",
        final["content"] in payloads,
        f"len={len(final['content'])}",
    )

    # losers retry against fresh version -> converge, no corruption
    r = c.put(
        f"/teams/eng/notes/{rid}/content",
        json={
            "offset": 0,
            "data": "converged",
            "truncate": True,
            "expected_version": final["version"],
        },
        headers=HB,
    )
    check("post-race write lands", r.status_code == 200)
    check(
        "post-race content",
        c.get(f"/teams/eng/notes/{rid}", headers=HB).json()["content"]
        == "converged",
    )

    # write-vs-delete race across processes
    dnote = c.post(
        "/teams/eng/notes", json={"title": "delrace", "content": "x"}, headers=H
    ).json()
    did, dv = dnote["id"], dnote["version"]
    dcodes = []

    def deleter():
        r = c.delete(f"/teams/eng/notes/{did}?version={dv}", headers=H)
        with lock:
            dcodes.append(r.status_code)

    def writer2():
        r = c.put(
            f"/teams/eng/notes/{did}/content",
            json={
                "offset": 0,
                "data": "y",
                "expected_version": dv,
                "truncate": True,
            },
            headers=H,
        )
        with lock:
            dcodes.append(r.status_code)

    ts = [threading.Thread(target=deleter), threading.Thread(target=writer2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    check(
        "delete-vs-write: one winner, consistent state",
        sorted(dcodes) in ([200, 204], [204, 404], [204, 409])
        or (204 in dcodes and all(x != 500 for x in dcodes)),
        f"codes={dcodes}",
    )
    gone = c.get(f"/teams/eng/notes/{did}", headers=H).status_code == 404
    intact = c.get(f"/teams/eng/notes/{did}", headers=H)
    check(
        "post-delete-race state consistent",
        gone or intact.json()["content"] == "y",
        f"status={intact.status_code}",
    )

    # --- metrics reflects the traffic ---
    snap = c.get("/metrics").json()
    race_route = snap["routes"].get(
        "PUT /teams/{team_id}/notes/{note_id}/content"
    )
    # Per-process counters: whichever worker answered /metrics only saw
    # its own share of the ~15 PUTs — presence + nonzero is the signal.
    check(
        "metrics captured PUT traffic",
        race_route is not None and race_route["requests"] >= 1,
        str(race_route),
    )
    total_fail = sum(r["failures"] for r in snap["routes"].values())
    check(
        "metrics: zero 5xx failures", total_fail == 0, f"failures={total_fail}"
    )

    # queue dir stayed empty (no infra errors to retry)
    qdir = Path(data_dir) / "queue"
    leftovers = [p for p in qdir.glob("*.json")] if qdir.exists() else []
    check("no queued writes left behind", not leftovers)


if __name__ == "__main__":
    sys.exit(main())
