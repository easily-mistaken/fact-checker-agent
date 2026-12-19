"""The resumable worker against real Postgres with `FakeLLMClient` (spec 0009, AC-6 to AC-11, AC-17)."""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from db_support import BODY, K, claim, expire_lease, extraction, failed_vote, make_available, ok_vote, report_for
from db_support import tallied as tally_of
from sqlalchemy import Engine, text
from structlog.testing import capture_logs
from worker_support import (
    ARTICLE,
    SENTENCES,
    HookedStore,
    calls,
    claim_text_of,
    extracted,
    fake_llm,
    per_claim,
    synthesised,
    verdict,
    work,
    worker_settings,
)

from factcheck.config import ExtractStep, QueueConfig, Settings, SynthStep
from factcheck.db.store import PostgresStore
from factcheck.llm.client import LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeCall, FakeLLMClient
from factcheck.models import ArticleStatus, ExtractionResult
from factcheck.pipeline.extract import article_id_for
from factcheck.prompts.registry import PromptError
from factcheck.store import ArticleNotFound, LeaseLost, StoreError, StoreUnavailable
from factcheck.worker.loop import run_worker

pytestmark = pytest.mark.db

AID = article_id_for(ARTICLE)


@pytest.fixture
def settings(migrated: str) -> Settings:
    return worker_settings(migrated)


@pytest.fixture
async def hooked(settings: Settings, clean: None) -> AsyncIterator[HookedStore]:
    s = await HookedStore.connect(settings)
    yield s
    await s.aclose()


def transitions(logs: Sequence[Mapping[str, Any]]) -> list[ArticleStatus]:
    return [e["to"] for e in logs if e["event"] == "store.transition" and e["changed"]]


def events(logs: Sequence[Mapping[str, Any]], name: str) -> list[Mapping[str, Any]]:
    return [e for e in logs if e["event"] == name]


async def once(store: PostgresStore, client: FakeLLMClient, settings: Settings) -> str:
    return await run_worker(
        store=store, client=client, settings=settings, stop=asyncio.Event(), once=True, worker_id="test-worker"
    )


def vote_count(raw: Engine) -> int:
    with raw.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM votes")).scalar_one()


def available_in_s(raw: Engine, article_id: str) -> float:
    """Seconds until the article is claimable, by the database clock."""
    with raw.connect() as conn:
        return conn.execute(
            text("SELECT extract(epoch FROM available_at - now()) FROM articles WHERE id = :id"), {"id": article_id}
        ).scalar_one()


# Happy path (AC-6, AC-10, AC-17)


async def test_a_submitted_article_runs_to_done(hooked: HookedStore, settings: Settings) -> None:
    await hooked.create_article(ARTICLE, k=K)
    fake = fake_llm()
    with capture_logs() as logs:
        assert await once(hooked, fake, settings) == "drained"

    assert transitions(logs) == ["extracting", "verifying", "synthesising", "done"]
    assert calls(fake) == {"extract@v1": 1, "verify@v1": 2 * K, "synth@v1": 1}
    result = await hooked.get_result(AID)
    assert result is not None
    assert result.article.status == "done"
    assert result.extraction is not None
    assert len(result.extraction.claims) == 2
    assert [len(v.votes) for v in result.verdicts] == [K, K]
    assert all(v.status == "verified" for v in result.verdicts)
    assert result.report is not None
    assert events(logs, "worker.claimed")[0]["step"] == "extract"
    assert [e["step"] for e in events(logs, "worker.step")] == ["extract", "verify", "synthesise"]
    assert events(logs, "worker.stopped")[0]["reason"] == "drained"
    assert events(logs, "worker.article_done")[0]["latency_ms"] >= 0


async def test_two_articles_are_both_done_after_one_run(hooked: HookedStore, settings: Settings) -> None:
    second = ARTICLE + "\nGrace Hopper retired in 1986."
    await hooked.create_article(ARTICLE, k=K)
    await hooked.create_article(second, k=K)
    assert await once(hooked, fake_llm(), settings) == "drained"
    for body in (ARTICLE, second):
        article = await hooked.get_article(article_id_for(body))
        assert article is not None
        assert article.status == "done"


async def test_a_rejected_commentary_costs_a_second_synth_call(hooked: HookedStore, settings: Settings) -> None:
    lease = await claim(hooked, ARTICLE)
    replies = iter([synthesised("Exactly 7 claims were wrong."), synthesised()])
    fake = fake_llm(synth=lambda _: next(replies))
    assert await work(hooked, fake, settings, lease) == "done"
    assert calls(fake)["synth@v1"] == 2


async def test_tallies_use_the_article_k(hooked: HookedStore, migrated: str) -> None:
    settings = worker_settings(migrated, votes_k=5)
    lease = await claim(hooked, ARTICLE, k=3)
    fake = fake_llm()
    assert await work(hooked, fake, settings, lease) == "done"
    assert calls(fake)["verify@v1"] == 2 * 3
    result = await hooked.get_result(AID)
    assert result is not None
    assert [len(v.votes) for v in result.verdicts] == [3, 3]


