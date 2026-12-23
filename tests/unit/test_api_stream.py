"""The event stream, offline (spec 0014, AC-2, AC-11 to AC-19): a stub store serves events, no database.

Streams are read through `sse_support.open_stream`, which calls the app directly, so a test can read
event by event and drop the connection partway.
"""

import asyncio
import time
from collections.abc import Iterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest
import structlog
from api_support import (
    AID,
    BODY,
    NOW,
    DownStore,
    article,
    extraction,
    failed,
    report,
    result,
    verified,
)
from fastapi import FastAPI
from pydantic import ValidationError
from starlette.types import Message, Receive, Scope, Send
from structlog.testing import capture_logs
from structlog.typing import EventDict

from factcheck.api.app import STREAM_RETRY_MS, create_app, stop_streams, stream_state
from factcheck.api.schemas import ClaimOut, article_resource, claim_out, event_out
from factcheck.api.streams import ClientGoneMiddleware
from factcheck.config import ApiConfig, Settings
from factcheck.models import (
    Article,
    ArticleEvent,
    ArticleResult,
    ArticleStatus,
    ClaimsExtracted,
    ClaimTallied,
    EventData,
    ReportSaved,
    StatusChanged,
)
from factcheck.store import StoreError, StoreUnavailable
from sse_support import SseMessage, open_stream

PATH = f"/articles/{AID}/events"
EXT = extraction(2)
C0, C1 = EXT.claims


def status_data(status: ArticleStatus, attempts: int = 1) -> StatusChanged:
    if status == "failed":
        return StatusChanged(
            status="failed", attempts=attempts, available_at=NOW, error_type="LLMTimeout", error="timed out"
        )
    return StatusChanged(status=status, attempts=attempts, available_at=NOW + timedelta(seconds=30))


def extracted() -> ClaimsExtracted:
    return ClaimsExtracted(flags=[], duplicates_dropped=1, invalid_dropped=0, claims=EXT.claims)


def event(seq: int, data: EventData) -> ArticleEvent:
    return ArticleEvent(article_id=AID, seq=seq, data=data, created_at=NOW)


def full_log() -> list[ArticleEvent]:
    """A finished article: queued, extracting, the claims, verifying, two verdicts, synthesising, report, done."""
    rep = report(2)
    data: list[EventData] = [
        status_data("queued", 0),
        status_data("extracting"),
        extracted(),
        status_data("verifying"),
        ClaimTallied.of(C0, verified(C0)),
        ClaimTallied.of(C1, verified(C1)),
        status_data("synthesising"),
        ReportSaved(summary=rep.summary, commentary=rep.commentary, source=rep.source, totals=rep.totals),
        status_data("done"),
    ]
    return [event(i + 1, d) for i, d in enumerate(data)]


def done_result(event_seq: int = 9) -> ArticleResult:
    return result(article("done", event_seq=event_seq), EXT, [verified(C0), verified(C1)], report(2))


class EventStore(DownStore):
    """Serves one article, its stored result, and an event list a test may grow while a stream is open."""

    def __init__(self, row: Article, stored: ArticleResult | None = None, events: Sequence[ArticleEvent] = ()) -> None:
        super().__init__(StoreError("not scripted"))
        self.row = row
        self.stored = stored
        self.events = list(events)
        self.errors: list[Exception] = []
        """Raised by the next polls, one each, before the events are served again."""
        self.always: Exception | None = None
        self.hang = False
        self.polls = 0
        self.polled = asyncio.Event()
        self.reads: list[str] = []

    async def get_article(self, article_id: str) -> Article | None:
        self.reads.append("get_article")
        return self.row if article_id == AID else None

    async def get_result(self, article_id: str) -> ArticleResult | None:
        self.reads.append("get_result")
        return self.stored if article_id == AID else None

    async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
        self.polls += 1
        self.polled.set()
        if self.hang:
            await asyncio.Event().wait()
        if self.always is not None:
            raise self.always
        if self.errors:
            raise self.errors.pop(0)
        return [e for e in self.events if e.seq > after_seq][:limit]


def settings(**api: Any) -> Settings:
    api.setdefault("stream_poll_s", 0.01)
    return Settings(_env_file=None, api=ApiConfig(**api))  # pyright: ignore[reportCallIssue] (a real init argument)


def app_for(store: DownStore, **api: Any) -> FastAPI:
    return create_app(store=store, settings=settings(**api))


