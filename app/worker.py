import httpx

from app import queue
from app.main import app

REPLAY_HEADER = "x-internal-replay"

# In-process replay client: queued requests are re-dispatched through the
# ASGI app directly — no socket, no dependency on the server being up.
# ASGITransport is async-only in current httpx, hence AsyncClient.
_client = httpx.AsyncClient(
    transport=httpx.ASGITransport(app=app),
    base_url="http://queue.internal",
    timeout=10.0,
)

_HOP_BY_HOP = {"content-length", "host", "connection", "transfer-encoding"}


async def process_pending() -> int:
    # Returns number of items examined. 2xx -> ack; 4xx -> dead letter
    # (deterministic failure, retrying can't help — e.g. 409 stale version,
    # 404 deleted note); 5xx/transport error -> reschedule with backoff.
    count = 0
    for item in queue.pending():
        count += 1
        if not queue.claim(item):
            continue  # another worker process took it
        headers = {
            k: v
            for k, v in item["headers"].items()
            if k.lower() not in _HOP_BY_HOP
        }
        headers[REPLAY_HEADER] = "1"
        try:
            body = (
                item["body_path"].read_bytes() if item.get("body_path") else b""
            )
            resp = await _client.request(
                item["method"], item["path"], headers=headers, content=body
            )
        except Exception:
            queue.reschedule(item)
            continue
        if 200 <= resp.status_code < 300:
            queue.ack(item["id"])
        elif 400 <= resp.status_code < 500:
            queue.mark_dead(item)
        else:
            queue.reschedule(item)
    return count
