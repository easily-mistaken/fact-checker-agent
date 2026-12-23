"""The HTTP API on real Postgres (spec 0010): submit, duplicates, retry, progress, size cap, and logs.

Requests go through `httpx.ASGITransport`, which runs no lifespan, so the `store` fixture closes the store.
"""

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
import structlog
from db_support import BODY, K, body, claim, extraction, ok_vote, store_settings, tallied
from structlog.testing import capture_logs

from factcheck.api.app import create_app
from factcheck.config import Settings
from factcheck.db.store import PostgresStore
from factcheck.pipeline.extract import article_id_for

pytestmark = pytest.mark.db


@pytest.fixture
def settings(migrated: str) -> Settings:
    return store_settings(migrated)


@pytest.fixture
async def client(store: PostgresStore, settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(store=store, settings=settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_a_new_article_is_202_with_location_and_queued(client: httpx.AsyncClient) -> None:
    # covers: AC-7
    response = await client.post("/articles", json={"body": BODY})
    aid = article_id_for(BODY)
    assert response.status_code == 202
    assert response.headers["location"] == f"/articles/{aid}"
    data = response.json()
    assert (data["id"], data["created"], data["status"], data["k"], data["attempts"]) == (aid, True, "queued", K, 0)
    assert (data["claims"], data["totals"], data["extraction"], data["report"]) == (None, None, None, None)
    assert data["next_attempt_at"] is not None
    assert data["error"] is None
    assert data["body"] == BODY
    read = await client.get(f"/articles/{aid}")
    assert read.status_code == 200
    assert read.json() == {k: v for k, v in data.items() if k != "created"}


async def test_the_same_text_again_is_200_and_changes_nothing(client: httpx.AsyncClient) -> None:
    # covers: AC-7, AC-8
    first = (await client.post("/articles", json={"body": BODY})).json()
    again = await client.post("/articles", json={"body": "  " + BODY.replace("\n", "\r\n") + "\n\n"})
    assert again.status_code == 200
    assert again.headers["location"] == f"/articles/{first['id']}"
    data = again.json()
    assert (data["id"], data["created"]) == (first["id"], False)
    assert (data["updated_at"], data["attempts"], data["status"]) == (first["updated_at"], 0, "queued")


async def test_racing_duplicates_give_one_202_and_one_200(client: httpx.AsyncClient) -> None:
    # covers: AC-8
    responses = await asyncio.gather(*(client.post("/articles", json={"body": BODY}) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 202]
    assert len({r.json()["id"] for r in responses}) == 1


async def test_an_existing_article_keeps_its_own_k(store: PostgresStore, client: httpx.AsyncClient) -> None:
    # covers: AC-8
    await store.create_article(BODY, k=5)
    data = (await client.post("/articles", json={"body": BODY})).json()
    assert (data["created"], data["k"]) == (False, 5)


async def test_a_failed_article_comes_back_failed_and_is_not_requeued(
    store: PostgresStore, client: httpx.AsyncClient
) -> None:
    # covers: AC-8, AC-4
    lease = await claim(store, BODY)
    await store.mark_failed(lease.article.id, lease_token=lease.token, error_type="LLMTimeout", error="slow")
    response = await client.post("/articles", json={"body": BODY})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "failed"
    assert data["error"] == {"type": "LLMTimeout", "message": "slow"}
    stored = await store.get_article(lease.article.id)
    assert stored is not None
    assert stored.status == "failed"


async def test_retry_requeues_a_failed_article_once(store: PostgresStore, client: httpx.AsyncClient) -> None:
    # covers: AC-12
    lease = await claim(store, BODY)
    aid = lease.article.id
    await store.mark_failed(aid, lease_token=lease.token, error_type="LLMTimeout", error="slow")
    first = await client.post(f"/articles/{aid}/retry")
    assert first.status_code == 202
    data = first.json()
    assert (data["status"], data["attempts"], data["error"]) == ("queued", 0, None)
    second = await client.post(f"/articles/{aid}/retry")
    assert second.status_code == 409
    assert second.json() == {"detail": f"article {aid} is queued, not failed"}


async def test_racing_retries_give_one_202_and_one_409(store: PostgresStore, client: httpx.AsyncClient) -> None:
    # covers: AC-12
    lease = await claim(store, BODY)
    await store.mark_failed(lease.article.id, lease_token=lease.token, error_type="LLMTimeout", error="slow")
    responses = await asyncio.gather(*(client.post(f"/articles/{lease.article.id}/retry") for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [202, 409]


async def test_retry_of_an_unknown_article_is_404(client: httpx.AsyncClient) -> None:
    # covers: AC-12
    aid = article_id_for("never stored")
    response = await client.post(f"/articles/{aid}/retry")
    assert response.status_code == 404
    assert response.json() == {"detail": f"no article with id {aid}"}
    assert (await client.get(f"/articles/{aid}")).status_code == 404


async def test_partial_progress_shows_verified_and_pending_claims(
    store: PostgresStore, client: httpx.AsyncClient
) -> None:
    # covers: AC-4, AC-5, AC-11
    lease = await claim(store, BODY)
    aid, token = lease.article.id, lease.token
    await store.transition(aid, "extracting", lease_token=token)
    ext = extraction(BODY, n_claims=2)
    await store.save_extraction(ext)
    await store.transition(aid, "verifying", lease_token=token)
    first = ext.claims[0]
    votes = [ok_vote(first.id, i) for i in range(K)]
    for vote in votes:
        await store.save_vote(vote)
    await store.save_claim_tally(tallied(first.id, votes))

    data = (await client.get(f"/articles/{aid}")).json()
    assert data["status"] == "verifying"
    assert [c["status"] for c in data["claims"]] == ["verified", "pending"]
    assert data["totals"] == {"supported": 1, "refuted": 0, "unverifiable": 0, "failed": 0, "pending": 1}
    assert len(data["claims"][0]["votes"]) == K
    assert data["claims"][1]["votes"] is None
    assert "lease_owner" not in data
    assert "test-worker" not in str(data)


async def test_an_extraction_with_no_claims_shows_an_empty_list(
    store: PostgresStore, client: httpx.AsyncClient
) -> None:
    # covers: AC-4
    lease = await claim(store, BODY)
    await store.transition(lease.article.id, "extracting", lease_token=lease.token)
    await store.save_extraction(extraction(BODY, n_claims=0))
    data = (await client.get(f"/articles/{lease.article.id}")).json()
    assert data["claims"] == []
    assert data["extraction"]["flags"] == ["no_claims"]


async def test_health_is_200_when_the_database_answers(client: httpx.AsyncClient, settings: Settings) -> None:
    # covers: AC-13, AC-3; spec 0015 AC-1 added the article limit
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "max_article_chars": settings.extract.max_article_chars}


async def test_a_body_over_the_cap_is_413(client: httpx.AsyncClient, settings: Settings) -> None:
    # covers: AC-10 (by Content-Length)
    payload = b'{"body": "' + b"x" * (12 * settings.extract.max_article_chars + 4096) + b'"}'
    response = await client.post("/articles", content=payload, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert (await client.get(f"/articles/{article_id_for('x')}")).status_code == 404


async def test_a_streamed_body_over_the_cap_is_413(client: httpx.AsyncClient, settings: Settings) -> None:
    # covers: AC-10 (no Content-Length: the bytes are counted as they arrive)
    chunk = b"x" * 65_536
    chunks = (12 * settings.extract.max_article_chars + 4096) // len(chunk) + 2

    async def stream() -> AsyncIterator[bytes]:
        yield b'{"body": "'
        for _ in range(chunks):
            yield chunk
        yield b'"}'

    response = await client.post("/articles", content=stream(), headers={"content-type": "application/json"})
    assert "content-length" not in response.request.headers
    assert response.status_code == 413


async def test_the_longest_article_in_escaped_multibyte_text_is_accepted(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    # covers: AC-10 (the cap never refuses an article within the character limit)
    text = "é" * settings.extract.max_article_chars
    response = await client.post("/articles", json={"body": text})  # httpx escapes it as é, 6 bytes each
    assert response.status_code == 202


async def test_each_request_logs_one_line_with_route_and_article(client: httpx.AsyncClient) -> None:
    # covers: AC-17; spec 0013 AC-14 (an unknown path reaches the frontend fallback, logged `spa`; one under
    # /articles is 404 JSON whether or not web/dist is built)
    aid = article_id_for(body(1))
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
        await client.post("/articles", json={"body": body(1)})
        await client.get(f"/articles/{aid}")
        await client.get("/articles/nowhere/else")
    requests = [e for e in logs if e["event"] == "api.request"]
    assert [(e["method"], e["route"], e["status_code"]) for e in requests] == [
        ("POST", "/articles", 202),
        ("GET", "/articles/{article_id}", 200),
        ("GET", "spa", 404),
    ]
    assert [e.get("article_id") for e in requests] == [aid, aid, None]
    assert all(isinstance(e["duration_ms"], int) for e in requests)
    assert "Marie Curie" not in str(logs)
