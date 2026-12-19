# 0010. Article API: a thin FastAPI edge over the Store port

**Date**: 2026-12-19
**Status**: In Progress

## Summary

This spec adds the HTTP API (the web interface clients call) on top of the queue and worker you already have. `POST /articles` stores the text and returns at once; `GET /articles/{id}` shows the status, every claim with its text span and votes, and the summary when done; `POST /articles/{id}/retry` queues a failed article again. The API never calls the LLM. Sending the same text twice returns the stored article, so a duplicate costs nothing. You run it with `factcheck serve`, as its own process next to one or more `factcheck worker` processes.

## Requirements

**User stories**:
- As a client, I want to submit an article and get its ID back at once, so that I never wait minutes on an open request.
- As a client, I want to poll one URL and see the status, each claim with where it sits in the text, how the votes went, and the summary, so that I can show progress and then the result.
- As a client, I want resubmitting the same text to hand back what is stored, so that a retry on my side never pays for the LLM twice.
- As the operator, I want a failed article to be retried only when someone asks for it explicitly, so that a client looping on `POST` can't keep spending money.
- As the operator, I want to run the API and the workers as separate processes, so that a worker crash or drain never takes the API down.

**Acceptance criteria**:

*Setup*

- **AC-1**: Dependencies: `fastapi` and `uvicorn` join the runtime dependencies (plain `uvicorn`, not `uvicorn[standard]`, and plain `fastapi`, not `fastapi[standard]`, chosen on purpose although the `fastapi` skill defaults to `[standard]`); `httpx` joins the dev group. Added with `uv add`, so `uv.lock` updates. No other new dependency.
- **AC-2**: `config.py` gains `class ApiConfig(BaseModel)` with `host: str = "127.0.0.1"` and `port: int = Field(default=8000, ge=1, le=65535)`, and `Settings.api: ApiConfig = ApiConfig()` (env `FACTCHECK_API__HOST`, `FACTCHECK_API__PORT`). `.env.example` gains both lines, commented out with their defaults and a one line comment each, the same way the `FACTCHECK_QUEUE__*` lines are written.
- **AC-3**: The `Store` port gains `async def ping(self) -> None`: it returns when the database answers and raises `StoreUnavailable` when it does not. `PostgresStore.ping` runs `SELECT 1` through `_read()` inside `_mapped_errors()`. `PORT_METHODS` in `tests/unit/test_store_port.py` gains `"ping"` (that test asserts the port's declared methods equal the set). `store.py` still imports only `models`.

*Response shape (pure mapping in `api/schemas.py`)*

- **AC-4**: `api/schemas.py` defines the response models and one pure function `article_resource(result: ArticleResult) -> ArticleResource`. `ArticleResource` has exactly these fields:
  - `id`, `status` (one of the six stored statuses, unchanged), `k`, `attempts`, `created_at`, `updated_at`;
  - `next_attempt_at`: `article.available_at` when `status == "queued"`, else `null`;
  - `error`: `{"type": last_error_type, "message": last_error}` when `status == "failed"`, else `null` (even when an older error is still stored);
  - `body`: the stored canonical text, always present (spans index into it);
  - `extraction`: `null` until an extraction is stored, then `{"flags", "duplicates_dropped", "invalid_dropped"}`;
  - `totals`: `null` until extracted, then `{"supported", "refuted", "unverifiable", "failed", "pending"}`, where the first four come from `VerdictCounts.of_claims(result.verdicts)` and `pending` is extracted claims minus tallied ones;
  - `claims`: `null` until extracted (so `null` means "not extracted yet" and `[]` means "extracted, no checkable claims"), then one `ClaimOut` per extracted claim in `idx` order;
  - `report`: `null` when none is stored, else `{"summary", "commentary", "source", "totals"}` (shown whenever stored, whatever the status, because the first report wins and never changes).

  `SubmittedArticle(ArticleResource)` adds `created: bool` and is what `POST /articles` returns.

  Types: `api/schemas.py` reuses the domain types from `models` rather than declaring them again: `ArticleStatus`, `ExtractionFlag`, `SpanMethod`, `Verdict`, `ConfidenceLabel`, `VoteStatus`, `ReportSource`, and `VerdictCounts` (for a claim's `counts` and the report's `totals`). It adds its own `Totals` model (`supported`, `refuted`, `unverifiable`, `failed`, `pending`, all non negative ints) for the article level `totals`, and `type ClaimState = Literal["pending", "verified", "failed"]` for `ClaimOut.status`. `span_score` is `float | None`; timestamps are `datetime` (ISO 8601 in JSON).
- **AC-5**: `ClaimOut` has `id`, `idx`, `text`, `quote`, `span_start`, `span_end`, `span_match`, `span_score`, and `status` (`pending` when no tally is stored for the claim, else the tally's `verified` or `failed`), plus `verdict`, `agreement`, `confidence`, `justification`, `counts` (`VerdictCounts`), and `votes`, filled from the claim's `ClaimVerdict`:
  - `verified`: all six filled;
  - `failed`: `counts` and `votes` filled; `verdict`, `agreement`, `confidence`, `justification` are `null` (as `ClaimVerdict` requires);
  - `pending`: all six `null` (`get_result` returns no votes for an untallied claim). Each `VoteOut` has `sample_idx`, `status`, `verdict`, `self_confidence`, `reasoning`, `error_type`, `model`, and `prompt_id`, in `sample_idx` order.
- **AC-6**: No response anywhere contains `lease_owner`, `lease_expires_at`, a lease token, `raw_response`, token counts, latency, a vote's `error` message, `attempts` of a vote, or extraction or report level `prompt_id` and `model`. A unit test serialises a fully populated result (leased article, raw responses, failed votes) and asserts none of these keys appear at any depth.

*POST /articles*

- **AC-7**: `POST /articles` takes JSON `{"body": str}` (a Pydantic request model; any other content type or shape gets FastAPI's own 422). It runs `canonical_article_text`, then `validate_article(max_chars=settings.extract.max_article_chars)`, then the NUL and encoding checks of AC-9, then `store.create_article(body, k=settings.votes_k)`, then `store.get_result(id)`, and returns `SubmittedArticle`: `created` comes from the `(article, created)` tuple `create_article` returns, the rest from the `get_result` read. Status **202** when `created` is true, **200** when the article already existed, with a relative `Location: /articles/{id}` header both times. It makes no LLM call and needs no OpenAI key. Every handler is `async` and touches only `await store.*` (no thread pool).
- **AC-8**: Resubmitting text that is already stored, in any status, changes nothing and returns that article as it stands (claims and report included when done). A `failed` article comes back `failed` with its `error` and is **not** requeued. An article stored with a different `k` keeps its own `k`, which the response shows. Two identical `POST`s racing each other produce one 202 and one 200 with the same `id` (the `ON CONFLICT` in `create_article` does this).
- **AC-9**: Bad input returns **422** with `{"detail": "<message>"}` and stores nothing:
  - an empty or whitespace only body, or one over the character limit (the `ArticleInputError` message from `validate_article`);
  - a body containing a NUL character: `"the article contains a NUL character"`, checked in the API after `validate_article` (`create_article` raises `ValueError` for it, which would otherwise be a 500);
  - a body that cannot be encoded as UTF-8 (a lone surrogate from a `\ud800` style JSON escape): `"the article is not valid UTF-8 text"`, checked with `body.encode("utf-8")` in a `try`;
  - as a backstop, any `StoreIntegrityError` from `create_article`.

  A missing or malformed JSON body returns FastAPI's default 422.
- **AC-10**: A request body bigger than `12 * settings.extract.max_article_chars + 4096` bytes (604,096 with the default) is refused with **413** `{"detail": "request body too large"}` by a pure ASGI middleware in `api/limits.py`, which `create_app` adds with the cap from settings, inside the request log middleware so the log records the 413 the client gets. It passes non `http` scopes through. A `Content-Length` header over the cap is refused at once, before routing and without reading the body. Otherwise it wraps `receive`, counts body bytes as the route reads them, and when the count passes the cap raises a private `_TooLarge`, which it turns into the 413 if the response has not started (if it has, it raises again). The cap guards bodies a route reads: a route that never reads its body (retry, health, an unknown path) never holds it in memory, so a streamed body sent there is not refused. FastAPI's app level `max_body_size` is not used: it wraps outside every user middleware and can swap a handler's response for a 413 after the log line recorded the handler's status, so the client got 413 while the log said 200 (found by the cross check of the 2026-12-19 amendment, reproduced). Tests: 413 with the JSON body for a large `Content-Length` and for a streamed body with no `Content-Length` (an `httpx` async generator body, since `httpx` sets `Content-Length` for bytes), and multibyte text at the character limit accepted. (The factor 12 covers the worst JSON encoding of one character, a surrogate pair written as two `\uXXXX` escapes, so no article within the character limit is ever refused here.)

*GET /articles/{id}*

- **AC-11**: `GET /articles/{article_id}` returns **200** with `ArticleResource` from `store.get_result`. An ID that is not 64 lowercase hex characters returns **404** without touching the database; an unknown ID returns **404**. Both use `{"detail": "no article with id <id>"}`. The check is one shared helper in `api/` using `^[0-9a-f]{64}$` (the `Article.id` pattern), so uppercase hex is 404 too; GET and retry both use it.

*POST /articles/{id}/retry*

- **AC-12**: `POST /articles/{article_id}/retry` calls `store.requeue_failed(id)`. When it returns true, the response is **202** with `ArticleResource` read back through `get_result` (status `queued`, attempts 0, unless a worker has already claimed it). If that read back finds nothing (articles are never deleted, so this is a bug), the response is **500** `{"detail": "internal error"}`. When it returns false, the response is **409** `{"detail": "article <id> is <status>, not failed"}`, naming the status read best effort by `get_article` just after, and nothing changes. A malformed or unknown ID returns **404** (`ArticleNotFound` from `requeue_failed` included). Two retries racing each other produce one 202 and one 409.

*Health*

- **AC-13**: `GET /health` calls `store.ping()` and returns **200** `{"status": "ok"}`, or **503** `{"detail": "database unavailable"}` with `Retry-After: 5`.

*Error mapping (in `api/` only)*

- **AC-14**: `api/errors.py` registers exception handlers on the app: `StoreUnavailable` maps to **503** with `Retry-After: 5` and `{"detail": "database unavailable"}`; any other `StoreError` maps to **500** `{"detail": "internal error"}`. Neither leaks the exception message. `StoreIntegrityError` maps to 422 only inside `POST /articles` (AC-9). `LeaseLost` can never reach the API (no route uses a fenced write). Any unhandled exception is FastAPI's default 500.

*Running it*

- **AC-15**: `factcheck serve [--host H] [--port P]` (the flags override `Settings.api`):
  - it checks the settings and `require_database_url()` first (`ConfigError` exits **2**, same messages as `submit`), and needs no OpenAI key and renders no prompt;
  - it connects with `PostgresStore.connect(settings)` before starting the server (`StoreError` exits **1** with the error type and message);
  - it imports `factcheck.api` lazily inside the command, so other CLI commands don't load FastAPI;
  - logging is already configured by the CLI's `main` callback (`configure_logging`), as for every command;
  - it builds the app with `create_app(store=store, settings=settings)` and runs `uvicorn.Server(uvicorn.Config(app, host=..., port=..., log_config=None, access_log=False, lifespan="on"))` with `await server.serve()` inside `asyncio.run`, one process (`lifespan="on"` so a lifespan failure stops startup loudly);
  - a port already in use makes uvicorn call `sys.exit(1)` during startup; `serve` lets that exit status stand (1) after its `finally` closes the store, and the build checks the bind error still reaches the terminal with `log_config=None`;
  - the app gets the store through a FastAPI dependency (`StoreDep = Annotated[Store, Depends(get_store)]`, reading `request.app.state.store` set by `create_app`), per the `fastapi` skill's conventions; tests build the app with their own store the same way;
  - on SIGTERM or Ctrl+C uvicorn stops accepting, drains open requests, and runs the app's lifespan shutdown, which awaits `store.aclose()` (`create_app` registers that lifespan). Recent uvicorn versions raise the captured signal again once `serve()` returns, so code after it may never run; the lifespan is the place that is sure to close the pool. `serve` also calls `aclose()` in a `finally` for the paths where the lifespan never ran (a port already in use); closing twice is harmless (`engine.dispose()`). The exit status after a signal is uvicorn's own; the spec does not promise 0;
  - it logs `api.started` with `host` and `port` from the lifespan startup.
- **AC-16**: The API and workers run as separate processes against the same database: `factcheck serve` plus any number of `factcheck worker`. The API never starts a worker, and the worker never serves HTTP. `docker compose` stays Postgres only.

*Logging*

- **AC-17**: Every request logs one `api.request` line (info) with `method`, `route` (the matched route's template, such as `/articles/{article_id}`, never the raw path; `"unmatched"` when no route matched, as for a 404 on an unknown path or a 413 refused by its `Content-Length` before routing; a 405 logs the route its path matched, and a 413 for a streamed body logs the route that was reading it), `status_code` (the status the client received), and `duration_ms`. It is a pure ASGI middleware in `api/logs.py` (not `BaseHTTPMiddleware`, which runs the handler in another task and would hide context variables), added last so it is the outermost user middleware, outside `api/limits.py`, and every 413 gets its line with status 413. It clears `structlog.contextvars` at the start of each request; when the request names an article (path ID, or the ID computed in `POST`), the handler binds `article_id`, and the log line carries it. An exception that escapes the app is logged with `status_code` 500, then raised again so FastAPI's own 500 handling runs. A 503 or 500 from AC-14 also logs `api.store_error` (warning for 503, error for 500) with `error_type` and `error`. Article bodies, claim text, and votes are never logged.

*Boundaries*

- **AC-18**: `api/` imports only `store` (the port), `models`, `config`, and `pipeline.extract` (for `canonical_article_text`, `validate_article`, `ArticleInputError`), plus `fastapi`, `starlette`, and `pydantic`. It never imports `openai`, `typer`, `rich`, `uvicorn`, `sqlalchemy`, `psycopg`, `alembic`, `factcheck.db`, `factcheck.worker`, or `factcheck.evals`. A test in `tests/unit/test_import_boundary.py` imports every `factcheck.api` module and finds none of those loaded. `cli.py` is the composition root: the only place that builds `PostgresStore` and runs uvicorn.

*Done when*

- **AC-19**: A `db` test proves the scope's "Done when" in one process. Setup: one `PostgresStore` built from `worker_settings(url)` (`tests/db/worker_support.py`, pool size 12, so 5 requests and 2 workers never starve the pool), shared by the app and both workers and closed by the test (`ASGITransport` runs no lifespan); `fake_llm()` from the same file; 5 bodies, each the worker support `SENTENCES` joined as text plus one unique line (`"Article number {n}."`), so the fixed fake extraction finds its quotes in every body and every span is located; workers `run_worker(store=..., client=..., settings=..., stop=stop, once=True, worker_id="api-test-a")` and `"api-test-b"`, sharing one `asyncio.Event` `stop` that is never set. The test sends 5 `POST /articles` with distinct bodies concurrently through `httpx.AsyncClient(transport=ASGITransport(app))` (all 202, 5 distinct IDs), runs two `run_worker(once=True)` tasks side by side with a scripted `FakeLLMClient` until both return, then `GET`s each ID: all `done`, every claim `verified` with a span, a report present. It then records the fake's call count, `POST`s the same 5 bodies again (all 200, `created` false, `done`), runs `run_worker(once=True)` once more, and asserts the fake recorded **zero** new calls.

## Decision

**Chosen option**: Option 1: a thin FastAPI adapter over the `Store` port, with its own response models, run as its own process and composed in `cli.py`.

`api/` maps HTTP to the existing `Store` methods and maps `ArticleResult` to a public response shape. It holds no pipeline logic, never calls the LLM, and adds no table.

**Implementation skills**: `fastapi` (`fastapi/fastapi`, `.agents/skills/fastapi/`) for routes, `Annotated` parameters, and the store dependency · `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for the request and response models and `ApiConfig`

## Feature design

**Data model sketch**: no new table, column, or migration. The API reads and writes only through the `Store` port of specs 0007 and 0008:

| Store call | Used by | Effect |
|---|---|---|
| `create_article(body, k)` | `POST /articles` | inserts a `queued` article, or returns the stored one (`ON CONFLICT`) |
| `get_result(id)` | `POST /articles`, `GET /articles/{id}`, retry read back | reads the article, extraction, tallied claims, report |
| `requeue_failed(id)` | `POST /articles/{id}/retry` | `failed` back to `queued`, attempts 0; `False` otherwise |
| `ping()` (new, AC-3) | `GET /health` | `SELECT 1` |

**State transitions**: the API causes exactly two: `(none) → queued` through `create_article`, and `failed → queued` through `requeue_failed`. Every other move belongs to the worker (spec 0009). The API shows the six stored statuses as they are.

```mermaid
stateDiagram-v2
  [*] --> queued: POST /articles (new text)
  failed --> queued: POST /articles/{id}/retry
  queued --> extracting: worker
  extracting --> verifying: worker
  verifying --> synthesising: worker
  synthesising --> done: worker
  extracting --> failed: worker
  verifying --> failed: worker
  synthesising --> failed: worker
```

**API surface** (no auth on any route; the server binds to 127.0.0.1 by default):

| Endpoint | Method | Key inputs | Key outputs | Key errors |
|---|---|---|---|---|
| `/articles` | POST | JSON `body: str` (req) | 202 new / 200 existing, `SubmittedArticle`, `Location` | 413 too large, 422 empty, too long, or refused text, 503 database down |
| `/articles/{article_id}` | GET | path ID | 200 `ArticleResource` | 404 malformed or unknown, 503 |
| `/articles/{article_id}/retry` | POST | path ID | 202 `ArticleResource` | 404, 409 not failed, 503 |
| `/health` | GET | none | 200 `{"status": "ok"}` | 503 with `Retry-After: 5` |

FastAPI's generated docs (`/docs`, `/openapi.json`) stay on; every route declares its response model and status codes.

Example `GET` while verifying (abridged):

```json
{
  "id": "3f9c…", "status": "verifying", "k": 3, "attempts": 1,
  "created_at": "…", "updated_at": "…", "next_attempt_at": null, "error": null,
  "body": "The Eiffel Tower …",
  "extraction": {"flags": [], "duplicates_dropped": 0, "invalid_dropped": 0},
  "totals": {"supported": 1, "refuted": 0, "unverifiable": 0, "failed": 0, "pending": 1},
  "claims": [
    {"id": "…", "idx": 0, "text": "…", "quote": "…", "span_start": 4, "span_end": 17,
     "span_match": "exact", "span_score": 100.0, "status": "verified", "verdict": "supported",
     "agreement": 1.0, "confidence": "high", "justification": "…",
     "counts": {"supported": 3, "refuted": 0, "unverifiable": 0, "failed": 0},
     "votes": [{"sample_idx": 0, "status": "ok", "verdict": "supported", "self_confidence": 0.9,
                "reasoning": "…", "error_type": null, "model": "…", "prompt_id": "verify@v1"}]},
    {"id": "…", "idx": 1, "text": "…", "quote": "…", "span_start": null, "span_end": null,
     "span_match": "none", "span_score": null, "status": "pending", "verdict": null,
     "agreement": null, "confidence": null, "justification": null, "counts": null, "votes": null}
  ],
  "report": null
}
```

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| POST | stored body and `id` | `canonical_article_text(request.body)`; `id` is its sha256 inside `create_article` |
| POST | character limit | `settings.extract.max_article_chars` |
| POST | `k` for a new article | `settings.votes_k`; an existing article keeps its stored `k` |
| POST | `created`, 202 or 200 | the `bool` from `create_article` |
| POST | `Location` | `/articles/{id}` from the returned article |
| POST | byte cap for 413 | derived: `12 * max_article_chars + 4096` (AC-10) |
| all reads | `status`, `k`, `attempts`, `created_at`, `updated_at` | `articles` columns through `get_result` |
| all reads | `next_attempt_at` | `articles.available_at`, shown only when `status == "queued"` |
| all reads | `error.type`, `error.message` | `last_error_type`, `last_error` (already capped at 1000 characters), shown only when `failed` |
| all reads | `body` | `articles.body` (canonical) |
| all reads | `extraction.*` | the stored `ExtractionResult` |
| all reads | claim fields and spans | the stored `Claim` rows |
| all reads | claim `status` | `pending` when the claim has no `ClaimVerdict` in `result.verdicts`, else the verdict's `status` |
| all reads | verdict, agreement, confidence, justification, counts, votes | the claim's `ClaimVerdict` |
| all reads | `totals` | `VerdictCounts.of_claims(result.verdicts)` plus `pending` = claims minus verdicts |
| all reads | `report.*` | the stored `Report` (`summary`, `commentary`, `source`, `totals`) |
| retry | 409 detail status | `get_article(id).status` read after `requeue_failed` returns false |
| health, 503 | `Retry-After` | constant 5 seconds (`api/errors.py`) |
| serve | host, port | `--host`/`--port`, else `settings.api` |
| logs | `route` | the matched route's template (`request.scope["route"].path`) |

**Key invariants**:
- The API never calls the LLM, never holds a lease, and never writes a status except through `create_article` and `requeue_failed`.
- Resubmitting stored text never changes the stored article (status, `k`, attempts, error all unchanged).
- `claims is null` if and only if `extraction is null` if and only if `totals is null`.
- Each claim's `status` is `pending` exactly when it has no stored tally; `totals.pending` equals the number of `pending` claims.
- `error` is non null exactly when `status == "failed"`; `next_attempt_at` is non null exactly when `status == "queued"`.
- No response carries a lease field, a lease token, raw model output, tokens, or latency (AC-6).
- `report` being non null does **not** imply `done`: a retried article keeps its stored report and can be `queued` with one. Clients decide "finished" by `status`.
- An article the worker requeued with backoff shows `error: null` and a `next_attempt_at`, even though `last_error` is stored; the reason for a retry is visible only once the article ends `failed` (or in `factcheck status`).

**Security model**: No users, tenants, or auth, as everywhere else in the system. The server binds to `127.0.0.1` by default, so only the local machine can reach it; listening on another interface is a deliberate `--host` or `FACTCHECK_API__HOST` change. Every new text sent to `POST` spends LLM money once the worker picks it up, so exposing the port without auth exposes your OpenAI budget; auth gets its own decision before the Release 5 UI or any exposure. No CORS headers until Release 5. Article text is untrusted input: it is stored and sent to the model (prompt injection defence stays deferred in the scope), and is never logged. `lease_owner` (host and PID) and the lease token never leave the process (spec 0008). Error details from failed articles are shown in full, which suits one trusted user. Rate limiting on `POST` is deferred with auth; the 413 cap bounds memory per request.

**Configuration required**:
- `FACTCHECK_API__HOST`: interface `factcheck serve` listens on (default `127.0.0.1`).
- `FACTCHECK_API__PORT`: port (default `8000`).
- Reuses `FACTCHECK_DATABASE_URL`, `FACTCHECK_DB_POOL_SIZE`, `FACTCHECK_VOTES_K`, `FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS`. No OpenAI key.

**Critical test scenarios** (route tests are `db` tests in `tests/db/test_api.py` through `httpx.AsyncClient(transport=ASGITransport(app))` on the test database; mapping and error handler tests are offline in `tests/unit/test_api.py`):
- Happy path: POST new text gives 202, `Location`, `created` true, `queued`, `claims` null; GET gives the same resource. Verifies **AC-7**, **AC-11**.
- Duplicate: POST the same text with different line endings and surrounding whitespace gives 200, the same `id`, `created` false, and no change to `updated_at` or attempts. Verifies **AC-7**, **AC-8**.
- Racing duplicates: two identical POSTs through `asyncio.gather` give one 202 and one 200. Verifies **AC-8**.
- Failed resubmit: an article made `failed` by `mark_failed` comes back from POST as 200, `failed`, with `error`, and is still `failed` afterwards. Verifies **AC-8**, **AC-4**.
- Retry: on that failed article, 202 and `queued` with attempts 0; a second retry gives 409 naming `queued`; retry on a `done` article gives 409; unknown and malformed IDs give 404. Verifies **AC-12**.
- Bad input: empty body, whitespace only, one character over the limit, a NUL character, a lone surrogate escape (`"\ud800"` in the JSON), and a missing `body` field each give 422 and store nothing. Verifies **AC-9**.
- Oversized: a `Content-Length` above the cap gives 413 `{"detail": "request body too large"}`, also on a route that never reads the body, such as retry; a streamed async generator body with no `Content-Length` that passes the cap gives 413; a body exactly at the character limit with multibyte characters is accepted. Verifies **AC-10**.
- Partial progress: after `save_extraction` and one claim's tally, GET shows one `verified` and one `pending` claim and `totals.pending == 1`; a stored but zero claim extraction shows `claims: []`. Verifies **AC-4**, **AC-5**.
- Mapping (unit): `article_resource` over hand built `ArticleResult`s covering not extracted, partial, done with report, failed, and queued with `available_at`; the forbidden keys test. Verifies **AC-4**, **AC-5**, **AC-6**.
- Database down (unit): `DownStore(error)` in `tests/unit/api_support.py` implements every `Store` method (Pyright strict clean) and raises the given error from each; it is a stub that only raises, not a second fake store. With `StoreUnavailable` it gives 503 with `Retry-After: 5` on every route and on `/health`; one raising a plain `StoreError` gives 500 with no message leaked. Verifies **AC-13**, **AC-14**.
- Serve (unit): `factcheck serve` with no database URL exits 2; with an unreachable URL exits 1. Verifies **AC-15**.
- Logs (db): a GET logs one `api.request` with the route template and `article_id`; a POST logs the computed `article_id`; an unknown path logs `route="unmatched"`; a 413 by `Content-Length` logs `route="unmatched"` and `status_code=413`, also when sent to retry; a streamed 413 logs `route="/articles"`; a 405 logs its route; no body text appears in any log line. (`api.started` comes from the lifespan, which `ASGITransport` does not run; it is checked by hand in build step 3.) Verifies **AC-17**.
- Boundaries (unit): the import test. Verifies **AC-18**.
- Done when (db): AC-19's concurrent submit, two workers, duplicate, zero calls test. Verifies **AC-19**, **AC-16**.
- Auth/permission: no auth exists by design; the default bind is checked by asserting `ApiConfig().host == "127.0.0.1"`. Verifies **AC-2**.

## Build plan

Skateboard: the first three steps give you a usable whole (submit and read over HTTP, with a worker running beside it); the rest grow it.

1. Add `fastapi` and `uvicorn` (runtime) and `httpx` (dev) with `uv add`; add `ApiConfig` and its `.env.example` lines; add `Store.ping` to the port, `PostgresStore`, and every structural `Store` in `tests/`. Satisfies **AC-1**, **AC-2**, **AC-3**.
2. Write `api/schemas.py` (request model, `ArticleResource`, `SubmittedArticle`, `ClaimOut`, `VoteOut`, report and totals models) and the pure `article_resource` mapping, with the unit mapping and forbidden keys tests. Satisfies **AC-4**, **AC-5**, **AC-6**.
3. Write `api/app.py` with `create_app(*, store, settings)`, the `POST /articles` and `GET /articles/{article_id}` routes, `api/errors.py` handlers, and the `factcheck serve` command in `cli.py`; add the import boundary test. Try it by hand: `factcheck serve`, `factcheck worker`, and `curl`. Satisfies **AC-7**, **AC-8**, **AC-9**, **AC-11**, **AC-14**, **AC-15**, **AC-16**, **AC-18**.
4. Add `db` route tests for submit, duplicate, racing duplicates, failed resubmit, bad input, and partial progress, plus the unit error handler and `serve` exit code tests. Satisfies **AC-7**, **AC-8**, **AC-9**, **AC-11**, **AC-14**, **AC-15**.
5. Add `POST /articles/{article_id}/retry` and `GET /health`, with their tests. Satisfies **AC-12**, **AC-13**.
6. Add the `api/limits.py` middleware in `create_app`, inside the request log middleware, and the 413 tests. Satisfies **AC-10**.
7. Add the request logging middleware and `api.store_error` logging, with the log test. Satisfies **AC-17**.
8. Write the "Done when" `db` test with two concurrent workers and the zero calls check. Satisfies **AC-19**, **AC-16**.

## Consequences

**Positive**:
- The API is a few hundred lines of mapping: every hard guarantee (dedup, idempotent create, the fenced queue, resume) already lives in the store and worker and is reused, not reimplemented.
- The public response shape is chosen field by field: secrets of the queue (lease fields) can't leak by accident, and a new storage field stays hidden until someone exposes it. It is only partly decoupled, because it reuses the domain `Literal` types and `VerdictCounts`; renaming one of those changes the API.
- A duplicate submit is free and safe by construction, since the ID is the content hash and the API never calls the LLM.
- Separate processes keep LLM load off the API's event loop, and you scale workers without touching the API.

**Negative / tradeoffs**:
- Two 422 shapes: FastAPI's own validation errors carry a list in `detail`, while the app's input errors carry a string. Clients that parse `detail` must handle both.
- A second set of models (`ArticleResource` and friends) must be kept in step with `ArticleResult` when the domain grows; the mapping tests catch drift but not new fields you forgot to expose.
- No auth: safe only while the port stays on localhost. Anyone who can reach it can spend your LLM budget.
- Polling only: a client sees progress at the rate it polls, and every poll reads the full result, body included. Fine at this volume; live updates are #15.
- Running the service now means two commands (`serve` and `worker`) and no single launcher.
- While an article waits on a worker's backoff retry, the API does not say why (`error` is shown only when `failed`), by your choice.

**Neutral**:
- `Store` gains `ping`, so every structural `Store` in tests gains a method.
- `factcheck submit` and `factcheck status` keep talking to the database directly; they do not go through the API.
- `uvicorn` runs with its own logging config off, so request logs come only from structlog.

## Follow-up

- [ ] #15 (live verdict stream): `GET /articles/{id}/events` (SSE) builds on `article_resource` and these routes.
- [ ] Before the Release 5 UI or any exposure beyond localhost: decide auth, CORS origins, and rate limiting on `POST /articles`.
- [ ] #13 (fault injection): drive the API with `serve` plus several real `worker` processes, including `kill -9` of a worker under API load; consider adding `api` and `worker` services to `docker compose` then (needs a Dockerfile).
- [ ] Record in `AGENTS.md` via `/sync`: the `api/` package and its import boundary, `api/` as a consumer of `pipeline.extract`, `factcheck serve`, `FACTCHECK_API__*`, `Store.ping`, the rule that HTTP codes are mapped in `api/errors.py` only, and the newly installed `fastapi` skill (`fastapi/fastapi`, `.agents/skills/fastapi/`) in `## Agent skills` (replacing the "Release 3 follow-up" line).
- [ ] Likely existing bug outside this feature: `factcheck submit` on text with a NUL character hits `create_article`'s `ValueError`, which `submit` does not catch (it catches only `StoreIntegrityError`). Confirm and fix with `/debug`.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).
