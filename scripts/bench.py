"""Performance probe: measures zstd codec cost, blob store throughput,
and API-level read/write latency at several sizes.

Usage: .venv/Scripts/python scripts/bench.py
"""

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="bluestaq-bench-"))
os.environ["BLUESATAQ_DATA_DIR"] = str(tmp)

from app import store  # noqa: E402

TEXT = b"the quick brown fox jumps over the lazy dog\n" * 200  # ~9KB
BINARY = os.urandom(1024 * 1024)  # 1MB incompressible


def timeit(fn, n=20):
    fn()  # warmup
    ts = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) * 1000)
    return statistics.median(ts), min(ts), max(ts)


def bench_store():
    print("== blob store (median ms over 20 iters) ==")
    for label, data in [("9KB text", TEXT), ("1MB random", BINARY)]:
        med, lo, hi = timeit(lambda: store.write_blob("b", 1, data))
        ref = store.blob_ref("b", 1)
        wmed, _, _ = med, lo, hi
        rmed, rlo, rhi = timeit(lambda: store.read_blob_ref(ref))
        print(
            f"  {label:>10}: write {wmed:8.2f} ms "
            f"(min {lo:.2f} max {hi:.2f}) | "
            f"read+decompress {rmed:8.2f} ms "
            f"(min {rlo:.2f} max {rhi:.2f})"
        )


def bench_codec():
    print("== codec only (per 64KiB chunk, median of 200) ==")
    chunk = TEXT * 8  # ~72KB -> two-ish chunks worth

    def enc():
        return store._encode_chunk(chunk)

    def dec_():
        return store._decode_chunk(enc())

    for name, fn in [("encode", enc), ("encode+decode", dec_)]:
        ts = []
        for _ in range(200):
            t0 = time.perf_counter()
            fn()
            ts.append((time.perf_counter() - t0) * 1000)
        print(f"  {name:>15}: {statistics.median(ts):8.3f} ms")


def bench_api():
    print("== API via TestClient (median of 15) ==")
    os.environ["BLUESATAQ_WORKER_INTERVAL"] = "3600"
    from fastapi.testclient import TestClient

    from app import db, queue
    from app.main import app

    db.DB_PATH = tmp / "api.db"
    store.BLOB_DIR = tmp / "api-blobs"
    queue.QUEUE_DIR = tmp / "api-q"
    queue.DEAD_DIR = tmp / "api-q" / "dead"

    H = {"X-Author-Id": "alice"}
    with TestClient(app) as c:
        conn = db.get_connection()
        conn.execute(
            "INSERT OR IGNORE INTO memberships VALUES ('eng','alice','admin','t')"
        )
        conn.commit()
        conn.close()

        for size_kb in (1, 256, 1024):
            payload = (b"note line\n" * (size_kb * 1024 // 9))[: size_kb * 1024]
            r = c.post(
                "/teams/eng/notes",
                json={
                    "title": f"s{size_kb}",
                    "content": payload.decode("latin1"),
                },
                headers=H,
            )
            nid = r.json()["id"]
            ver = r.json()["version"]

            def rd():
                return c.get(f"/teams/eng/notes/{nid}", headers=H)

            med, lo, hi = timeit(rd, n=15)
            print(
                f"  read  {size_kb:>5}KB note: {med:8.2f} ms (min {lo:.2f} max {hi:.2f})"
            )

            def wr():
                return c.put(
                    f"/teams/eng/notes/{nid}/content",
                    json={
                        "offset": 0,
                        "data": payload[:1024].decode("latin1"),
                        "expected_version": ver,
                    },
                    headers=H,
                )

            # version bumps each write; do a few sequentially
            ts = []
            for _ in range(10):
                t0 = time.perf_counter()
                rr = wr()
                ts.append((time.perf_counter() - t0) * 1000)
                if rr.status_code == 200:
                    ver = rr.json()["version"]
            print(
                f"  write {size_kb:>5}KB note: {statistics.median(ts):8.2f} ms"
            )


def bench_concurrent_writes():
    print("== concurrent same-version writes (CAS contention) ==")
    import threading

    os.environ["BLUESATAQ_WORKER_INTERVAL"] = "3600"
    from fastapi.testclient import TestClient

    from app import db, queue
    from app.main import app

    db.DB_PATH = tmp / "cc.db"
    store.BLOB_DIR = tmp / "cc-blobs"
    queue.QUEUE_DIR = tmp / "cc-q"
    queue.DEAD_DIR = tmp / "cc-q" / "dead"
    H = {"X-Author-Id": "alice"}

    with TestClient(app) as c:
        conn = db.get_connection()
        conn.execute(
            "INSERT OR IGNORE INTO memberships VALUES ('eng','alice','admin','t')"
        )
        conn.commit()
        conn.close()
        for writers in (2, 8, 32):
            # fresh note per batch: all writers race the SAME version
            n = c.post(
                "/teams/eng/notes",
                json={"title": f"c{writers}", "content": "x"},
                headers=H,
            ).json()
            nid = n["id"]
            codes = []
            lock = threading.Lock()

            def w(_):
                r = c.put(
                    f"/teams/eng/notes/{nid}/content",
                    json={"offset": 1, "data": "y", "expected_version": 1},
                    headers=H,
                )
                with lock:
                    codes.append(r.status_code)

            t0 = time.perf_counter()
            ts = [threading.Thread(target=w, args=(i,)) for i in range(writers)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            dt = (time.perf_counter() - t0) * 1000
            ok = codes.count(200)
            print(
                f"  {writers:>3} writers: {ok} ok / {len(codes) - ok} 409 "
                f"in {dt:7.1f} ms total"
            )


if __name__ == "__main__":
    bench_codec()
    bench_store()
    bench_api()
    bench_concurrent_writes()