def kinds(messages: Sequence[SseMessage]) -> list[str | None]:
    return [m.event for m in messages]


def lines(logs: list[EventDict], name: str) -> list[EventDict]:
    return [e for e in logs if e["event"] == name]


@pytest.fixture
def logs() -> Iterator[list[EventDict]]:
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as captured:
        yield captured


# The pure mapping (AC-12)


def test_status_events_map_like_the_resource() -> None:
    queued = event_out(event(1, status_data("queued", 2)))
    assert queued.model_dump() == {
        "status": "queued",
        "attempts": 2,
        "next_attempt_at": NOW + timedelta(seconds=30),
        "error": None,
    }
    gone = event_out(event(2, status_data("failed")))
    assert gone.model_dump() == {
        "status": "failed",
        "attempts": 1,
        "next_attempt_at": None,
        "error": {"type": "LLMTimeout", "message": "timed out"},
    }
    running = event_out(event(3, status_data("verifying")))
    assert running.model_dump()["next_attempt_at"] is None


def test_an_extraction_event_lists_every_claim_pending() -> None:
    out = event_out(event(1, extracted())).model_dump()
    assert out["extraction"] == {"flags": [], "duplicates_dropped": 1, "invalid_dropped": 0}
    assert [(c["id"], c["status"], c["votes"]) for c in out["claims"]] == [
        (C0.id, "pending", None),
        (C1.id, "pending", None),
    ]


@pytest.mark.parametrize("tally", [verified(C0), failed(C0)], ids=["verified", "failed"])
def test_a_claim_event_is_the_same_claim_out_as_the_snapshot(tally: Any) -> None:
    out = event_out(event(1, ClaimTallied.of(C0, tally)))
    assert isinstance(out, ClaimOut)
    assert out == claim_out(C0, tally)
    snapshot = article_resource(result(article("verifying"), EXT, [tally]))
    assert snapshot.claims is not None
    assert snapshot.claims[0] == out


def test_a_report_event_is_the_report_out() -> None:
    rep = report(2)
    out = event_out(
        event(1, ReportSaved(summary=rep.summary, commentary=rep.commentary, source="llm", totals=rep.totals))
    )
    assert out == article_resource(done_result()).report


# Start: snapshot, resume, refusals (AC-11 to AC-13)


async def test_a_new_stream_starts_with_the_snapshot_then_newer_events_then_end() -> None:
    events = full_log()
    store = EventStore(article("extracting", event_seq=2), result(article("extracting", event_seq=2)), events)
    stream = await open_stream(app_for(store), PATH)
    assert stream.status == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    messages = await stream.rest()
    first = messages[0]
    assert (first.event, first.id, first.retry) == ("snapshot", "2", STREAM_RETRY_MS)
    assert first.data == article_resource(result(article("extracting", event_seq=2))).model_dump(mode="json")
    assert [m.id for m in messages[1:-1]] == [str(n) for n in range(3, 10)]
    assert all(m.retry is None for m in messages[1:])
    assert kinds(messages[1:]) == ["extraction", "status", "claim", "claim", "status", "report", "status", "end"]
    end = messages[-1]
    assert (end.id, end.data) == (None, {"status": "done"})
    assert store.reads == ["get_result"]


async def test_a_finished_article_gets_its_snapshot_then_end_at_once() -> None:
    store = EventStore(article("done", event_seq=9), done_result(), full_log())
    messages = await (await open_stream(app_for(store), PATH)).rest()
    assert kinds(messages) == ["snapshot", "end"]
    assert messages[0].id == "9"


async def test_a_resume_sends_no_snapshot_and_exactly_the_newer_events() -> None:
    store = EventStore(article("done", event_seq=9), done_result(), full_log())
    messages = await (await open_stream(app_for(store), PATH, {"Last-Event-ID": "6"})).rest()
    assert [(m.event, m.id) for m in messages] == [("status", "7"), ("report", "8"), ("status", "9"), ("end", None)]
    assert messages[0].retry == STREAM_RETRY_MS
    assert all(m.retry is None for m in messages[1:])
    assert store.reads == ["get_article"], "a resume reads the article, not the whole result"


async def test_a_resume_with_nothing_newer_sends_end_carrying_retry() -> None:
    store = EventStore(article("done", event_seq=9), done_result(), full_log())
    messages = await (await open_stream(app_for(store), PATH, {"Last-Event-ID": "9"})).rest()
    assert [(m.event, m.retry) for m in messages] == [("end", STREAM_RETRY_MS)]


