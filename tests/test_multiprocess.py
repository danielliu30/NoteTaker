"""Multi-process concurrency tests.

The in-process tests can't prove cross-worker correctness: _WRITE_LOCK is
per-process, so two uvicorn workers race the same note through separate
interpreter processes sharing one sqlite db + blob dir. These tests spawn
real `uvicorn` subprocesses and hit them over HTTP — the scenario the
take-home's "multiple workers" requirement actually implies.
"""

import os
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
AUTHOR = {"X-Author-Id": "alice"}
WORKERS = 3


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_health(port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=1
            ) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"worker on :{port} never became healthy")


@pytest.fixture(scope="module")
def workers(tmp_path_factory):
    data = tmp_path_factory.mktemp("mp-data")
    env = {
        **os.environ,
        "BLUESATAQ_DATA_DIR": str(data),
        "BLUESATAQ_ADMINS": "eng:alice",
        "BLUESATAQ_WORKER_INTERVAL": "999",
    }
    procs, bases = [], []
    for _ in range(WORKERS):
        port = _free_port()
        p = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(p)
        bases.append(f"http://127.0.0.1:{port}")
    for b in bases:
        _wait_health(int(b.rsplit(":", 1)[1]))
    yield bases
    for p in procs:
        p.terminate()
    for p in procs:
        p.wait(timeout=10)


def _put(base: str, note_id: str, expected: int, data: str):
    return httpx.put(
        f"{base}/teams/eng/notes/{note_id}/content",
        json={
            "offset": 0,
            "data": data,
            "expected_version": expected,
            "truncate": True,
        },
        headers=AUTHOR,
        timeout=15,
    )


def _get(base: str, note_id: str):
    r = httpx.get(
        f"{base}/teams/eng/notes/{note_id}", headers=AUTHOR, timeout=15
    )
    return r


def test_concurrent_writes_across_processes_one_winner_clean_content(workers):
    # Create through worker 0.
    r = httpx.post(
        f"{workers[0]}/teams/eng/notes",
        json={"title": "mp", "content": "seed"},
        headers=AUTHOR,
        timeout=15,
    )
    assert r.status_code == 201
    note_id = r.json()["id"]

    # 12 writers spread across 3 processes, all against version 1.
    payloads = [f"writer-{i:02d}-" + "x" * 5000 for i in range(12)]
    targets = [workers[i % WORKERS] for i in range(12)]

    def write(i):
        return _put(targets[i], note_id, 1, payloads[i]).status_code

    with ThreadPoolExecutor(max_workers=12) as ex:
        codes = list(ex.map(write, range(12)))

    assert codes.count(200) == 1, f"expected exactly one winner: {codes}"
    assert codes.count(409) == 11

    # The surviving content must be EXACTLY one writer's payload — no
    # interleaving from a losing process that raced the blob swap.
    final = _get(workers[0], note_id).json()
    assert final["version"] == 2
    assert final["content"] in payloads


def test_concurrent_retries_after_conflict_converge(workers):
    # Losers retry with the fresh version: sequential-ish convergence even
    # when issued simultaneously across processes.
    r = httpx.post(
        f"{workers[0]}/teams/eng/notes",
        json={"title": "mp2", "content": "seed"},
        headers=AUTHOR,
        timeout=15,
    )
    note_id = r.json()["id"]

    # Round 1: everyone races v1 -> one winner (v2).
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        codes = list(
            ex.map(
                lambda i: _put(workers[i], note_id, 1, f"r1-{i}").status_code,
                range(WORKERS),
            )
        )
    assert codes.count(200) == 1

    # Round 2: all losers retry against v2 simultaneously -> one more winner.
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        codes = list(
            ex.map(
                lambda i: _put(workers[i], note_id, 2, f"r2-{i}").status_code,
                range(WORKERS),
            )
        )
    assert codes.count(200) == 1
    assert codes.count(409) == WORKERS - 1

    final = _get(workers[0], note_id).json()
    assert final["version"] == 3
    assert final["content"].startswith("r2-")


def test_write_vs_delete_across_processes(workers):
    r = httpx.post(
        f"{workers[0]}/teams/eng/notes",
        json={"title": "mp3", "content": "seed"},
        headers=AUTHOR,
        timeout=15,
    )
    note_id = r.json()["id"]

    def write(i):
        return _put(workers[i % WORKERS], note_id, 1, f"w{i}").status_code

    def delete(i):
        return httpx.delete(
            f"{workers[i % WORKERS]}/teams/eng/notes/{note_id}?version=1",
            headers=AUTHOR,
            timeout=15,
        ).status_code

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(write, i) for i in range(3)]
        futs += [ex.submit(delete, i) for i in range(3)]
        codes = [f.result() for f in futs]

    # Exactly one mutation wins — a write (200) XOR the delete (204).
    # Losers get 409 if a write won first (stale version) or 404 if the
    # delete committed first (note gone) — both are correct outcomes.
    winners = [c for c in codes if c in (200, 204)]
    assert len(winners) == 1, f"expected one winner: {codes}"
    assert all(c in (200, 204, 404, 409) for c in codes)

    # Final state must be consistent: either the note is gone, or it
    # exists at version 2 with exactly the winner's content.
    r = _get(workers[0], note_id)
    if r.status_code == 200:
        body = r.json()
        assert body["version"] == 2
        assert body["content"] in {f"w{i}" for i in range(3)}
    else:
        assert r.status_code == 404