# Resume from any stored state (AC-3, AC-6, AC-9)


async def _with_claims(store: PostgresStore) -> ExtractionResult:
    ext = extraction(BODY, n_claims=2)
    await store.save_extraction(ext)
    return ext


async def extraction_with_claims(store: PostgresStore) -> None:
    await _with_claims(store)


async def extraction_with_zero_claims(store: PostgresStore) -> None:
    await store.save_extraction(extraction(BODY, n_claims=0))


async def mixed_votes(store: PostgresStore) -> None:
    """Claim 0: sample 0 ok, sample 1 failed, sample 2 missing. Claim 1: verified."""
    ext = await _with_claims(store)
    c0, c1 = ext.claims
    await store.save_vote(ok_vote(c0.id, 0))
    await store.save_vote(failed_vote(c0.id, 1))
    votes = [ok_vote(c1.id, i) for i in range(K)]
    for v in votes:
        await store.save_vote(v)
    await store.save_claim_tally(tally_of(c1.id, votes))


async def all_votes_untallied(store: PostgresStore) -> None:
    """Claim 0 holds k ok votes but no tally; claim 1 is verified."""
    ext = await _with_claims(store)
    for c in ext.claims:
        votes = [ok_vote(c.id, i) for i in range(K)]
        for v in votes:
            await store.save_vote(v)
        if c.idx == 1:
            await store.save_claim_tally(tally_of(c.id, votes))


async def report_stored(store: PostgresStore) -> None:
    ext = await _with_claims(store)
    for c in ext.claims:
        votes = [ok_vote(c.id, i) for i in range(K)]
        for v in votes:
            await store.save_vote(v)
        await store.save_claim_tally(tally_of(c.id, votes))
    await store.save_report(report_for(ext.article_id, ["supported", "supported"]))


@dataclass(frozen=True)
class Resume:
    build: Callable[[PostgresStore], Awaitable[None]]
    calls: dict[str, int]
    moves: list[ArticleStatus]
    verify_texts: list[str]


RESUMES = {
    "extraction with claims": Resume(
        extraction_with_claims,
        {"verify@v1": 2 * K, "synth@v1": 1},
        ["verifying", "synthesising", "done"],
        ["Claim number 0."] * K + ["Claim number 1."] * K,
    ),
    # Zero claims counts as every claim verified, so it goes straight to synthesising (AC-3).
    "extraction with zero claims": Resume(extraction_with_zero_claims, {}, ["synthesising", "done"], []),
    "some votes ok, failed, or missing": Resume(
        mixed_votes, {"verify@v1": 2, "synth@v1": 1}, ["verifying", "synthesising", "done"], ["Claim number 0."] * 2
    ),
    "every vote stored, one untallied": Resume(
        all_votes_untallied, {"synth@v1": 1}, ["verifying", "synthesising", "done"], []
    ),
    "report stored": Resume(report_stored, {}, ["synthesising", "done"], []),
}


@pytest.mark.parametrize("case", RESUMES.values(), ids=RESUMES.keys())
async def test_resume_pays_only_for_what_is_missing(hooked: HookedStore, settings: Settings, case: Resume) -> None:
    lease = await claim(hooked, BODY)
    await case.build(hooked)
    fake = fake_llm()
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease) == "done"
    assert dict(calls(fake)) == case.calls
    assert sorted(claim_text_of(c) for c in fake.calls if c.prompt_id == "verify@v1") == case.verify_texts
    assert transitions(logs) == case.moves
    result = await hooked.get_result(article_id_for(BODY))
    assert result is not None
    assert result.article.status == "done"
    assert all(v.status == "verified" and len(v.votes) == K for v in result.verdicts)
    assert result.report is not None


async def test_an_extraction_stored_first_by_another_worker_is_the_one_used(
    hooked: HookedStore, settings: Settings
) -> None:
    lease = await claim(hooked, ARTICLE)
    theirs = extraction(ARTICLE, n_claims=1)

    async def store_theirs_first(_: ExtractionResult) -> None:
        await PostgresStore.save_extraction(hooked, theirs)

    hooked.hook_before("save_extraction", store_theirs_first)
    fake = fake_llm()
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease) == "done"
    assert events(logs, "worker.extraction_reused")
    assert [claim_text_of(c) for c in fake.calls if c.prompt_id == "verify@v1"] == ["Claim number 0."] * K
    result = await hooked.get_result(AID)
    assert result is not None
    assert result.extraction is not None
    assert [c.id for c in result.extraction.claims] == [c.id for c in theirs.claims]


# Failure policy (AC-4, AC-5, AC-8)