@pytest.mark.parametrize("value", ["", "abc", "-1", "1.0", " 3", "12345678901", "10"])
async def test_an_unusable_last_event_id_falls_back_to_the_snapshot(value: str) -> None:
    store = EventStore(article("done", event_seq=9), done_result(), full_log())
    stream = await open_stream(app_for(store), PATH, {"Last-Event-ID": value})
    assert stream.status == 200
    assert kinds(await stream.rest()) == ["snapshot", "end"]


async def test_a_malformed_id_is_404_with_no_query_and_no_slot() -> None:
    app = app_for(DownStore(StoreError("never called")))
    stream = await open_stream(app, "/articles/not-an-id/events")
    assert stream.status == 404
    assert (await stream.body())["detail"] == "no article with id not-an-id"
    await stream.finished()
    assert stream_state(app).open == 0


async def test_an_unknown_article_is_404_before_the_stream_starts() -> None:
    app = app_for(EventStore(article("done")))
    stream = await open_stream(app, f"/articles/{'0' * 64}/events")
    assert stream.status == 404
    await stream.finished()
    assert stream_state(app).open == 0


async def test_a_store_failure_at_start_is_503() -> None:
    app = app_for(DownStore(StoreUnavailable("connection refused")))
    stream = await open_stream(app, PATH)
    assert stream.status == 503
    assert stream.headers["retry-after"] == "5"
    assert await stream.body() == {"detail": "database unavailable"}
    await stream.finished()
    assert stream_state(app).open == 0


# The poll loop (AC-14, AC-15)


async def test_events_that_land_while_open_stream_in_order_and_end_on_done() -> None:
    events = full_log()
    store = EventStore(article("queued", event_seq=1), result(article("queued", event_seq=1)), events[:1])
    stream = await open_stream(app_for(store), PATH)
    assert (await stream.next()) is not None
    for e in events[1:]:
        store.events.append(e)
        message = await stream.next()
        assert message is not None
        assert message.id == str(e.seq)
    assert kinds(await stream.rest()) == ["end"]


async def test_a_full_batch_is_followed_by_the_next_call_at_once() -> None:
    many = (
        [event(1, status_data("queued", 0))]
        + [event(n, ClaimTallied.of(C0, failed(C0))) for n in range(2, 251)]
        + [event(251, status_data("failed"))]
    )
    store = EventStore(article("failed", event_seq=0), result(article("failed", event_seq=0)), many)
    started = time.monotonic()
    messages = await (await open_stream(app_for(store, stream_poll_s=5, stream_outage_s=30), PATH)).rest()
    assert time.monotonic() - started < 2, "no poll wait between full batches"
    assert [m.id for m in messages[1:-1]] == [str(n) for n in range(1, 252)]
    assert messages[-1].data == {"status": "failed"}


async def test_a_resumed_failed_article_whose_retry_lands_after_the_start_read_does_not_end() -> None:
    # covers: AC-20 (the unit case): the start read says failed, the first poll brings queued
    store = EventStore(article("failed", event_seq=3), None, [event(4, status_data("queued", 0))])
    stream = await open_stream(app_for(store), PATH, {"Last-Event-ID": "3"})
    message = await stream.next()
    assert message is not None
    assert (message.event, message.id, message.data["status"]) == ("status", "4", "queued")
    with pytest.raises(TimeoutError):
        await stream.next(timeout_s=0.2)
    await stream.close()


async def test_the_lifetime_cap_closes_with_no_end(logs: list[EventDict]) -> None:
    app = app_for(EventStore(article("verifying", event_seq=0), result(article("verifying"))), stream_max_s=0.2)
    stream = await open_stream(app, PATH)
    assert kinds(await stream.rest()) == ["snapshot"]
    await stream.finished()
    assert stream_state(app).open == 0
    assert lines(logs, "api.stream_closed")[0]["reason"] == "lifetime"


async def test_the_lifetime_cap_is_checked_between_full_batches() -> None:
    many = [event(n, status_data("queued", 0)) for n in range(1, 1001)]

    class Slow(EventStore):
        async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
            await asyncio.sleep(0.05)
            return await super().events_after(article_id, after_seq, limit=limit)

    app = app_for(Slow(article("queued"), result(article("queued")), many), stream_max_s=0.12, stream_poll_s=0.1)
    messages = await (await open_stream(app, PATH)).rest()
    assert 1 < len(messages) < 1001, "closed partway through the backlog, with no end"
    assert messages[-1].event == "status"


