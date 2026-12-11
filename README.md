# bluestaq — team note-taking service

A minimal REST service for capturing and working with notes, scoped by team
and author. Built for correctness under concurrent edits: optimistic
versioning, immutable versioned blobs, chunked I/O.

## Stack

- **Python 3.12 + FastAPI** — routing, validation, JSON for free via type hints
- **SQLite (stdlib `sqlite3`, WAL mode)** — note metadata; single file, zero infra
- **Filesystem blobs** — note content as immutable versioned files
  (`data/blobs/{note_id}/v{n}.bin`); the DB row's `blob_ref` points at the
  current one
- **pytest + FastClient** — unit/integration tests, no external services

## Correctness model

- Every note has a monotonic `version` and an `ETag` (`{id}:v{n}`).
- Every mutation (`PUT .../content`, `PATCH`, `DELETE`) requires the caller's
  version (`expected_version` in body, `If-Match` header, or `?version=`).
- The version check is a **compare-and-swap**: a single
  `UPDATE/DELETE ... WHERE version = ?`. A stale writer gets `409` with
  `current_version` in the body — no lost updates, no read-modify-write race.
- Writes never mutate an existing blob. A content update writes `v{n+1}.bin`
  and atomically re-points the row, so a reader mid-fetch of `v{n}` is never
  corrupted. Old versions are retained for audit (GC is future work).
- Reads always return the latest committed state; there are no read locks.
- Deletes are version-checked: a stale client cannot delete a note that has
  moved on. A reader that fetched the row just before a delete may see a 404
  on the blob read — the window is one request and the outcome is a clean
  404, never partial/corrupt content.
- An in-process `threading.Lock` serializes write sequences so concurrent
  same-version writers can't collide on blob filenames; the CAS clause is
  the real guard and also covers multi-process deployments (untested).

## API

All endpoints require an `X-Author-Id` header (auth stub — identifies the
author, no real authN/Z). All note endpoints are team-scoped via the path.

| Method | Path | Body / params | Returns |
|---|---|---|---|
| POST | `/teams/{team}/notes` | `{title, content?}` | `201` note metadata + etag |
| GET | `/teams/{team}/notes` | `?author_id=`, `?q=` (title search) | list of metadata (no content) |
| GET | `/teams/{team}/notes/{id}` | `?offset=&length=` or `Range: bytes=…` | full JSON, or raw chunk + `X-Note-Version`/`X-Note-Size`/`Content-Range` |
| PUT | `/teams/{team}/notes/{id}/content` | `{offset, data, expected_version}` | updated metadata + new etag |
| PATCH | `/teams/{team}/notes/{id}` | `{title, expected_version}` | updated metadata + new etag |
| DELETE | `/teams/{team}/notes/{id}` | `If-Match` header or `?version=` | `204` |

### Chunked write semantics

`PUT .../content` replaces `len(data)` bytes starting at `offset` (byte
offsets into the UTF-8 content). `offset == size` appends,
`offset < size` overwrites, `offset > size` → `400` (gaps rejected).
Multi-chunk writes must carry the current `expected_version` each time.

### Errors

`404` not found / wrong team · `409` version conflict (`current_version` in
body) · `400` bad offset / missing delete version · `422` validation ·
`401` missing `X-Author-Id`.

## Run

```sh
py -3.12 -m venv .venv          # or: python3.12 -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # .venv/bin/pip on *nix
.venv/Scripts/uvicorn app.main:app --reload     # serves on :8000
```

## Test

```sh
.venv/Scripts/python -m pytest -q
```

57 tests covering CRUD, team scoping, optimistic concurrency (incl. a real
threaded same-version race → exactly one winner), chunked I/O, auth, cache,
and the transcription interface.

## Configuration

Env vars (all optional):

- `BLUESATAQ_DATA_DIR` — data directory (default `./data`)
- `BLUESATAQ_TRANSCRIPTION` — `manual` (default, identity) or `tts` (stub,
  raises `NotImplementedError`)

## Known limitations / future work

- **Single process assumed.** SQLite + filesystem blobs; the CAS update is
  correct across processes but blob filename collisions under a true
  multi-process race are guarded only by the in-process lock.
- **Auth is a stub.** `X-Author-Id` header only; no authN/Z, no per-author
  permissions (any team member can edit any team note).
- **Search is `instr()` substring matching** on title — fine at MVP scale.
  Upgrade path: SQLite FTS5 virtual table.
- **Caching** is a small in-process LRU keyed by immutable `blob_ref`.
- **TTS** is an interface only (`app/transcription.py`); manual entry is the
  implemented path.
- **Blob GC**: superseded `v{n}.bin` files accumulate; a sweeper comparing
  `list_versions()` against live `blob_ref`s is future work.
