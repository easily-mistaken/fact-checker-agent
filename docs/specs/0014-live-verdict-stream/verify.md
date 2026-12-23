# Verify: live verdict stream · spec 0014 · updated 2026-12-23
_Steps derived from spec 0014 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

You may run any of these or skip them. The manual steps assume `docker compose up -d`, `uv run factcheck db upgrade`, then `uv run factcheck serve` and `uv run factcheck worker` in two terminals.

## UI / manual
- [x] Submit an article (`curl -s -X POST localhost:8000/articles -H 'content-type: application/json' -d '{"body": "..."}'`), then `curl -N localhost:8000/articles/<id>/events` → `event: snapshot` with `id:` equal to the article's `event_seq` and `retry: 2000`, then `status`, `extraction`, `claim`, `report` events with rising ids, then `event: end` with `data: {"status": "done"}` and no `id` → AC-12, AC-14
- [x] Stop the curl partway, then run it again with `-H 'Last-Event-ID: <last id seen>'` → no snapshot; the first event is the next seq and carries `retry: 2000`; no event repeats → AC-13
- [x] `Last-Event-ID: abc`, `-1`, or a number above the article's `event_seq` → a snapshot, as on a new connection → AC-13
- [x] `curl -i localhost:8000/articles/nothex/events` → 404 JSON; an unknown 64 hex ID → 404 JSON; with Postgres stopped → 503 with `Retry-After: 5` → AC-11
- [x] A stream on a `done` article → the snapshot, then `end` at once → AC-14
- [x] With `FACTCHECK_API__MAX_STREAMS=2`, hold two streams open → a third is 503, `Retry-After: 5`, `{"detail": "too many open streams"}`; close one → a new one is 200 → AC-18
- [x] With `FACTCHECK_API__STREAM_MAX_S=5` on a `queued` article and no worker → the stream closes after about 5 s with no `end` → AC-15
- [x] Stop Postgres while a stream is open: a blip under 30 s is invisible; past `FACTCHECK_API__STREAM_OUTAGE_S` the stream closes with no `end`, and `api.stream_store_error` is logged → AC-16
- [x] Send SIGTERM to `serve` with a stream open → it exits within 3 s and the stream ends with no `end` → AC-17
- [x] Read the `serve` log for one stream → `api.stream_opened` (`resumed`, `after_seq`), `api.stream_closed` (`reason`, `events_sent`, `duration_ms`), both with `article_id`, and one `api.request` with route `/articles/{article_id}/events`; no claim text or article body → AC-19
- [x] `/docs` lists `GET /articles/{article_id}/events` → AC-11

## Value sourcing
- [x] A `status` event for `queued` after a retry delay → `next_attempt_at` equals the row's `available_at` (`GET /articles/{id}` shows the same); a running status shows null → AC-12
- [x] A `status` event for `failed` → `error.type` and `error.message` match the row's `last_error_type` and `last_error`; a 1500 character error shows its first 1000 → AC-12
- [x] A `status` event's `attempts` equals the row's `attempts` right after that write (a requeue with refund shows one less) → AC-5
- [x] An `extraction` event → every claim `pending`, spans equal the stored claim rows → AC-12
- [x] A `claim` event → the same object as that claim in `GET /articles/{id}` afterwards, votes included → AC-12, AC-20
- [x] A failed vote inside a `claim` event → no `error`, `attempts`, `raw_response`, or token keys → AC-9
- [x] A `report` event → equals the `report` in `GET /articles/{id}` → AC-12
- [x] The snapshot `id` equals `event_seq` from the same read (`GET` right after shows the same number while the article is idle) → AC-10, AC-12
- [x] A connect after `POST /articles/{id}/retry` → a snapshot showing `queued`, then the new run's events → AC-20

## Commands
- [x] `git diff main -- pyproject.toml uv.lock` → empty → AC-1
- [x] `uv run pytest tests/unit/test_api_stream.py -k settings` → the defaults and the poll validator → AC-2
- [x] `uv run factcheck db current` → `0004`; `uv run pytest tests/db/test_migrations.py tests/db/test_constraints.py tests/unit/test_db_schema.py` → pass (`alembic check` clean) → AC-3
- [x] `uv run pytest tests/unit/test_event_models.py` → pass → AC-4
- [x] `uv run pytest tests/db/test_events.py` → pass → AC-5 to AC-10
- [x] `uv run pytest tests/unit/test_store_port.py` → `events_after` is on the port → AC-10
- [x] `uv run pytest tests/unit/test_api_stream.py` → pass → AC-11 to AC-19
- [x] `uv run pytest tests/db/test_api_stream_db.py` → pass → AC-20
- [x] `uv run pytest tests/db/test_serve_shutdown.py` → pass → AC-17
- [x] `uv run pytest tests/db/chaos` and `uv run pytest -m chaos` → pass → AC-21

## Acceptance-criteria coverage
- AC-1 … the `git diff` command · AC-2 … the settings command · AC-3 … the migration commands · AC-4 … `test_event_models.py` · AC-5 to AC-8 … `test_events.py`, the attempts value step · AC-9 … `test_events.py`, the failed vote value step · AC-10 … `test_events.py`, `test_store_port.py`, the snapshot id step · AC-11 … the 404/503 and `/docs` manual steps · AC-12 … the curl step and the value sourcing steps · AC-13 … the resume and fallback steps · AC-14 … the curl and `done` article steps · AC-15 … the lifetime step · AC-16 … the outage step · AC-17 … the SIGTERM step, `test_serve_shutdown.py` · AC-18 … the slot cap step · AC-19 … the log step · AC-20 … `test_api_stream_db.py`, the retry step · AC-21 … the chaos commands
