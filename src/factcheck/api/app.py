"""The HTTP API (spec 0010): a thin FastAPI edge over the `Store` port. It never calls the LLM.

`create_app` takes the store and settings, so `cli.py` (the composition root) and the tests choose the
store; this package never imports `factcheck.db` or `uvicorn` (AC-18).
"""

import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated, Any, cast

import structlog
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

from factcheck.api.errors import install_error_handlers
from factcheck.api.limits import BodyLimitMiddleware
from factcheck.api.logs import RequestLogMiddleware
from factcheck.api.schemas import ArticleResource, Health, SubmitRequest, SubmittedArticle, article_resource, submitted
from factcheck.api.web import mount_web
from factcheck.config import Settings
from factcheck.pipeline.extract import ArticleInputError, canonical_article_text, validate_article
from factcheck.store import ArticleNotFound, Store, StoreIntegrityError

log = structlog.get_logger()

ARTICLE_ID = re.compile(r"[0-9a-f]{64}")
"""The `Article.id` pattern: 64 lowercase hex characters."""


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


@router.get("/health", responses={503: _ERROR})
async def health(store: StoreDep) -> Health:
    """200 when the database answers; `StoreUnavailable` becomes 503 with `Retry-After` (api/errors.py)."""
    await store.ping()
    return Health(status="ok")


def create_app(*, store: Store, settings: Settings) -> FastAPI:
    """Build the API over `store`. Its lifespan logs `api.started` and closes the store at shutdown."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        log.info("api.started", host=settings.api.host, port=settings.api.port)
        try:
            yield
        finally:
            await store.aclose()

    app = FastAPI(
        title="factcheck",
        summary="Fact check articles with LLM voting (spec 0010).",
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.settings = settings
    install_error_handlers(app)
    app.include_router(router)
    # After every API route (and FastAPI's /docs, /redoc, /openapi.json), so the fallback never shadows one.
    mount_web(app, settings.api.web_dir)
    # Added last is outermost: the log wraps the body limit, so every 413 is logged with its real status.
    app.add_middleware(BodyLimitMiddleware, max_bytes=max_request_bytes(settings))
    app.add_middleware(RequestLogMiddleware)
    return app
