---
name: guardrails
description: Coding and commit rules for the bluestaq repo — small reviewable changes, tests with code, verify before reporting.
---

# bluestaq guardrails

## Commits & change size

- One logical change per commit — a single function, a single self-contained
  piece of logic, or one feature end-to-end (code + its tests + its docs).
- Never bundle unrelated fixes into one commit.
- Tests ship in the same commit as the code they cover — never separate,
  never deferred.
- Keep commits small and readable; the history is the review artifact.
- Direct commits to `main` are fine for this project (no PR workflow),
  but each commit must stand alone as reviewable.

## Before reporting done

- Run the cheapest sufficient check: `./.venv/Scripts/python -m pytest -q`
  for backend changes; `cd ui && npm run build` (and `npm run test:ui`
  for UI behavior changes).
- Fix failures rather than reporting around them.
- Match existing code style: compact code, minimal comments (only where
  the "why" isn't obvious — concurrency, storage layout, security bounds),
  stdlib-first, no new dependencies without a reason.

## Project invariants (don't break these)

- Every mutation requires a version (`expected_version` / `If-Match` /
  `?version=`); stale writers get `409` + `current_version`.
- Blobs are immutable and versioned; new content is staged then published
  only by the CAS winner (safe across processes).
- Every error body is `{"detail": "<string>"}` (+ optional context fields).
- All endpoints are team-scoped and permission-checked.
- Note size is bounded (`BLUESATAQ_MAX_NOTE_BYTES`, RAM-derived default).
