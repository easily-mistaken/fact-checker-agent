"""The scope's "Done when" for the article API (spec 0010, AC-19), in one process on real Postgres.

Five articles go in concurrently through the API, two workers finish them, and a second submit of the
same five makes zero LLM calls.
"""

import asyncio

import httpx
import pytest
from worker_support import SENTENCES, fake_llm, worker_settings

from factcheck.api.app import create_app
from factcheck.db.store import PostgresStore
from factcheck.pipeline.extract import canonical_article_text
from factcheck.worker.loop import run_worker

pytestmark = pytest.mark.db

BODIES = [canonical_article_text("\n".join(SENTENCES) + f"\nArticle number {n}.") for n in range(5)]


async def test_five_concurrent_submits_finish_and_a_duplicate_costs_nothing(migrated: str, clean: None) -> None:
    # covers: AC-19, AC-16
    settings = worker_settings(migrated)
    store = await PostgresStore.connect(settings)
    fake = fake_llm()
    stop = asyncio.Event()  # never set: `once=True` returns when nothing is claimable

    async def run(worker_id: str) -> None:
        await run_worker(store=store, client=fake, settings=settings, stop=stop, once=True, worker_id=worker_id)

    try:
        app = create_app(store=store, settings=settings)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            submitted = await asyncio.gather(*(client.post("/articles", json={"body": b}) for b in BODIES))
            assert [r.status_code for r in submitted] == [202] * 5
            ids = [r.json()["id"] for r in submitted]
            assert len(set(ids)) == 5

            await asyncio.gather(run("api-test-a"), run("api-test-b"))

            for aid in ids:
                data = (await client.get(f"/articles/{aid}")).json()
                assert data["status"] == "done"
                assert data["report"] is not None
                assert [c["status"] for c in data["claims"]] == ["verified", "verified"]
                assert all(c["span_match"] == "exact" and c["span_start"] is not None for c in data["claims"])

            paid = len(fake.calls)
            again = await asyncio.gather(*(client.post("/articles", json={"body": b}) for b in BODIES))
            assert [r.status_code for r in again] == [200] * 5
            assert all(r.json()["created"] is False and r.json()["status"] == "done" for r in again)

            await run("api-test-c")
            assert len(fake.calls) == paid  # zero new LLM calls
    finally:
        await store.aclose()
