import json
import os
import time
import uuid
from pathlib import Path

# Durable retry queue: failed mutating requests are persisted as
# {id}.json (metadata) + {id}.bin (raw body) under the data dir, so they
# survive process crashes. A worker replays them; exhausted items move to
# dead/ for inspection. Filesystem-based so the queue stays up even when
# SQLite itself is the thing that failed.
QUEUE_DIR = Path(os.environ.get("BLUESATAQ_DATA_DIR", "data")) / "queue"
DEAD_DIR = QUEUE_DIR / "dead"
MAX_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0
# A claimed item whose worker died stays invisible until its claim file
# is this old, then pending() renames it back so another worker retries.
CLAIM_STALE_SECONDS = 120.0


def enqueue(method: str, path: str, headers: dict, body: bytes) -> str:
    qid = uuid.uuid4().hex
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    (QUEUE_DIR / f"{qid}.bin").write_bytes(body)
    meta = {
        "id": qid,
        "method": method,
        "path": path,
        "headers": headers,
        "attempts": 0,
        "next_attempt": 0.0,
        "created_at": time.time(),
    }
    (QUEUE_DIR / f"{qid}.json").write_text(json.dumps(meta))
    return qid


def _meta_file(qid: str) -> Path:
    return QUEUE_DIR / f"{qid}.json"


def _body_file(qid: str) -> Path:
    return QUEUE_DIR / f"{qid}.bin"


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _claim_file(qid: str) -> Path:
    return QUEUE_DIR / f"{qid}.claim"


def claim(item: dict) -> bool:
    # Atomic cross-process claim: rename .json -> .claim. Only one worker
    # can move the file — losers get OSError because the source is gone.
    try:
        os.rename(_meta_file(item["id"]), _claim_file(item["id"]))
    except OSError:
        return False
    return True


def _release_claim(item: dict) -> None:
    _claim_file(item["id"]).unlink(missing_ok=True)


def _recover_stale_claims() -> None:
    # A worker that died mid-replay leaves a .claim file. After the stale
    # threshold, rename it back to .json so the item becomes pending again.
    now = time.time()
    for claim_path in QUEUE_DIR.glob("*.claim"):
        try:
            if now - claim_path.stat().st_mtime > CLAIM_STALE_SECONDS:
                os.rename(claim_path, claim_path.with_suffix(".json"))
        except OSError:
            pass


def pending() -> list[dict]:
    # Items whose backoff has elapsed, oldest first.
    now = time.time()
    items = []
    if not QUEUE_DIR.is_dir():
        return items
    _recover_stale_claims()
    for meta_path in QUEUE_DIR.glob("*.json"):
        meta = _load(meta_path)
        if meta and meta["next_attempt"] <= now:
            meta["body_path"] = _body_file(meta["id"])
            items.append(meta)
    return sorted(items, key=lambda m: m["created_at"])


def ack(qid: str) -> None:
    _meta_file(qid).unlink(missing_ok=True)
    _body_file(qid).unlink(missing_ok=True)
    _claim_file(qid).unlink(missing_ok=True)


def reschedule(item: dict) -> None:
    # Exponential backoff: 1s, 2s, 4s, 8s, 16s ... capped at 30s.
    item["attempts"] += 1
    if item["attempts"] >= MAX_ATTEMPTS:
        mark_dead(item)
        return
    delay = min(
        BASE_BACKOFF_SECONDS * (2 ** (item["attempts"] - 1)),
        MAX_BACKOFF_SECONDS,
    )
    item["next_attempt"] = time.time() + delay
    # body_path is a runtime-only Path added by pending(); don't persist it.
    persisted = {k: v for k, v in item.items() if k != "body_path"}
    _meta_file(item["id"]).write_text(json.dumps(persisted))
    _release_claim(item)


def mark_dead(item: dict) -> None:
    DEAD_DIR.mkdir(parents=True, exist_ok=True)
    # The live meta may be at .claim (claimed) or .json (unclaimed); dead
    # letters always store it as {id}.json for inspection.
    meta_src = _claim_file(item["id"])
    if not meta_src.exists():
        meta_src = _meta_file(item["id"])
    if meta_src.exists():
        meta_src.replace(DEAD_DIR / f"{item['id']}.json")
    body_src = _body_file(item["id"])
    if body_src.exists():
        body_src.replace(DEAD_DIR / body_src.name)
