"""Queue guarantees on real Postgres: racing claimers, crash and fence, crash loop, logging (spec 0008, AC-8, 15, 16).

Leases expire by raw SQL scoped to one row (`expire_lease`), never by sleeping.
"""

import asyncio
import json
import logging
from collections.abc import Iterator, MutableMapping
from typing import Any

import pytest
import structlog
from db_support import BODY, K, body, expire_lease, extraction, ok_vote, report_for, tallied
from db_support import claim as claim_article
from sqlalchemy import Engine, text
from structlog.testing import capture_logs

from factcheck.db.store import PostgresStore
from factcheck.models import Lease
from factcheck.store import LeaseLost

pytestmark = pytest.mark.db


async def claim_once(store: PostgresStore, n: int) -> Lease | None:
    return await store.claim_next(worker_id=f"racer-{n}", lease_s=60, max_attempts=3)


def lease_columns(raw: Engine, article_id: str) -> tuple[object, object, object]:
    with raw.connect() as conn:
        row = conn.execute(
            text("SELECT lease_token, lease_owner, lease_expires_at FROM articles WHERE id = :id"), {"id": article_id}
        ).one()
    return (row.lease_token, row.lease_owner, row.lease_expires_at)


# Racing claimers (AC-8)


async def test_ten_racing_claimers_and_one_article_give_one_lease(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=K)
    leases = await asyncio.gather(*(claim_once(store, n) for n in range(10)))
    won = [lease for lease in leases if lease is not None]
    assert len(won) == 1
    assert leases.count(None) == 9
    assert (won[0].article.id, won[0].article.attempts) == (article.id, 1)


async def test_ten_racing_claimers_and_five_articles_claim_each_once(store: PostgresStore) -> None:
    ids = {(await store.create_article(body(n), k=K))[0].id for n in range(5)}
    leases = await asyncio.gather(*(claim_once(store, n) for n in range(10)))
    won = [lease for lease in leases if lease is not None]
    assert sorted(lease.article.id for lease in won) == sorted(ids)
    assert all(lease.article.attempts == 1 for lease in won)


async def test_two_racing_claimers_recover_one_expired_lease_once(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY, worker_id="crashed")
    expire_lease(raw, lease.article.id)
    with capture_logs() as logs:
        leases = await asyncio.gather(*(claim_once(store, n) for n in range(2)))
    won = [lease for lease in leases if lease is not None]
    assert len(won) == 1
    assert won[0].article.attempts == 2, "attempts rose by exactly 1"
    recovered = [e for e in logs if e["event"] == "queue.lease_recovered"]
    assert len(recovered) == 1
    assert recovered[0]["lease_owner"] == "crashed"


async def test_a_created_article_is_claimable_at_once(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=K)
    lease = await claim_once(store, 0)
    assert lease is not None
    assert lease.article.id == article.id


# Crash and fence (AC-15)


async def test_a_stale_worker_is_fenced_out_while_the_new_owner_finishes(store: PostgresStore, raw: Engine) -> None:
    # 1. A claims and starts; A's lease expires.
    a = await claim_article(store, BODY, k=1, worker_id="worker-a")
    aid = a.article.id
    assert await store.transition(aid, "extracting", lease_token=a.token)
    ext = extraction(BODY, n_claims=2)
    await store.save_extraction(ext)
    expire_lease(raw, aid)

    # 2. B sweeps and claims it.
    b = await store.claim_next(worker_id="worker-b", lease_s=60, max_attempts=3)
    assert b is not None
    assert (b.article.id, b.article.attempts, b.article.lease_owner) == (aid, 2, "worker-b")

    # 3. A is refused every status write; its data writes stay idempotent and unfenced.
    with pytest.raises(LeaseLost):
        await store.transition(aid, "verifying", lease_token=a.token)
    with pytest.raises(LeaseLost):
        await store.mark_failed(aid, lease_token=a.token, error_type="X", error="y")
    with pytest.raises(LeaseLost):
        await store.requeue(aid, lease_token=a.token)
    assert not await store.heartbeat(aid, lease_token=a.token, lease_s=60)
    c0, c1 = ext.claims
    a_vote = ok_vote(c0.id, 0)
    assert await store.save_vote(a_vote), "a new (claim, sample) from the stale worker is stored"
    assert not await store.save_vote(a_vote), "a repeat of an ok vote changes nothing"

    # 4. B drives the article to done, and the lease ends cleared.
    assert await store.transition(aid, "verifying", lease_token=b.token)
    assert [(t.claim.idx, t.sample_idx) for t in await store.vote_tasks(aid)] == [(1, 0)]
    b_vote = ok_vote(c1.id, 0)
    await store.save_vote(b_vote)
    await store.save_claim_tally(tallied(c0.id, [a_vote], k=1))
    await store.save_claim_tally(tallied(c1.id, [b_vote], k=1))
    assert await store.transition(aid, "synthesising", lease_token=b.token)
    await store.save_report(report_for(aid, ["supported", "supported"]))
    assert await store.transition(aid, "done", lease_token=b.token)
    assert lease_columns(raw, aid) == (None, None, None)
    done = await store.get_article(aid)
    assert done is not None
    assert (done.status, done.attempts) == ("done", 2)


