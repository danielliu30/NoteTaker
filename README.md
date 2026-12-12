# bluestaq — team note-taking service

A minimal REST service for capturing and working with notes, scoped by team
and author. Built for correctness under concurrent edits: optimistic
versioning, immutable versioned blobs, chunked I/O.

## Stack

- **Python 3.12 + FastAPI** — routing, validation, JSON for free via type hints
- **SQLite (stdlib `sqlite3`, WAL mode)** — note metadata; single file, zero infra
- **Filesystem blobs** — note content as immutable versioned directories of
  fixed-size chunk files (`data/blobs/{note_id}/v{n}/c000000.bin`, …,
  64 KiB each). Chunking is automatic and transparent: callers send whole
  payloads, `read_blob_ref` reassembles. The DB row's `blob_ref` points at
  the current version.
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

## Multi-tenancy & permissions

Every endpoint is team-scoped (`/teams/{team}/...`) and every caller must
be an allowlisted member of that team. `X-Author-Id` identifies the member
(auth stub — real authN would verify a token).

Roles (ordered by capability):

| Role | read | write | delete own | delete any | manage members |
|---|---|---|---|---|---|
| viewer | ✓ | | | | |
| editor | ✓ | ✓ | ✓ | | |
| admin | ✓ | ✓ | ✓ | ✓ | ✓ |

