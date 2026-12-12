"""Probe the practical size ceiling: upload + write payloads of increasing
size against a live server, reporting status/latency. There is currently NO
explicit limit — this finds where memory/time actually breaks.

Usage: .venv/Scripts/python scripts/probe_limits.py [base_url]
"""

import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
AUTHOR = {"X-Author-Id": "alice"}
SIZES_MB = [1, 5, 10, 25, 50, 100, 200]


def mb(n: int) -> bytes:
    # Compressible-ish pattern: repeated text compresses well on store but
    # still exercises the full in-memory path.
    return (
        b"bluestaq probe payload line 0123456789\n"
        * (n * 1024 * 1024 // 45 + 1)
    )[: n * 1024 * 1024]


def probe_upload(client, size_mb: int):
    data = mb(size_mb)
    t0 = time.time()
    r = client.post(
        f"{BASE}/teams/eng/notes/upload",
        data={"title": f"probe-{size_mb}mb"},
        files={
            "file": (f"probe-{size_mb}mb.bin", data, "application/octet-stream")
        },
        headers=AUTHOR,
        timeout=300,
    )
    dt = time.time() - t0
    ok = r.status_code in (200, 201)
    print(
        f"  upload {size_mb:>4}MB -> {r.status_code} in {dt:6.1f}s"
        + ("" if ok else f"  {r.text[:120]}")
    )
    return ok, r.json().get("id") if ok else None, dt


def probe_write(client, note_id: str, size_mb: int):
    data = mb(size_mb)
    # First get current version
    g = client.get(
        f"{BASE}/teams/eng/notes/{note_id}", headers=AUTHOR, timeout=300
    )
    ver = g.json()["version"]
    t0 = time.time()
    r = client.put(
        f"{BASE}/teams/eng/notes/{note_id}/content",
        json={
            "offset": 0,
            "data": data.decode("latin1"),
            "expected_version": ver,
            "truncate": True,
        },
        headers={**AUTHOR, "Content-Type": "application/json"},
        timeout=600,
    )
    dt = time.time() - t0
    ok = r.status_code == 200
    print(
        f"  rewrite {size_mb:>4}MB -> {r.status_code} in {dt:6.1f}s"
        + ("" if ok else f"  {r.text[:120]}")
    )
    return ok, dt


def probe_read(client, note_id: str):
    t0 = time.time()
    r = client.get(
        f"{BASE}/teams/eng/notes/{note_id}?raw=1", headers=AUTHOR, timeout=300
    )
    dt = time.time() - t0
    print(
        f"  read raw -> {r.status_code}, {len(r.content) / 1e6:.0f}MB in {dt:6.1f}s"
    )
    return r.status_code == 200


def main():
    print(
        f"Probing {BASE} — no explicit size limit exists; finding practical ceiling"
    )
    with httpx.Client() as c:
        # Upload path
        last_ok, note_id = None, None
        for mb_ in SIZES_MB:
            try:
                ok, nid, _ = probe_upload(c, mb_)
            except Exception as e:
                print(
                    f"  upload {mb_:>4}MB -> EXCEPTION {type(e).__name__}: {e}"
                )
                ok = False
            if ok:
                last_ok, note_id = mb_, nid
            else:
                print(f"  >> upload ceiling between {last_ok}MB and {mb_}MB")
                break
        # Rewrite path on the biggest successful note
        if note_id:
            for mb_ in [s for s in SIZES_MB if s <= (last_ok or 0)]:
                try:
                    ok, _ = probe_write(c, note_id, mb_)
                except Exception as e:
                    print(
                        f"  rewrite {mb_:>4}MB -> EXCEPTION {type(e).__name__}: {e}"
                    )
                    break
                if not ok:
                    break
            probe_read(c, note_id)


if __name__ == "__main__":
    main()
