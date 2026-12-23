"""The event log on real Postgres (spec 0014, AC-5 to AC-10).

Every write that changes state appends exactly one event in its own transaction, a repeat or a failed
write appends none, and `seq` runs 1..`articles.event_seq` per article with no gap.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from db_support import (
    BODY,
    K,
    body,
    expire_lease,
    extraction,
    failed_vote,
    make_available,
    ok_vote,
    report_for,
    tallied,
)
from db_support import claim as claim_article
from sqlalchemy import Engine, text
from worker_support import SENTENCES, fake_llm, per_claim, verdict, worker_settings

from factcheck.db.store import PostgresStore
from factcheck.llm.client import LLMTimeout
from factcheck.models import (
    Article,
    ArticleEvent,
    Claim,
    ClaimsExtracted,
    ClaimTallied,
    ClaimVerdict,
    ExtractionResult,
    ReportSaved,
    StatusChanged,
)
from factcheck.pipeline.extract import article_id_for, canonical_article_text
from factcheck.store import LeaseLost, StoreIntegrityError
from factcheck.worker.loop import run_worker

pytestmark = pytest.mark.db

AID = article_id_for(BODY)


def log_of(raw: Engine, article_id: str = AID) -> tuple[list[tuple[int, str]], int]:
    """The article's (seq, kind) pairs in seq order, and its `event_seq`."""
    with raw.connect() as conn:
        rows = conn.execute(
            text("SELECT seq, kind FROM article_events WHERE article_id = :a ORDER BY seq"), {"a": article_id}
        ).all()
        seq = conn.execute(text("SELECT event_seq FROM articles WHERE id = :a"), {"a": article_id}).scalar_one()
    return [(r.seq, r.kind) for r in rows], seq


def count(raw: Engine, article_id: str = AID) -> int:
    events, seq = log_of(raw, article_id)
    assert [s for s, _ in events] == list(range(1, seq + 1)), "seq must be exactly 1..event_seq"
    return seq


async def last(store: PostgresStore, article_id: str = AID) -> ArticleEvent:
    events = await store.events_after(article_id, 0, limit=1000)
    assert events, "no events"
    return events[-1]


def status_of(event: ArticleEvent) -> StatusChanged:
    assert isinstance(event.data, StatusChanged), f"expected a status event, got {event.data.kind}"
    return event.data


async def stored(store: PostgresStore, n_claims: int = 2) -> ExtractionResult:
    await store.create_article(BODY, k=K)
    ext = extraction(BODY, n_claims=n_claims)
    assert await store.save_extraction(ext)
    return ext


# Writes (AC-5, AC-6)


async def test_create_article_appends_queued_as_seq_1_and_a_repeat_appends_nothing(
    store: PostgresStore, raw: Engine
) -> None:
    article, created = await store.create_article(BODY, k=K)
    assert created
    assert article.event_seq == 1
    event = await last(store)
    assert (event.seq, event.article_id) == (1, AID)
    assert status_of(event) == StatusChanged(status="queued", attempts=0, available_at=article.available_at)
    again, created = await store.create_article(BODY, k=K)
    assert not created
    assert again.event_seq == 1
    assert count(raw) == 1


async def test_transition_appends_on_a_change_only(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY)
    assert count(raw) == 1, "the claim itself appends nothing"
    assert await store.transition(AID, "extracting", lease_token=lease.token)
    assert count(raw) == 2
    event = status_of(await last(store))
    assert (event.status, event.attempts, event.error_type, event.error) == ("extracting", 1, None, None)
    assert not await store.transition(AID, "extracting", lease_token=lease.token), "a repeat is refused"
    assert not await store.transition(AID, "synthesising", lease_token=lease.token), "a guarded move is refused"
    assert count(raw) == 2


async def test_heartbeat_appends_nothing(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY)
    assert await store.heartbeat(AID, lease_token=lease.token, lease_s=60)
    assert count(raw) == 1