"Delete" is ownership-based: the note's author may always delete it;
deleting *other* members' notes requires `admin`. Non-members and
under-privileged members get `403` (we don't distinguish which).
Membership is managed by admins:

- `PUT /teams/{t}/members/{member}` `{role}` — add/update (upsert)
- `GET /teams/{t}/members` — list
- `DELETE /teams/{t}/members/{member}` — remove

Last-admin protection: an admin can't demote or remove the team's final
admin. Bootstrap admins via env `BLUESATAQ_ADMINS="eng:alice,design:bob"`
(seeded at startup, idempotent).

## API

All note endpoints require `X-Author-Id` and team membership; mutations
additionally require the matching permission.

| Method | Path | Body / params | Returns |
|---|---|---|---|
| POST | `/teams/{team}/notes` | `{title, content?}` JSON | `201` note metadata + etag |
| POST | `/teams/{team}/notes/upload` | multipart: `title` + `file` | `201` note metadata + etag (file bytes = note body) |
| GET | `/teams/{team}/notes` | `?author_id=`, `?q=` (title search) | list of metadata (no content) |
| GET | `/teams/{team}/notes/{id}` | `?offset=&length=`, `Range: bytes=…`, `?raw=1` | full JSON, raw chunk, or full bytes |
| PUT | `/teams/{team}/notes/{id}/content` | JSON `{offset, data, expected_version}` **or** octet-stream body + `?offset=&expected_version=` | updated metadata + new etag |
| PATCH | `/teams/{team}/notes/{id}` | `{title, expected_version}` | updated metadata + new etag |
| GET | `/teams/{team}/notes/{id}/versions` | — | content versions + current version |
| POST | `/teams/{team}/notes/{id}/revert` | `{target_version, expected_version}` | note restored as a new version |
| DELETE | `/teams/{team}/notes/{id}` | `If-Match` header or `?version=` | `204` (author or admin only) |

### Response contract

Every response is one of three shapes — clients can rely on this:

- **Success** → the resource JSON (`NoteResponse`, `NoteDetailResponse`,
  `MemberResponse`, `VersionsResponse`), a bare array for lists, `204`
  empty for deletes, `202 {status:"queued", queue_id}` for deferred
  writes, or `application/octet-stream` for byte-range/raw reads.
- **Failure** → always `{"detail": <string>}` plus optional context
  fields: `current_version` on `409`, `errors` (field-level list) on
  `422`. `detail` is *always* a string — validation errors are
  normalized into this envelope.
- **Outcome is carried by the status code**: `2xx` committed, `202`
  queued for retry, `4xx` rejected (fix and resend — `409` includes the
  current version to retry against), `5xx` server error.

### Accepted input formats (explicit)

Every endpoint accepts exactly the media types below; anything else is
rejected (`415`/`422`). All text is UTF-8; binary bodies are raw bytes.
Offsets and lengths are **byte offsets** into the stored content.

| Endpoint | Accepted `Content-Type` | Body | Notes |
|---|---|---|---|
| `POST /teams/{t}/notes` | `application/json` | `{"title": str, "content": str}` — `content` optional, default `""` | title 1–200 chars |
| `POST /teams/{t}/notes/upload` | `multipart/form-data` | form field `title` (str) + `file` (any bytes, any format) | file bytes stored verbatim |
| `PUT /teams/{t}/notes/{id}/content` | `application/json` | `{"offset": int≥0, "data": str, "expected_version": int≥1}` | `data` stored as UTF-8; replaces `len(data)` bytes at `offset` |
| `PUT /teams/{t}/notes/{id}/content` | `application/octet-stream` | raw bytes body; `?offset=&expected_version=` query params required | byte-exact binary writes |
| `PUT /teams/{t}/notes/{id}/content` | anything else | — | `415 Unsupported Media Type` |
| `PATCH /teams/{t}/notes/{id}` | `application/json` | `{"title": str, "expected_version": int≥1}` | title edit, CAS-guarded |
| `POST /teams/{t}/notes/{id}/revert` | `application/json` | `{"target_version": int≥1, "expected_version": int≥1}` | restore as new version |
| `PUT /teams/{t}/members/{m}` | `application/json` | `{"role": "viewer"\|"editor"\|"admin"}` | admin only |
| `DELETE /teams/{t}/notes/{id}` | — (no body) | version via `If-Match` header or `?version=` | author or admin |

**Output formats** for `GET /notes/{id}`: default `application/json`
(`{..., "content": str}` UTF-8, invalid sequences replaced); `?offset=&length=`
or `Range: bytes=…` → `application/octet-stream` slice +
`X-Note-Version`/`X-Note-Size`/`Content-Range` headers; `?raw=1` → full
`application/octet-stream` body. `GET /notes` always returns JSON metadata
only (no content).

### Chunked write semantics

`PUT .../content` replaces `len(data)` bytes starting at `offset` (byte
offsets into the raw content). `offset == size` appends,
`offset < size` overwrites, `offset > size` → `400` (gaps rejected).
Multi-chunk writes must carry the current `expected_version` each time.
Whether the caller chunks or sends the whole payload, the blob store splits
content into 64 KiB chunk files automatically — chunking is an internal
storage detail, not an API burden.

### Versioning & revert

Every mutation bumps `version` and writes a new immutable blob version;
old versions are retained. `GET .../versions` lists content versions
(title-only edits share the previous blob, so content versions are a
subset). `POST .../revert {target_version, expected_version}` restores the
content as of `target_version` as a **new** version — undo is append-only,
never destructive, and still CAS-guarded. `target_version` resolves to the
latest content version ≤ target.

### File-format notes

`POST .../notes/upload` accepts any file (multipart `file` field + `title`).
The bytes are stored verbatim. Retrieve with `GET ...?raw=1` for exact
bytes, chunked `?offset=&length=` for partial reads, or the default JSON
read for UTF-8 text.

### Errors

`404` not found / wrong team · `409` version conflict (`current_version` in
body) · `400` bad offset / missing delete version · `413` note exceeds the
size limit · `416` malformed/unsatisfiable `Range` header · `422` validation · `401` missing `X-Author-Id` · `415`
unsupported content type.

## Run

Docker (everything — API + UI):

```sh
docker compose up --build     # API on :8000, UI on :8080
```

State persists in the `notes-data` volume (`/data` in the api container:
sqlite + blobs + retry queue). Bootstrap admins via `BLUESATAQ_ADMINS`
in `docker-compose.yml`.

Local dev:

```sh
py -3.12 -m venv .venv          # or: python3.12 -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # .venv/bin/pip on *nix
.venv/Scripts/uvicorn app.main:app --reload     # serves on :8000
```

## Optional UI

`ui/` is a React + Vite single-page app (Bluestaq theme) — a separate
dev tool, **not** served by the API. It supports note list/search,
create, edit+save (whole-content replace via `truncate`), rename, file
upload, version-history revert, delete, a 409-conflict reload flow,
member management (admin), and a built-in API reference panel.

```sh
cd ui
npm install
npm run dev        # serves on :5173
npm run build      # static bundle in ui/dist
npm run test:ui    # Playwright smoke: builds app, boots scratch backend,
                   # drives Chrome through CRUD/conflict/permissions/revert/
                   # upload/search/member edge cases (19 checks)
```

The API base URL is fixed at build time (`VITE_API_URL`, default
`http://localhost:8000`). In the UI set **Team** and **Member** (sent as
`X-Author-Id`), then Apply. The server has open CORS
(`allow_origins=["*"]`) purely so the UI can call it cross-origin — fine
for a demo, don't ship that to production.

## Performance notes

Measured on this dev machine via `scripts/bench.py` (medians):

- **Codec is free**: zstd encode ~0.006 ms, encode+decode ~0.015 ms per
  64 KiB chunk — compression is not a bottleneck at note scale.
- **Blob store**: write 9KB text ~2.3 ms, 1MB random ~15 ms; read+decompress
  ~0.2 ms / ~2.3 ms — dominated by filesystem I/O, not the codec.
- **API (TestClient)**: read ~5 ms (1KB) → ~9 ms (1MB, cache-assisted);
  write ~10 ms → ~30 ms at 1MB — cost scales with payload, mostly blob I/O.
- **CAS contention**: N writers on one version → exactly 1 succeeds,
  N−1 get `409`; total time grows ~linearly with losers (each is one
  failed indexed UPDATE — cheap). The `_WRITE_LOCK` serializes the
  read-modify-write so losers never write orphan blobs.

## Test

```sh
.venv/Scripts/python -m pytest -q     # 113 tests: unit + e2e + concurrency
.venv/Scripts/python scripts/smoke.py # live-server smoke, every endpoint
.venv/Scripts/python scripts/bench.py # perf probe
```

93 tests covering CRUD, file upload, binary chunked writes, team scoping,
role-based permissions and membership management, optimistic concurrency
(incl. a real threaded same-version race → exactly one winner), chunked
storage across 64 KiB boundaries with collision-safe writes, idempotent
creates, the retry queue, auth, cache, and the transcription interface.

## Configuration

Env vars (all optional):

- `BLUESATAQ_DATA_DIR` — data directory (default `./data`)
- `BLUESATAQ_TRANSCRIPTION` — `manual` (default, identity) or `tts` (stub,
  raises `NotImplementedError`)
- `BLUESATAQ_ADMINS` — comma-separated `team:member` pairs seeded as
  admins at startup (e.g. `eng:alice,design:bob`)
- `BLUESATAQ_WORKER_INTERVAL` — retry-queue poll seconds (default `0.5`)
- `BLUESATAQ_MAX_NOTE_BYTES` — max note size in bytes. Default is dynamic:
  `RAM / 8` clamped to 16 MiB–1 GiB (every read/write reassembles the
  whole blob in memory, so this bound IS the OOM guard).

- **zstd compression** — each 64 KiB chunk is zstd-compressed; chunks that
  don't shrink (already-compressed uploads) are stored raw via a 1-byte
  codec flag. Decompression is transparent inside `read_blob_ref`.
- **Collision-safe blob writes** — chunks are staged in a *unique* temp
  dir, the version CAS runs first, and only the winning process publishes
  (atomic swap) into `v{n}/`. Safe across processes, not just threads;
  readers never see a partial chunk set or a missing dir.
- **Durable retry queue** — mutating requests that hit infra failures
  (`sqlite3.OperationalError`, `OSError`) are persisted to
  `data/queue/{id}.{json,bin}` and acknowledged `202`. A background worker
  replays them in-process through the ASGI app with exponential backoff
  (1s→30s cap, max 5 attempts), then dead-letters to `data/queue/dead/`.
  Filesystem-based so the queue survives SQLite being down and process
  crashes. `2xx` → ack, `4xx` → dead (deterministic, e.g. 409/404),
  `5xx`/transport → retry.
- **Idempotent creates** — every note carries an `idempotency_key`
  (unique per team): the `Idempotency-Key` header if sent, else a
  deterministic `sha256` of the operation + payload. A replayed create
  returns the existing note (`200`) instead of duplicating (`201` = fresh).
  Updates/deletes can't double-apply anyway — a replay hits the version
  CAS and gets `409` before touching blobs.
- **In-process LRU cache** — blob reads cached by immutable `blob_ref`.

## Known limitations / future work

- **Multi-process safe, single-node.** Writes are correct across worker
  processes (proven by `tests/test_multiprocess.py`: 3 real uvicorn
  processes racing the same note → exactly one winner, clean content) —
  blobs stage into unique temp dirs and only the CAS winner publishes.
  But sqlite + the filesystem are node-local: horizontal scaling still
  needs shared storage or a real DB.
- **Auth is a stub.** `X-Author-Id` header only; no authN/Z, no per-author
  permissions (any team member can edit any team note).
- **Replay is at-least-once.** Idempotency keys make creates safe, but a
  request that fails *after* a non-idempotent side effect could still
  double-apply in theory; CAS versioning bounds this for updates/deletes.
- **Worker is in-process.** The queue is durable, but replay only runs
  while the app runs — items persist across crashes and drain on restart.
- **Queue claims are atomic.** Each item is claimed by renaming its meta
  file (`.json` → `.claim`) before replay, so multiple app processes can
  safely share one queue dir — only one worker replays each item. Claims
  stale for >120s are recovered automatically (worker died mid-replay).
- **Search is `instr()` substring matching** on title — fine at MVP scale.
  Upgrade path: SQLite FTS5 virtual table.
- **Caching** is a small in-process LRU keyed by immutable `blob_ref`.
- **TTS** is an interface only (`app/transcription.py`); manual entry is the
  implemented path.
- **Blob GC**: superseded `v{n}.bin` files accumulate; a sweeper comparing
  `list_versions()` against live `blob_ref`s is future work.