async def test_failed_claims_requeue_then_only_the_failed_vote_is_paid(
    hooked: HookedStore, settings: Settings, raw: Engine
) -> None:
    lease = await claim(hooked, ARTICLE)
    split = per_claim({SENTENCES[1]: [verdict("SUPPORTED"), verdict("REFUTED"), LLMTimeout("slow")]}, default=verdict())
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(verify=split), settings, lease) == "requeued"
    (retry,) = events(logs, "worker.retry_scheduled")
    assert (retry["error_type"], retry["attempts"], retry["delay_s"]) == ("ClaimsUnverified", 1, 15.0)
    assert retry["error"] == "1 of 2 claims unverified after attempt 1"
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts, article.last_error_type) == ("queued", 1, None)
    assert 14 < available_in_s(raw, AID) <= 15

    make_available(raw, AID)
    lease = await hooked.claim_next(worker_id="w2", lease_s=60, max_attempts=3)
    assert lease is not None
    fake = fake_llm()
    assert await work(hooked, fake, settings, lease) == "done"
    assert calls(fake) == {"verify@v1": 1, "synth@v1": 1}


async def test_a_crash_loop_ends_failed_at_the_cap(hooked: HookedStore, settings: Settings, raw: Engine) -> None:
    await hooked.create_article(ARTICLE, k=K)
    fake = fake_llm(extract=LLMTimeout("request timed out"))
    outcomes: list[str] = []
    with capture_logs() as logs:
        for _ in range(3):
            lease = await hooked.claim_next(worker_id="w", lease_s=60, max_attempts=3)
            assert lease is not None
            outcomes.append(await work(hooked, fake, settings, lease))
            make_available(raw, AID)
    assert outcomes == ["requeued", "requeued", "failed"]
    assert [e["delay_s"] for e in events(logs, "worker.retry_scheduled")] == [15.0, 30.0]
    (failed,) = events(logs, "worker.article_failed")
    assert (failed["error_type"], failed["attempts"]) == ("LLMTimeout", 3)
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.last_error_type, article.last_error) == (
        "failed",
        "LLMTimeout",
        "request timed out",
    )


async def test_bad_input_fails_at_once(hooked: HookedStore, migrated: str) -> None:
    settings = worker_settings(migrated, extract=ExtractStep(max_article_chars=20))
    lease = await claim(hooked, ARTICLE)
    fake = fake_llm()
    assert await work(hooked, fake, settings, lease) == "failed"
    assert fake.calls == []
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts, article.last_error_type) == ("failed", 1, "ArticleInputError")


async def test_data_the_database_rejects_is_retried_then_failed(
    hooked: HookedStore, migrated: str, raw: Engine
) -> None:
    settings = worker_settings(migrated, queue=QueueConfig(poll_interval_s=0.01, max_attempts=2))
    nul = "Grace Hopper joined the Navy\x00 reserve in 1943."
    fake = fake_llm(extract=extracted([nul]))
    lease = await claim(hooked, ARTICLE, max_attempts=2)
    assert await work(hooked, fake, settings, lease) == "requeued"
    make_available(raw, AID)
    lease = await hooked.claim_next(worker_id="w", lease_s=60, max_attempts=2)
    assert lease is not None
    assert await work(hooked, fake, settings, lease) == "failed"
    article = await hooked.get_article(AID)
    assert article is not None
    assert article.last_error_type == "StoreIntegrityError"


async def test_a_config_error_requeues_with_a_refund_and_stops_the_worker(
    hooked: HookedStore, settings: Settings, raw: Engine
) -> None:
    await hooked.create_article(ARTICLE, k=K)
    fake = fake_llm(extract=LLMRequestError("invalid api key"))
    with capture_logs() as logs, pytest.raises(LLMRequestError):
        await once(hooked, fake, settings)
    (config_error,) = events(logs, "worker.config_error")
    assert config_error["error_type"] == "LLMRequestError"
    assert "exc_info" not in config_error
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts, article.lease_owner) == ("queued", 0, None)
    assert available_in_s(raw, AID) <= 0
    assert hooked.calls_to("requeue") == [("requeue", (0, True))]


async def test_only_a_real_bug_logs_a_traceback(hooked: HookedStore, migrated: str, raw: Engine) -> None:
    settings = worker_settings(migrated, queue=QueueConfig(poll_interval_s=0.01, max_attempts=5))
    lease = await claim(hooked, ARTICLE, max_attempts=5)

    async def bug(*_: Any) -> None:
        raise KeyError("a bug in a step")

    hooked.hook_before("save_extraction", bug)
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(), settings, lease) == "requeued"
    (retry,) = events(logs, "worker.retry_scheduled")
    assert isinstance(retry["exc_info"], KeyError)

    hooked.before.clear()
    make_available(raw, AID)
    lease = await hooked.claim_next(worker_id="w", lease_s=60, max_attempts=5)
    assert lease is not None
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(extract=LLMTimeout("slow")), settings, lease) == "requeued"
    assert "exc_info" not in events(logs, "worker.retry_scheduled")[0]


