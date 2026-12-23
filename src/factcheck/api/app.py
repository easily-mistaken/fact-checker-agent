"""The HTTP API (spec 0010): a thin FastAPI edge over the `Store` port. It never calls the LLM.

`create_app` takes the store and settings, so `cli.py` (the composition root) and the tests choose the
store; this package never imports `factcheck.db` or `uvicorn` (AC-18).

`GET /articles/{article_id}/events` (spec 0014) is a Server Sent Events stream: a snapshot (or a resume
after `Last-Event-ID`), then each stored event as it lands, polled every `stream_poll_s`, then `end`.
"""

import asyncio
import re
import time
from collections.abc import AsyncGenerator, AsyncIterable, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Annotated, Any, Literal, cast

import structlog
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.openapi.utils import get_openapi
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic.json_schema import models_json_schema

from factcheck.api.errors import RETRY_AFTER_S, install_error_handlers
from factcheck.api.limits import BodyLimitMiddleware
from factcheck.api.logs import RequestLogMiddleware
from factcheck.api.schemas import (
    ArticleResource,
    EndEvent,
    ExtractionEvent,
    Health,
    StatusEvent,
    SubmitRequest,
    SubmittedArticle,
    article_resource,
    event_out,
    submitted,
)
from factcheck.api.streams import ClientGoneMiddleware
from factcheck.api.web import mount_web
from factcheck.config import Settings
from factcheck.models import ArticleStatus, StatusChanged
from factcheck.pipeline.extract import ArticleInputError, canonical_article_text, validate_article
from factcheck.store import ArticleNotFound, Store, StoreError, StoreIntegrityError

log = structlog.get_logger()

ARTICLE_ID = re.compile(r"[0-9a-f]{64}")
"""The `Article.id` pattern: 64 lowercase hex characters."""

STREAM_RETRY_MS = 2000
"""The browser's reconnect delay, sent as `retry:` on a stream's first message (spec 0014, AC-12)."""
EVENT_BATCH = 100
"""Events per `events_after` call; a full batch is followed by the next call at once (AC-15)."""
LAST_EVENT_ID = re.compile(r"[0-9]{1,10}")
"""A usable `Last-Event-ID` (AC-13); anything else falls back to a snapshot."""
FINAL: frozenset[ArticleStatus] = frozenset({"done", "failed"})

type CloseReason = Literal["end", "lifetime", "outage", "shutdown", "client_gone", "error"]


def max_request_bytes(settings: Settings) -> int:
    """The byte cap for a request body (AC-10). 12 bytes covers the worst JSON encoding of one character."""
    return 12 * settings.extract.max_article_chars + 4096


async def get_store(request: Request) -> Store:
    return cast(Store, request.app.state.store)


async def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