# Store failures (AC-16)


async def test_a_store_blip_is_invisible(logs: list[EventDict]) -> None:
    store = EventStore(
        article("done", event_seq=0),
        result(article("done", event_seq=0), EXT, [verified(C0), verified(C1)], report(2)),
        full_log(),
    )
    store.errors = [StoreUnavailable("blip"), StoreUnavailable("blip")]
    messages = await (await open_stream(app_for(store), PATH)).rest()
    assert [m.id for m in messages[1:-1]] == [str(n) for n in range(1, 10)]
    assert messages[-1].event == "end"
    assert [e["error_type"] for e in lines(logs, "api.stream_store_error")] == ["StoreUnavailable"] * 2


async def test_an_outage_closes_the_stream_with_no_end(logs: list[EventDict]) -> None:
    store = EventStore(article("verifying"), result(article("verifying")))
    store.always = StoreUnavailable("down")
    app = app_for(store, stream_outage_s=0.1)
    stream = await open_stream(app, PATH)
    assert kinds(await stream.rest()) == ["snapshot"]
    await stream.finished()
    assert stream_state(app).open == 0
    assert lines(logs, "api.stream_closed")[0]["reason"] == "outage"


async def test_a_bug_while_polling_is_logged_and_closes_the_stream(logs: list[EventDict]) -> None:
    store = EventStore(article("verifying"), result(article("verifying")))
    store.always = RuntimeError("a bug")
    app = app_for(store)
    stream = await open_stream(app, PATH)
    assert kinds(await stream.rest()) == ["snapshot"]
    await stream.finished()
    assert stream_state(app).open == 0
    (failure,) = lines(logs, "api.stream_failed")
    assert failure["exc_info"] is True
    assert lines(logs, "api.stream_closed")[0]["reason"] == "error"


# Shutdown (AC-17)


async def test_stop_streams_ends_an_open_stream_within_a_second(logs: list[EventDict]) -> None:
    app = app_for(EventStore(article("verifying"), result(article("verifying"))), stream_poll_s=5, stream_outage_s=30)
    stream = await open_stream(app, PATH)
    assert (await stream.next()) is not None
    started = time.monotonic()
    stop_streams(app)
    assert await stream.rest(timeout_s=1) == []
    assert time.monotonic() - started < 1
    await stream.finished()
    assert stream_state(app).open == 0
    assert lines(logs, "api.stream_closed")[0]["reason"] == "shutdown"


async def test_stop_streams_cuts_a_stuck_store_call_short() -> None:
    store = EventStore(article("verifying"), result(article("verifying")))
    store.hang = True
    app = app_for(store)
    stream = await open_stream(app, PATH)
    assert (await stream.next()) is not None
    await asyncio.wait_for(store.polled.wait(), timeout=1)
    stop_streams(app)
    assert await stream.rest(timeout_s=1) == []
    await stream.finished(timeout_s=1)
    assert stream_state(app).open == 0


async def test_a_stream_opened_after_the_stop_ends_on_its_first_tick() -> None:
    app = app_for(EventStore(article("verifying"), result(article("verifying"))))
    stop_streams(app)
    messages = await (await open_stream(app, PATH)).rest(timeout_s=1)
    assert kinds(messages) == ["snapshot"]


async def test_stop_streams_uses_the_recorded_loop() -> None:
    app = app_for(EventStore(article("verifying")))
    state = stream_state(app)
    state.loop = asyncio.get_running_loop()
    stop_streams(app)
    assert not state.stop.is_set(), "scheduled on the loop, not set from this frame"
    await asyncio.sleep(0)
    assert state.stop.is_set()


# The slot cap and the open count (AC-18)


async def test_a_client_that_leaves_frees_its_slot(logs: list[EventDict]) -> None:
    app = app_for(EventStore(article("verifying"), result(article("verifying"))))
    stream = await open_stream(app, PATH)
    assert (await stream.next()) is not None
    assert stream_state(app).open == 1
    await stream.close()
    assert stream_state(app).open == 0
    assert lines(logs, "api.stream_closed")[0]["reason"] == "client_gone"