async def test_a_database_failure_mid_run_abandons_the_article(hooked: HookedStore, settings: Settings) -> None:
    lease = await claim(hooked, ARTICLE)

    async def down(*_: Any) -> None:
        raise StoreUnavailable("connection refused")

    hooked.hook_before("save_vote", down)
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(), settings, lease) == "abandoned"
    assert transitions(logs) == ["extracting", "verifying"]
    assert hooked.calls_to("requeue", "mark_failed") == []
    assert events(logs, "worker.abandoned")[0]["error_type"] == "StoreUnavailable"
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.lease_owner) == ("verifying", "test-worker")


async def test_once_stops_on_an_abandoned_article(hooked: HookedStore, settings: Settings) -> None:
    await hooked.create_article(ARTICLE, k=K)

    async def down(*_: Any) -> None:
        raise StoreUnavailable("connection refused")

    hooked.hook_before("save_vote", down)
    with pytest.raises(StoreUnavailable, match="connection refused"):
        await once(hooked, fake_llm(), settings)


async def test_the_long_running_loop_keeps_going_after_an_abandoned_article(
    hooked: HookedStore, settings: Settings
) -> None:
    await hooked.create_article(ARTICLE, k=K)
    stop = asyncio.Event()

    async def down(*_: Any) -> None:
        raise StoreUnavailable("connection refused")

    claims = 0

    async def count_claims(*_: Any) -> None:
        nonlocal claims
        claims += 1
        if claims >= 3:
            stop.set()

    hooked.hook_before("save_vote", down)
    hooked.hook_after("claim_next", count_claims)
    result = await run_worker(
        store=hooked, client=fake_llm(), settings=settings, stop=stop, once=False, worker_id="test-worker"
    )
    assert result == "stopped"
    assert claims >= 3


async def test_the_long_running_loop_keeps_going_after_a_claim_error(hooked: HookedStore, settings: Settings) -> None:
    stop = asyncio.Event()
    claims = 0

    async def flaky(*_: Any) -> None:
        nonlocal claims
        claims += 1
        if claims == 1:
            raise StoreUnavailable("connection refused")
        stop.set()

    hooked.hook_before("claim_next", flaky)
    with capture_logs() as logs:
        result = await run_worker(
            store=hooked, client=fake_llm(), settings=settings, stop=stop, once=False, worker_id="test-worker"
        )
    assert result == "stopped"
    assert claims == 2
    assert events(logs, "worker.claim_failed")[0]["error_type"] == "StoreUnavailable"


async def test_once_raises_a_claim_error(hooked: HookedStore, settings: Settings) -> None:
    async def down(*_: Any) -> None:
        raise StoreUnavailable("connection refused")

    hooked.hook_before("claim_next", down)
    with pytest.raises(StoreUnavailable):
        await once(hooked, fake_llm(), settings)


# Lease upkeep (AC-7)


def slow_verify(call: FakeCall) -> float:
    return 5.0 if call.prompt_id == "verify@v1" else 0.0


async def test_a_lost_heartbeat_cancels_the_votes_in_flight(
    hooked: HookedStore, settings: Settings, raw: Engine
) -> None:
    lease = await claim(hooked, ARTICLE)
    hooked.forced_heartbeat = False
    started = time.monotonic()
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(delay_s=slow_verify), settings, lease) == "lost"
    assert time.monotonic() - started < 2
    assert events(logs, "worker.lease_lost")[0]["source"] == "heartbeat"
    assert hooked.calls_to("requeue", "mark_failed") == []
    assert transitions(logs) == ["extracting"] or transitions(logs) == ["extracting", "verifying"]
    assert vote_count(raw) == 0


async def test_a_status_write_raising_lease_lost_stops_the_run(hooked: HookedStore, settings: Settings) -> None:
    lease = await claim(hooked, ARTICLE)

    async def lost(to: ArticleStatus) -> None:
        if to == "verifying":
            raise LeaseLost(AID)

    hooked.hook_before("transition", lost)
    fake = fake_llm()
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease) == "lost"
    assert events(logs, "worker.lease_lost")[0]["source"] == "status_write"
    assert calls(fake) == {"extract@v1": 1}
    assert hooked.calls_to("requeue", "mark_failed") == []