async def test_mark_failed_appends_failed_with_the_stored_message_and_a_repeat_appends_nothing(
    store: PostgresStore, raw: Engine
) -> None:
    lease = await claim_article(store, BODY)
    await store.mark_failed(AID, lease_token=lease.token, error_type="Boom", error="x" * 1500)
    event = status_of(await last(store))
    assert (event.status, event.attempts, event.error_type) == ("failed", 1, "Boom")
    assert event.error == "x" * 1000, "the event holds the stored, truncated message"
    with pytest.raises(LeaseLost):
        await store.mark_failed(AID, lease_token=lease.token, error_type="Boom", error="again")
    assert count(raw) == 2


async def test_requeue_appends_queued_with_the_new_availability_and_a_repeat_appends_nothing(
    store: PostgresStore, raw: Engine
) -> None:
    lease = await claim_article(store, BODY)
    await store.requeue(AID, lease_token=lease.token, delay_s=30, refund_attempt=True)
    article = await store.get_article(AID)
    assert article is not None
    event = status_of(await last(store))
    assert event == StatusChanged(status="queued", attempts=0, available_at=article.available_at)
    with pytest.raises(LeaseLost):
        await store.requeue(AID, lease_token=lease.token)
    assert count(raw) == 2


async def test_requeue_failed_appends_queued_with_attempts_0_once(store: PostgresStore, raw: Engine) -> None:
    lease = await claim_article(store, BODY)
    await store.mark_failed(AID, lease_token=lease.token, error_type="Boom", error="bad")
    assert await store.requeue_failed(AID)
    event = status_of(await last(store))
    assert (event.status, event.attempts, event.error_type, event.error) == ("queued", 0, None, None)
    assert not await store.requeue_failed(AID)
    assert count(raw) == 3


async def test_the_sweep_appends_queued_for_an_expired_lease(store: PostgresStore, raw: Engine) -> None:
    await claim_article(store, BODY)
    expire_lease(raw, AID)
    assert await store.claim_next(worker_id="w2", lease_s=60, max_attempts=3) is not None, "swept, then claimed"
    events = await store.events_after(AID, 0, limit=10)
    assert [status_of(e).status for e in events] == ["queued", "queued"]
    assert status_of(events[1]).attempts == 1
    assert count(raw) == 2


async def test_the_sweep_appends_failed_lease_expired_at_the_cap(store: PostgresStore, raw: Engine) -> None:
    await claim_article(store, BODY, max_attempts=1)
    before = await store.get_article(AID)
    assert before is not None
    expire_lease(raw, AID)
    assert await store.claim_next(worker_id="w2", lease_s=60, max_attempts=1) is None
    event = status_of(await last(store))
    assert (event.status, event.attempts, event.error_type) == ("failed", 1, "LeaseExpired")
    assert event.error == "lease expired after attempt 1"
    assert event.available_at == before.available_at, "a failed sweep keeps available_at"
    assert count(raw) == 2


async def test_the_sweep_appends_failed_attempts_exhausted_for_a_queued_row_at_the_cap(
    store: PostgresStore, raw: Engine
) -> None:
    lease = await claim_article(store, BODY)
    await store.requeue(AID, lease_token=lease.token)
    assert await store.claim_next(worker_id="w2", lease_s=60, max_attempts=1) is None
    event = status_of(await last(store))
    assert (event.status, event.error_type) == ("failed", "AttemptsExhausted")
    assert event.error == "requeued after attempt 1, the cap"
    assert count(raw) == 3


async def test_the_sweep_appends_one_event_per_recovered_row(store: PostgresStore, raw: Engine) -> None:
    ids = [(await store.create_article(body(n), k=K))[0].id for n in range(3)]
    for n in range(3):
        assert await store.claim_next(worker_id=f"w{n}", lease_s=60, max_attempts=3) is not None
    for aid in ids:
        expire_lease(raw, aid)
    await store.claim_next(worker_id="sweeper", lease_s=60, max_attempts=3)
    assert [count(raw, aid) for aid in ids] == [2, 2, 2]


async def test_save_extraction_appends_every_claim_once(store: PostgresStore, raw: Engine) -> None:
    ext = await stored(store)
    event = await last(store)
    assert event.data == ClaimsExtracted(flags=[], duplicates_dropped=1, invalid_dropped=0, claims=ext.claims), (
        "flags, counts, and every Claim in idx order"
    )
    assert not await store.save_extraction(extraction(BODY, n_claims=3))
    assert count(raw) == 2


