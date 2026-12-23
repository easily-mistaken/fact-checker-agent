# 0014. Live verdict stream: an append only event log read over SSE

**Date**: 2026-12-23
**Status**: In Progress

## Summary

This spec adds `GET /articles/{id}/events`, a Server Sent Events stream (SSE: one long HTTP response that the server keeps writing small messages to) that shows each status change, the claim list, every claim verdict, and the report as they land. Today a status is overwritten in place, so past changes are lost. To keep them, the store now writes every change to a new `article_events` table in the same transaction as the change itself, numbered 1, 2, 3 per article. A new client gets a full snapshot first and then only newer events. A client that reconnects sends the last number it saw and gets exactly the events after it, so it misses nothing and sees nothing twice. The API checks for new rows every half second. It never calls the LLM, and it ends each stream cleanly on `done`, on `failed`, after 10 minutes, or on shutdown.

## Requirements

**User stories**:
- As the results page (feature 16), I want status changes and verdicts pushed to me as they land, so that I can update live instead of polling `GET /articles/{id}`.
- As the results page, I want a dropped connection to resume from the last event I saw, so that a network blip never leaves me with a missing or doubled verdict.
- As the results page, I want a clear end signal on `done` or `failed`, so that I can stop listening and show the final state.
- As the operator, I want open streams bounded in number and lifetime, and ended quickly on SIGTERM, so that a forgotten tab or a restart never holds the API.
- As the developer, I want the fault injection suite to prove the event log stays complete and free of duplicates under crashes and duplicate delivery, so that "no miss, no duplicate" is tested, not hoped.

**Acceptance criteria**:

*Setup*

- **AC-1**: No new dependency. The stream uses `fastapi.sse` (`EventSourceResponse`, `ServerSentEvent`) from the installed FastAPI 0.168. `pyproject.toml` and `uv.lock` are unchanged.
- **AC-2**: `config.ApiConfig` gains four settings, each with a one line docstring, and `.env.example` gains each one, commented out with its default and a one line comment, written the same way as the `FACTCHECK_API__*` lines already there:
  - `stream_poll_s: PositiveFloat = Field(default=0.5, le=10)` (`FACTCHECK_API__STREAM_POLL_S`): how often an open stream asks the store for new events.
  - `stream_max_s: PositiveFloat = Field(default=600, le=86400)` (`FACTCHECK_API__STREAM_MAX_S`): how long one stream stays open before the server closes it, with no `end` event.
  - `stream_outage_s: PositiveFloat = Field(default=30, le=3600)` (`FACTCHECK_API__STREAM_OUTAGE_S`): how long polls may keep failing before the server closes the stream, with no `end` event.
  - `max_streams: PositiveInt = Field(default=100, le=10000)` (`FACTCHECK_API__MAX_STREAMS`): open streams per API process.
  - A `model_validator(mode="after")` raises when `stream_poll_s` is not below both `stream_max_s` and `stream_outage_s`, naming the env vars and the values (same style as `QueueConfig._two_heartbeats_per_lease`).

*The event log (data model)*

- **AC-3**: `db/schema.py` gains, and a new Alembic revision `0004_article_events` adds:
  - `articles.event_seq`: `Integer`, not null, `server_default 0`, `CheckConstraint("event_seq >= 0", name="event_seq")`.
  - Table `article_events`: `article_id Text` not null, FK `articles.id` `ON DELETE CASCADE`; `seq Integer` not null; `kind Text` not null; `data JSONB` not null (`sqlalchemy.dialects.postgresql.JSONB`); `created_at` via `_timestamp`. `PrimaryKeyConstraint("article_id", "seq")`. CHECKs: `seq >= 1` (name `seq`), `kind IN ('status','extraction','claim','report')` (name `kind`), `data->>'kind' = kind` (name `data_kind`). No other index (the PK serves `seq > N` per article).
  - The module docstring says six tables. Existing articles keep `event_seq = 0` and have no events. `alembic check` stays clean (the existing `db` test).