async def test_a_heartbeat_racing_the_end_leaves_it_done(hooked: HookedStore, settings: Settings) -> None:
    """Once the `done` write starts, the heartbeat is gone: a `False` beat now can never make it `lost`."""
    lease = await claim(hooked, ARTICLE)

    async def slow_done(to: ArticleStatus) -> None:
        if to == "done":
            hooked.forced_heartbeat = False
            await asyncio.sleep(0.1)  # many heartbeat intervals: a live heartbeat would answer False now

    hooked.hook_before("transition", slow_done)
    assert await work(hooked, fake_llm(), settings, lease, heartbeat_interval_s=0.005) == "done"
    beats_after_done = [i for i, (name, args) in enumerate(hooked.log) if name == "transition" and args == ("done",)]
    assert not any(name == "heartbeat" for name, _ in hooked.log[beats_after_done[0] :])


async def test_heartbeat_errors_are_retried(hooked: HookedStore, settings: Settings) -> None:
    lease = await claim(hooked, ARTICLE)
    beats = 0

    async def flaky(*_: Any) -> None:
        nonlocal beats
        beats += 1
        if beats == 1:
            raise StoreUnavailable("blip")

    hooked.hook_before("heartbeat", flaky)
    fake = fake_llm(delay_s=lambda c: 0.05 if c.prompt_id == "verify@v1" else 0.0)
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease, heartbeat_interval_s=0.01) == "done"
    assert events(logs, "worker.heartbeat_error")[0]["error_type"] == "StoreUnavailable"
    assert beats >= 2


@pytest.mark.parametrize("failure", ["error", "hang"])
async def test_the_lease_is_lost_at_the_local_deadline(hooked: HookedStore, migrated: str, failure: str) -> None:
    settings = worker_settings(migrated, queue=QueueConfig(lease_s=2, heartbeat_s=1, poll_interval_s=0.01))
    lease = await claim(hooked, ARTICLE, lease_s=2)

    async def broken(*_: Any) -> None:
        if failure == "error":
            raise StoreUnavailable("down")
        await asyncio.sleep(30)

    hooked.hook_before("heartbeat", broken)
    started = time.monotonic()
    with capture_logs() as logs:
        outcome = await work(
            hooked,
            fake_llm(delay_s=slow_verify),
            settings,
            lease,
            heartbeat_interval_s=0.05,
            lease_started_at=started - 1.7,  # the lease as this worker can prove it ends in 0.3 seconds
        )
    assert outcome == "lost"
    assert time.monotonic() - started < 1.5
    expected = "StoreUnavailable" if failure == "error" else "TimeoutError"
    assert events(logs, "worker.heartbeat_error")[0]["error_type"] == expected
    assert events(logs, "worker.lease_lost")[0]["source"] == "heartbeat"


async def test_duplicate_delivery_keeps_exactly_k_votes(hooked: HookedStore, settings: Settings, raw: Engine) -> None:
    """A's lease expires while its votes are in flight; B claims and finishes. A ends lost and writes no status.

    A's heartbeat is stalled (it answers True without reaching the database) until B holds the lease, as when a
    worker pauses; then it reaches the database again, finds the lease gone, and A is cancelled.
    """
    store_b = await HookedStore.connect(settings)
    voting = asyncio.Event()

    def delay_a(call: FakeCall) -> float:
        if call.prompt_id != "verify@v1":
            return 0.0
        voting.set()  # called once the call is in flight
        return 0.5

    hooked.forced_heartbeat = True
    lease_a = await claim(hooked, ARTICLE, worker_id="worker-a")
    a = asyncio.create_task(work(hooked, fake_llm(delay_s=delay_a), settings, lease_a, heartbeat_interval_s=0.05))
    try:
        await voting.wait()
        expire_lease(raw, AID)
        lease_b = await store_b.claim_next(worker_id="worker-b", lease_s=60, max_attempts=3)
        assert lease_b is not None
        assert lease_b.article.attempts == 2
        mark = len(hooked.log)
        hooked.forced_heartbeat = None
        assert await work(store_b, fake_llm(), settings, lease_b) == "done"
        assert await a == "lost"

        assert not [name for name, _ in hooked.log[mark:] if name in ("transition", "requeue", "mark_failed")]
        result = await store_b.get_result(AID)
        assert result is not None
        assert result.article.status == "done"
        assert [len(v.votes) for v in result.verdicts] == [K, K]
        assert vote_count(raw) == 2 * K
    finally:
        a.cancel()
        await asyncio.gather(a, return_exceptions=True)
        await store_b.aclose()


# Shutdown (AC-11)


async def test_stop_mid_pass_requeues_with_a_refund_and_keeps_votes(
    hooked: HookedStore, settings: Settings, raw: Engine
) -> None:
    await hooked.create_article(ARTICLE, k=K)
    stop = asyncio.Event()
    started = 0

    def delay(call: FakeCall) -> float:
        nonlocal started
        if call.prompt_id != "verify@v1":
            return 0.0
        started += 1
        return 0.0 if started <= 2 else 5.0

    async def stop_after_a_vote(*_: Any) -> None:
        stop.set()

    hooked.hook_after("save_vote", stop_after_a_vote)
    result = await run_worker(
        store=hooked, client=fake_llm(delay_s=delay), settings=settings, stop=stop, once=False, worker_id="w"
    )
    assert result == "stopped"
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts, article.lease_owner) == ("queued", 0, None)
    assert 1 <= vote_count(raw) < 2 * K
    assert hooked.calls_to("requeue") == [("requeue", (0, True))]


