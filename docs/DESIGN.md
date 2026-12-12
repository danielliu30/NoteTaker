# bluestaq — design doc

How the pieces fit together and what happens on each path. Plain language;
the README has the 30-second version.

**Contents:** [Components](#the-components) ·
[Data layout](#where-data-lives) ·
[Flows](#flow-create-a-note):
[create](#flow-create-a-note), [read](#flow-read-a-note),
[edit](#flow-edit-content), [rename](#flow-rename-and-metadata-edit),
[revert](#flow-revert-undo), [delete](#flow-delete),
[retry queue](#flow-failed-write-goes-to-retry-queue),
[members](#flow-members), [upload](#flow-file-upload) ·
[Input rules](#input-rules-what-gets-rejected) ·
[Cross-cutting](#cross-cutting-things-that-touch-every-request) ·
[Not handled yet](#whats-deliberately-not-handled-yet)

## The components

| Piece | File | Job |
|---|---|---|
| Routes | `app/main.py` | HTTP endpoints, auth checks, error → status code mapping |
| Note logic | `app/notes.py` | create/read/update/delete/revert, version checks |
| Blob storage | `app/store.py` | dispatcher + shared codec; picks `store_fs` or `store_s3` via `BLUESATAQ_BLOB_BACKEND` |
| Blob files (default) | `app/store_fs.py` | chunked, compressed files under `data/blobs/` |
| Blob objects (experimental) | `app/store_s3.py` | same chunks as S3/MinIO objects (`BLUESATAQ_BLOB_BACKEND=s3`) |
| Database | `app/db.py` | SQLite connection, schema, admin seeding |
| Permissions | `app/auth.py` | who is calling, what role they have on the team |
| Models | `app/models.py` | request/response shapes (Pydantic) |
| Cache | `app/cache.py` | small in-memory cache of recently read blobs |
| Retry queue | `app/queue.py` | saves failed writes to disk for later |
| Queue worker | `app/worker.py` | replays queued writes in the background |
| Rate limit | `app/ratelimit.py` | fixed-window per team+member (IP fallback); `429` + `Retry-After` |
| Metrics | `app/metrics.py` + `metrics.html` | per-route ok/5xx/4xx/latency counters → `GET /metrics` (JSON) + `GET /metrics/ui` (dashboard) |
| Transcription | `app/transcription.py` | interface for voice notes (stub for now) |
| Web UI | `ui/` | optional React frontend |

## Where data lives

This layout is the default filesystem backend (`store_fs`); the S3
backend stores the identical chunking as object keys instead.

```
data/
  notes.db            SQLite — one row per note (title, author, version,
                      which blob folder to read, size, idempotency key)
  memberships         SQLite — who's allowed on which team, and their role
  blobs/{note_id}/    one folder per note
    v1/c000000.bin    version 1, chunk 0 — zstd compressed (or raw)
    v2/c000000.bin    version 2, ...
    .v3.tmp-abc123/   in-progress write (staging, never read)
  queue/              failed writes waiting to retry ({id}.json + .bin)
    dead/             gave up after 5 tries
```

Two rules make this safe:

1. **The database row is the source of truth.** It says which blob folder
   the note's content lives in. Content files are never edited in place —
   every save writes a whole new version folder.
2. **Nothing is visible until it's finished.** New content is written to a
   staging folder first, then swapped in atomically. A reader either sees
   the complete old version or the complete new one — never half.

## Flow: create a note

**Happy path**
1. `POST /teams/eng/notes {title, content}` with `X-Author-Id: alice`
2. Check alice is a member of `eng` with write permission → else `403`
3. Write content to `blobs/{id}/v1/` on disk
4. Insert the row (version 1, points at v1)
5. Return `201` + the note

**Edge cases**
- Same request sent twice (retry, double-click, queue replay): an
  idempotency key — the `Idempotency-Key` header if sent, otherwise a hash
  of the request — matches the existing row → return `200` + the same
  note instead of a duplicate. Truly simultaneous identical creates race
  on a unique index; the loser cleans up its blob folder and returns the
  winner's note.
- Content over the size limit → `413`, nothing written.
- Database error mid-create → request saved to `data/queue/`, `202`.

## Flow: read a note

**Happy path**
1. `GET /teams/eng/notes/{id}` → member check → fetch row → read blob
   folder → decompress chunks → return JSON with content

**Edge cases**
- `?offset=100&length=50` or `Range: bytes=100-149` → return just that
  slice as raw bytes (for large notes you don't pull the whole thing).
  Malformed or impossible ranges → `416`.
- `?raw=1` → exact bytes, no JSON/text decoding (for binary uploads).
- Non-UTF8 content → JSON response replaces bad characters; use `?raw=1`
  for byte-exact.
- Note deleted a millisecond ago → row gone → `404`. A reader that grabbed
  the row just before the delete might hit a missing blob folder → also
  `404`. A blob folder being deleted *while* being read can come back
  short — the server checks the byte count against the row and treats a
  mismatch as gone rather than serving truncated content.
- Recently read blobs are cached in memory — safe because old versions
  are never modified.

## Flow: edit content

**Happy path**
1. `PUT /teams/eng/notes/{id}/content` with `{offset, data,
   expected_version}` (or raw bytes + query params)
2. Member check (needs write role) → load row → version must match
   `expected_version` → else `409` + current version
3. Read current content, splice in the new bytes at `offset`
   (`offset == size` appends, less overwrites, past the end → `400`)
4. Write the result as a NEW version folder `v{n+1}` in a staging dir
5. One atomic SQL update: "set version = version+1, point at the new
   blob — but only if version is still the one I read" → commit
6. Return updated note + new version

Steps 4–5 are the important part, and the order matters: the blob is
staged first, the database check runs while holding the write, and only
the process that *won* the check gets to move its staging folder into
place. A losing process just deletes its staging folder — it can never
touch the winner's files. This is what makes it safe with multiple
server processes, not just threads.

`"truncate": true` replaces the entire content (the only way to make a
note shorter — positional writes can't shrink trailing bytes).

**Edge cases**
- Two editors save at the same time → exactly one wins (`200`), the other
  gets `409` with the new version. Tested with real threads AND real
  separate processes.
- Edit races a delete → one wins; the loser gets `409` or `404`. Final
  state is always consistent.
- Write lands mid-delete → version check fails → `409`/`404`, no orphan
  blob left behind (staging folder cleaned up).
- Result exceeds the size cap → `413`, note untouched.
- Crash between staging and commit → orphan staging folder, harmless;
  the next writer overwrites it. Crash between publish and commit → an
  unreferenced `v{n}` folder may exist, but `/versions` only lists
  versions the database actually committed, so it can't be reverted to.

## Flow: rename and metadata edit

Same version-check pattern as content edits, but no new blob is written —
the row's blob pointer stays put and only the version counter bumps.
Stale version → `409`.

## Flow: revert (undo)

1. `POST /notes/{id}/revert {target_version, expected_version}`
2. Version check as usual → find the newest *content* version ≤ target
   (title-only edits share a blob, so "version 4" might mean "content of
   version 3")
3. Copy that old content forward as a brand-new version

Undo is append-only: nothing is destroyed, so you can revert away from a
revert, and history is always intact. `target_version` must be older than
current → else `400`; no content that old → `400`.

To see what you're reverting *to* first, `GET /notes/{id}/versions/{v}/content`
returns read-only content of any past version (same "state as of v"
resolution as revert — a title-only bump serves the blob that holds the
bytes). The UI's Preview button uses this.

## Flow: delete

1. `DELETE /notes/{id}?version=N` (or `If-Match` header)
2. Must be a member; must be the note's author OR an admin → else `403`
3. Version must match → else `409`
4. Row deleted, then blob folder removed

**Edge cases**
- Delete while someone reads → the reader either got the content already
  or gets a clean `404`. Never partial content (the size check above).
- Delete while someone writes → one wins the version check; the other
  gets `409`/`404`.
- A team can never lose its last admin (member changes run check+write in
  one atomic transaction).

## Flow: failed write goes to retry queue

1. A mutating request hits an infrastructure error (DB locked too long,
   disk error) → instead of a plain `500`, the request (method, path,
   headers, body) is written to `data/queue/{id}.json` + `.bin` → client
   gets `202 {"status":"queued","queue_id":...}`
2. Every ~0.5s the worker looks for due items, oldest first
3. Before replaying, it *claims* the item by renaming `.json` → `.claim`
   — an atomic move, so if several server processes share the queue dir,
   only one replays each item
4. Replays the request through the app in-process (no network needed)
5. `2xx` → delete the queue files (done). `4xx` → dead-letter (a `409` or
   `404` won't get better by retrying). `5xx`/crash → backoff 1s→30s,
   up to 5 attempts, then `dead/`
6. If a worker dies mid-replay, the `.claim` file goes stale after 120s
   and gets recovered automatically

Creates are safe to replay (idempotency key → returns existing note).
Edits/deletes are safe too — a replayed stale write just hits the version
check and dead-letters, which is correct: the note moved on while the
request was queued.

## Flow: members

- Admin adds/changes a role: `PUT /teams/{t}/members/{m} {"role":...}`
- Admin lists: `GET /teams/{t}/members`
- Admin removes: `DELETE /teams/{t}/members/{m}`
- Non-admins get `403` on all of these.
- Last-admin protection: you can't demote or remove the final admin —
  including the sneaky case where two admins remove each other at the same
  time (the check and the write happen in one atomic transaction).

Bootstrap: `BLUESATAQ_ADMINS="eng:alice"` seeds admins at startup.

## Flow: file upload

`POST /notes/upload` takes a multipart form (`title` + `file`) and stores
the bytes verbatim as the note body — any format works. Same versioning,
chunking, compression, and size limits as everything else. Read back with
`?raw=1` for exact bytes.

## Input rules (what gets rejected)

| Input | Rule | Bad → |
|---|---|---|
| `X-Author-Id`, team, member ids | `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` | `400` |
| titles | 1–200 chars after stripping whitespace | `422` |
| note size | ≤ RAM/8 clamped 16 MiB–1 GiB | `413` |
| request body | ≤ ~2× note cap (checked before buffering) | `413` |
| content type on writes | JSON or octet-stream only | `415` |
| `offset` | required unless `truncate: true` | `422` |
| `Range` header | must be a valid bytes range | `416` |
| `Idempotency-Key` | ≤ 200 chars (longer gets hashed) | — |
| `GET /notes` paging | `limit` 1–1000 (default 200), `offset` ≥ 0; total in `X-Total-Count` | `422` |

## Cross-cutting: things that touch every request

Three middlewares wrap all routes, outermost first:

1. **Metrics** (`app/metrics.py`) — times each request, buckets it by
   route *template* (not concrete ids, so cardinality stays flat), and
   counts ok (<400) / 5xx / 4xx + latency. Snapshot at `GET /metrics`
   (JSON), human view at `GET /metrics/ui`.
2. **Rate limit** (`app/ratelimit.py`) — fixed 60s window per
   `team:author` (IP fallback), `BLUESATAQ_RATE_LIMIT` req/min
   (default 300, `0` = off). Over → `429` + `Retry-After`. `/health`
   and preflights exempt.
3. **CORS** — wide open for the demo UI; also exposes the custom
   response headers (`X-Total-Count`, `X-Note-*`, `ETag`,
   `Retry-After`) browsers would otherwise hide from `fetch()`.

`GET /health` is a real check (DB `SELECT 1` + blob/queue dirs
writable) → `200` or `503`, which is what Docker's healthcheck uses.
`/favicon.ico` returns `204` so browser auto-requests don't pollute
the 4xx metrics.

## What's deliberately NOT handled (yet)

- Real login — `X-Author-Id` is self-declared
- Multi-machine deployment — SQLite is node-local (the experimental S3
  blob backend can offload content, but the DB and queue are still local)
- Full-text search — title substring match only
- Blob garbage collection — old versions accumulate
- Voice transcription — interface exists, no real provider
