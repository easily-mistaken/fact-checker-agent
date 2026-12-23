"""The API offline (spec 0010): the response mapping, the hidden fields, error mapping, config, and `serve`."""

import signal
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import structlog
from api_support import (
    AID,
    BODY,
    DownStore,
    article,
    extraction,
    failed,
    report,
    result,
    verified,
)
from fastapi import FastAPI
from structlog.testing import capture_logs
from structlog.typing import EventDict
from typer.testing import CliRunner

from factcheck.api.app import create_app, max_request_bytes, stream_state
from factcheck.api.limits import declared_length
from factcheck.api.schemas import article_resource, submitted
from factcheck.cli import app as cli_app
from factcheck.config import ApiConfig, Settings
from factcheck.models import Article, ArticleResult, ArticleStatus
from factcheck.store import Store, StoreError, StoreIntegrityError, StoreUnavailable

_IMPLEMENTS_PORT: type[Store] = DownStore  # Pyright strict fails this file if DownStore drifts from the port

runner = CliRunner()


# --- Mapping (AC-4, AC-5) ---


def test_before_extraction_claims_totals_and_extraction_are_null() -> None:
    # covers: AC-4
    r = article_resource(result(article("queued")))
    assert (r.claims, r.totals, r.extraction, r.report) == (None, None, None, None)
    assert r.body == BODY
    assert r.status == "queued"


def test_an_extraction_with_no_claims_gives_an_empty_list_not_null() -> None:
    # covers: AC-4
    r = article_resource(result(article("verifying"), extraction(0)))
    assert r.claims == []
    assert r.totals is not None
    assert r.totals.pending == 0
    assert r.extraction is not None
    assert r.extraction.flags == ["no_claims"]


def test_partial_progress_shows_pending_and_verified_claims_in_order() -> None:
    # covers: AC-4, AC-5
    ext = extraction(2)
    r = article_resource(result(article("verifying"), ext, [verified(ext.claims[0])]))
    assert r.claims is not None
    first, second = r.claims
    assert (first.idx, first.status, first.verdict, first.confidence) == (0, "verified", "supported", "high")
    assert first.agreement == 1.0
    assert first.votes is not None
    assert [v.sample_idx for v in first.votes] == [0, 1, 2]
    assert (first.span_start, first.span_end, first.span_match) == (0, 36, "exact")
    assert second.status == "pending"
    assert (second.verdict, second.agreement, second.confidence, second.justification) == (None, None, None, None)
    assert (second.counts, second.votes) == (None, None)
    assert r.totals is not None
    assert (r.totals.supported, r.totals.pending) == (1, 1)
    assert r.extraction is not None
    assert r.extraction.duplicates_dropped == 1


def test_a_failed_claim_keeps_counts_and_votes_but_no_verdict() -> None:
    # covers: AC-5
    ext = extraction(1)
    r = article_resource(result(article("failed"), ext, [failed(ext.claims[0])]))
    assert r.claims is not None
    claim = r.claims[0]
    assert claim.status == "failed"
    assert (claim.verdict, claim.agreement, claim.confidence, claim.justification) == (None, None, None, None)
    assert claim.counts is not None
    assert claim.counts.failed == 3
    assert claim.votes is not None
    assert {v.error_type for v in claim.votes} == {"LLMTimeout"}
    assert r.totals is not None
    assert r.totals.failed == 1


def test_a_done_article_carries_its_report() -> None:
    # covers: AC-4
    ext = extraction(2)
    r = article_resource(result(article("done"), ext, [verified(c) for c in ext.claims], report(2)))
    assert r.report is not None
    assert r.report.summary.startswith("Checked 2 claims: 2 supported")
    assert (r.report.source, r.report.totals.supported) == ("llm", 2)
    assert r.next_attempt_at is None


def test_a_queued_article_keeps_its_report_and_shows_next_attempt() -> None:
    # covers: AC-4 (report shown whenever stored; next_attempt_at only when queued)
    ext = extraction(1)
    a = article("queued", last_error_type="LLMTimeout", last_error="timed out")
    r = article_resource(result(a, ext, [verified(ext.claims[0])], report(1)))
    assert r.report is not None
    assert r.next_attempt_at == a.available_at
    assert r.error is None  # an older stored error is shown only when failed


def test_a_failed_article_shows_its_error() -> None:
    # covers: AC-4
    r = article_resource(result(article("failed")))
    assert r.error is not None
    assert (r.error.type, r.error.message) == ("LLMTimeout", "timed out after 60s")
    assert r.next_attempt_at is None