async def test_save_claim_tally_appends_on_a_real_change_only(store: PostgresStore, raw: Engine) -> None:
    ext = await stored(store)
    claim = ext.claims[0]
    votes = [failed_vote(claim.id, 0), failed_vote(claim.id, 1), ok_vote(claim.id, 2)]
    for v in votes:
        await store.save_vote(v)
    failed = tallied(claim.id, votes)
    assert failed.status == "failed"
    assert await store.save_claim_tally(failed)
    assert not await store.save_claim_tally(failed), "the same failed tally again is not a change"
    assert count(raw) == 3

    await store.save_vote(ok_vote(claim.id, 0))
    await store.save_vote(ok_vote(claim.id, 1))
    [owed] = await store.untallied_claims(AID)
    verified = tallied(claim.id, owed.votes)
    assert await store.save_claim_tally(verified)
    assert not await store.save_claim_tally(verified)
    assert count(raw) == 4
    event = await last(store)
    assert event.data == ClaimTallied.of(claim, verified)
    assert isinstance(event.data, ClaimTallied)
    assert event.data.claim == claim, "the stored claim, with its span"


async def test_save_report_appends_once(store: PostgresStore, raw: Engine) -> None:
    ext = await stored(store, n_claims=1)
    claim = ext.claims[0]
    votes = [ok_vote(claim.id, i) for i in range(K)]
    for v in votes:
        await store.save_vote(v)
    await store.save_claim_tally(tallied(claim.id, votes))
    report = report_for(AID, ["supported"])
    assert await store.save_report(report)
    assert not await store.save_report(report)
    assert count(raw) == 4
    assert (await last(store)).data == ReportSaved(
        summary=report.summary, commentary=report.commentary, source="llm", totals=report.totals
    )


# Order (AC-7)


async def test_concurrent_tallies_and_a_transition_number_events_without_a_gap(
    store: PostgresStore, raw: Engine
) -> None:
    lease = await claim_article(store, BODY)
    ext = extraction(BODY, n_claims=20)
    assert await store.save_extraction(ext)
    tallies: list[ClaimVerdict] = []
    for c in ext.claims:
        votes = [ok_vote(c.id, i) for i in range(K)]
        for v in votes:
            await store.save_vote(v)
        tallies.append(tallied(c.id, votes))
    outcomes = await asyncio.gather(
        *(store.save_claim_tally(t) for t in tallies), store.transition(AID, "extracting", lease_token=lease.token)
    )
    assert all(outcomes)
    events, seq = log_of(raw)
    assert seq == 2 + 20 + 1
    assert [s for s, _ in events] == list(range(1, seq + 1))
    assert sorted(k for _, k in events) == sorted(["status", "extraction", "status"] + ["claim"] * 20)


# Rollback (AC-8)


async def test_a_tally_that_differs_from_the_stored_votes_appends_nothing(store: PostgresStore, raw: Engine) -> None:
    ext = await stored(store)
    claim = ext.claims[0]
    votes = [ok_vote(claim.id, i) for i in range(K)]
    for v in votes:
        await store.save_vote(v)
    wrong = tallied(claim.id, [ok_vote(claim.id, i, "refuted") for i in range(K)])
    with pytest.raises(ValueError, match="differ"):
        await store.save_claim_tally(wrong)
    assert count(raw) == 2


async def test_a_lost_lease_transition_appends_nothing(store: PostgresStore, raw: Engine) -> None:
    await claim_article(store, BODY)
    with pytest.raises(LeaseLost):
        await store.transition(AID, "extracting", lease_token=str(uuid.uuid4()))
    assert count(raw) == 1


async def test_an_integrity_error_appends_nothing(store: PostgresStore, raw: Engine) -> None:
    await store.create_article(BODY, k=K)
    ext = extraction(BODY, n_claims=1)
    bad = ext.model_copy(update={"claims": [ext.claims[0].model_copy(update={"text": "nul \x00 here"})]})
    with pytest.raises(StoreIntegrityError):
        await store.save_extraction(bad)
    assert count(raw) == 1


# No hidden fields (AC-9)

