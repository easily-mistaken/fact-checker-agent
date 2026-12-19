# 0010. Rationale: article API

## Context

Release 3 makes the fact checker a service. The hard parts already exist. Spec 0007 stores articles under the sha256 of their canonical text, so identical text is one article, and `create_article` is idempotent. Spec 0008 turns the `articles` row into the job queue: inserting a `queued` row is the enqueue, so there is no outbox to keep in step. Spec 0009 runs the pipeline in a resumable worker. Today the only way in is the CLI (`factcheck submit`, `factcheck status`) talking to the database directly. Clients, the fault injection suite (#13), and the Release 5 UI need an HTTP surface.

BRIEF §3 sketches that surface (`POST /articles` returns an ID at once, `GET /articles/{id}` returns status, claims, and report), but left open several questions that specs 0008 and 0009 deferred here: whether resubmitting a `failed` article requeues it, which stored fields the response leaves out (`lease_owner` at least), how store errors become HTTP codes, and how the API and the workers run side by side.

The forces: one engineer, one trusted user, about an article a minute, and a provider rate limit as the real cap. Every new article costs real LLM money, and a client that retries blindly must never multiply that cost. Correctness under failure is the point of the project, so the API must not weaken any guarantee the store and worker give (dedup, fenced status writes, resume). The clean architecture rules hold: HTTP codes are mapped in `api/` only, all settings come through `Settings`, `pipeline/` stays free of edges, and the response must never expose the lease token (spec 0008 calls it a capability).

## Options considered

### Option 1: Thin FastAPI adapter over the `Store` port, own response models, separate process (chosen)

`api/` is a small FastAPI app built by `create_app(store, settings)`. Its routes call the existing `Store` methods and map `ArticleResult` to purpose built response models through one pure function. `cli.py` composes it (builds `PostgresStore`, runs uvicorn) as `factcheck serve`. Workers stay separate `factcheck worker` processes.

**Pros**:
- Reuses every guarantee in the store and worker; the API adds mapping, not logic.
- The response shape is a deliberate public contract, so storage fields (lease, raw output, tokens) can't leak and can change freely.
- API latency never competes with LLM work on one event loop; workers scale on their own.
- The app factory takes a `Store`, so tests run it over the real test database without starting a server.

**Cons**:
- A second family of models to keep in step with `ArticleResult`.
- Two commands to run the service.
- The app does not close its own resources when used without a lifespan, so tests close the store themselves.

### Option 2: Serve the stored models directly

Routes return `ArticleResult` (or `Article`) with `model_dump(exclude=...)` to drop the lease and raw fields. No extra models.

**Pros**:
- Least code; any new domain field shows up in the API automatically.
- One source of truth for field names.

**Cons**:
- Every new storage field leaks by default unless someone remembers to exclude it, the opposite of what the lease token rule needs.
- The shape clients see is the storage shape: no `pending` claims (`get_result` lists tallied claims only), no `null` versus `[]` distinction, no `next_attempt_at`, and a refactor of storage breaks clients.
- OpenAPI docs would describe internal types.

### Option 3: Embed the worker in the API process

`create_app` starts N worker loops in its lifespan, so one command runs everything.

**Pros**:
- One process, one command, simplest local setup.
- No question about how many workers are running.

**Cons**:
- LLM calls, retries, and heartbeats share the event loop with request handling; a slow verify pass slows every poll.
- Two shutdown protocols (uvicorn's and the worker's drain with requeue) fight over the same signals.
- Scaling the API means scaling workers and the LLM spend with it, and a worker bug takes the API down.

## Rationale

Option 1 fits because the forces put all the risk in places that are already built and tested. Dedup comes from the content hash, the enqueue is the row insert, and the queue's fencing lives in the store. The API's job is to expose those safely and add nothing that could weaken them. A thin adapter with no LLM access and only two unfenced writes (`create_article`, `requeue_failed`) can't break a lease or pay twice. Option 2 saves a few dozen lines but makes leaking the default, and spec 0008 is explicit that the lease token is a capability that must never leave the process. Its shape is also wrong for clients (no pending claims). Option 3 trades a second terminal for a shared event loop and tangled signal handling. That is the wrong trade when the worker's careful shutdown (spec 0009, AC-11) is one of the hardest won pieces of the system.

The smaller calls, made during the design conversation (your pick) or by me where expertise settles it:

| Call | Pick | Why | Runner up |
|---|---|---|---|
| Failed resubmit | `POST` returns it as is; explicit `POST /articles/{id}/retry` (yours) | A blind client loop can't restart paid work; mirrors `--retry-failed` | `?retry_failed=true` on `POST` |
| Status values | all six stored statuses (yours) | No mapping layer; the UI can show which step runs | collapsed `processing` / `done` / `failed` |
| POST codes and body | 202 new, 200 existing, full resource plus `created` (yours) | The code says whether work was queued; a duplicate of a done article gets its result in one call | always 202 with `{id, status}` |
| Vote detail | votes without raw output, tokens, latency (yours) | Explains a split vote without debug data in the public shape | claim level only |
| Article text | canonical body always (yours) | Spans index into it, and canonical text can differ from what was sent | opt in `?include=body` |
| Error detail | type and message, only when `failed` (yours) | What you need to decide on a retry; one trusted user | type only |
| Run fields | `k`, attempts, timestamps, `next_attempt_at`, extraction flags (yours) | Explains progress, backoff, and odd extractions | plus prompt and model IDs |
| Before extraction | `claims: null` (yours) | Tells "not yet" apart from "no claims" | `[]` plus a flag |
| Retry on non failed | 409 (yours) | Never a silent no op; never reruns a done article | 200 no op |
| Bad ID | 404 without a query (yours) | No such article can exist | 422 |
| Error body | FastAPI default `{"detail"}` (yours) | No extra code; accepted cost: two `detail` shapes | RFC 9457 problem details |
| Database down | 503 with `Retry-After: 5` (yours) | Honest "try again shortly" | 500 |
| Extra routes | `GET /health` with a database check (yours) | Readiness for you and for tests | none |
| Processes | separate `serve` and `worker` (yours) | Option 3's cons | embedded worker |
| Server and deps | uvicorn; `fastapi` + `uvicorn` runtime, `httpx` dev (yours) | FastAPI's default server; nothing unused in the lockfile | `fastapi[standard]` |
| Compose | Postgres only (yours) | Fastest loop; revisit at #13 | api and worker services |
| Auth and bind | none, `127.0.0.1` by default (yours) | Single local user; auth decided with the UI | static API key |
| CORS | none until Release 5 (yours) | No browser client yet | configurable allowlist |
| Size cap | 413 by byte size before reading it all (yours), through a small pure ASGI middleware in `api/limits.py`, inside the request log (amended 2026-12-19; first built on FastAPI's `max_body_size`) | Bounds memory per request, and the log always sees the status the client got; `max_body_size` wraps outside user middleware and could log 200 for a 413 | rely on `validate_article` |
| NUL and bad UTF-8 | checked in the API, 422 (cross check) | `create_article` raises `ValueError` for NUL, which would be a 500 | map `ValueError` globally, which would hide real bugs |
| Request log middleware | pure ASGI, outermost (cross check) | `BaseHTTPMiddleware` runs the handler in another task, hiding context variables | `BaseHTTPMiddleware` |
| FastAPI install | plain `fastapi`, not `[standard]` (yours) | The `fastapi` skill defaults to `[standard]`; you chose a lean lockfile on purpose | `fastapi[standard]` |
| Tests | `db` route tests via `ASGITransport`, unit tests for mapping and errors (yours) | Real idempotency semantics, no fake store to keep in step | in memory fake store |
| Done proof | one in process `db` test with two workers (yours) | Deterministic, offline, in CI | plus a manual live run |
| Health check | new `Store.ping` (mine) | A real `SELECT 1` through the mapped errors; one small port method | `get_article` on a dummy ID, which is a hack |
| Byte cap value | `12 * max_article_chars + 4096` (mine) | Worst case JSON encoding of one character is 12 bytes, so no valid article is ever refused | 4 bytes per character, which would refuse escaped text |
| Composition | `cli.py` builds the store and runs uvicorn; `api/` never imports `factcheck.db` or `uvicorn`; routes get the store through a `StoreDep` dependency (mine, shaped by the `fastapi` skill) | Same root as the worker; tests inject the store | an app module that reads settings at import |
| Closing the pool | in the app lifespan, and again in `serve`'s `finally` (mine) | uvicorn may raise the signal again after `serve()`, skipping later code | only after `serve()` returns |
| Report visibility | whenever stored (mine) | The first report wins and never changes, so showing it early is never wrong | only when `done` |
| Failed vote detail | `error_type` only (mine) | Says why a vote failed without provider messages | full `error` text |
| FastAPI import | lazy inside `serve` (mine) | Other CLI commands stay fast | top level import |
| Request logs | structlog `api.request` with the route template; uvicorn access log off (mine) | One log stream, with no IDs or text in the path field | uvicorn's access log |
| 413 and 405 log route | 413 by `Content-Length`: `unmatched` (refused before routing); streamed 413: the route reading the body; 405: the matched route (amended 2026-12-19 after `/check verify` and its cross check) | Each logs what is actually known when the response is decided | keep FastAPI's `max_body_size` and document the wrong status |
| OpenAPI docs | on (mine) | Free documentation on localhost | off |