- **AC-4**: `models.py` gains the event types, all Pydantic, reused by `db/` and `api/` and never declared again:
  - `type EventKind = Literal["status", "extraction", "claim", "report"]`.
  - `StatusChanged`: `kind: Literal["status"] = "status"`, `status: ArticleStatus`, `attempts: NonNegativeInt`, `available_at: datetime`, `error_type: str | None`, `error: str | None`. A validator: `error_type` and `error` are set only when `status == "failed"`, and both are set then.
  - `ClaimsExtracted`: `kind: Literal["extraction"] = "extraction"`, `flags: list[ExtractionFlag]`, `duplicates_dropped: NonNegativeInt`, `invalid_dropped: NonNegativeInt`, `claims: list[Claim]`.
  - `EventVote`: `sample_idx`, `status: VoteStatus`, `verdict`, `self_confidence`, `reasoning`, `error_type`, `model`, `prompt_id` (the `VoteOut` field set; no `error`, `raw_response`, tokens, latency, or `attempts`).
  - `ClaimTallied`: `kind: Literal["claim"] = "claim"`, `claim: Claim`, `status: ClaimStatus`, `verdict`, `agreement`, `confidence`, `justification`, `counts: VerdictCounts`, `votes: list[EventVote]` (sorted by `sample_idx`), with the same consistency rules as `ClaimVerdict._is_consistent`.
  - `ReportSaved`: `kind: Literal["report"] = "report"`, `summary`, `commentary`, `source: ReportSource`, `totals: VerdictCounts`.
  - `type EventData = Annotated[StatusChanged | ClaimsExtracted | ClaimTallied | ReportSaved, Field(discriminator="kind")]` and `ArticleEvent`: `article_id`, `seq: PositiveInt`, `data: EventData`, `created_at: datetime`.
  - `Article` gains `event_seq: NonNegativeInt = 0`.

*Writing events (`PostgresStore`)*

