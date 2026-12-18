"""Lease upkeep and recovery: heartbeat, requeue, requeue_failed, the sweep (spec 0008, AC-5 to 7, AC-9, AC-12, AC-13).

Time moves by raw SQL on one row (`expire_lease`, `make_available`), never by sleeping.
"""

import math
import uuid

import pytest
from db_support import BODY, K, body, expire_lease, extraction, make_available, ok_vote
from db_support import claim as claim_article
from sqlalchemy import Engine, text
from structlog.testing import capture_logs

from factcheck.db.store import PostgresStore
from factcheck.models import Lease
from factcheck.store import ArticleNotFound, LeaseLost

pytestmark = pytest.mark.db

OTHER_TOKEN = str(uuid.uuid4())
MISSING = "1" * 64


async def next_lease(store: PostgresStore, *, max_attempts: int = 3, worker_id: str = "w2") -> Lease | None:
    return await store.claim_next(worker_id=worker_id, lease_s=60, max_attempts=max_attempts)


def seconds_left(raw: Engine, column: str, article_id: str) -> float:
    with raw.connect() as conn:
        delta = conn.execute(text(f"SELECT {column} - now() FROM articles WHERE id = :id"), {"id": article_id})
        return delta.scalar_one().total_seconds()


# Heartbeat (AC-9)


async def test_heartbeat_extends_the_lease_on_the_database_clock(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY, lease_s=10)
    assert seconds_left(raw, "lease_expires_at", lease.article.id) <= 10
    assert await store.heartbeat(lease.article.id, lease_token=lease.token, lease_s=300)
    assert 295 < seconds_left(raw, "lease_expires_at", lease.article.id) <= 301


async def test_a_late_heartbeat_still_extends_an_unswept_lease(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY)
    expire_lease(raw, lease.article.id)
    assert await store.heartbeat(lease.article.id, lease_token=lease.token, lease_s=60)
    assert seconds_left(raw, "lease_expires_at", lease.article.id) > 55
    assert await next_lease(store) is None, "the renewed lease is not swept"


