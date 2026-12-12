"""API-level rate limiting — fixed window per client.

Key is "{team}:{author}" parsed from the path + X-Author-Id header, falling
back to the client IP for unauthenticated requests. /health and CORS
preflights are exempt.

BLUESATAQ_RATE_LIMIT sets max requests per 60s window (default 300;
0 disables). Limits are per-process — with N workers the effective cap
is N x limit, which is acceptable for a single-node service.
"""

import os
import time

from fastapi import Request
from fastapi.responses import JSONResponse

_WINDOW = 60.0
_MAX_KEYS = 10000  # bound memory if many distinct clients appear
_buckets: dict[str, tuple[float, int]] = {}


def _limit() -> int:
    return int(os.environ.get("BLUESATAQ_RATE_LIMIT", "300"))


def _key(request: Request) -> str:
    # /teams/{team}/... -> scope the limit per team+member so one busy
    # team doesn't starve another team's users on the same account.
    parts = request.url.path.strip("/").split("/")
    team = parts[1] if len(parts) > 1 and parts[0] == "teams" else "-"
    author = request.headers.get("x-author-id")
    if author:
        return f"{team}:{author}"
    client = request.client.host if request.client else "unknown"
    return f"{team}:ip:{client}"


def _allow(key: str) -> tuple[bool, int]:
    # Returns (allowed, retry_after_seconds). Fixed window: simple and
    # good enough — bursts at a window boundary are acceptable here.
    limit = _limit()
    if limit <= 0:
        return True, 0
    now = time.monotonic()
    start, count = _buckets.get(key, (now, 0))
    if now - start >= _WINDOW:
        start, count = now, 0
    count += 1
    if len(_buckets) > _MAX_KEYS:
        _buckets.clear()
    _buckets[key] = (start, count)
    if count <= limit:
        return True, 0
    return False, max(1, int(_WINDOW - (now - start)))


async def rate_limit_middleware(request: Request, call_next):
    if request.url.path == "/health" or request.method == "OPTIONS":
        return await call_next(request)
    ok, retry = _allow(_key(request))
    if not ok:
        return JSONResponse(
            status_code=429,
            content={"detail": "rate limit exceeded"},
            headers={"Retry-After": str(retry)},
        )
    return await call_next(request)