def test_submitted_adds_created_to_the_same_resource() -> None:
    # covers: AC-4
    resource = article_resource(result(article("queued")))
    out = submitted(resource, created=True)
    assert out.created is True
    assert out.model_dump(exclude={"created"}) == resource.model_dump()


FORBIDDEN = {
    "lease_owner",
    "lease_expires_at",
    "lease_token",
    "token",
    "raw_response",
    "tokens_in",
    "tokens_out",
    "latency_ms",
    "last_error",
    "last_error_type",
    "available_at",
}


def _keys(value: Any, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():  # pyright: ignore[reportUnknownVariableType]  -- a JSON dump is untyped
            found.append(f"{path}.{k}")
            found += _keys(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]  -- untyped JSON
            found += _keys(v, f"{path}[{i}]")
    return found


def test_no_hidden_field_appears_at_any_depth() -> None:
    # covers: AC-6
    ext = extraction(2)
    verdicts = [verified(ext.claims[0]), failed(ext.claims[1])]
    for a in (article("verifying"), article("done"), article("failed")):
        rep = report(1) if a.status == "done" else None
        dumped = article_resource(result(a, ext, verdicts, rep)).model_dump(mode="json")
        keys = _keys(dumped)
        leaked = sorted(k for k in keys if k.rsplit(".", 1)[-1] in FORBIDDEN)
        assert leaked == []
        # A vote carries no `error` message and no `attempts`; the article's own `attempts` is allowed.
        assert not [k for k in keys if ".votes[" in k and k.rsplit(".", 1)[-1] in ("error", "attempts")]
        # No extraction or report level provenance.
        assert not [k for k in keys if k in (".extraction.prompt_id", ".extraction.model", ".report.model")]
        assert not [k for k in keys if k in (".report.prompt_id",)]
        text = str(dumped)
        for secret in ("host-1", "raw extraction output", "vote output", "raw synth output", "never shown"):
            assert secret not in text


# --- Config (AC-2) and the byte cap (AC-10) ---


def test_the_api_binds_to_localhost_by_default() -> None:
    # covers: AC-2
    assert ApiConfig().host == "127.0.0.1"
    assert ApiConfig().port == 8000


def test_api_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-2
    monkeypatch.setenv("FACTCHECK_API__HOST", "0.0.0.0")
    monkeypatch.setenv("FACTCHECK_API__PORT", "9001")
    s = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]  -- a real pydantic-settings init argument
    assert (s.api.host, s.api.port) == ("0.0.0.0", 9001)


@pytest.mark.parametrize("port", [0, 65536])
def test_an_out_of_range_port_is_refused(port: int) -> None:
    # covers: AC-2
    with pytest.raises(ValueError, match="port"):
        ApiConfig(port=port)