- **AC-5**: Each of these writes appends **exactly one** event, in the **same transaction** as the change, and **only when the change happened**:

  | Method | Appends when | Kind and data |
  |---|---|---|
  | `create_article` | the insert created the row (`created` true) | `status` (`queued`) as seq 1, with `attempts` and `available_at` copied from the inserted row; only the insert path sets `event_seq = 1` and writes the event, a repeat writes neither |
  | `claim_next` (the sweep CTE) | for each row the sweep recovers | `status` (`queued`, or `failed` with `LeaseExpired` / `AttemptsExhausted` and its message). The sweep `UPDATE` also sets `event_seq = event_seq + 1` and its `RETURNING` adds `event_seq` and the new `attempts`, `available_at`, `last_error_type`, and `last_error`; one multi row `INSERT` of those events follows in the same transaction, before the claim statement. For `failed`, `available_at` is the column's unchanged value |
  | `transition` | `changed` is true | `status` (the new status) |
  | `mark_failed` | always on success | `status` (`failed`, error type and the stored, truncated message) |
  | `requeue` | always on success | `status` (`queued`, the new `available_at` and `attempts`) |
  | `requeue_failed` | returns true | `status` (`queued`, attempts 0) |
  | `save_extraction` | the extraction was inserted | `extraction` (flags, counts, every `Claim` in `idx` order) |
  | `save_claim_tally` | the claim row was updated, and its `UPDATE` now changes a row only when a tally field really differs (`status`, `verdict`, `agreement`, `confidence`, or `justification` `IS DISTINCT FROM` the new value, added to the `WHERE` beside `status <> 'verified'`), so a repeated `failed` tally returns `False` and appends nothing | `claim` (the stored `Claim`, the tally, and its votes as `EventVote`) |
  | `save_report` | the report was inserted | `report` |

  The claim itself (`claim_next`'s lease update) and `heartbeat` append nothing: neither changes status. Every status event's fields come from the row as it stands after the write (`RETURNING`): `attempts`, `available_at`, and `last_error_type` / `last_error` only when the status is `failed`.
- **AC-6**: Repeats append nothing. A `db` test calls each method in AC-5 twice with the same arguments (for the fenced ones, a second call that returns `False` or raises `LeaseLost`) and asserts the article's event count and `event_seq` rose by exactly one. A refused `transition` (`changed` false) appends nothing, and the same `failed` tally saved twice appends one event (the second call returns `False`).
- **AC-7**: Event numbers are gapless and in commit order per article. Each append bumps the number with `UPDATE articles SET event_seq = event_seq + 1 ... RETURNING event_seq`: folded into the method's own `UPDATE articles` where it has one (`transition`, `mark_failed`, `requeue`, `requeue_failed`, the sweep), or as a separate statement after the data write otherwise (`save_extraction`, `save_claim_tally`, `save_report`). The insert uses that number. The bump is the last write in its transaction, so the article row lock is held as briefly as possible. Lock order is always the claim row before the article row, never the reverse. A `db` test runs 20 concurrent `save_claim_tally` calls (distinct claims of one article) plus a `transition` and asserts `seq` is exactly `1..event_seq` with no gap and `articles.event_seq = max(seq)`.
- **AC-8**: A write that fails appends nothing. `db` tests: `save_claim_tally` raising `ValueError` (counts differ), `transition` raising `LeaseLost`, and a `StoreIntegrityError` on insert each leave the event count and `event_seq` unchanged.
- **AC-9**: No event row ever holds a lease field, a lease token, `raw_response`, `tokens_in`, `tokens_out`, `latency_ms`, a vote's `error`, or a vote's `attempts`. A `db` test runs one article through the in process worker with a failed vote in it and scans every key of every `data` value at any depth.

*Reading events (the `Store` port)*

- **AC-10**: The `Store` port gains `async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]`: the article's events with `seq > after_seq` in `seq` order, at most `limit`; `[]` for an unknown article. It raises `ValueError` when `after_seq < 0` or `limit` is not in `1..1000`. `PostgresStore` runs it through `_read()`. `get_article` and `get_result` return `event_seq` on `Article`, and `get_result` reads it in the same `REPEATABLE READ` transaction as the rest, so a snapshot and its number always agree. `PORT_METHODS` in `tests/unit/test_store_port.py` gains `"events_after"`. `store.py` still imports only `models`.

*The stream (`api/`)*

- **AC-11**: `GET /articles/{article_id}/events` with `response_class=EventSourceResponse` is an async generator route. Everything that can refuse the request runs in dependencies, before the response starts (FastAPI starts an SSE generator in a producer task, so an error inside it can no longer change the status code), in this order, so a 404 never takes a slot:
  1. `require_article_id` (malformed ID: 404 JSON, no query);
  2. `stream_start`, which reads the start state (AC-12, AC-13) and returns a `StreamStart` dataclass (`snapshot: ArticleResource | None`, `last_seq: int`, `tracked_status: ArticleStatus`, `resumed: bool`): an unknown article is 404 JSON, `StoreUnavailable` is 503 through `errors.py`;
  3. a `yield` dependency `stream_slot` that refuses with 503, `Retry-After: 5`, `{"detail": "too many open streams"}` when `max_streams` streams are open in this process, otherwise counts the stream as open, records the monotonic open time (the lifetime clock of AC-15), and releases the slot in `finally` (its teardown runs after the response ends). The check and the increment have no `await` between them.
  The generator builds every `ServerSentEvent` itself from `StreamStart`. The route is in OpenAPI. `/articles` is already in `web.API_PREFIXES`.
- **AC-12**: With no usable `Last-Event-ID` (AC-13), the stream starts with a snapshot. The start dependency reads `store.get_result`. The first message is `event: snapshot`, `id: <article.event_seq>`, `retry: 2000` (constant `STREAM_RETRY_MS`), and `data` set to `article_resource(result)` (the `GET /articles/{id}` body). Then come the events with `seq > event_seq`, each as `event: <kind>`, `id: <seq>`, and `data` set to its public shape (pure mapping `event_out(event)` in `api/schemas.py`):
  - `status` → `StatusEvent {status, attempts, next_attempt_at, error}`: `next_attempt_at` is `available_at` when `queued`, else null; `error` is `ArticleError(type=error_type, message=error)` when `failed`, else null (the same rules as `ArticleResource`); the message is the stored text, already cut to 1000 characters by the store.
  - `extraction` → `ExtractionEvent {extraction: ExtractionInfo, claims: list[ClaimOut]}`, every claim `pending`.
  - `claim` → `ClaimOut`, built by one helper `claim_out(claim: Claim, tally: ClaimVerdict | ClaimTallied | None) -> ClaimOut` that `article_resource` also uses (refactored out of it), so the snapshot and claim events cannot drift. `None` gives `pending`; a tally's `status` (`verified` or `failed`) becomes the `ClaimState`. Votes map field by field to `VoteOut`, the same way as `_vote_out` (`EventVote` and `VoteOut` have the same eight fields).
  - `report` → `ReportOut`.
- **AC-13**: Resume. The route reads the `Last-Event-ID` header only (no query parameter). It is usable when it matches `^[0-9]{1,10}$` and its value is at most the article's `event_seq` at connect time. A usable value N makes the start dependency read `store.get_article` (not `get_result`). The stream then sends **no snapshot** and exactly the events with `seq > N`, in order; the first message the stream sends also carries `retry: 2000` (the first event, or `end` when nothing is newer). A missing, malformed, or too large value falls back to the snapshot of AC-12. No other status code ever comes from the header.
- **AC-14**: End. The stream tracks the article's status: it starts from the start read (snapshot or `get_article`), and each delivered `status` event updates it. After a poll that returns fewer than its `limit` (so it has caught up), if the tracked status is `done` or `failed`, the stream sends `event: end`, `data: {"status": "<done|failed>"}`, with no `id` field (so a client's last event ID stays the last real event), and closes. A connect to a finished article gets the snapshot (or nothing to resume) and then `end` at once. When several closes are due in one tick, `end` wins, then the stop event (AC-17), then the lifetime cap (AC-15).
- **AC-15**: Poll loop. Each tick calls `events_after(article_id, last_seq, limit=100)` and yields each event. A full batch (100) is followed by the next call at once, with no wait. Otherwise the loop waits `stream_poll_s`, waking at once if the stop event is set (AC-17). Each `events_after` call is raced against the stop event (`asyncio.wait`, the call cancelled when the stop wins), so a store call stuck until the pool timeout cannot delay shutdown. FastAPI's built in keep alive comment (`: ping`, every 15 s while idle) keeps the connection open. After `stream_max_s` since `stream_slot` took the slot (monotonic clock, checked after each batch is sent, including in the no wait loop after a full batch), the stream closes with **no** `end` event, so the browser reconnects with `Last-Event-ID` and loses nothing.
- **AC-16**: Store failure during a poll. A `StoreError` from `events_after` is logged (`api.stream_store_error`, warning, `error_type`), and the tick is skipped; the next tick tries again. The outage timer starts at the first failing poll (monotonic) and resets on any successful poll; when it reaches `stream_outage_s`, the stream closes with no `end` event. A store failure in `stream_start` is not a poll: it is a plain 503 before the stream starts. Any other exception is a bug: logged with `exc_info` as `api.stream_failed`, and the stream closes.
- **AC-17**: Shutdown. `create_app` creates `app.state.stream_stop` (an `asyncio.Event`), and the lifespan records the running loop in `app.state` at startup. A public function `stop_streams(app)` in `api/app.py` sets that event through `loop.call_soon_threadsafe`, so it is safe from a signal handler; with no loop recorded yet (a signal before startup, or a test that runs no lifespan) it sets the event directly. The event stays set, so a stream opened after the stop ends on its first tick. `cli.py`'s `serve` runs a small `uvicorn.Server` subclass whose `handle_exit` calls `super().handle_exit(...)` and then `stop_streams(app)`, and passes `timeout_graceful_shutdown=5` to `uvicorn.Config` as a backstop. Every open stream ends within one tick (no `end` event). A unit test proves `stop_streams` ends an open stream within 1 s. A `db` test runs `factcheck serve` in a subprocess with one open stream, sends SIGTERM, and asserts the process ends within 3 s with return code `-signal.SIGTERM` (uvicorn 0.58 raises the captured signal again after a clean shutdown, as `serve` does today), and that the stream ended and the lifespan ran.
- **AC-18**: The open stream count is exact. A unit test asserts it returns to 0 after each way a stream ends: `end`, lifetime cap, outage, stop event, a bug, and a client that disconnects. With `max_streams=2`, a third connect is 503 with `Retry-After: 5`. After one stream closes, a new connect gets 200.
- **AC-19**: Logs. `api.stream_opened` (`resumed: bool`, `after_seq`), and `api.stream_closed` (`reason`, one of `end`, `lifetime`, `outage`, `shutdown`, `client_gone`, `error`; `events_sent`; `duration_ms`), both with `article_id` bound, plus `api.stream_refused` when the cap refuses one. `api.stream_closed` is logged from the generator's `finally`: each normal exit sets `reason` first, and a stream cancelled with no reason set (the client left) logs `client_gone`. No log line carries event data, claim text, or the article body. `RequestLogMiddleware` logs the stream once, when it ends, with route `/articles/{article_id}/events`.