async def test_stop_during_a_claim_requeues_before_any_step(hooked: HookedStore, settings: Settings) -> None:
    await hooked.create_article(ARTICLE, k=K)
    stop = asyncio.Event()

    async def stop_now(*_: Any) -> None:
        stop.set()

    hooked.hook_after("claim_next", stop_now)
    fake = fake_llm()
    result = await run_worker(store=hooked, client=fake, settings=settings, stop=stop, once=False, worker_id="w")
    assert result == "stopped"
    assert fake.calls == []
    assert hooked.calls_to("transition") == []
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts) == ("queued", 0)


async def test_stop_during_the_done_write_lets_it_finish(hooked: HookedStore, settings: Settings) -> None:
    await hooked.create_article(ARTICLE, k=K)
    stop = asyncio.Event()

    async def stop_while_finishing(to: ArticleStatus) -> None:
        if to == "done":
            stop.set()
            await asyncio.sleep(0.05)

    hooked.hook_before("transition", stop_while_finishing)
    with capture_logs() as logs:
        result = await run_worker(
            store=hooked, client=fake_llm(), settings=settings, stop=stop, once=False, worker_id="w"
        )
    assert result == "stopped"
    article = await hooked.get_article(AID)
    assert article is not None
    assert article.status == "done"
    assert hooked.calls_to("requeue") == []
    assert len(events(logs, "worker.article_done")) == 1  # the stop does not skip the success log


async def test_stop_while_idle_returns_stopped(hooked: HookedStore, settings: Settings) -> None:
    stop = asyncio.Event()
    stop.set()
    result = await run_worker(store=hooked, client=fake_llm(), settings=settings, stop=stop, once=False, worker_id="w")
    assert result == "stopped"
    assert hooked.calls_to("claim_next") == []


# Gaps filled by /test: rarer branches of AC-6, AC-7, AC-8, AC-10, AC-11


async def test_a_refused_move_to_a_status_already_reached_goes_on(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-6 (a `False` transition re-reads; the status already equals the target, so the run goes on)."""
    lease = await claim(hooked, ARTICLE)

    async def move_first(to: ArticleStatus) -> None:
        if to == "verifying":  # someone (a repeat) already made this move, so the real call answers False
            assert await PostgresStore.transition(hooked, AID, "verifying", lease_token=lease.token)

    hooked.hook_before("transition", move_first)
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(), settings, lease) == "done"
    refused = [e for e in logs if e["event"] == "store.transition" and not e["changed"]]
    assert [e["to"] for e in refused] == ["verifying"]


async def test_a_refused_move_is_a_step_refused_retry_with_a_traceback(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-6, AC-8 (`StepRefused` means a bug: retried with backoff, logged with its traceback)."""
    lease = await claim(hooked, ARTICLE)
    hooked.refused_moves = frozenset({"synthesising"})
    fake = fake_llm()
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease) == "requeued"
    (retry,) = events(logs, "worker.retry_scheduled")
    assert retry["error_type"] == "StepRefused"
    assert isinstance(retry["exc_info"], Exception)
    assert calls(fake)["synth@v1"] == 0