def test_the_byte_cap_admits_the_worst_case_encoding_of_the_longest_article() -> None:
    # covers: AC-10
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]  -- a real pydantic-settings init argument
    assert max_request_bytes(settings) == 12 * 50_000 + 4096
    worst = '{"body": "' + "\\ud83d\\ude00" * (settings.extract.max_article_chars // 2) + '"}'
    assert len(worst.encode()) <= max_request_bytes(settings)


# --- Error mapping with a store that is down (AC-13, AC-14) ---


async def _client(store: Store) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(store=store, settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def down() -> AsyncIterator[httpx.AsyncClient]:
    async for client in _client(DownStore(StoreUnavailable("connection refused at db:5432"))):
        yield client


@pytest.fixture
async def broken() -> AsyncIterator[httpx.AsyncClient]:
    async for client in _client(DownStore(StoreError("secret internal detail"))):
        yield client


ROUTES = [
    ("POST", "/articles", {"body": BODY}),
    ("GET", f"/articles/{AID}", None),
    ("POST", f"/articles/{AID}/retry", None),
    ("GET", "/health", None),
]


@pytest.mark.parametrize(("method", "path", "payload"), ROUTES)
async def test_an_unreachable_database_is_503_with_retry_after(
    down: httpx.AsyncClient, method: str, path: str, payload: dict[str, str] | None
) -> None:
    # covers: AC-13, AC-14
    response = await down.request(method, path, json=payload)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert response.json() == {"detail": "database unavailable"}
    assert "5432" not in response.text


@pytest.mark.parametrize(("method", "path", "payload"), ROUTES)
async def test_any_other_store_error_is_500_without_its_message(
    broken: httpx.AsyncClient, method: str, path: str, payload: dict[str, str] | None
) -> None:
    # covers: AC-14
    response = await broken.request(method, path, json=payload)
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error"}
    assert "secret" not in response.text


@pytest.mark.parametrize("bad", ["XYZ", AID.upper(), AID[:-1], AID + "0"])
async def test_a_malformed_id_is_404_without_a_query(down: httpx.AsyncClient, bad: str) -> None:
    # covers: AC-11, AC-12 (the store is down, so any query would have made this a 503)
    for method, path in (("GET", f"/articles/{bad}"), ("POST", f"/articles/{bad}/retry")):
        response = await down.request(method, path)
        assert response.status_code == 404
        assert response.json() == {"detail": f"no article with id {bad}"}


@pytest.mark.parametrize(
    ("payload", "detail"),
    [
        ({"body": ""}, "the article is empty"),
        ({"body": "  \n\t "}, "the article is empty"),
        ({"body": "x" * 50_001}, "the article has 50,001 characters"),
        ({"body": "a NUL \u0000 here"}, "the article contains a NUL character"),
    ],
)
async def test_bad_text_is_422_before_the_store_is_touched(
    down: httpx.AsyncClient, payload: dict[str, str], detail: str
) -> None:
    # covers: AC-9 (the store is down, so reaching it would have made this a 503)
    response = await down.post("/articles", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"].startswith(detail)


@pytest.mark.parametrize("raw", [b'{"bod": "x"}', b"not json", b'{"body": 42}', b'{"body": "lone \\ud800 surrogate"}'])
async def test_a_bad_request_body_is_422(down: httpx.AsyncClient, raw: bytes) -> None:
    # covers: AC-7, AC-9
    response = await down.post("/articles", content=raw, headers={"content-type": "application/json"})
    assert response.status_code == 422


async def test_openapi_lists_the_routes() -> None:
    # covers: AC-7, AC-11, AC-12, AC-13
    async for client in _client(DownStore(StoreError("unused"))):
        paths = (await client.get("/openapi.json")).json()["paths"]
        assert set(paths) == {
            "/articles",
            "/articles/{article_id}",
            "/articles/{article_id}/retry",
            "/articles/{article_id}/events",  # spec 0014, AC-11
            "/health",
        }


# --- Body cap and its log lines (AC-10, AC-17). The store is down, so a 413 proves no route ran. ---

CAP = max_request_bytes(Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- a real pydantic-settings init argument
TOO_LARGE = {"detail": "request body too large"}


def _oversized() -> bytes:
    return b'{"body": "' + b"x" * CAP + b'"}'


async def _streamed_oversized() -> AsyncIterator[bytes]:
    chunk = b"x" * 65_536
    yield b'{"body": "'
    for _ in range(CAP // len(chunk) + 2):
        yield chunk
    yield b'"}'


def _request_lines(logs: list[EventDict]) -> list[tuple[str, str, int]]:
    return [(e["method"], e["route"], e["status_code"]) for e in logs if e["event"] == "api.request"]


@pytest.mark.parametrize("path", ["/articles", f"/articles/{AID}/retry", "/nowhere"])
async def test_an_oversized_content_length_is_413_before_routing(down: httpx.AsyncClient, path: str) -> None:
    # covers: AC-10, AC-17 (refused before routing, so the route is unmatched and the log says 413)
    with capture_logs() as logs:
        response = await down.post(path, content=_oversized(), headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.json() == TOO_LARGE
    assert _request_lines(logs) == [("POST", "unmatched", 413)]


async def test_a_streamed_body_over_the_cap_is_413_logged_under_its_route(down: httpx.AsyncClient) -> None:
    # covers: AC-10, AC-17 (no Content-Length: refused while the route reads it)
    with capture_logs() as logs:
        response = await down.post(
            "/articles", content=_streamed_oversized(), headers={"content-type": "application/json"}
        )
    assert "content-length" not in response.request.headers
    assert response.status_code == 413
    assert response.json() == TOO_LARGE
    assert _request_lines(logs) == [("POST", "/articles", 413)]


async def test_a_streamed_body_to_a_route_that_never_reads_it_is_not_refused(down: httpx.AsyncClient) -> None:
    # covers: AC-10 (the cap guards bodies a route reads; retry never holds this one)
    response = await down.post(f"/articles/{AID}/retry", content=_streamed_oversized())
    assert response.status_code == 503  # the route ran and met the down store


async def test_a_body_at_the_cap_reaches_the_route(down: httpx.AsyncClient) -> None:
    # covers: AC-10
    payload = b'{"body": "' + b"x" * (CAP - 12) + b'"}'
    assert len(payload) == CAP
    response = await down.post("/articles", content=payload, headers={"content-type": "application/json"})
    assert response.status_code == 422  # past the cap, then refused by the character limit


async def test_a_405_logs_the_route_its_path_matched(down: httpx.AsyncClient) -> None:
    # covers: AC-17
    with capture_logs() as logs:
        response = await down.delete("/articles")
    assert response.status_code == 405
    assert _request_lines(logs) == [("DELETE", "/articles", 405)]


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([(b"content-length", b"42")], 42),
        ([(b"content-length", b"-1")], None),
        ([(b"content-length", b"4x")], None),
        ([], None),
    ],
)
def test_declared_length_reads_only_a_plain_number(headers: list[tuple[bytes, bytes]], expected: int | None) -> None:
    # covers: AC-10
    assert declared_length({"type": "http", "headers": headers}) == expected


# --- serve (AC-15) ---


def test_serve_needs_a_database_url() -> None:
    # covers: AC-15
    result_ = runner.invoke(cli_app, ["serve"])
    assert result_.exit_code == 2
    assert "FACTCHECK_DATABASE_URL" in result_.output


def test_serve_exits_1_when_the_database_cannot_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-15
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", "postgresql+psycopg://u:hunter2@127.0.0.1:1/db")
    result_ = runner.invoke(cli_app, ["serve", "--port", "8799"])
    assert result_.exit_code == 1
    assert "StoreUnavailable" in result_.output


async def test_a_bug_is_logged_as_500_and_still_answered_500() -> None:
    # covers: AC-17 (an exception that escapes the app is logged with status 500, then FastAPI answers 500)
    app = create_app(store=DownStore(RuntimeError("a bug")), settings=Settings(_env_file=None))  # pyright: ignore[reportCallIssue]  -- real init arg
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
            response = await client.get(f"/articles/{AID}")
    assert response.status_code == 500
    lines = [e for e in logs if e["event"] == "api.request"]
    assert [(e["route"], e["status_code"], e["article_id"]) for e in lines] == [("/articles/{article_id}", 500, AID)]


# --- Paths a working database rarely takes (AC-9, AC-12, AC-14, AC-15, AC-17) ---


class ScriptedStore(DownStore):
    """A stub answering only the calls a test scripts; every other method raises `StoreError`."""

    def __init__(
        self,
        *,
        create: tuple[Article, bool] | Exception | None = None,
        requeued: bool = False,
        current: Article | None = None,
        stored: ArticleResult | None = None,
    ) -> None:
        super().__init__(StoreError("not scripted"))
        self.create = create
        self.requeued = requeued
        self.current = current
        self.stored = stored
        self.closed = 0

    async def create_article(self, body: str, *, k: int) -> tuple[Article, bool]:
        if isinstance(self.create, Exception):
            raise self.create
        if self.create is None:
            raise self.error
        return self.create

    async def requeue_failed(self, article_id: str) -> bool:
        return self.requeued

    async def get_article(self, article_id: str) -> Article | None:
        return self.current

    async def get_result(self, article_id: str) -> ArticleResult | None:
        return self.stored

    async def aclose(self) -> None:
        self.closed += 1


async def test_a_database_refusal_of_the_text_is_422_and_logged() -> None:
    # covers: AC-9 (the StoreIntegrityError backstop in POST /articles)
    store = ScriptedStore(create=StoreIntegrityError("value too long", constraint="ck_articles_body"))
    async for client in _client(store):
        with capture_logs() as logs:
            response = await client.post("/articles", json={"body": BODY})
        assert response.status_code == 422
        assert response.json() == {"detail": "the database refused the article text"}
        refused = [e for e in logs if e["event"] == "api.article_refused"]
        assert [(e["error_type"], e["constraint"]) for e in refused] == [("StoreIntegrityError", "ck_articles_body")]


async def test_a_submit_whose_read_back_finds_nothing_is_500() -> None:
    # covers: AC-7 (articles are never deleted, so a missing read back is a bug, not a 404)
    async for client in _client(ScriptedStore(create=(article(), True), stored=None)):
        response = await client.post("/articles", json={"body": BODY})
        assert response.status_code == 500
        assert response.json() == {"detail": "internal error"}


@pytest.mark.parametrize("status", ["queued", "extracting", "verifying", "synthesising", "done"])
async def test_retry_of_an_article_that_is_not_failed_is_409_naming_its_status(status: ArticleStatus) -> None:
    # covers: AC-12
    async for client in _client(ScriptedStore(requeued=False, current=article(status))):
        response = await client.post(f"/articles/{AID}/retry")
        assert response.status_code == 409
        assert response.json() == {"detail": f"article {AID} is {status}, not failed"}


async def test_retry_whose_status_read_finds_nothing_is_404() -> None:
    # covers: AC-12
    async for client in _client(ScriptedStore(requeued=False, current=None)):
        response = await client.post(f"/articles/{AID}/retry")
        assert response.status_code == 404
        assert response.json() == {"detail": f"no article with id {AID}"}


async def test_retry_whose_read_back_finds_nothing_is_500() -> None:
    # covers: AC-12
    async for client in _client(ScriptedStore(requeued=True, stored=None)):
        response = await client.post(f"/articles/{AID}/retry")
        assert response.status_code == 500
        assert response.json() == {"detail": "internal error"}


async def test_a_successful_retry_returns_the_requeued_article() -> None:
    # covers: AC-12
    async for client in _client(ScriptedStore(requeued=True, stored=result(article("queued", attempts=0)))):
        response = await client.post(f"/articles/{AID}/retry")
        assert response.status_code == 202
        assert (response.json()["status"], response.json()["attempts"], response.json()["error"]) == ("queued", 0, None)


@pytest.mark.parametrize(
    ("error", "level", "status"),
    [(StoreUnavailable("connection refused at db:5432"), "warning", 503), (StoreError("disk full"), "error", 500)],
)
async def test_a_store_error_logs_its_type_and_message(error: StoreError, level: str, status: int) -> None:
    # covers: AC-17 (the message goes to the log, never to the response)
    async for client in _client(DownStore(error)):
        with capture_logs() as logs:
            response = await client.get(f"/articles/{AID}")
        assert response.status_code == status
        lines = [e for e in logs if e["event"] == "api.store_error"]
        assert [(e["log_level"], e["error_type"], e["error"]) for e in lines] == [
            (level, type(error).__name__, str(error))
        ]


async def test_the_lifespan_logs_api_started_and_closes_the_store() -> None:
    # covers: AC-15 (the lifespan also passes through both middlewares untouched)
    store = ScriptedStore()
    settings = Settings(_env_file=None, api=ApiConfig(host="127.0.0.1", port=8123))  # pyright: ignore[reportCallIssue]  -- real init args
    app = create_app(store=store, settings=settings)
    with capture_logs() as logs:
        async with app.router.lifespan_context(app):
            assert store.closed == 0
    assert store.closed == 1
    started = [e for e in logs if e["event"] == "api.started"]
    assert [(e["host"], e["port"]) for e in started] == [("127.0.0.1", 8123)]


def test_serve_runs_uvicorn_with_the_flags_and_closes_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-15 (flags override settings, uvicorn logs nothing of its own, the store is closed after)
    import uvicorn

    store = ScriptedStore()
    seen: list[uvicorn.Config] = []
    servers: list[uvicorn.Server] = []

    async def connect(settings: Settings) -> ScriptedStore:
        return store

    async def serve(self: uvicorn.Server) -> None:
        seen.append(self.config)
        servers.append(self)

    monkeypatch.setenv("FACTCHECK_DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("FACTCHECK_API__PORT", "9000")
    monkeypatch.setattr("factcheck.cli.PostgresStore.connect", connect)
    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    result_ = runner.invoke(cli_app, ["serve", "--host", "0.0.0.0", "--port", "8124"])
    assert result_.exit_code == 0, result_.output
    (config,) = seen
    assert (config.host, config.port, config.log_config, config.access_log, config.lifespan) == (
        "0.0.0.0",
        8124,
        None,
        False,
        "on",
    )
    assert store.closed == 1
    # spec 0014, AC-17: a graceful shutdown backstop, and the exit handler ends every open stream
    assert config.timeout_graceful_shutdown == 5
    web = config.app
    assert isinstance(web, FastAPI)
    servers[0].handle_exit(signal.SIGTERM, None)
    assert servers[0].should_exit
    assert stream_state(web).stop.is_set()


def test_serve_takes_host_and_port_from_settings_without_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-2, AC-15
    import uvicorn

    seen: list[uvicorn.Config] = []

    async def connect(settings: Settings) -> ScriptedStore:
        return ScriptedStore()

    async def serve(self: uvicorn.Server) -> None:
        seen.append(self.config)

    monkeypatch.setenv("FACTCHECK_DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("FACTCHECK_API__PORT", "9000")
    monkeypatch.setattr("factcheck.cli.PostgresStore.connect", connect)
    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    result_ = runner.invoke(cli_app, ["serve"])
    assert result_.exit_code == 0, result_.output
    assert [(c.host, c.port) for c in seen] == [("127.0.0.1", 9000)]