async def test_the_end_frees_its_slot() -> None:
    app = app_for(EventStore(article("done", event_seq=9), done_result(), full_log()))
    stream = await open_stream(app, PATH)
    await stream.rest()
    await stream.finished()
    assert stream_state(app).open == 0


async def test_past_max_streams_a_connect_is_503_until_one_closes(logs: list[EventDict]) -> None:
    app = app_for(EventStore(article("verifying"), result(article("verifying"))), max_streams=2)
    first, second = await open_stream(app, PATH), await open_stream(app, PATH)
    assert (first.status, second.status) == (200, 200)
    third = await open_stream(app, PATH)
    assert third.status == 503
    assert third.headers["retry-after"] == "5"
    assert await third.body() == {"detail": "too many open streams"}
    assert len(lines(logs, "api.stream_refused")) == 1
    await first.close()
    fourth = await open_stream(app, PATH)
    assert fourth.status == 200
    for s in (second, fourth):
        await s.close()
    assert stream_state(app).open == 0


# Logs (AC-19)


async def test_the_stream_logs_open_and_close_with_no_event_data(logs: list[EventDict]) -> None:
    store = EventStore(article("done", event_seq=9), done_result(), full_log())
    stream = await open_stream(app_for(store), PATH, {"Last-Event-ID": "4"})
    await stream.rest()
    await stream.finished()
    (opened,) = lines(logs, "api.stream_opened")
    assert (opened["resumed"], opened["after_seq"], opened["article_id"]) == (True, 4, AID)
    (closed,) = lines(logs, "api.stream_closed")
    assert (closed["reason"], closed["events_sent"], closed["article_id"]) == ("end", 6, AID)
    assert isinstance(closed["duration_ms"], int)
    (request,) = lines(logs, "api.request")
    assert (request["route"], request["status_code"]) == ("/articles/{article_id}/events", 200)
    text = repr(logs)
    for secret in (BODY, C0.text, C1.text, "Reason 0.", report(2).summary):
        assert secret not in text


# Settings (AC-2)


def test_the_stream_settings_have_their_defaults() -> None:
    api = ApiConfig()
    assert (api.stream_poll_s, api.stream_max_s, api.stream_outage_s, api.max_streams) == (0.5, 600, 30, 100)


@pytest.mark.parametrize(
    "fields",
    [
        {"stream_poll_s": 1, "stream_max_s": 1},
        {"stream_poll_s": 2, "stream_outage_s": 1},
        {"stream_poll_s": 11},
        {"max_streams": 0},
        {"stream_max_s": 86401},
    ],
)
def test_bad_stream_settings_are_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ApiConfig(**fields)


def test_the_poll_validator_names_the_env_vars() -> None:
    with pytest.raises(ValidationError, match=r"FACTCHECK_API__STREAM_POLL_S.*FACTCHECK_API__STREAM_MAX_S"):
        ApiConfig(stream_poll_s=5, stream_max_s=4)


# A client that leaves mid message (api/streams.py)


def broken_app(*, disconnect_first: bool, error: Exception) -> Any:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if disconnect_first:
            await receive()
        raise BaseExceptionGroup("unhandled errors in a TaskGroup", [error])

    return app


async def _call(app: Any) -> None:
    messages: list[Message] = [{"type": "http.disconnect"}]

    async def receive() -> Message:
        return messages[0]

    async def send(message: Message) -> None:
        return None

    await ClientGoneMiddleware(app)({"type": "http"}, receive, send)


async def test_a_broken_stream_after_the_client_left_ends_quietly() -> None:
    await _call(broken_app(disconnect_first=True, error=anyio.BrokenResourceError()))


async def test_a_broken_stream_before_any_disconnect_is_raised() -> None:
    with pytest.raises(BaseExceptionGroup):
        await _call(broken_app(disconnect_first=False, error=anyio.BrokenResourceError()))


async def test_any_other_error_after_the_client_left_is_raised() -> None:
    with pytest.raises(BaseExceptionGroup):
        await _call(broken_app(disconnect_first=True, error=RuntimeError("a bug")))


def test_a_non_http_scope_passes_through_untouched() -> None:
    async def lifespan_app(scope: Scope, receive: Receive, send: Send) -> None:
        raise BaseExceptionGroup("startup failed", [anyio.BrokenResourceError()])

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        return None

    with pytest.raises(BaseExceptionGroup):
        asyncio.run(ClientGoneMiddleware(lifespan_app)({"type": "lifespan"}, receive, send))