async def test_a_crash_loop_ends_failed_and_requeue_failed_revives_it(store: PostgresStore, raw: Engine) -> None:
    first = await claim_article(store, BODY, worker_id="crash-1")
    aid = first.article.id
    assert await store.transition(aid, "extracting", lease_token=first.token)
    expire_lease(raw, aid)
    for n in (2, 3):
        lease = await store.claim_next(worker_id=f"crash-{n}", lease_s=60, max_attempts=3)
        assert lease is not None
        assert (lease.article.id, lease.article.attempts) == (aid, n)
        assert await store.transition(aid, "extracting", lease_token=lease.token)
        expire_lease(raw, aid)

    assert await store.claim_next(worker_id="crash-4", lease_s=60, max_attempts=3) is None
    failed = await store.get_article(aid)
    assert failed is not None
    assert (failed.status, failed.last_error_type, failed.attempts) == ("failed", "LeaseExpired", 3)
    assert lease_columns(raw, aid) == (None, None, None)

    assert await store.requeue_failed(aid)
    revived = await store.get_article(aid)
    assert revived is not None
    assert (revived.status, revived.attempts) == ("queued", 0)
    again = await store.claim_next(worker_id="fresh", lease_s=60, max_attempts=3)
    assert again is not None
    assert (again.article.id, again.article.attempts) == (aid, 1)


# Logging (AC-16)


@pytest.fixture
def all_levels() -> Iterator[None]:
    """Let debug events through even if an earlier test (a CLI run) configured structlog at INFO."""
    saved = structlog.get_config()
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG))
    yield
    structlog.configure(**saved)


@pytest.mark.usefixtures("all_levels")
async def test_queue_events_carry_their_fields_and_never_the_token(store: PostgresStore, raw: Engine) -> None:
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
        a = await claim_article(store, BODY, worker_id="worker-a")
        aid = a.article.id
        await store.heartbeat(aid, lease_token=a.token, lease_s=60)
        await store.requeue(aid, lease_token=a.token, delay_s=0, refund_attempt=True)
        b = await claim_article(store, BODY, worker_id="worker-b")
        expire_lease(raw, aid)
        c = await store.claim_next(worker_id="worker-c", lease_s=60, max_attempts=3)
        assert c is not None
        for op in (
            store.transition(aid, "extracting", lease_token=b.token),
            store.mark_failed(aid, lease_token=b.token, error_type="X", error="y"),
            store.requeue(aid, lease_token=b.token),
        ):
            with pytest.raises(LeaseLost):
                await op
        await store.mark_failed(aid, lease_token=c.token, error_type="LLMTimeout", error="slow")
        await store.requeue_failed(aid)

    by_event: dict[str, list[MutableMapping[str, Any]]] = {}
    for entry in logs:
        by_event.setdefault(entry["event"], []).append(entry)
    assert all(e["article_id"] == aid for e in logs)
    assert [(e["attempts"], e["lease_owner"]) for e in by_event["queue.claimed"]] == [
        (1, "worker-a"),
        (1, "worker-b"),
        (2, "worker-c"),
    ]
    assert {"extended": True, "log_level": "debug"}.items() <= by_event["queue.heartbeat"][0].items()
    assert {"delay_s": 0, "refund_attempt": True, "log_level": "info"}.items() <= by_event["queue.requeued"][0].items()
    assert {"outcome": "requeued", "attempts": 1, "lease_owner": "worker-b", "log_level": "warning"}.items() <= (
        by_event["queue.lease_recovered"][0].items()
    )
    assert [(e["op"], e["log_level"]) for e in by_event["queue.lease_lost"]] == [
        ("transition", "warning"),
        ("mark_failed", "warning"),
        ("requeue", "warning"),
    ]
    assert {"changed": True, "log_level": "info"}.items() <= by_event["queue.requeued_failed"][0].items()
    assert len(by_event["store.article_failed"]) == 1

    dumped = json.dumps(logs, default=str)
    for token in (a.token, b.token, c.token):
        assert token not in dumped