async def test_heartbeat_with_a_lost_lease_returns_false(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    assert not await store.heartbeat(lease.article.id, lease_token=OTHER_TOKEN, lease_s=60)
    unleased, _ = await store.create_article(body(1), k=K)
    assert not await store.heartbeat(unleased.id, lease_token=OTHER_TOKEN, lease_s=60)


@pytest.mark.parametrize(("token", "lease_s"), [("nope", 60), (OTHER_TOKEN.upper(), 60), (OTHER_TOKEN, 0)])
async def test_heartbeat_rejects_bad_arguments(store: PostgresStore, token: str, lease_s: int) -> None:
    lease = await claim_article(store, BODY)
    with pytest.raises(ValueError, match=r"canonical|lease_s"):
        await store.heartbeat(lease.article.id, lease_token=token, lease_s=lease_s)
    with pytest.raises(ValueError, match="lease_s"):
        await store.heartbeat(lease.article.id, lease_token=lease.token, lease_s=86401)


async def test_heartbeat_for_a_missing_article_raises(store: PostgresStore) -> None:
    with pytest.raises(ArticleNotFound):
        await store.heartbeat(MISSING, lease_token=OTHER_TOKEN, lease_s=60)


# Requeue (AC-12)


async def test_requeue_from_running_keeps_rows_and_errors_and_clears_the_lease(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY, k=1)
    aid, token = lease.article.id, lease.token
    assert await store.transition(aid, "extracting", lease_token=token)
    ext = extraction(BODY, n_claims=1)
    await store.save_extraction(ext)
    assert await store.transition(aid, "verifying", lease_token=token)
    await store.save_vote(ok_vote(ext.claims[0].id, 0))
    assert await store.requeue(aid, lease_token=token) is None
    after = await store.get_article(aid)
    assert after is not None
    assert (after.status, after.attempts, after.lease_owner, after.lease_expires_at) == ("queued", 1, None, None)
    result = await store.get_result(aid)
    assert result is not None
    assert result.extraction == ext
    again = await next_lease(store)
    assert again is not None
    assert (again.article.id, again.article.attempts) == (aid, 2)
    assert await store.transition(aid, "verifying", lease_token=again.token), "resume skips extraction"


async def test_requeue_with_a_delay_hides_the_article_until_the_database_clock_passes(
    store: PostgresStore, raw: Engine
) -> None:
    lease = await claim_article(store, BODY)
    await store.requeue(lease.article.id, lease_token=lease.token, delay_s=30)
    assert 25 < seconds_left(raw, "available_at", lease.article.id) <= 30
    assert await next_lease(store) is None
    make_available(raw, lease.article.id)
    later = await next_lease(store)
    assert later is not None
    assert later.article.id == lease.article.id


async def test_requeue_with_refund_restores_the_attempts_from_before_the_claim(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    assert lease.article.attempts == 1
    await store.requeue(lease.article.id, lease_token=lease.token, refund_attempt=True)
    after = await store.get_article(lease.article.id)
    assert after is not None
    assert after.attempts == 0


async def test_requeue_without_refund_keeps_the_claims_attempt(store: PostgresStore) -> None:
    """covers: AC-12 (`refund_attempt=False` leaves `attempts` as the claim set it)."""
    lease = await claim_article(store, BODY)
    await store.requeue(lease.article.id, lease_token=lease.token)
    after = await store.get_article(lease.article.id)
    assert after is not None
    assert after.attempts == 1


async def test_requeue_with_no_delay_is_claimable_at_once(store: PostgresStore, raw: Engine) -> None:
    """covers: AC-12 (`delay_s=0` puts `available_at` at the database `now()`)."""
    lease = await claim_article(store, BODY)
    await store.requeue(lease.article.id, lease_token=lease.token, delay_s=0)
    assert seconds_left(raw, "available_at", lease.article.id) <= 0
    again = await next_lease(store)
    assert again is not None
    assert again.article.id == lease.article.id


async def test_requeue_keeps_the_last_error(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    await store.mark_failed(lease.article.id, lease_token=lease.token, error_type="LLMTimeout", error="slow")
    assert await store.requeue_failed(lease.article.id)
    again = await next_lease(store)
    assert again is not None
    await store.requeue(again.article.id, lease_token=again.token)
    after = await store.get_article(again.article.id)
    assert after is not None
    assert (after.last_error_type, after.last_error) == ("LLMTimeout", "slow")


@pytest.mark.parametrize("delay_s", [-1.0, 86400.5, math.inf, math.nan])
async def test_requeue_rejects_a_bad_delay(store: PostgresStore, delay_s: float) -> None:
    lease = await claim_article(store, BODY)
    with pytest.raises(ValueError, match="delay_s"):
        await store.requeue(lease.article.id, lease_token=lease.token, delay_s=delay_s)
    assert await store.get_article(lease.article.id) == lease.article


async def test_requeue_with_a_lost_lease_or_a_missing_article_raises(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    with pytest.raises(ValueError, match="canonical"):
        await store.requeue(lease.article.id, lease_token="x")
    with pytest.raises(LeaseLost):
        await store.requeue(lease.article.id, lease_token=OTHER_TOKEN)
    await store.requeue(lease.article.id, lease_token=lease.token)
    with pytest.raises(LeaseLost):
        await store.requeue(lease.article.id, lease_token=lease.token)
    with pytest.raises(ArticleNotFound):
        await store.requeue(MISSING, lease_token=OTHER_TOKEN)


# requeue_failed (AC-13)


async def test_requeue_failed_resets_attempts_and_keeps_everything(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY, k=1)
    aid = lease.article.id
    assert await store.transition(aid, "extracting", lease_token=lease.token)
    ext = extraction(BODY, n_claims=1)
    await store.save_extraction(ext)
    await store.mark_failed(aid, lease_token=lease.token, error_type="LLMTimeout", error="slow")
    assert await store.requeue_failed(aid)
    after = await store.get_article(aid)
    assert after is not None
    assert (after.status, after.attempts, after.last_error_type, after.last_error) == (
        "queued",
        0,
        "LLMTimeout",
        "slow",
    )
    result = await store.get_result(aid)
    assert result is not None
    assert result.extraction == ext
    assert await next_lease(store) is not None, "claimable at once"


async def test_requeue_failed_makes_a_delayed_article_claimable_at_once(store: PostgresStore, raw: Engine) -> None:
    """covers: AC-6, AC-13. The sweep fails a capped requeue even while its delay runs; `requeue_failed` resets
    `available_at`, so the revived article is not left hidden behind the old delay."""
    lease = await claim_article(store, BODY, max_attempts=1)
    await store.requeue(lease.article.id, lease_token=lease.token, delay_s=3600)
    assert await next_lease(store, max_attempts=1) is None
    failed = await store.get_article(lease.article.id)
    assert failed is not None
    assert (failed.status, failed.last_error_type) == ("failed", "AttemptsExhausted")
    assert await store.requeue_failed(lease.article.id)
    assert seconds_left(raw, "available_at", lease.article.id) <= 0
    again = await next_lease(store, max_attempts=1)
    assert again is not None
    assert (again.article.id, again.article.attempts) == (lease.article.id, 1)


async def test_requeue_failed_from_any_other_status_changes_nothing(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=K)
    assert not await store.requeue_failed(article.id)
    lease = await next_lease(store)
    assert lease is not None
    assert not await store.requeue_failed(article.id)
    assert await store.get_article(article.id) == lease.article
    with pytest.raises(ArticleNotFound):
        await store.requeue_failed(MISSING)


# The sweep (AC-5 to AC-7)


async def test_an_expired_lease_below_the_cap_is_requeued_and_claimed_again(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY, worker_id="w1")
    assert await store.transition(lease.article.id, "extracting", lease_token=lease.token)
    expire_lease(raw, lease.article.id)
    with capture_logs() as logs:
        again = await next_lease(store, worker_id="w2")
    assert again is not None
    assert (again.article.id, again.article.status, again.article.attempts) == (lease.article.id, "queued", 2)
    assert again.article.lease_owner == "w2"
    recovered = [e for e in logs if e["event"] == "queue.lease_recovered"]
    assert len(recovered) == 1
    assert {"outcome": "requeued", "attempts": 1, "lease_owner": "w1", "log_level": "warning"}.items() <= recovered[
        0
    ].items()


async def test_an_expired_lease_at_the_cap_fails_with_lease_expired(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY, max_attempts=1)
    assert await store.transition(lease.article.id, "extracting", lease_token=lease.token)
    expire_lease(raw, lease.article.id)
    with capture_logs() as logs:
        assert await next_lease(store, max_attempts=1) is None
    failed = await store.get_article(lease.article.id)
    assert failed is not None
    assert (failed.status, failed.last_error_type, failed.last_error) == (
        "failed",
        "LeaseExpired",
        "lease expired after attempt 1",
    )
    assert (failed.attempts, failed.lease_owner) == (1, None)
    assert [e["outcome"] for e in logs if e["event"] == "queue.lease_recovered"] == ["failed_lease_expired"]


async def test_an_unleased_queued_article_at_the_cap_fails_with_attempts_exhausted(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY, max_attempts=1)
    await store.requeue(lease.article.id, lease_token=lease.token)
    with capture_logs() as logs:
        assert await next_lease(store, max_attempts=1) is None, "never claimed at the cap"
    failed = await store.get_article(lease.article.id)
    assert failed is not None
    assert (failed.status, failed.last_error_type, failed.last_error) == (
        "failed",
        "AttemptsExhausted",
        "requeued after attempt 1, the cap",
    )
    recovered = [e for e in logs if e["event"] == "queue.lease_recovered"]
    assert [(e["outcome"], e["lease_owner"]) for e in recovered] == [("failed_attempts_exhausted", None)]


async def test_a_claimed_queued_article_whose_lease_expired_is_swept_too(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY)
    expire_lease(raw, lease.article.id)
    again = await next_lease(store)
    assert again is not None
    assert (again.article.id, again.article.attempts) == (lease.article.id, 2)


async def test_the_sweep_runs_even_when_another_article_is_claimed(store: PostgresStore, raw: Engine) -> None:
    stale = await claim_article(store, body(1), max_attempts=1)
    expire_lease(raw, stale.article.id)
    fresh, _ = await store.create_article(body(2), k=K)
    lease = await next_lease(store, max_attempts=1)
    assert lease is not None
    assert lease.article.id == fresh.id
    failed = await store.get_article(stale.article.id)
    assert failed is not None
    assert failed.status == "failed"


async def test_a_live_lease_is_never_swept(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    assert await next_lease(store) is None
    assert await store.get_article(lease.article.id) == lease.article