async def test_a_vanished_result_is_an_article_not_found_retry(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-5, AC-6 (`get_result` returning None raises `ArticleNotFound`, which is a retry, not an abandon)."""
    lease = await claim(hooked, ARTICLE)
    hooked.hidden_result = True
    fake = fake_llm()
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease) == "requeued"
    (retry,) = events(logs, "worker.retry_scheduled")
    assert retry["error_type"] == "ArticleNotFound"
    assert "exc_info" not in retry
    assert fake.calls == []


async def test_a_rejected_summary_retries_and_resumes_with_only_synth(
    hooked: HookedStore, settings: Settings, raw: Engine
) -> None:
    """covers: AC-8, AC-9 (`SummaryCheckError` is a retry; the next run keeps every vote and pays only for synth)."""
    lease = await claim(hooked, ARTICLE)
    rejected = fake_llm(synth=synthesised("Exactly 7 claims were wrong."))
    with capture_logs() as logs:
        assert await work(hooked, rejected, settings, lease) == "requeued"
    (retry,) = events(logs, "worker.retry_scheduled")
    assert retry["error_type"] == "SummaryCheckError"
    assert "exc_info" not in retry
    assert calls(rejected)["synth@v1"] == 2

    make_available(raw, AID)
    lease = await hooked.claim_next(worker_id="w", lease_s=60, max_attempts=3)
    assert lease is not None
    fake = fake_llm()
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease) == "done"
    assert calls(fake) == {"synth@v1": 1}
    assert transitions(logs) == ["synthesising", "done"]


async def test_a_heartbeat_that_finds_no_article_means_the_lease_is_gone(
    hooked: HookedStore, settings: Settings
) -> None:
    """covers: AC-7 (`ArticleNotFound` from a heartbeat is a lost lease, not a heartbeat error to retry)."""
    lease = await claim(hooked, ARTICLE)

    async def gone(*_: Any) -> None:
        raise ArticleNotFound(AID)

    hooked.hook_before("heartbeat", gone)
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(delay_s=slow_verify), settings, lease) == "lost"
    assert events(logs, "worker.heartbeat_error") == []
    assert events(logs, "worker.lease_lost")[0]["source"] == "heartbeat"


async def test_no_task_outlives_process_article(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-7 (the work and heartbeat tasks are gone when `process_article` returns, on every path)."""
    lease = await claim(hooked, ARTICLE)
    hooked.forced_heartbeat = False
    before = asyncio.all_tasks()
    assert await work(hooked, fake_llm(delay_s=slow_verify), settings, lease) == "lost"
    await asyncio.sleep(0)
    leftover = [t for t in asyncio.all_tasks() - before if not t.done()]
    assert leftover == []


@pytest.mark.parametrize(
    ("error", "outcome"),
    [(LeaseLost(AID), "lost"), (StoreError("could not be requeued"), "abandoned")],
    ids=["lease lost", "store error"],
)
async def test_a_failing_retry_requeue_is_lost_or_abandoned(
    hooked: HookedStore, settings: Settings, error: Exception, outcome: str
) -> None:
    """covers: AC-8 (`LeaseLost` from the final write is `lost`; any other store error is `abandoned`)."""
    lease = await claim(hooked, ARTICLE)

    async def fail(*_: Any) -> None:
        raise error

    hooked.hook_before("requeue", fail)
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(extract=LLMTimeout("slow")), settings, lease) == outcome
    assert events(logs, "worker.retry_scheduled") == []
    if outcome == "lost":
        assert events(logs, "worker.lease_lost")[0]["source"] == "status_write"
    else:
        assert events(logs, "worker.abandoned")[0]["error_type"] == "StoreError"


async def test_once_raises_the_store_error_behind_an_abandoned_final_write(
    hooked: HookedStore, settings: Settings
) -> None:
    """covers: AC-10 (with `once`, an abandoned article raises the store error that caused it)."""
    await hooked.create_article(ARTICLE, k=K)

    async def fail(*_: Any) -> None:
        raise StoreError("could not be requeued")

    hooked.hook_before("requeue", fail)
    with pytest.raises(StoreError, match="could not be requeued"):
        await once(hooked, fake_llm(extract=LLMTimeout("slow")), settings)


async def test_a_missing_prompt_mid_run_stops_the_worker_with_a_refund(hooked: HookedStore, migrated: str) -> None:
    """covers: AC-5, AC-8 (`PromptError` is a `stop_worker`: refunded requeue, then raised, no traceback)."""
    settings = worker_settings(migrated, synth=SynthStep(prompt="v99"))
    await hooked.create_article(ARTICLE, k=K)
    with capture_logs() as logs, pytest.raises(PromptError):
        await once(hooked, fake_llm(), settings)
    (config_error,) = events(logs, "worker.config_error")
    assert config_error["error_type"] == "UnknownPrompt"  # a PromptError subclass
    assert "exc_info" not in config_error
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts) == ("queued", 0)


async def test_long_errors_are_cut_in_logs_but_kept_longer_in_the_store(hooked: HookedStore, migrated: str) -> None:
    """covers: AC-8 (log `error` is cut to 200 characters; `mark_failed` keeps the first 1000)."""
    settings = worker_settings(migrated, queue=QueueConfig(poll_interval_s=0.01, max_attempts=1))
    lease = await claim(hooked, ARTICLE, max_attempts=1)
    message = "e" * 1500
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(extract=LLMTimeout(message)), settings, lease) == "failed"
    (failed,) = events(logs, "worker.article_failed")
    assert failed["error"] == "e" * 200
    article = await hooked.get_article(AID)
    assert article is not None
    assert article.last_error == "e" * 1000


@pytest.mark.parametrize("once_mode", [True, False], ids=["once", "long running"])
async def test_a_value_error_from_claim_next_propagates(
    hooked: HookedStore, settings: Settings, once_mode: bool
) -> None:
    """covers: AC-10 (bad claim arguments are a bug: never swallowed, even by the long running loop)."""

    async def bug(*_: Any) -> None:
        raise ValueError("lease_s must be positive")

    hooked.hook_before("claim_next", bug)
    with pytest.raises(ValueError, match="lease_s"):
        await run_worker(
            store=hooked, client=fake_llm(), settings=settings, stop=asyncio.Event(), once=once_mode, worker_id="w"
        )


