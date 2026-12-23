"""The scope's "Done when" for the live verdict stream (spec 0014, AC-20), in one process on real Postgres.

A client sees every status change and verdict in order, and a client that drops partway and reconnects
with `Last-Event-ID` catches up with no event missed or doubled.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import pytest
from worker_support import SENTENCES, fake_llm, worker_settings

from factcheck.api.app import create_app
from factcheck.config import ApiConfig, QueueConfig, Settings
from factcheck.db.store import PostgresStore
from factcheck.llm.client import LLMTimeout
from factcheck.llm.fake import FakeLLMClient
from factcheck.pipeline.extract import canonical_article_text
from factcheck.worker.loop import run_worker
from sse_support import SseMessage, open_stream

pytestmark = pytest.mark.db

ARTICLE_TEXT = canonical_article_text("\n".join(SENTENCES) + "\n")


def fold(snapshot: dict[str, Any], deltas: Sequence[SseMessage]) -> dict[str, Any]:
    """Apply the stream's deltas to its snapshot, the way a client would."""
    state = dict(snapshot)
    for message in deltas:
        data = message.data
        match message.event:
            case "status":
                state |= {k: data[k] for k in ("status", "attempts", "next_attempt_at", "error")}
            case "extraction":
                state |= {"extraction": data["extraction"], "claims": data["claims"]}
            case "claim":
                claims: list[dict[str, Any]] = state["claims"]
                state["claims"] = [data if c["id"] == data["id"] else c for c in claims]
            case "report":
                state["report"] = data
            case _:
                pass
    return state


async def stream_settings(url: str, **queue: Any) -> tuple[Settings, PostgresStore]:
    q = QueueConfig(lease_s=60, heartbeat_s=20, poll_interval_s=0.01, **queue)
    settings = worker_settings(url, api=ApiConfig(stream_poll_s=0.05), queue=q)
    return settings, await PostgresStore.connect(settings)


@pytest.fixture
async def http(migrated: str, clean: None) -> AsyncIterator[tuple[Settings, PostgresStore]]:
    settings, store = await stream_settings(migrated)
    try:
        yield settings, store
    finally:
        await store.aclose()


async def work_once(store: PostgresStore, client: FakeLLMClient, settings: Settings) -> None:
    stop = asyncio.Event()  # never set: `once=True` returns when nothing is claimable
    await run_worker(store=store, client=client, settings=settings, stop=stop, once=True, worker_id="stream-test")


async def test_a_dropped_client_resumes_with_no_event_missed_or_doubled(
    http: tuple[Settings, PostgresStore],
) -> None:
    # covers: AC-20, AC-12, AC-13, AC-14
    settings, store = http
    app = create_app(store=store, settings=settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        aid = (await client.post("/articles", json={"body": ARTICLE_TEXT})).json()["id"]
        path = f"/articles/{aid}/events"
        first = await open_stream(app, path)
        snapshot = await first.next()
        assert snapshot is not None
        assert snapshot.event == "snapshot"
        worker = asyncio.create_task(work_once(store, fake_llm(), settings))
        before: list[SseMessage] = []
        while not before or before[-1].event != "claim":
            message = await first.next()
            assert message is not None, "the stream ended before the first verdict"
            before.append(message)
        await first.close()
        assert before[-1].id is not None

        second = await open_stream(app, path, {"Last-Event-ID": before[-1].id})
        after = await second.rest()
        await worker
        final = (await client.get(f"/articles/{aid}")).json()

    assert after[0].event != "snapshot", "a resume sends no snapshot"
    assert after[-1].event == "end"
    assert after[-1].data == {"status": "done"}
    deltas = before + after[:-1]
    ids = [int(m.id) for m in [snapshot, *deltas] if m.id is not None]
    stored = await store.get_article(aid)
    assert stored is not None
    assert ids == list(range(int(snapshot.id or 0), stored.event_seq + 1)), "every seq once, in order"
    statuses = [snapshot.data["status"]] + [m.data["status"] for m in deltas if m.event == "status"]
    assert statuses == ["queued", "extracting", "verifying", "synthesising", "done"]
    folded = fold(snapshot.data, deltas)
    for key in ("status", "claims", "report"):
        assert folded[key] == final[key], key


async def test_a_failed_then_retried_article_streams_end_then_a_fresh_stream(migrated: str, clean: None) -> None:
    # covers: AC-20 (the retry case), AC-14
    settings, store = await stream_settings(migrated, max_attempts=1)
    try:
        app = create_app(store=store, settings=settings)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            aid = (await client.post("/articles", json={"body": ARTICLE_TEXT})).json()["id"]
            path = f"/articles/{aid}/events"
            first = await open_stream(app, path)
            await work_once(store, fake_llm(extract=LLMTimeout("slow")), settings)
            failed = await first.rest()
            assert [(m.event, m.data.get("status")) for m in failed] == [
                ("snapshot", "queued"),
                ("status", "extracting"),
                ("status", "failed"),
                ("end", "failed"),
            ]
            assert failed[2].data["error"]["type"] == "LLMTimeout"

            assert (await client.post(f"/articles/{aid}/retry")).status_code == 202
            second = await open_stream(app, path)
            opened = await second.next()
            assert opened is not None
            assert (opened.event, opened.data["status"]) == ("snapshot", "queued")
            await work_once(store, fake_llm(), settings)
            rest = await second.rest()
        statuses = [m.data["status"] for m in rest if m.event in ("status", "end")]
        assert statuses == ["extracting", "verifying", "synthesising", "done", "done"]
        assert rest[-1].event == "end"
    finally:
        await store.aclose()
