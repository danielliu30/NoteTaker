# bluestaq — team note-taking service

A small REST API for teams to capture and edit notes. The point of the
project is correctness: two people editing the same note at the same time
should never silently lose each other's work, and nothing should ever
serve half-written or corrupted content.

There's also an optional web UI (`ui/`, React) for poking at it in a
browser — the API works fine without it. See `docs/DESIGN.md` for how
the pieces fit together and what happens on each request path.

**Contents:** [Quick start](#quick-start-docker-recommended) ·
[How it works](#how-it-works-in-plain-terms) ·
[API cheat sheet](#api-cheat-sheet) ·
[Design choices](#the-3-design-choices-that-mattered-most) ·
[With more time](#with-more-time) ·
[Tests](#running-the-tests) ·
[Web UI](#web-ui) ·
[Config](#configuration) ·
[Limitations](#honest-limitations)

## Quick start: Docker (recommended)

You need Docker Desktop installed and running. That's it.

```sh
docker compose up --build
```

Wait for it to say the api is "healthy" (first build takes a few minutes,
after that it's seconds). Then:

- **API** → http://localhost:8000
- **API docs (try it in browser)** → http://localhost:8000/docs
- **Web UI** → http://localhost:8080

To try the UI: just open it — it defaults to **Team** `eng`,
**Member** `alice` and works immediately. `alice` is a seeded admin
(see `docker-compose.yml` for the `BLUESATAQ_ADMINS` setting — change
it to seed your own). To test other roles, switch **Member** to `bob`
(editor) or `carol` (viewer) — add them first via the Members panel or
`PUT /teams/eng/members/{name}` as admin.

Your data lives in a Docker volume called `notes-data`, so it survives
`docker compose down`. To wipe everything:

```sh
docker compose down -v
```

## Quick start (local dev, no Docker)

```sh
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt  # runtime + tests + ruff; runtime-only: requirements.txt
.venv/bin/uvicorn app.main:app --reload        # serves on :8000
```

## How it works, in plain terms

**Where things live**

- `app/` — the API code (FastAPI + SQLite + plain files)
- `ui/` — the optional React frontend
- `tests/` — ~160 tests
- `scripts/` — `smoke.py` (live server, every endpoint), `smoke_mp.py`
  (3 worker processes + write races), `bench.py` (timing),
  `probe_limits.py` (size ceiling)

**How notes are stored**

Each note has two parts: a row in a SQLite database (title, author,
version number, which blob to read) and the actual content stored as
chunks. By default chunks are files under `data/blobs/`; an optional
S3/MinIO backend (`BLUESATAQ_BLOB_BACKEND=s3`, experimental — verified
against a mock, not a real deployment) stores the same chunks as
objects. Either way, callers never deal with chunks — the server handles
it.

Every save creates a **new** blob version (`v1`, `v2`, …) and the
database row just points at the new one. Old versions are never
overwritten or deleted, which is what makes "undo" safe — reverting just
copies an old version forward as a new one. Each chunk is also zstd
compressed (skipped automatically if the data doesn't shrink, e.g. an
already-compressed image).

**How edits don't trample each other**

Every note has a `version` number that goes up by one on every change.
To edit or delete a note you must say "I think it's version N"
(`expected_version` in the body, or `If-Match` / `?version=`). If someone
else saved first, the version has moved and you get:

```
409 {"detail": "version conflict, current version is 5", "current_version": 5}
```

So the loser finds out immediately instead of silently overwriting. The
check is a single conditional SQL statement, so it's safe even with
multiple server processes running — we test that with real separate
processes, not just threads.

**Who can do what**

Everything is scoped to a team. You identify yourself with the
`X-Author-Id` header (a stub — a real system would verify a login token).
Each person has a role per team:

| Role | read | write | delete own notes | delete others' | manage members |
|---|---|---|---|---|---|
| viewer | ✓ | | | | |
| editor | ✓ | ✓ | ✓ | | |
| admin | ✓ | ✓ | ✓ | ✓ | ✓ |

Only the note's author (or an admin) can delete it. Admins add/remove
members via `PUT/GET/DELETE /teams/{team}/members/{member}`. A team can
never lose its last admin. Seed the first admin with
`BLUESATAQ_ADMINS="eng:alice"`.

## API cheat sheet

All endpoints live under `/teams/{team}/` and need the `X-Author-Id`
header. Interactive docs at `/docs` — click **Authorize** and enter
your member id (e.g. `alice`) to try endpoints in the browser.

| What | Call |
|---|---|
| Create note | `POST /notes` `{title, content?}` → `201` |
| Upload a file as a note | `POST /notes/upload` (form: `title` + `file`) → `201` |
| List notes | `GET /notes` (`?q=search`, `?author_id=`, `?limit=`/`?offset=` paging — total in `X-Total-Count` header) |
| Read a note | `GET /notes/{id}` (add `?offset=&length=` or `Range` header for a slice, `?raw=1` for raw bytes) |
| Edit content | `PUT /notes/{id}/content` — JSON `{offset, data, expected_version}` or raw bytes + query params; add `"truncate": true` to replace the whole note |
| Rename | `PATCH /notes/{id}` `{title, expected_version}` |
| Version history | `GET /notes/{id}/versions` |
| Preview old version | `GET /notes/{id}/versions/{v}/content` (read-only — see what v3 said before reverting) |
| Undo | `POST /notes/{id}/revert` `{target_version, expected_version}` |
| Delete | `DELETE /notes/{id}?version=N` (or `If-Match` header) → `204` |
| Members | `PUT/GET/DELETE /members/{member}` (admin only) |
| Ops | `GET /health` (component checks), `GET /metrics` (JSON stats), `GET /metrics/ui` (graph dashboard) |

**Quick curl tour** (against `docker compose up`, base `:8000`; every
`/teams/*` call needs `-H "X-Author-Id: alice"`):

```sh
curl http://localhost:8000/health                                   # liveness + component checks
curl http://localhost:8000/metrics                                  # per-route stats
curl -H "X-Author-Id: alice" "localhost:8000/teams/eng/notes"       # list notes
curl -H "X-Author-Id: alice" -X POST localhost:8000/teams/eng/notes \
  -H "Content-Type: application/json" \
  -d '{"title":"hello","content":"world"}'                          # create -> 201
curl -H "X-Author-Id: alice" -X PUT \
  "localhost:8000/teams/eng/notes/{id}/content" \
  -H "Content-Type: application/json" \
  -d '{"offset":0,"data":"world!","expected_version":1,"truncate":true}'
# stale expected_version -> 409 {"detail":"version conflict...","current_version":N}
```

**What the responses look like**

- Success: the note/member JSON, a list for list endpoints, `204` for
  deletes, `202 {"status":"queued"}` if a write had to be retried later
- Failure: always `{"detail": "what went wrong"}` — plus
  `current_version` on a `409` so you can retry against the fresh version
- The status code tells you the outcome: `2xx` done, `202` queued,
  `4xx` your request was rejected, `5xx` server problem

**Input formats** — `PUT .../content` accepts `application/json`
(`data` is text, stored as UTF-8) or `application/octet-stream` (raw
bytes). Anything else → `415`. Offsets are byte offsets. `GET` returns
JSON by default, a byte slice with `?offset&length`/`Range`, or exact
bytes with `?raw=1`.

**Errors you'll see:** `400` bad input · `401` missing `X-Author-Id` ·
`403` not a member / not allowed · `404` no such note · `409` version
conflict · `413` note too big · `415` wrong content type · `416` bad
range · `422` body didn't match the schema · `429` rate limited
(retry after `Retry-After` seconds).

## The 3 design choices that mattered most

**1. Every edit must say which version it saw.**
Every note carries a version number; every change requires the caller to
send the version they based their edit on. If the note moved on, they get
a `409` with the fresh version and can retry. *Why:* it's the simplest
way to guarantee two editors never silently overwrite each other — no
locks to leak, no deadlocks, and it works across multiple server
processes. *Trade-off:* clients have to handle conflicts (retry logic),
and a "stale" edit is rejected rather than merged — we chose correctness
over convenience.

**2. Note text lives in files, not the database.**
SQLite only stores the metadata row (title, author, version, pointer to
the content). The content itself is stored as chunks — files on disk by
default, or S3 objects with the experimental backend — grouped one
"folder"/prefix per version, zstd-compressed. *Why:* it matches how the
problem was described ("a row can't hold the blob"), keeps the DB tiny
and fast, and
immutable version folders make undo and safe reads nearly free. *Trade-off:*
two storage systems to keep consistent, and everything is node-local — no
horizontal scaling.

**3. Failed writes go to a file-based retry queue, not just an error.**
If the DB or disk hiccups during a write, the request is saved as files
and a background worker replays it with backoff. The client gets `202`
("accepted, will land soon") instead of a failure. *Why:* note capture
should be reliable — a transient failure shouldn't lose what someone
just typed. Files were chosen over a real queue (Redis etc.) so it works
with zero extra infrastructure and survives crashes. *Trade-off:* replay
is at-least-once and in-process — a permanently broken request eventually
lands in `dead/` for a human to look at.

## With more time

The MVP proves the correctness model. Productionizing it would add:

- **Real auth** — replace the `X-Author-Id` stub with token/OAuth
  verification, per-user permissions, and audit logging
- **Distributed everything** — Postgres instead of SQLite, a managed
  queue (Redis/SQS) instead of the file queue — so multiple machines can
  serve the same notes. (An experimental S3 blob backend already exists;
  it just hasn't been proven against a real deployment.)
- **Exactly-once queue semantics** — consumer groups, dead-letter
  alerting, and idempotency keys on every mutating endpoint
- **Full-text search** — SQLite FTS5 or Elasticsearch instead of title
  substring matching
- **Blob garbage collection** — sweep superseded versions, retention
  policies
- **Collaboration features** — real-time co-editing (the version model
  would need operational transforms or CRDTs), comments, sharing links
- **Voice capture** — a real transcription provider behind the existing
  `TranscriptionProvider` interface (meeting bots for Meet/Zoom)
- **Operations** — tracing/alerting on top of the existing metrics,
  backups, CI/CD, staging environment

## If the database hiccups

Covered above (design choice #3): failed writes land in `data/queue/`,
get retried with backoff, and dead-letter to `data/queue/dead/` after 5
tries. Creates can't duplicate on replay (idempotency keys); stale edits
just fail the version check. The queue is plain files, so it survives
restarts. `docs/DESIGN.md` has the full replay flow.

## Size limits

Notes are capped so a huge file can't eat all the memory (every read or
write loads the whole note). Default: **1/8 of your machine's RAM**,
clamped between 16 MiB and 1 GiB. Override with
`BLUESATAQ_MAX_NOTE_BYTES`. Over the limit → `413`.

## Running the tests

```sh
.venv/bin/python -m pytest -q          # ~160 tests: unit + e2e + races
.venv/bin/python scripts/smoke.py       # live-server check, every endpoint
.venv/bin/python scripts/smoke_mp.py    # same, but 3 real worker processes
cd ui && npm run test:ui               # browser test (Playwright + Chrome)
```

The tests cover the ugly parts on purpose: two writers racing the same
version (exactly one wins), writes racing deletes, identical creates
deduping, reverts, chunked writes across the 64 KiB boundary, permission
denials, oversized notes, bad ranges, and — in `test_multiprocess.py` —
three real server processes fighting over the same note.

## Web UI

Optional React + Vite app, Bluestaq-themed. Not served by the API.

```sh
cd ui
npm install
npm run dev        # http://localhost:5173 — set VITE_API_URL if needed
npm run build      # static files in ui/dist (what Docker serves)
npm run test:ui    # the Playwright smoke described above
```

It does everything the API does: browse/search notes, create, edit,
upload files, rename, revert versions, delete, manage members (as admin),
and shows a friendly banner when you hit a version conflict. It also has
a built-in API reference panel.

## Configuration

All env vars are optional:

| Var | What it does |
|---|---|
| `BLUESATAQ_DATA_DIR` | where db/blobs/queue live (default `./data`) |
| `BLUESATAQ_ADMINS` | seed admins, e.g. `"eng:alice,design:bob"` |
| `BLUESATAQ_MAX_NOTE_BYTES` | note size cap (default: RAM/8, clamped) |
| `BLUESATAQ_WORKER_INTERVAL` | retry-queue poll seconds (default `0.5`) |
| `BLUESATAQ_RATE_LIMIT` | requests/min per client (default `300`, `0` = off) |
| `BLUESATAQ_TRANSCRIPTION` | `manual` (default) or `tts` (stub) |
| `BLUESATAQ_BLOB_BACKEND` | `fs` (default) or `s3` (experimental) |
| `BLUESATAQ_S3_ENDPOINT` / `BLUESATAQ_S3_BUCKET` / `BLUESATAQ_S3_SECURE` | S3 backend connection (only with `s3`) |
| `VITE_API_URL` | UI build-time API URL (default `http://localhost:8000`) |

## Honest limitations

- **Single machine.** SQLite is node-local, and the default blob storage
  is files on the same disk — fine for one node or a few worker
  processes on it, not for multiple servers sharing data. The S3 blob
  backend can offload content to object storage, but it's experimental
  and the database is still single-node either way.
- **Login is fake.** `X-Author-Id` is self-declared; anyone can claim to
  be anyone. Fine for a demo, not for production.
- **Search is substring matching** on titles — no full-text search yet.
- **Old blob versions pile up** — there's no garbage collector yet.
- **Voice notes aren't real** — there's a `TranscriptionProvider`
  interface with a stub, but nothing actually transcribes audio.
- **Rate limit is per-process** — with multiple workers the effective
  cap is `limit × workers`; fine on one node, needs a shared store
  (Redis) for real multi-machine limiting.
- **Metrics are per-process too** — `GET /metrics` shows in-memory
  counters that reset on restart; fine for a demo, export to Prometheus
  for real observability.
- CORS is wide open so the UI can call the API — demo-only, don't ship
  that to production.