*Proof*

- **AC-20**: The scope's "Done when", as one `db` test (`tests/db/test_api_stream.py`). One `PostgresStore` (from `worker_settings(url)`) is shared by the app and an in process `run_worker(once=True)` with `fake_llm()` and `stream_poll_s=0.05`. A client posts an article and opens the stream through `httpx.ASGITransport` (`httpx_sse` is not added; the test parses the `text/event-stream` lines itself, in a helper). Partway through (after the first `claim` event), it drops the connection. It reconnects with `Last-Event-ID` set to the last `id` it saw and reads until `end`. Asserts:
  - the ids across both connections are `snapshot`'s id, then every seq from it to the article's final `event_seq`, each exactly once, in order;
  - every status the article passed through appears as a `status` event, in order, ending `done`;
  - folding the snapshot and the deltas (a test helper: replace status fields, set claims on `extraction`, replace a claim by `id` on `claim`, set report on `report`) gives the same `status`, `claims`, and `report` as `GET /articles/{id}` afterwards.
  A second case: a retried article (`failed` → `POST /retry` → `done`) streamed from the start shows `failed`, `end`; a new stream after the retry shows the snapshot, then `queued` ... `done`, then `end`. A unit case: a resume of a `failed` article whose retry commits just after the start read streams the `queued` event and does not end.