StoreDep = Annotated[Store, Depends(get_store)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

_ERROR: dict[str, Any] = {"description": "Error", "content": {"application/json": {"example": {"detail": "..."}}}}

router = APIRouter()


def not_found(article_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"no article with id {article_id}")


def require_article_id(article_id: str) -> None:
    """A malformed ID is 404 without a query: no such article can exist (AC-11)."""
    if not ARTICLE_ID.fullmatch(article_id):
        raise not_found(article_id)
    structlog.contextvars.bind_contextvars(article_id=article_id)


@router.post(
    "/articles",
    status_code=202,
    responses={
        200: {"model": SubmittedArticle, "description": "The text was already stored; nothing was queued"},
        202: {"description": "A new article was stored and queued"},
        413: _ERROR,
        422: _ERROR,
        503: _ERROR,
    },
)
async def submit_article(
    payload: SubmitRequest, response: Response, store: StoreDep, settings: SettingsDep
) -> SubmittedArticle:
    """Store an article and queue it for the worker. Resubmitting stored text returns it unchanged."""
    body = canonical_article_text(payload.body)
    try:
        validate_article(body, max_chars=settings.extract.max_article_chars)
    except ArticleInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "\x00" in body:
        raise HTTPException(status_code=422, detail="the article contains a NUL character")
    try:
        body.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(status_code=422, detail="the article is not valid UTF-8 text") from exc
    try:
        article, created = await store.create_article(body, k=settings.votes_k)
    except StoreIntegrityError as exc:
        log.warning("api.article_refused", error_type=type(exc).__name__, constraint=exc.constraint)
        raise HTTPException(status_code=422, detail="the database refused the article text") from exc
    structlog.contextvars.bind_contextvars(article_id=article.id)
    result = await store.get_result(article.id)
    if result is None:  # articles are never deleted, so this is a bug
        raise HTTPException(status_code=500, detail="internal error")
    response.status_code = 202 if created else 200
    response.headers["Location"] = f"/articles/{article.id}"
    return submitted(article_resource(result), created=created)


@router.get("/articles/{article_id}", responses={404: _ERROR, 503: _ERROR})
async def read_article(article_id: str, store: StoreDep) -> ArticleResource:
    """The article's status, claims with spans and votes, and the report once stored."""
    require_article_id(article_id)
    result = await store.get_result(article_id)
    if result is None:
        raise not_found(article_id)
    return article_resource(result)


@router.post("/articles/{article_id}/retry", status_code=202, responses={404: _ERROR, 409: _ERROR, 503: _ERROR})
async def retry_article(article_id: str, store: StoreDep) -> ArticleResource:
    """Queue a `failed` article again, with attempts reset to 0. Any other status is 409."""
    require_article_id(article_id)
    try:
        requeued = await store.requeue_failed(article_id)
    except ArticleNotFound as exc:
        raise not_found(article_id) from exc
    if not requeued:
        current = await store.get_article(article_id)
        if current is None:
            raise not_found(article_id)
        raise HTTPException(status_code=409, detail=f"article {article_id} is {current.status}, not failed")
    result = await store.get_result(article_id)
    if result is None:  # articles are never deleted, so this is a bug
        raise HTTPException(status_code=500, detail="internal error")
    return article_resource(result)


@dataclass(frozen=True)
class StreamStart:
    """What a stream starts from, read before the response starts, so a refusal is still a status code."""

    snapshot: ArticleResource | None
    """The `GET /articles/{id}` body, or None when resuming."""
    last_seq: int
    """The last seq the client has: the snapshot's `event_seq`, or the resumed `Last-Event-ID`."""
    tracked_status: ArticleStatus
    resumed: bool


@dataclass(frozen=True)
class StreamSlot:
    opened_at: float
    """`time.monotonic()` when the slot was taken: the start of the lifetime clock (AC-15)."""


async def stream_article_id(article_id: str) -> None:
    """`require_article_id` as an async dependency: it runs in the request task, so its log binding stays."""
    require_article_id(article_id)


async def stream_start(
    article_id: str,
    store: StoreDep,
    last_event_id: Annotated[str | None, Header(description="Resume after this event id")] = None,
) -> StreamStart:
    """A snapshot, or a resume when `Last-Event-ID` is usable (AC-12, AC-13). Unknown is 404; store down is 503."""
    if last_event_id is not None and LAST_EVENT_ID.fullmatch(last_event_id):
        after = int(last_event_id)
        article = await store.get_article(article_id)
        if article is None:
            raise not_found(article_id)
        if after <= article.event_seq:
            return StreamStart(snapshot=None, last_seq=after, tracked_status=article.status, resumed=True)
    result = await store.get_result(article_id)
    if result is None:
        raise not_found(article_id)
    return StreamStart(
        snapshot=article_resource(result),
        last_seq=result.article.event_seq,
        tracked_status=result.article.status,
        resumed=False,
    )


def _streams(request: Request) -> "StreamState":
    return cast(StreamState, request.app.state.streams)


async def stream_slot(request: Request, settings: SettingsDep) -> AsyncGenerator[StreamSlot]:
    """Count the stream as open for its whole life; refuse one past `max_streams` with 503 (AC-11, AC-18)."""
    streams = _streams(request)
    if streams.open >= settings.api.max_streams:
        log.warning("api.stream_refused", open_streams=streams.open, max_streams=settings.api.max_streams)
        raise HTTPException(
            status_code=503, detail="too many open streams", headers={"Retry-After": str(RETRY_AFTER_S)}
        )
    streams.open += 1  # no await between the check and the increment
    try:
        yield StreamSlot(opened_at=time.monotonic())
    finally:
        streams.open -= 1


class _Stopped:
    """`_unless_stopped`'s answer when the stop event won the race."""


STOPPED = _Stopped()


def _drain(task: "asyncio.Task[Any]") -> None:
    """Retrieve a dropped task's outcome, so a late failure never logs "exception was never retrieved"."""
    if not task.cancelled():
        task.exception()


async def _unless_stopped[T](call: Coroutine[Any, Any, T], stop: asyncio.Event) -> T | _Stopped:
    """Run `call` raced against `stop`; when the stop wins, `call` is cancelled (AC-15)."""
    work = asyncio.ensure_future(call)
    stopper = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({work, stopper}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (work, stopper):
            if not task.done():
                task.cancel()
            task.add_done_callback(_drain)
    return work.result() if work.done() and not work.cancelled() else STOPPED


async def _sleep_unless_stopped(seconds: float, stop: asyncio.Event) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


StartDep = Annotated[StreamStart, Depends(stream_start)]
SlotDep = Annotated[StreamSlot, Depends(stream_slot)]


@router.get(
    "/articles/{article_id}/events",
    response_class=EventSourceResponse,
    dependencies=[Depends(stream_article_id)],
    responses={404: _ERROR, 503: _ERROR},
)
async def stream_events(
    article_id: str, start: StartDep, slot: SlotDep, store: StoreDep, settings: SettingsDep, request: Request
) -> AsyncIterable[ServerSentEvent]:
    """Status changes, the claim list, each claim verdict, and the report as they land (spec 0014).

    Starts with `snapshot` (the `GET /articles/{id}` body), or with no snapshot when `Last-Event-ID` names
    an event the article has; then `status`, `extraction`, `claim`, and `report` events with `id` set to
    their seq; then `end` on `done` or `failed`. A close with no `end` (lifetime, outage, shutdown) is
    meant to be resumed with `Last-Event-ID`.

    Each `event:` carries one schema as its `data`: `snapshot` an `ArticleResource`, `status` a
    `StatusEvent`, `extraction` an `ExtractionEvent`, `claim` a `ClaimOut`, `report` a `ReportOut`, and
    `end` an `EndEvent`.
    """
    api = settings.api
    stop = _streams(request).stop
    last, status = start.last_seq, start.tracked_status
    retry: int | None = STREAM_RETRY_MS  # only on the first message
    sent = 0
    reason: CloseReason | None = None
    failing_since: float | None = None
    log.info("api.stream_opened", resumed=start.resumed, after_seq=last)
    try:
        if start.snapshot is not None:
            yield ServerSentEvent(event="snapshot", id=str(last), retry=retry, data=start.snapshot)
            retry, sent = None, sent + 1
        while True:
            full = False
            try:
                batch = await _unless_stopped(store.events_after(article_id, last, limit=EVENT_BATCH), stop)
            except StoreError as exc:
                log.warning("api.stream_store_error", error_type=type(exc).__name__)
                now = time.monotonic()
                failing_since = now if failing_since is None else failing_since
                if now - failing_since >= api.stream_outage_s:
                    reason = "outage"
                    break
            else:
                if isinstance(batch, _Stopped):
                    reason = "shutdown"
                    break
                failing_since = None
                for event in batch:
                    yield ServerSentEvent(event=event.data.kind, id=str(event.seq), retry=retry, data=event_out(event))
                    retry, sent, last = None, sent + 1, event.seq
                    if isinstance(event.data, StatusChanged):
                        status = event.data.status
                full = len(batch) == EVENT_BATCH
                if not full and status in FINAL:
                    yield ServerSentEvent(
                        event="end", retry=retry, data=EndEvent(status="done" if status == "done" else "failed")
                    )
                    sent += 1
                    reason = "end"
                    break
            if stop.is_set():
                reason = "shutdown"
                break
            if time.monotonic() - slot.opened_at >= api.stream_max_s:
                reason = "lifetime"
                break
            if not full:
                await _sleep_unless_stopped(api.stream_poll_s, stop)
    except Exception:
        reason = "error"
        log.error("api.stream_failed", exc_info=True)
    finally:
        log.info(
            "api.stream_closed",
            reason=reason or "client_gone",
            events_sent=sent,
            duration_ms=round((time.monotonic() - slot.opened_at) * 1000),
        )


@router.get("/health", responses={503: _ERROR})
async def health(store: StoreDep, settings: SettingsDep) -> Health:
    """200 with the article size limit when the database answers; `StoreUnavailable` is 503 (api/errors.py)."""
    await store.ping()
    return Health(status="ok", max_article_chars=settings.extract.max_article_chars)


@dataclass
class StreamState:
    """Per app stream bookkeeping (spec 0014, AC-17, AC-18), in `app.state.streams`."""

    stop: asyncio.Event
    """Set once at shutdown and never cleared: every stream ends within one tick, and a new one at once."""
    loop: asyncio.AbstractEventLoop | None = None
    """The running loop, recorded by the lifespan, so `stop_streams` can set `stop` from a signal handler."""
    open: int = 0
    """Streams open now in this process."""


def stream_state(app: FastAPI) -> StreamState:
    return cast(StreamState, app.state.streams)


def stop_streams(app: FastAPI) -> None:
    """End every open stream within one tick, with no `end` event. Safe to call from a signal handler (AC-17)."""
    streams = stream_state(app)
    if streams.loop is None or streams.loop.is_closed():
        streams.stop.set()
    else:
        streams.loop.call_soon_threadsafe(streams.stop.set)


TITLE = "factcheck"
SUMMARY = "Fact check articles with LLM voting (spec 0010)."
OPENAPI_VERSION = "0.1.0"
"""FastAPI's default `version`, kept so the document only gains the stream schemas (spec 0015, AC-2)."""
STREAM_SCHEMAS = (StatusEvent, ExtractionEvent, EndEvent)
"""The stream payloads no route returns, so FastAPI would leave them out of the document."""


def openapi_document() -> dict[str, Any]:
    """The API's OpenAPI document, plus the stream's event schemas, which the frontend's types come from.

    `factcheck openapi` prints it and `create_app` serves it, so `web/openapi.json` and `/openapi.json`
    always agree (spec 0015, AC-2, AC-3). It reads `router.routes`, so a path operation added straight
    to the app instead of to `router` would be missing from both: add every route to `router`.
    """
    document = get_openapi(title=TITLE, version=OPENAPI_VERSION, summary=SUMMARY, routes=router.routes)
    _, defs = models_json_schema(
        [(model, "serialization") for model in STREAM_SCHEMAS], ref_template="#/components/schemas/{model}"
    )
    schemas: dict[str, Any] = document.setdefault("components", {}).setdefault("schemas", {})
    for name, schema in cast(dict[str, Any], defs.get("$defs", {})).items():
        schemas.setdefault(name, schema)
    return document


def create_app(*, store: Store, settings: Settings) -> FastAPI:
    """Build the API over `store`. Its lifespan logs `api.started` and closes the store at shutdown."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        stream_state(app).loop = asyncio.get_running_loop()
        log.info("api.started", host=settings.api.host, port=settings.api.port)
        try:
            yield
        finally:
            await store.aclose()

    app = FastAPI(title=TITLE, summary=SUMMARY, version=OPENAPI_VERSION, lifespan=lifespan)
    cached: dict[str, Any] = {}

    def openapi() -> dict[str, Any]:
        if not cached:
            cached.update(openapi_document())
        return cached

    app.openapi = openapi
    app.state.store = store
    app.state.settings = settings
    app.state.streams = StreamState(stop=asyncio.Event())
    install_error_handlers(app)
    app.include_router(router)
    # After every API route (and FastAPI's /docs, /redoc, /openapi.json), so the fallback never shadows one.
    mount_web(app, settings.api.web_dir)
    # Added last is outermost: the log wraps the body limit, so every 413 is logged with its real status.
    # Innermost: a client that leaves a stream mid message ends the request quietly (api/streams.py).
    app.add_middleware(ClientGoneMiddleware)
    app.add_middleware(BodyLimitMiddleware, max_bytes=max_request_bytes(settings))
    app.add_middleware(RequestLogMiddleware)
    return app