# Which close wins when several are due in one tick (AC-14)


class StopsDuringPoll(EventStore):
    """Sets the app's stop event inside `events_after`, after an optional wait, then answers."""

    app: FastAPI | None = None
    wait_s = 0.0

    async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
        if self.wait_s:
            await asyncio.sleep(self.wait_s)
        assert self.app is not None
        stop_streams(self.app)
        return [e for e in self.events if e.seq > after_seq][:limit]


async def test_end_wins_over_a_stop_that_lands_in_the_same_tick(logs: list[EventDict]) -> None:
    # covers: AC-14 (end, then the stop event, then the lifetime cap)
    store = StopsDuringPoll(article("done", event_seq=9), done_result(), full_log())
    app = app_for(store)
    store.app = app
    messages = await (await open_stream(app, PATH)).rest()
    assert kinds(messages) == ["snapshot", "end"]
    assert lines(logs, "api.stream_closed")[0]["reason"] == "end"


async def test_the_stop_wins_over_a_lifetime_cap_due_in_the_same_tick(logs: list[EventDict]) -> None:
    # covers: AC-14 (the poll outlives the 0.02 s lifetime and sets the stop: shutdown, not lifetime)
    store = StopsDuringPoll(article("verifying"), result(article("verifying")))
    store.wait_s = 0.05
    app = app_for(store, stream_poll_s=0.01, stream_max_s=0.02)
    store.app = app
    messages = await (await open_stream(app, PATH)).rest()
    assert kinds(messages) == ["snapshot"]
    assert lines(logs, "api.stream_closed")[0]["reason"] == "shutdown"


# The outage timer (AC-16)


class Flaky(EventStore):
    """Follows a script of poll outcomes ("fail" raises, "ok" answers nothing new), then serves its events."""

    def __init__(self, script: Sequence[str], *args: Any) -> None:
        super().__init__(*args)
        self.script = list(script)

    async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
        if self.script:
            if self.script.pop(0) == "fail":
                raise StoreUnavailable("blip")
            return []
        return await super().events_after(article_id, after_seq, limit=limit)


async def test_a_successful_poll_resets_the_outage_timer(logs: list[EventDict]) -> None:
    # covers: AC-16 (four bursts of failures add up past stream_outage_s, but none lasts that long alone)
    script = (["fail"] * 4 + ["ok"]) * 4
    store = Flaky(script, article("verifying", event_seq=0), result(article("verifying", event_seq=0)), full_log())
    app = app_for(store, stream_poll_s=0.02, stream_outage_s=0.2)
    messages = await (await open_stream(app, PATH)).rest()
    assert messages[-1].event == "end"
    assert [m.id for m in messages[1:-1]] == [str(n) for n in range(1, 10)]
    assert len(lines(logs, "api.stream_store_error")) == 16
    assert lines(logs, "api.stream_closed")[0]["reason"] == "end"


# The settings reach the app from the environment and are documented (AC-2)

STREAM_SETTINGS = {
    "STREAM_POLL_S": "stream_poll_s",
    "STREAM_MAX_S": "stream_max_s",
    "STREAM_OUTAGE_S": "stream_outage_s",
    "MAX_STREAMS": "max_streams",
}


def test_the_stream_settings_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for env, value in zip(STREAM_SETTINGS, ("0.25", "120", "15", "7"), strict=True):
        monkeypatch.setenv(f"FACTCHECK_API__{env}", value)
    api = Settings(_env_file=None).api  # pyright: ignore[reportCallIssue] (a real init argument)
    assert (api.stream_poll_s, api.stream_max_s, api.stream_outage_s, api.max_streams) == (0.25, 120, 15, 7)


@pytest.mark.parametrize("env", sorted(STREAM_SETTINGS))
def test_env_example_lists_each_stream_setting_commented_with_its_default(env: str) -> None:
    lines_ = Path(".env.example").read_text().splitlines()
    (i,) = [n for n, line in enumerate(lines_) if line.startswith(f"# FACTCHECK_API__{env}=")]
    shown = lines_[i].split("=", 1)[1]
    assert float(shown) == getattr(ApiConfig(), STREAM_SETTINGS[env])
    assert lines_[i - 1].startswith("# "), "a one line comment above it"
    assert "=" not in lines_[i - 1], "the line above is a comment, not another setting"
