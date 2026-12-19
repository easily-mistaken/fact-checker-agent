# Verify: article API · spec 0010 · updated 2026-12-19
_Steps derived from spec 0010 acceptance criteria and its Value sourcing table. `/check verify` runs these; `/test` locks the durable ones._

Point `FACTCHECK_DATABASE_URL` at the **test** database for steps 1 to 6 and 8 to 9, so nothing submitted here waits in your dev queue to be paid for by a worker later.

## UI / manual
- [x] `uv run factcheck serve` starts, logs `api.started` with host `127.0.0.1` and port `8000` → AC-2, AC-15
- [x] `GET /health` → 200 `{"status": "ok"}` → AC-13, AC-3
- [x] `POST /articles {"body": "<new text>"}` → 202, `created: true`, `Location: /articles/<id>`, `status: queued`, `claims`/`totals`/`extraction`/`report` all `null`, `next_attempt_at` set, `body` is the canonical text → AC-7, AC-4
- [x] The `id` equals the sha256 of the canonical text (`canonical_article_text`): send the same text with CRLF line endings and surrounding spaces → 200, `created: false`, same `id`, same `updated_at` and `attempts` → AC-7, AC-8
- [x] An article stored with `k=5` and resubmitted while `FACTCHECK_VOTES_K=3` keeps `k: 5` → AC-8
- [x] Empty body, whitespace only, 50,001 characters, a NUL character, `{"body": 42}`, a missing `body` field → each 422, nothing stored → AC-9
- [x] A body over `12 * FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS + 4096` bytes → 413 `{"detail": "request body too large"}`, the same when sent to `/articles/<id>/retry`; a 50,000 character body of `é` (escaped as `é`) → 202 → AC-10
- [x] `GET /articles/XYZ` and `GET /articles/<ID IN UPPERCASE>` → 404 `{"detail": "no article with id ..."}`; an unknown valid ID → 404 → AC-11
- [x] `POST /articles/<queued id>/retry` → 409 naming `queued`; on a `done` article → 409 naming `done`; after a worker marks one `failed`: `POST /articles` returns it `failed` with `error: {type, message}` and does not requeue it, then `retry` → 202 `queued`, attempts 0, `error: null` → AC-12, AC-8, AC-4
- [x] Run `uv run factcheck worker` beside `serve` on a real article (paid): polling GET shows `extracting` → `verifying` → `done`; while verifying some claims are `pending` with `votes: null` and `totals.pending` counts them; when done every claim is `verified` with votes (verdict, reasoning, model, prompt_id) and the report shows → AC-4, AC-5, AC-16
- [x] No response contains `lease_owner`, `lease_expires_at`, a token, `raw_response`, `tokens_in`/`tokens_out`, `latency_ms`, or a vote's `error` message (check a GET taken while a worker holds the lease) → AC-6
- [x] With `FACTCHECK_LOG_FORMAT=json`: one `api.request` line per request with `method`, the route template (`/articles/{article_id}`), `status_code`, `duration_ms`, and `article_id` when the request names one; an unknown path logs `route: unmatched`; a 413 by `Content-Length` logs `route: unmatched` with `status_code: 413`, also when sent to retry; a 405 logs its route; no article text in any line → AC-17
- [x] `docker compose stop` while `serve` runs: every route → 503 `{"detail": "database unavailable"}` with `Retry-After: 5`, and an `api.store_error` warning; `docker compose start` → 200 again → AC-14, AC-13
- [x] SIGTERM (or Ctrl+C) stops `serve` after open requests finish; the process exits → AC-15

## Commands
- [x] `uv run pytest tests/unit/test_api.py tests/unit/test_import_boundary.py tests/unit/test_store_port.py` → all pass offline → AC-2 to AC-6, AC-9 to AC-11, AC-13 to AC-15, AC-17, AC-18
- [x] `FACTCHECK_TEST_DATABASE_URL=... uv run pytest tests/db/test_api_db.py tests/db/test_api_worker.py` → all pass → AC-3 to AC-5, AC-7, AC-8, AC-10 to AC-13, AC-16, AC-17, AC-19
- [x] `uv run factcheck serve` with no `FACTCHECK_DATABASE_URL` → exit 2; with an unreachable URL → exit 1 naming `StoreUnavailable` → AC-15
- [x] `uv run pyright` and `uv run ruff check .` → clean → AC-1, AC-18

## Acceptance-criteria coverage
- AC-1 deps: Commands (pyright, lock) · AC-2 config: manual 1, unit tests · AC-3 ping: manual 2, `test_health_is_200_when_the_database_answers`
- AC-4, AC-5 shape: manual 3, 9, 10, unit mapping tests, `test_partial_progress_shows_verified_and_pending_claims` · AC-6 hidden fields: manual 11, `test_no_hidden_field_appears_at_any_depth`
- AC-7, AC-8 submit and duplicates: manual 3 to 5, 9, db tests · AC-9 bad input: manual 6, unit tests · AC-10 size cap: manual 7, db tests
- AC-11 GET and bad IDs: manual 8 · AC-12 retry: manual 9, db tests · AC-13 health: manual 2, 13 · AC-14 error mapping: manual 13, unit tests
- AC-15 serve: manual 1, 14, Commands · AC-16 separate processes: manual 10, `test_api_worker.py` · AC-17 logs: manual 12, log tests
- AC-18 boundaries: `test_api_modules_load_no_storage_llm_or_cli_library` · AC-19 done when: `test_five_concurrent_submits_finish_and_a_duplicate_costs_nothing`
