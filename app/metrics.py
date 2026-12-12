"""Lightweight in-process metrics — per-route request counts, failures,
and latency. No external deps; snapshot via GET /metrics.

Counters are per-process (same caveat as the rate limiter) and reset on
restart — fine for a single-node demo; a real deployment would push to
Prometheus/OTel instead.
"""

import os
import time
from collections import defaultdict

from fastapi import Request
from fastapi.responses import JSONResponse

_START = time.monotonic()

# route_key -> [requests, failures(5xx), client_errors(4xx), successes(<400),
#               total_ms, max_ms]
_stats: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0, 0, 0.0, 0.0])


def _route_key(request: Request) -> str:
    # Prefer the route template ("/teams/{team_id}/notes/{note_id}") so
    # per-note ids don't explode cardinality; fall back for 404s.
    route = request.scope.get("route")
    path = getattr(route, "path", None) or request.url.path
    return f"{request.method} {path}"


async def metrics_middleware(request: Request, call_next):
    start = time.monotonic()
    response = await call_next(request)
    ms = (time.monotonic() - start) * 1000
    s = _stats[_route_key(request)]
    s[0] += 1
    if response.status_code >= 500:
        s[1] += 1
    elif response.status_code >= 400:
        s[2] += 1
    else:
        s[3] += 1
    s[4] += ms
    s[5] = max(s[5], ms)
    return response


def snapshot() -> dict:
    routes = {}
    for key, (count, failures, client_err, ok, total_ms, max_ms) in sorted(
        _stats.items()
    ):
        routes[key] = {
            "requests": int(count),
            "successes": int(ok),
            "failures": int(failures),
            "client_errors": int(client_err),
            "avg_ms": round(total_ms / count, 2) if count else 0,
            "max_ms": round(max_ms, 2),
        }
    return {
        "uptime_s": round(time.monotonic() - _START, 1),
        "routes": routes,
    }


async def metrics_endpoint(request: Request):
    return JSONResponse(snapshot())