FORBIDDEN = {
    "lease_token",
    "lease_owner",
    "lease_expires_at",
    "raw_response",
    "tokens_in",
    "tokens_out",
    "latency_ms",
}
"""Keys no event may hold at any depth. A vote's `error` and `attempts` are checked inside each vote."""
VOTE_KEYS = {"sample_idx", "status", "verdict", "self_confidence", "reasoning", "error_type", "model", "prompt_id"}


def keys(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every (path, key) in a JSON value, at any depth."""
    if isinstance(value, dict):
        obj: dict[str, Any] = value  # pyright: ignore[reportUnknownVariableType] (a JSON object from the driver)
        for k, v in obj.items():
            yield path, k
            yield from keys(v, f"{path}.{k}")
    elif isinstance(value, list):
        items: list[Any] = value  # pyright: ignore[reportUnknownVariableType] (a JSON array from the driver)
        for i, v in enumerate(items):
            yield from keys(v, f"{path}[{i}]")


async def test_no_event_holds_a_lease_field_raw_output_usage_or_a_vote_error(
    migrated: str, raw: Engine, clean: None
) -> None:
    # covers: AC-9 (one article through the in process worker, with a failed vote, then finished)
    settings = worker_settings(migrated)
    store = await PostgresStore.connect(settings)
    stop = asyncio.Event()  # never set: `once=True` returns when nothing is claimable
    split = per_claim({SENTENCES[1]: [verdict("SUPPORTED"), verdict("REFUTED"), LLMTimeout("slow")]}, default=verdict())
    try:
        article, _ = await store.create_article(canonical_article_text("\n".join(SENTENCES) + "\n"), k=K)
        await run_worker(
            store=store, client=fake_llm(verify=split), settings=settings, stop=stop, once=True, worker_id="a"
        )
        make_available(raw, article.id)
        await run_worker(store=store, client=fake_llm(), settings=settings, stop=stop, once=True, worker_id="b")
        done = await store.get_article(article.id)
        assert done is not None
        assert done.status == "done"
    finally:
        await store.aclose()
    with raw.connect() as conn:
        data: list[Any] = list(
            conn.execute(
                text("SELECT data FROM article_events WHERE article_id = :a ORDER BY seq"), {"a": article.id}
            ).scalars()
        )
    found = [(p, k) for d in data for p, k in keys(d) if k in FORBIDDEN]
    assert not found, found
    votes = [v for d in data if d["kind"] == "claim" for v in d["votes"]]
    assert any(v["status"] == "failed" for v in votes), "the run must store a failed vote's event"
    assert all(set(v) == VOTE_KEYS for v in votes), "no vote error or attempts"


# Reading (AC-10)


async def test_events_after_reads_in_order_with_a_limit(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    await store.transition(AID, "extracting", lease_token=lease.token)
    await store.save_extraction(extraction(BODY))
    assert [e.seq for e in await store.events_after(AID, 0, limit=1000)] == [1, 2, 3]
    assert [e.seq for e in await store.events_after(AID, 1, limit=1)] == [2]
    assert await store.events_after(AID, 3, limit=10) == []
    assert await store.events_after("0" * 64, 0, limit=10) == []


@pytest.mark.parametrize(("after_seq", "limit"), [(-1, 10), (0, 0), (0, 1001)])
async def test_events_after_rejects_bad_arguments(store: PostgresStore, after_seq: int, limit: int) -> None:
    with pytest.raises(ValueError, match=r"after_seq|limit"):
        await store.events_after(AID, after_seq, limit=limit)


async def test_get_article_and_get_result_carry_event_seq(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY)
    await store.transition(AID, "extracting", lease_token=lease.token)
    article = await store.get_article(AID)
    result = await store.get_result(AID)
    assert isinstance(article, Article)
    assert article.event_seq == 2
    assert result is not None
    assert result.article.event_seq == 2


def test_claim_tallied_refuses_a_verdict_for_another_claim() -> None:
    ext = extraction(BODY, n_claims=2)
    other: Claim = ext.claims[1]
    votes = [ok_vote(ext.claims[0].id, i) for i in range(K)]
    with pytest.raises(ValueError, match="another claim"):
        ClaimTallied.of(other, tallied(ext.claims[0].id, votes))