- **AC-21**: The fault injection oracle checks the event log. `tests/db/chaos/chaos_support.py` gains `_check_events(raw, article)`, called from `check_run` for every chaos article (both layers). It runs only on articles the chaos run created itself on its fresh test database, so every one has a full log from seq 1. It reads only `article_events`, `articles`, `claims`, and `reports`. It never orders `claim` events against `status` events, because a tally is not lease fenced, so a stale worker's tally can land after a requeue. It reports a problem when:
  - `seq` is not exactly `1..articles.event_seq`;
  - the first event is not `status` `queued`, or a pair of consecutive `status` events is not a legal move (`models.can_transition`, plus `failed → queued` from `requeue_failed` and `queued → queued` from a requeue or a sweep of a claimed article);
  - the last `status` event's status differs from `articles.status`, or a `status` `done` event is not the last event;
  - the count of `extraction` events is not 1 when an extraction is stored (or 0 when not), or any `claim` event precedes it;
  - any claim has more than one `verified` `claim` event, or its last `claim` event's status and verdict differ from its stored row;
  - the count of `report` events is not 1 when a report is stored (or 0 when not), or it precedes the last `claim` event.
  The AC-12 self tests of spec 0012 gain two cases that the oracle must catch: an event row deleted by raw SQL (a gap), and a second `report` event inserted by raw SQL.

## Decision

**Chosen option**: Option 1: An append only event log written in the store's own transactions, read by a polling SSE stream.

Every state change the store makes also appends a numbered row to `article_events` in the same transaction. `GET /articles/{id}/events` sends a snapshot (or resumes from `Last-Event-ID`), then polls `events_after` every 0.5 s and streams what it finds, ending on `done` or `failed`.

**Implementation skills**: `fastapi` (`fastapi/fastapi`, `.agents/skills/fastapi/`, its `references/streaming.md` for `EventSourceResponse` and `ServerSentEvent`) · `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`, the discriminated union for `EventData`)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**:

| Table | Column | Type | Null | Rule |
|---|---|---|---|---|
| `articles` (existing) | `event_seq` | integer | not null, default 0 | `>= 0`; equals the article's newest `seq` |
| `article_events` (new) | `article_id` | text | not null | FK `articles.id` `ON DELETE CASCADE` |
| | `seq` | integer | not null | `>= 1`, gapless per article |
| | `kind` | text | not null | `status`, `extraction`, `claim`, `report` |
| | `data` | jsonb | not null | one `EventData` value; `data->>'kind' = kind` |
| | `created_at` | timestamptz | not null | default `now()` |
| | PK | `(article_id, seq)` | | serves `seq > N` reads |

One `articles` row has many `article_events` (1:N). Events are kept for as long as the article. `snapshot` and `end` are stream messages only, never stored.

**State transitions**: unchanged (spec 0007 and 0008). The log records each move that `ALLOWED_FROM` or `requeue_failed` allows, plus `queued → queued` (a requeue or a sweep of an article that was claimed but not yet moved).

**API surface**:

| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `/articles/{article_id}/events` | GET | `article_id` (path, 64 hex); `Last-Event-ID` (header, opt) | `text/event-stream`: `snapshot` (unless resuming), then `status` / `extraction` / `claim` / `report` with `id` = seq, then `end` | none (localhost, spec 0010) | 404 malformed or unknown ID · 503 store down · 503 + `Retry-After: 5` too many streams |

**SSE messages**:

| `event:` | `id:` | `data:` |
|---|---|---|
| `snapshot` | `event_seq` at read | `ArticleResource` |
| `status` | seq | `StatusEvent {status, attempts, next_attempt_at, error}` |
| `extraction` | seq | `ExtractionEvent {extraction, claims}` |
| `claim` | seq | `ClaimOut` |
| `report` | seq | `ReportOut` |
| `end` | none | `{"status": "done" \| "failed"}` |

