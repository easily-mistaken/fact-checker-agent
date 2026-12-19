# api/

The HTTP API over the `Store` port: submit an article, read its status and results, retry a failed one, check health. It only queues and reads; workers do the fact checking in separate processes. Spec: [docs/specs/0010-article-api/index.md](../../../docs/specs/0010-article-api/index.md).

## Files

- [app.py](app.py): `create_app(store=, settings=)`, the four routes (`POST /articles`, `GET /articles/{article_id}`, `POST /articles/{article_id}/retry`, `GET /health`), the `StoreDep` and `SettingsDep` dependencies, `require_article_id`, and `max_request_bytes`.
- [schemas.py](schemas.py): the request and response models and the pure mapping `article_resource(result)` and `submitted(...)`. Reuses the domain types from `models`, never declares them again.
- [errors.py](errors.py): `StoreUnavailable` to 503 with `Retry-After: 5`, any other `StoreError` to 500; neither response carries the exception message.
- [limits.py](limits.py): `BodyLimitMiddleware`, the request body cap (413).
- [logs.py](logs.py): `RequestLogMiddleware`, one `api.request` line per request.
- Building `PostgresStore`, running uvicorn, and exit codes live in `cli.py` (`serve`), never here.

## Conventions

- The app is built by `create_app`, not a module level app (the `fastapi` skill prefers one; the spec chose `create_app` so tests and `serve` pass their own store). Routes get the store and settings only through `StoreDep` and `SettingsDep`, which read `request.app.state`.
- Every handler is `async` and touches only `await store.*`. No LLM call, no OpenAI key, no thread pool.
- HTTP codes are decided here only: in the routes (`HTTPException`) and in `errors.py`. Error bodies are FastAPI's `{"detail": ...}`.
- Article IDs are checked by `require_article_id` (`^[0-9a-f]{64}$`) before any store call, so a malformed ID is 404 without a query.
- Middleware order matters: `create_app` adds `BodyLimitMiddleware` first and `RequestLogMiddleware` last, so the log is outermost and sees the status the client really gets. Do not use FastAPI's `max_body_size`: it wraps outside every user middleware and can log 200 for a 413.
- An error raised while a route reads its body must be an `HTTPException`; FastAPI turns any other exception there into a 400 (that is why `limits._TooLarge` subclasses it).
- Both middlewares are pure ASGI, never `BaseHTTPMiddleware`, which runs the app in another task and hides the `article_id` a handler binds with `structlog.contextvars`.
- Log lines carry `route` as the matched template (`unmatched` before routing), never the raw path. Never log article bodies, claim text, or votes.
- The lifespan logs `api.started` and closes the store; `serve` also closes it in a `finally` for the paths where the lifespan never ran.
- A response never exposes lease fields, raw LLM output, token counts, latency, or a vote's `error` message (a unit test scans every key at any depth).

## Tests

- Offline: `tests/unit/test_api.py`, with `DownStore` (every method raises) in `tests/unit/api_support.py`, a `ScriptedStore` stub in the test file, and builders for articles, extractions, votes, and reports.
- Against Postgres (`db` marker): `tests/db/test_api_db.py` (routes through `httpx.ASGITransport`, which runs no lifespan, so the fixture closes the store) and `tests/db/test_api_worker.py` (the "Done when" proof with two in process workers).

_Drafted by /sync from the introducing change, worth a quick human pass._