async def test_a_failing_stop_requeue_is_logged_and_ignored(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-11 (a `LeaseLost` from the requeue on stop is logged; the sweep recovers the article)."""
    await hooked.create_article(ARTICLE, k=K)
    stop = asyncio.Event()

    async def stop_now(*_: Any) -> None:
        stop.set()

    async def lost(*_: Any) -> None:
        raise LeaseLost(AID)

    hooked.hook_after("claim_next", stop_now)
    hooked.hook_before("requeue", lost)
    with capture_logs() as logs:
        result = await run_worker(
            store=hooked, client=fake_llm(), settings=settings, stop=stop, once=False, worker_id="w"
        )
    assert result == "stopped"
    assert events(logs, "worker.stop_requeue_failed")[0]["error_type"] == "LeaseLost"


# Review fixes (docs/reviews/2026-12-18-feat-resumable-pipeline-worker.md)


async def test_stop_during_a_retry_requeue_still_logs_it(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-11, AC-16 (a final write that finishes under a stop still logs `worker.retry_scheduled`)."""
    await hooked.create_article(ARTICLE, k=K)
    stop = asyncio.Event()

    async def stop_while_requeueing(*_: Any) -> None:
        stop.set()
        await asyncio.sleep(0.05)

    hooked.hook_before("requeue", stop_while_requeueing)
    with capture_logs() as logs:
        result = await run_worker(
            store=hooked, client=fake_llm(extract=LLMTimeout("slow")), settings=settings, stop=stop, once=False,
            worker_id="w",
        )  # fmt: skip
    assert result == "stopped"
    assert hooked.calls_to("requeue") == [("requeue", (15.0, False))]  # the retry only, no second stop requeue
    (retry,) = events(logs, "worker.retry_scheduled")
    assert retry["error_type"] == "LLMTimeout"


async def test_a_bug_in_the_heartbeat_goes_through_the_failure_policy(hooked: HookedStore, settings: Settings) -> None:
    """covers: AC-7, AC-8 (a heartbeat that raises something other than a store error is a `retry`, not a crash)."""
    lease = await claim(hooked, ARTICLE)

    async def bug(*_: Any) -> None:
        raise ValueError("heartbeat bug")

    hooked.hook_before("heartbeat", bug)
    fake = fake_llm(delay_s=lambda c: 0.2 if c.prompt_id == "verify@v1" else 0.0)
    with capture_logs() as logs:
        assert await work(hooked, fake, settings, lease, heartbeat_interval_s=0.01) == "requeued"
    assert events(logs, "worker.heartbeat_failed")[0]["error_type"] == "ValueError"
    (retry,) = events(logs, "worker.retry_scheduled")
    assert retry["error_type"] == "ValueError"
    assert "exc_info" in retry  # a real bug keeps its traceback
    article = await hooked.get_article(AID)
    assert article is not None
    assert (article.status, article.attempts) == ("queued", 1)


async def test_run_worker_drives_each_lease_through_process_article(
    hooked: HookedStore, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """covers: AC-10, AC-11 (the loop runs `process_article`, with the queue's heartbeat interval)."""
    import factcheck.worker.loop as loop

    seen: list[float] = []
    real = loop.process_article

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["heartbeat_interval_s"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(loop, "process_article", spy)
    await hooked.create_article(ARTICLE, k=K)
    assert await once(hooked, fake_llm(), settings) == "drained"
    assert seen == [settings.queue.heartbeat_s]


async def test_a_heartbeat_bug_after_the_final_write_began_is_logged_not_acted_on(
    hooked: HookedStore, settings: Settings
) -> None:
    """covers: AC-7, AC-16 (spec 0009 Follow-up: a late heartbeat bug is logged once; the outcome stays `done`)."""
    lease = await claim(hooked, ARTICLE)
    entered = asyncio.Event()

    async def bug_when_cancelled(*_: Any) -> None:
        entered.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise ValueError("heartbeat bug while stopping") from None

    async def wait_for_beat(to: ArticleStatus) -> None:
        if to == "verifying":
            await entered.wait()  # a beat is in flight before the work can reach its final write

    hooked.hook_before("heartbeat", bug_when_cancelled)
    hooked.hook_before("transition", wait_for_beat)
    with capture_logs() as logs:
        assert await work(hooked, fake_llm(), settings, lease, heartbeat_interval_s=0.01) == "done"
    (failed,) = events(logs, "worker.heartbeat_failed")
    assert failed["error_type"] == "ValueError"
    assert failed["ignored"] is True
    assert "exc_info" in failed  # a real bug keeps its traceback
    assert events(logs, "worker.retry_scheduled") == []
    assert len(events(logs, "worker.article_done")) == 1
    assert hooked.calls_to("requeue", "mark_failed") == []