The first message carries `retry: 2000` (the browser's reconnect delay, in ms). Comments `: ping` are FastAPI's keep alive.

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| snapshot | the whole resource | `article_resource(store.get_result(id))`, spec 0010 |
| snapshot `id` | `event_seq` | `articles.event_seq`, read in the same `REPEATABLE READ` transaction as the resource |
| resume start | N | `Last-Event-ID` header (validated, AC-13) |
| resume start | tracked status, current `event_seq` | `store.get_article(id)` |
| `status` event | `status`, `attempts` | `articles` row after the write (`RETURNING`), stored in `StatusChanged` |
| `status` event | `next_attempt_at` | `StatusChanged.available_at` when `queued`, else null |
| `status` event | `error` | `last_error_type` / `last_error` (truncated to 1000 by the store), only when `failed` |
| `status` event, retry delay | when the retry happens | `available_at` set by `requeue(delay_s=...)`, decided by `plan.retry_delay_s` (spec 0009) |
| `extraction` event | claims with spans | the `Claim` list `save_extraction` stored, all shown `pending` |
| `claim` event | text, quote, span | the stored `claims` row (immutable after extraction), read under the claim lock `save_claim_tally` already takes |
| `claim` event | tally and votes | the `ClaimVerdict` passed to `save_claim_tally`, already checked against the stored votes; votes reduced to `EventVote` |
| `report` event | summary, totals | the `Report` passed to `save_report` |
| totals between events | supported / refuted / unverifiable / failed / pending | not sent in deltas; the client derives them from its claim set (the snapshot carries `totals`, the report carries its own) |
| every event `id` | seq | `article_events.seq` |
| `end` | final status | the tracked status (AC-14) |
| timing | poll, lifetime, outage, cap | `settings.api.stream_*`, `max_streams` (AC-2) |
| `retry:` hint | 2000 ms | constant `STREAM_RETRY_MS` in `api/app.py` |
| batch size | 100 | constant `EVENT_BATCH` in `api/app.py` |

**Key invariants**:
- An event exists if and only if its change committed. Same transaction, appended only on a real change, so redelivery, a repeated call, or a rollback never adds one.
- Per article, `seq` runs `1..articles.event_seq` with no gap, in commit order: the bump takes the article's row lock.
- Lock order: a claim row before its article row, never the reverse.
- A verified claim has exactly one `verified` claim event (a verified tally is final, spec 0007). The extraction and the report each have at most one event.
- A stream never sends an event twice and never skips one: it sends seq strictly increasing from its start point, and a resume starts exactly after the client's last id.
- No event, stored or streamed, carries lease fields, raw LLM output, tokens, latency, or a vote's error message.
- `api/` still touches only `await store.*` (no SQL, no `factcheck.db`). `pipeline/` and `worker/` are unchanged.

**Security model**: The same as spec 0010. No users, no auth, and no CORS headers (the page is same origin, served by `factcheck serve`; in dev, the Vite proxy forwards `/articles`). The server binds to `127.0.0.1` by default. The stream is read only and spends no LLM money. It shows exactly what `GET /articles/{id}` already shows, including the article body in the snapshot. Each open stream costs one short indexed query per 0.5 s and one slot, so `max_streams` bounds what one local client can tie up. The deferred "API auth, CORS, and rate limiting" item covers this route too before any exposure beyond localhost.

**Configuration required**:
- `FACTCHECK_API__STREAM_POLL_S`: how often an open stream polls for events (default 0.5).
- `FACTCHECK_API__STREAM_MAX_S`: the most seconds one stream stays open (default 600).
- `FACTCHECK_API__STREAM_OUTAGE_S`: the most seconds of failing polls before a stream closes (default 30).
- `FACTCHECK_API__MAX_STREAMS`: open streams per API process (default 100).

**Critical test scenarios**:
- Happy path: post, stream, drop after the first verdict, resume with `Last-Event-ID`, read to `end`; every seq exactly once, in order, and the folded state equals `GET`, verifies **AC-12**, **AC-13**, **AC-14**, **AC-20**.
- Failure case: duplicate delivery and SIGKILL under seeded faults leave a gapless log with one verified event per claim and legal status moves, verifies **AC-6**, **AC-7**, **AC-21**.
- Failure case: the store goes down mid stream; a blip is invisible, and an outage longer than 30 s closes the stream without `end`, verifies **AC-16**.
- Failure case: SIGTERM with an open stream; `serve` ends within 3 s (return code `-SIGTERM`, as today), verifies **AC-17**.
- Limits: the third stream at `max_streams=2` is 503, and the count is exact after every kind of close, verifies **AC-18**.
- Auth/permission: none by design (localhost, spec 0010). A malformed ID is 404 with no query, and an unknown one is 404 before any stream starts, verifies **AC-11**.

## Build plan

Skateboard: the first milestone is the usable whole (a log that is always right, and a stream that reads it), proven end to end. Then it grows its bounds, then its proof under faults.

**Milestone 1: The event log** (the store writes and reads history)
1. [x] `models.py`: `EventKind`, `StatusChanged`, `ClaimsExtracted`, `EventVote`, `ClaimTallied`, `ReportSaved`, `EventData`, `ArticleEvent`, and `Article.event_seq`, with unit tests of the validators, satisfies **AC-4**.
2. [x] `db/schema.py` and the Alembic revision `0004_article_events`; `alembic check` clean, satisfies **AC-3**.
3. [x] `PostgresStore`: a private `_append_event(conn, article_id, data)` for the data writes, `event_seq` folded into the status `UPDATE`s and the sweep CTE (a multi row insert of the recovered rows' events in the same transaction), `create_article` inserting seq 1, and the `IS DISTINCT FROM` guard on the tally `UPDATE`, satisfies **AC-5**, **AC-6**, **AC-7**.
4. [x] `Store.events_after`, `event_seq` on `get_article` / `get_result`, and `PORT_METHODS`, satisfies **AC-10**.
5. [x] `db` tests: one per row of the AC-5 table, the repeat test, the concurrent gapless test, the rollback tests, and the key scan, satisfies **AC-5**, **AC-6**, **AC-7**, **AC-8**, **AC-9**.

**Milestone 2: The stream** (the skateboard rolls)
6. [x] `ApiConfig.stream_poll_s` (the other three settings can land here too) and `.env.example`, satisfies **AC-2**.
7. [x] `api/schemas.py`: the shared `ClaimOut` helper, `StatusEvent`, `ExtractionEvent`, `EndEvent`, and the pure `event_out`, with unit tests, satisfies **AC-12**.
8. [x] `api/app.py`: the route, its start dependency (snapshot or resume, `Last-Event-ID` rules), and the poll loop with the end rule, unit tested on a `ScriptedStore` that serves events, satisfies **AC-11**, **AC-12**, **AC-13**, **AC-14**, **AC-15**.
9. [x] `tests/db/test_api_stream.py`: the "Done when" test and the retry case, satisfies **AC-20**.

**Milestone 3: Bounds** (it can't hold the API)
10. [x] The `stream_slot` dependency and the 503, the lifetime cap, and outage handling, with the count test over every close path, satisfies **AC-15**, **AC-16**, **AC-18**.
11. [x] `stream_stop`, `stop_streams`, the `uvicorn.Server` subclass in `cli.py`, `timeout_graceful_shutdown=5`, and the SIGTERM subprocess test, satisfies **AC-17**.
12. [x] The `api.stream_*` log lines, with a test that no event data reaches a log, satisfies **AC-19**.
13. [x] Confirm no dependency changed, satisfies **AC-1**.

**Milestone 4: Proof under faults**
14. [x] `_check_events` in the chaos oracle, called from `check_run`, plus the two new oracle self tests; run `uv run pytest tests/db/chaos` and `uv run pytest -m chaos`, satisfies **AC-21**.

## Consequences

**Positive**:
- "Every status change, in order" becomes a stored fact, not a reconstruction: retries, sweeps, and failures all show up, numbered.
- No miss and no duplicate rest on database guarantees (one transaction, a row lock, a primary key), not on timing. The chaos suite proves them under crashes.
- The wake up is swappable. `LISTEN/NOTIFY` can replace the 0.5 s poll later without touching the log, the wire format, or the client.
- No new dependency and no new process. The API stays a thin edge over the `Store` port.

**Negative / tradeoffs**:
- Every write that changes state now also updates the article row and inserts an event: about one more statement per write, and the article row lock is taken by tallies too. A sweep that finds that row locked skips it until its next pass (`SKIP LOCKED`), which delays recovery by one poll at most.
- Each open stream runs one indexed query every 0.5 s, about 200 queries per second at the 100 stream cap. Fine for one local user, but it is load that NOTIFY would remove.
- Up to 0.5 s of extra latency per event.
- `EventVote` is a third vote shape beside `Vote` and `VoteOut`. It exists because `Vote` requires `error` and `raw_response`, which must not be stored in events.
- The browser's `EventSource` does not reconnect after a non 200 response (the 503 cap, a 404) and ignores `Retry-After`, so the results page must handle a closed stream itself (see Follow-up).
- A stream ends on `failed`, so a retry started elsewhere is not seen until the client opens a new stream.

**Neutral**:
- One migration, which adds a column with a default (instant on Postgres 17) and a table. Articles stored before it have no events; their streams start from the snapshot, which covers them.
- The log grows by tens of rows per article and is never pruned. Articles are never deleted today.
- `RequestLogMiddleware` logs a stream once, when it ends, so its `duration_ms` is the stream's lifetime.

## Follow-up

- [ ] Results page (#16) contract: open `EventSource('/articles/{id}/events')`; on `end`, call `close()`; on an error where `readyState` is `CLOSED` (a 503 or 404, which `EventSource` never retries), wait about 5 s and open a new stream, or fall back to polling `GET /articles/{id}`; after `POST /articles/{id}/retry`, open a new stream (it starts with a snapshot); derive totals from the claim set between the snapshot and the report.
- [ ] A shared or pushed wake up (`LISTEN/NOTIFY`, one listener per API process) if measured poll load or latency ever matters · needs a decision.
- [ ] Per vote events (a `VoteTally` filling one vote at a time) were left out on purpose; revisit with #16 if the page wants them · needs a decision.
