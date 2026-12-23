# api/

The HTTP API over the `Store` port: submit an article, read its status and results, retry a failed one, check health. It only queues and reads; workers do the fact checking in separate processes. Spec: [docs/specs/0010-article-api/index.md](../../../docs/specs/0010-article-api/index.md).

## Files

- [app.py](app.py): `create_app(store=, settings=)`, the five routes (`POST /articles`, `GET /articles/{article_id}`, `POST /articles/{article_id}/retry`, `GET /articles/{article_id}/events`, `GET /health`), the `StoreDep` and `SettingsDep` dependencies, `require_article_id`, and `max_request_bytes`. `GET /health` also reports `max_article_chars` (spec [0015](../../../docs/specs/0015-fact-check-results-page/index.md), AC-1). `openapi_document()` builds the OpenAPI document from `router.routes` plus the stream payloads in `STREAM_SCHEMAS`; `create_app` serves it (built once), and `factcheck openapi` prints it. The event stream (spec [0014](../../../docs/specs/0014-live-verdict-stream/index.md)) also lives here: its dependencies `stream_article_id`, `stream_start`, `stream_slot`, the poll loop, `StreamState` in `app.state.streams`, and `stop_streams(app)`.
- [schemas.py](schemas.py): the request and response models and the pure mapping `article_resource(result)` and `submitted(...)`, plus the stream payloads (`StatusEvent`, `ExtractionEvent`, `EndEvent`) and `event_out(event)`. Reuses the domain types from `models`, never declares them again.
- [errors.py](errors.py): `StoreUnavailable` to 503 with `Retry-After: 5`, any other `StoreError` to 500; neither response carries the exception message.
- [limits.py](limits.py): `BodyLimitMiddleware`, the request body cap (413).
- [logs.py](logs.py): `RequestLogMiddleware`, one `api.request` line per request.
- [streams.py](streams.py): `ClientGoneMiddleware`, which ends a request quietly when FastAPI 0.168 raises only `anyio.BrokenResourceError` after the client disconnected from a stream; any other error still raises.
- [web.py](web.py): `mount_web(app, web_dir)`, the built frontend (spec [0013](../../../docs/specs/0013-design-system-ui-foundation/index.md), AC-14): `GET|HEAD /assets/{file_path:path}` with a one year immutable cache, and the `/{path:path}` fallback that answers `index.html` with `no-cache` and the CSP, or 404 JSON for an API prefix (`API_PREFIXES`) or a client that `prefers_json`.
- Building `PostgresStore`, running uvicorn, and exit codes live in `cli.py` (`serve`), never here.

## Conventions

- The app is built by `create_app`, not a module level app (the `fastapi` skill prefers one; the spec chose `create_app` so tests and `serve` pass their own store). Routes get the store and settings only through `StoreDep` and `SettingsDep`, which read `request.app.state`.
- Every handler is `async` and touches only `await store.*`. No LLM call, no OpenAI key, no thread pool.
- HTTP codes are decided here only: in the routes (`HTTPException`) and in `errors.py`. Error bodies are FastAPI's `{"detail": ...}`.
- Article IDs are checked by `require_article_id` (`^[0-9a-f]{64}$`) before any store call, so a malformed ID is 404 without a query.
- Middleware order matters: `create_app` adds `ClientGoneMiddleware` first, then `BodyLimitMiddleware`, and `RequestLogMiddleware` last, so the log is outermost and sees the status the client really gets. Do not use FastAPI's `max_body_size`: it wraps outside every user middleware and can log 200 for a 413.
- An error raised while a route reads its body must be an `HTTPException`; FastAPI turns any other exception there into a 400 (that is why `limits._TooLarge` subclasses it).
- Every middleware here is pure ASGI, never `BaseHTTPMiddleware`, which runs the app in another task and hides the `article_id` a handler binds with `structlog.contextvars`.
- Log lines carry `route` as the matched template (`unmatched` before routing), never the raw path. Never log article bodies, claim text, or votes.
- The lifespan logs `api.started` and closes the store; `serve` also closes it in a `finally` for the paths where the lifespan never ran.
- `create_app` calls `mount_web` after every API route, so the fallback never shadows one. A new API path prefix goes in `web.API_PREFIXES`, so an unknown path under it stays 404 JSON. A missing build logs `api.web_missing` once and the API still works.
- The two web routes are the one exception to the thread pool rule above: they stat files through `run_in_threadpool` (starlette's, so `api/` imports no anyio), and serve only regular files from inside `web_dir` (`StaticFiles.lookup_path` refuses a path that escapes it).
- The web routes log `route` as `static` and `spa` (`logs.STATIC`, `logs.SPA`, matched by route name), so an unknown frontend path logs `spa`, not `unmatched`.
- The event stream uses `fastapi.sse` (`EventSourceResponse`, `ServerSentEvent`). Everything that can refuse it (bad ID, unknown article, store down, the `max_streams` cap) runs as a dependency before the response starts, so a refusal is still a status code. After that, problems become close reasons (`end`, `lifetime`, `outage`, `shutdown`, `client_gone`, `error`) in one `api.stream_closed` line, never an error response.
- Every store call in the poll loop is raced against `StreamState.stop` (`_unless_stopped`), and every wait uses `_sleep_unless_stopped`, so a shutdown never waits on a poll. `cli.py` sets the stop from uvicorn's `handle_exit` through `stop_streams` (thread safe), with `timeout_graceful_shutdown=5`.
- Stream settings are `FACTCHECK_API__STREAM_POLL_S`, `STREAM_MAX_S`, `STREAM_OUTAGE_S`, and `MAX_STREAMS` (`config.ApiConfig`, poll must stay below the lifetime and outage limits). `api.stream_*` lines carry counts, seqs, and reasons only, never event data.
- The frontend's types come from this API's OpenAPI document (spec 0015, AC-2 to AC-4): `web/openapi.json` is `uv run factcheck openapi` output and `web/src/lib/api.gen.ts` is generated from it. After changing a route or a schema, run `uv run factcheck openapi > web/openapi.json`, then `pnpm --dir web gen:api`, and commit both; `tests/unit/test_api_openapi.py` and the CI web job fail when either is stale. Add every path operation to `router`, never straight to the app, or it is missing from the document. A payload no route returns (like a stream event) goes in `STREAM_SCHEMAS`.
- A response never exposes lease fields, raw LLM output, token counts, latency, or a vote's `error` message (a unit test scans every key at any depth).

## Tests

- Offline: `tests/unit/test_api.py`, with `DownStore` (every method raises) in `tests/unit/api_support.py`, a `ScriptedStore` stub in the test file, and builders for articles, extractions, votes, and reports.
- The OpenAPI document, the `/health` limit, and `factcheck openapi`: `tests/unit/test_api_openapi.py`, which also fails when `web/openapi.json` is stale.
- The frontend serving: `tests/unit/test_api_web.py`, on a temp dir holding a fake build.
- The event stream: `tests/unit/test_api_stream.py` (offline, `EventStore` and scripted stores). httpx's `ASGITransport` buffers the whole body, so stream tests read through `tests/sse_support.py` (`open_stream`, `SseStream`), never a plain client. Against Postgres: `tests/db/test_api_stream_db.py` (the "Done when" proof with a worker) and `tests/db/test_serve_shutdown.py` (SIGTERM to a real `factcheck serve`).
- Against Postgres (`db` marker): `tests/db/test_api_db.py` (routes through `httpx.ASGITransport`, which runs no lifespan, so the fixture closes the store) and `tests/db/test_api_worker.py` (the "Done when" proof with two in process workers).

_Drafted by /sync from the introducing change, worth a quick human pass._
