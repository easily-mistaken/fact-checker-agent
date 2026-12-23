"""In process chaos runs over the real worker (spec 0012, AC-1 to AC-5, AC-7 abandon path, AC-8, AC-9, AC-11, AC-12).

Two `run_worker` loops share one queue in one event loop. Each has its own `ChaosStore` (a `HookedStore` that
injects `StoreUnavailable` and records status writes) and its own client stack, `RetryingLLMClient` over
`FaultyLLM`. A janitor expires each abandoned lease, and a rendezvous stages real duplicate delivery.
Retry waits are milliseconds and lease time moves only by raw SQL on one row; nothing sleeps out a lease.
Raw SQL from async code runs in a thread: a blocking `UPDATE` on the loop's thread would wait on a row lock held
by a transaction that needs the same loop to commit, and hang the run.
"""

import asyncio
import contextlib
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from chaos_support import (
    CLAIMS,
    ChaosArticle,
    FaultKind,
    FaultLog,
    FaultPlan,
    FaultyLLM,
    MemoryCallLog,
    Snapshot,
    Verb,
    article_index,
    article_states,
    captured_log_problems,
    chaos_articles,
    chaos_fake,
    chaos_settings,
    check_run,
    failure_message,
    snapshot,
)
from db_support import K, expire_lease_if_owned
from pydantic import BaseModel
from sqlalchemy import Engine, text
from structlog.testing import capture_logs
from worker_support import HookedStore

from factcheck.db.store import PostgresStore
from factcheck.llm.client import LLMResult
from factcheck.llm.limiter import RateLimiter
from factcheck.llm.retry import RetryingLLMClient
from factcheck.models import LLMVerdict, Vote, VoteTask
from factcheck.store import StoreError, StoreUnavailable
from factcheck.worker.loop import run_worker

pytestmark = pytest.mark.db

ARTICLES = 5
WORKERS = 2
RUN_TIMEOUT_S = 30.0
POLL_S = 0.02
RENDEZVOUS_WAIT_S = 5.0
STOP_TIMEOUT_S = 10.0
STORE_FAULT_RATE = 0.02
STORE_FAULT_CAP = 3
FAULTABLE = frozenset(
    {"save_extraction", "save_vote", "save_claim_tally", "save_report", "transition", "requeue", "get_result"}
)
STATUS_WRITES = frozenset({"transition", "requeue", "mark_failed"})
RECORDED = STATUS_WRITES | {"claim_next", "heartbeat"}


@dataclass(frozen=True)
class Write:
    """One recorded store call, in order across both workers: status writes, claims, and heartbeats."""

    seq: int
    worker_id: str
    method: str
    article: int | None
    outcome: str
    """`ok` or the error type; a claim's or heartbeat's result otherwise (`none`, `extended`, `lost`)."""

    def describe(self) -> str:
        where = "-" if self.article is None else f"article {self.article}"
        return f"#{self.seq} {self.worker_id} {self.method} {where}: {self.outcome}"


@dataclass(frozen=True)
class Rendezvous:
    article_id: str
    holder: str
    other: str
    start: int
    """The write recorder's length when the holder's lease was expired."""


type ExtraFault = Callable[["ChaosStore", str, str, tuple[Any, ...]], bool]
"""A forced store fault for the oracle self tests: `(store, method, when, args) -> fault now?`."""


@dataclass
class Harness:
    """Shared state of one in process run: faults, snapshots, the write recorder, and the rendezvous."""

    raw: Engine
    articles: list[ChaosArticle]
    plan: FaultPlan
    store_faults: bool = True
    duplicates: bool = True
    extra_fault: ExtraFault | None = None
    calls: MemoryCallLog = field(default_factory=MemoryCallLog)
    faults: FaultLog = field(default_factory=FaultLog)
    writes: list[Write] = field(default_factory=list[Write])
    snapshots: list[Snapshot] = field(default_factory=list[Snapshot])
    fired_store_faults: int = 0
    enabled: bool = True
    force_store_fault: bool = False
    abandoned: dict[str, str] = field(default_factory=dict[str, str])
    staging: set[str] = field(default_factory=set[str])
    """Holders of a rendezvous, until their next claim: no store fault may cut the staging or the fencing short."""
    store_calls: Counter[tuple[int, str]] = field(default_factory=Counter[tuple[int, str]])
    triggers: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    rearmed: set[int] = field(default_factory=set[int])
    """Articles whose rendezvous was cancelled or found no lease: the next verify request of either worker fires it."""
    open: Rendezvous | None = None
    claimed: asyncio.Event = field(default_factory=asyncio.Event)
    rendezvous: list[Rendezvous] = field(default_factory=list[Rendezvous])

    def __post_init__(self) -> None:
        if self.duplicates:
            self.triggers = self.plan.duplicate_triggers(len(self.articles), K)
            self.faults.add(f"duplicate triggers (article, holder verify request): {self.triggers}")

    def index_of(self, article_id: str | None) -> int | None:
        return next((a.index for a in self.articles if a.id == article_id), None)

    def by_id(self, article_id: str) -> ChaosArticle:
        return next(a for a in self.articles if a.id == article_id)

    # The write recorder

    def record(self, store: "ChaosStore", method: str, outcome: str, article_id: str | None) -> None:
        if method in RECORDED:
            self.writes.append(Write(len(self.writes), store.worker_id, method, self.index_of(article_id), outcome))

    # Store faults (AC-5)

    def fault_point(self, store: "ChaosStore", method: str, when: str, n: int, args: tuple[Any, ...]) -> None:
        """Raise an injected `StoreUnavailable` here if the plan, the forced fault, or a self test says so."""
        if not self.enabled:
            return
        if store.worker_id in self.staging and self.extra_fault is None:
            return
        forced = self.extra_fault is not None and self.extra_fault(store, method, when, args)
        if not forced:
            if not self.store_faults or method not in FAULTABLE or self.fired_store_faults >= STORE_FAULT_CAP:
                return
            if method == "get_result" and when == "after":
                return
            planned = self.plan.store_fault(store.worker_index, method, n, rate=STORE_FAULT_RATE) == when
            if not (planned or self.force_store_fault):
                self._maybe_force(store, method, when, args)
                return
        self.fired_store_faults += 1
        self.force_store_fault = False
        article = store.current
        if article is not None:
            self.abandoned[store.worker_id] = article
        side = "before the call (not written)" if when == "before" else "after the call (written)"
        self.faults.add(
            f"store fault: {store.worker_id} {method}#{n} on article {self.index_of(article)}, StoreUnavailable {side}"
        )
        raise StoreUnavailable(f"injected store fault on {method}")

    def _maybe_force(self, store: "ChaosStore", method: str, when: str, args: tuple[Any, ...]) -> None:
        """No store fault yet when the last article starts verifying: force the next eligible call to fault."""
        last = self.articles[-1].id
        starts_verify = method == "transition" and when == "after" and args[:1] == ("verifying",)
        if starts_verify and store.current == last and self.fired_store_faults == 0:
            self.force_store_fault = True
            self.faults.add("store fault forced: none yet as the last article starts verifying")

    async def janitor(self, store: "ChaosStore") -> None:
        """Before a worker claims again: snapshot the article it abandoned, then expire that lease if still its own."""
        article_id = self.abandoned.pop(store.worker_id, None)
        if article_id is None:
            return
        article = self.by_id(article_id)
        mark = len(self.calls.entries)
        snap = await asyncio.to_thread(snapshot, self.raw, article, mark=mark, label=f"abandon by {store.worker_id}")
        if await asyncio.to_thread(expire_lease_if_owned, self.raw, article_id, store.worker_id):
            self.snapshots.append(snap)
            self.faults.add(f"janitor: expired {store.worker_id}'s abandoned lease on article {article.index}")
        else:
            self.faults.add(f"janitor: {store.worker_id} no longer holds article {article.index} (done or requeued)")

    # Duplicate delivery (AC-4)

    async def rendezvous_at(self, worker_id: str, article: int, n: int) -> None:
        """At a trigger: expire the holder's lease and wait until the other worker claims the same article."""
        if article in self.rearmed:
            self.rearmed.discard(article)
        elif (article, n) in self.triggers:
            self.triggers.remove((article, n))
        else:
            return
        where = f"article {article} at {worker_id}'s verify request {n}"
        if self.open is not None:
            self.faults.add(f"duplicate skipped: a rendezvous is already open ({where})")
            return
        article_id = self.articles[article - 1].id
        other = next(f"chaos-w{i}" for i in range(WORKERS) if f"chaos-w{i}" != worker_id)
        # Open it before the first await, so the other worker cannot open a second one meanwhile.
        opened = Rendezvous(article_id=article_id, holder=worker_id, other=other, start=len(self.writes))
        self.open = opened
        self.claimed = asyncio.Event()
        self.staging.add(worker_id)
        self.faults.add(f"duplicate: expiring {worker_id}'s lease on {where}, the request waits for {other}")
        try:
            if not self.enabled or not await asyncio.to_thread(expire_lease_if_owned, self.raw, article_id, worker_id):
                self.faults.add(f"duplicate skipped: {worker_id} holds no lease ({where}), re-armed")
                self.rearmed.add(article)
                return
            loop = asyncio.get_running_loop()
            deadline = loop.time() + RENDEZVOUS_WAIT_S
            while not self.claimed.is_set():
                left = deadline - loop.time()
                if left <= 0:
                    self.faults.add(f"duplicate timed out: {other} never claimed article {article}")
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.claimed.wait(), timeout=min(POLL_S, left))
                if not self.claimed.is_set():
                    # The holder's heartbeat extends an expired lease while its token still matches: expire again.
                    await asyncio.to_thread(expire_lease_if_owned, self.raw, article_id, worker_id)
            self.rendezvous.append(opened)
            self.faults.add(f"duplicate: {other} claimed article {article}, {worker_id}'s request goes on")
        except asyncio.CancelledError:
            if not self.claimed.is_set():
                self.faults.add(f"duplicate cancelled: {worker_id}'s paused request was cancelled ({where}), re-armed")
                self.rearmed.add(article)
            raise
        finally:
            self.open = None

    def on_claim(self, worker_id: str, article_id: str) -> None:
        if self.open is not None and self.open.article_id == article_id and worker_id == self.open.other:
            self.claimed.set()


class ChaosStore(HookedStore):
    """One worker's store: store faults before and after calls, the janitor, lease tracking, the write recorder."""

    harness: Harness
    worker_id: str
    worker_index: int
    current: str | None = None
    """The article of this worker's latest claim: the one every later call is about."""

    async def _around(self, name: str, call: Callable[[], Awaitable[Any]], *args: Any) -> Any:
        h = self.harness
        n = h.store_calls[(self.worker_index, name)]
        h.store_calls[(self.worker_index, name)] += 1
        if name == "claim_next":
            h.staging.discard(self.worker_id)
            await h.janitor(self)
        h.fault_point(self, name, "before", n, args)
        try:
            result = await call()
        except StoreError as exc:
            h.record(self, name, type(exc).__name__, self.current)
            raise
        if name == "claim_next":
            if result is not None:
                self.current = result.article.id
                h.on_claim(self.worker_id, result.article.id)
            h.record(self, name, "claimed" if result is not None else "none", self.current if result else None)
        elif name == "heartbeat":
            h.record(self, name, "extended" if result else "lost", self.current)
        else:
            h.record(self, name, "ok", self.current)
        h.fault_point(self, name, "after", n, args)
        return result


class DuplicateGate:
    """Answers every request; pauses a verify request at a duplicate trigger (counted per worker, per article)."""

    def __init__(self, harness: Harness) -> None:
        self._harness = harness
        self._verify_requests: Counter[int] = Counter()

    def verb(self, step: str, key: str) -> Verb:
        return "answer"

    async def pause(self, worker_id: str, step: str, key: str) -> None:
        if step != "verify":
            return
        article = article_index(key)
        n = self._verify_requests[article]
        self._verify_requests[article] += 1
        await self._harness.rendezvous_at(worker_id, article, n)


def all_finished(raw: Engine, articles: list[ChaosArticle]) -> bool:
    with raw.connect() as conn:
        statuses = conn.execute(
            text("SELECT status FROM articles WHERE id = ANY(:ids)"), {"ids": [a.id for a in articles]}
        ).scalars()
        return all(s in ("done", "failed") for s in statuses)


async def run_chaos(
    harness: Harness,
    url: str,
    *,
    store_class: type[ChaosStore] = ChaosStore,
    llm_class: type[FaultyLLM] = FaultyLLM,
) -> list[str]:
    """Run 2 workers until every article is terminal (30 s cap), stop them, and return every problem found."""
    settings = chaos_settings(url)
    problems: list[str] = []
    stores: list[ChaosStore] = []
    clients: list[RetryingLLMClient] = []
    counts: Counter[tuple[str, str]] = Counter()
    try:
        for i in range(WORKERS):
            store = await store_class.connect(settings)
            store.harness, store.worker_id, store.worker_index = harness, f"chaos-w{i}", i
            stores.append(store)
            inner = llm_class(
                chaos_fake(),
                plan=harness.plan,
                worker_id=store.worker_id,
                counts=counts,
                calls=harness.calls,
                faults=harness.faults,
                gate=DuplicateGate(harness) if harness.duplicates else None,
            )
            limiter = RateLimiter.from_config(settings.llm)
            clients.append(RetryingLLMClient(inner=inner, limiter=limiter, config=settings.llm))
        for article in harness.articles:
            await stores[0].create_article(article.body, k=K)

        stop = asyncio.Event()
        with capture_logs() as logs:
            workers = [
                asyncio.create_task(
                    run_worker(store=s, client=c, settings=settings, stop=stop, once=False, worker_id=s.worker_id)
                )
                for s, c in zip(stores, clients, strict=True)
            ]
            try:
                async with asyncio.timeout(RUN_TIMEOUT_S):
                    while True:  # the database cannot set an event: poll it
                        finished = await asyncio.to_thread(all_finished, harness.raw, harness.articles)
                        if finished or any(w.done() for w in workers):
                            break
                        await asyncio.sleep(POLL_S)
            except TimeoutError:
                problems.append(f"AC-1: the articles did not all finish within {RUN_TIMEOUT_S:.0f} seconds")
            harness.enabled = False
            stop.set()
            done, pending = await asyncio.wait(workers, timeout=STOP_TIMEOUT_S)
            for w in pending:
                w.cancel()
                problems.append("AC-11: a worker did not stop within 10 seconds of the stop event")
            for s, w in zip(stores, workers, strict=True):
                if w not in done:
                    continue
                if w.exception() is not None:
                    problems.append(f"AC-11: {s.worker_id}'s run_worker raised {w.exception()!r}")
                elif w.result() != "stopped":
                    problems.append(f"AC-11: {s.worker_id}'s run_worker returned {w.result()!r}, not 'stopped'")
            if pending:
                await asyncio.wait(pending)
        problems.extend(captured_log_problems(logs))
    finally:
        for c in clients:
            await c.aclose()
        for s in stores:
            await s.aclose()
    problems.extend(check_run(harness.raw, harness.articles, harness.calls.entries, harness.snapshots, K))
    return problems


def duplicate_problems(harness: Harness) -> list[str]:
    """AC-4: each rendezvous made both workers hold the article, and the stale one was fenced."""
    if not harness.rendezvous:
        return ["AC-1: no duplicate delivery happened (every trigger was skipped or timed out, see the faults)"]
    problems: list[str] = []
    for r in harness.rendezvous:
        index = harness.index_of(r.article_id)
        second = next(
            (
                w
                for w in harness.writes[r.start :]
                if w.worker_id == r.other and w.method == "claim_next" and w.article == index
            ),
            None,
        )
        if second is None:
            problems.append(f"AC-4: no second claim of article {index} by {r.other} was recorded")
            continue
        if not any(
            w.worker_id == r.holder and w.method == "claim_next" and w.article == index
            for w in harness.writes[: second.seq]
        ):
            problems.append(f"AC-4: {r.holder} never claimed article {index} before {r.other} did")
        window: list[Write] = []
        for w in harness.writes[second.seq + 1 :]:
            if w.worker_id != r.holder:
                continue
            if w.method == "claim_next":
                break
            window.append(w)
        stale_ok = [w for w in window if w.method in STATUS_WRITES and w.outcome == "ok" and w.article == index]
        if stale_ok:
            problems.append(
                f"AC-4: stale {r.holder} made successful status writes on article {index} after the second claim:"
                f" {[w.describe() for w in stale_ok]}"
            )
        if not any(w.outcome == "LeaseLost" for w in window):
            problems.append(f"AC-4: stale {r.holder} never hit LeaseLost on article {index} after the second claim")
    return problems


def replay_command(request: pytest.FixtureRequest, seed: int) -> str:
    node = request.node
    path = node.path.relative_to(request.config.rootpath)
    return f"uv run pytest '{path}::{node.originalname}' --chaos-seed {seed}"


def fail_with(request: pytest.FixtureRequest, seed: int, harness: Harness, problems: list[str]) -> None:
    extra = [
        f"snapshots ({len(harness.snapshots)}):",
        *(f"  {s.describe()}" for s in harness.snapshots),
        f"write recorder ({len(harness.writes)}):",
        *(f"  {w.describe()}" for w in harness.writes if w.method != "heartbeat" or w.outcome == "lost"),
    ]
    pytest.fail(
        failure_message(
            seed=seed,
            replay=replay_command(request, seed),
            problems=problems,
            faults=harness.faults.events,
            states=article_states(harness.raw, harness.articles),
            extra=extra,
        ),
        pytrace=False,
    )


async def test_chaos_inprocess(
    chaos_seed: int, migrated: str, raw: Engine, clean: None, request: pytest.FixtureRequest
) -> None:
    """AC-1 to AC-5, AC-7, AC-11: LLM faults, store faults, and duplicate delivery; every article ends correct."""
    harness = Harness(
        raw=raw,
        articles=chaos_articles(chaos_seed, ARTICLES),
        plan=FaultPlan(chaos_seed, FaultPlan.in_process_rate(chaos_seed)),
    )
    harness.faults.add(f"llm fault rate {harness.plan.rate:.3f}")
    problems = await run_chaos(harness, migrated)
    if harness.fired_store_faults == 0:
        problems.append("AC-1: no store fault was injected")
    problems.extend(duplicate_problems(harness))
    if problems:
        fail_with(request, chaos_seed, harness, problems)


# Oracle self tests (AC-12): a broken component must make the checks fail.

SELF_TEST_SEED = 1


class IgnoresStoredVotes(ChaosStore):
    """A broken store: `vote_tasks` lists every sample of every unverified claim, paid or not."""

    async def vote_tasks(self, article_id: str) -> list[VoteTask]:
        result = await PostgresStore.get_result(self, article_id)
        assert result is not None
        assert result.extraction is not None
        verified = {v.claim_id for v in result.verdicts if v.status == "verified"}
        return [
            VoteTask(claim=c, sample_idx=i)
            for c in result.extraction.claims
            if c.id not in verified
            for i in range(result.article.k)
        ]


def after_last_vote_of(article: ChaosArticle) -> ExtraFault:
    """Fault once, after the save that leaves every sample of `article` with a stored vote."""
    saved: set[tuple[str, int]] = set()
    fired = False

    def fault(store: ChaosStore, method: str, when: str, args: tuple[Any, ...]) -> bool:
        nonlocal fired
        if fired or method != "save_vote" or when != "after" or store.current != article.id:
            return False
        vote: Vote = args[0]
        saved.add((vote.claim_id, vote.sample_idx))
        fired = len(saved) == CLAIMS * K
        return fired

    return fault


class ForcedFirstVerifyFault(FaultPlan):
    """The usual plan, plus a timeout on the first verify request of the first claim, so a retry is certain."""

    def __init__(self, seed: int, rate: float, claim: str) -> None:
        super().__init__(seed, rate)
        self._claim = claim

    def decide(self, step: str, key: str, n: int) -> FaultKind | None:
        if step == "verify" and key == self._claim and n == 0:
            return "timeout"
        return super().decide(step, key, n)


_FLIP: dict[LLMVerdict, LLMVerdict] = {"SUPPORTED": "REFUTED", "REFUTED": "UNVERIFIABLE", "UNVERIFIABLE": "SUPPORTED"}


class FlipsOnRetry(FaultyLLM):
    """A broken fake: any answered verify request with n >= 1 gets a different verdict."""

    def transform[T: BaseModel](self, step: str, n: int, result: LLMResult[T]) -> LLMResult[T]:
        if step != "verify" or n < 1:
            return result
        parsed: Any = result.parsed
        flipped = parsed.model_copy(update={"verdict": _FLIP[parsed.verdict]})
        return result.model_copy(update={"parsed": flipped})


async def test_oracle_catches_reverification(migrated: str, raw: Engine, clean: None) -> None:
    """AC-12 (a): a store that ignores stored votes re-verifies a complete article after its abandon; AC-7 trips."""
    articles = chaos_articles(SELF_TEST_SEED, ARTICLES)
    harness = Harness(
        raw=raw,
        articles=articles,
        plan=FaultPlan(SELF_TEST_SEED, FaultPlan.in_process_rate(SELF_TEST_SEED)),
        store_faults=False,
        duplicates=False,
        extra_fault=after_last_vote_of(articles[0]),
    )
    problems = await run_chaos(harness, migrated, store_class=IgnoresStoredVotes)
    assert harness.snapshots, "the forced fault must abandon article 1 and the janitor must snapshot it"
    assert any(p.startswith("AC-7: article 1 claim") for p in problems), problems


async def test_oracle_catches_wrong_verdicts(migrated: str, raw: Engine, clean: None) -> None:
    """AC-12 (b): a fake that changes its verdict on a retried answer stores wrong votes; AC-2 trips."""
    articles = chaos_articles(SELF_TEST_SEED, ARTICLES)
    rate = FaultPlan.in_process_rate(SELF_TEST_SEED)
    harness = Harness(
        raw=raw,
        articles=articles,
        plan=ForcedFirstVerifyFault(SELF_TEST_SEED, rate, articles[0].sentences[0]),
        store_faults=False,
        duplicates=False,
    )
    problems = await run_chaos(harness, migrated, llm_class=FlipsOnRetry)
    assert any(p.startswith("AC-2: article 1 claim 0") for p in problems), problems


async def clean_run(migrated: str, raw: Engine) -> Harness:
    """A run with no faults, which the oracle must pass, for the event log self tests to break."""
    harness = Harness(
        raw=raw,
        articles=chaos_articles(SELF_TEST_SEED, ARTICLES),
        plan=FaultPlan(SELF_TEST_SEED, 0.0),
        store_faults=False,
        duplicates=False,
    )
    assert await run_chaos(harness, migrated) == []
    return harness


def _problems_after(harness: Harness, sql: str) -> list[str]:
    with harness.raw.begin() as conn:
        conn.execute(text(sql), {"id": harness.articles[0].id})
    return check_run(harness.raw, harness.articles, harness.calls.entries, harness.snapshots, K)


async def test_oracle_catches_a_gap_in_the_event_log(migrated: str, raw: Engine, clean: None) -> None:
    """Spec 0014, AC-21: an event row deleted by raw SQL leaves a gap; the event check trips."""
    harness = await clean_run(migrated, raw)
    sql = "DELETE FROM article_events WHERE article_id = :id AND seq = 2"
    problems = await asyncio.to_thread(_problems_after, harness, sql)
    assert any(p.startswith("AC-21: article 1 events have seq") for p in problems), problems


async def test_oracle_catches_a_second_report_event(migrated: str, raw: Engine, clean: None) -> None:
    """Spec 0014, AC-21: a second report event inserted by raw SQL (numbered in order); the event check trips."""
    harness = await clean_run(migrated, raw)
    sql = (
        "WITH bumped AS (UPDATE articles SET event_seq = event_seq + 1 WHERE id = :id RETURNING event_seq)"
        " INSERT INTO article_events (article_id, seq, kind, data)"
        " SELECT :id, bumped.event_seq, 'report', e.data FROM bumped, article_events e"
        " WHERE e.article_id = :id AND e.kind = 'report'"
    )
    problems = await asyncio.to_thread(_problems_after, harness, sql)
    assert any(p.startswith("AC-21: article 1 events hold 2 report events") for p in problems), problems
    assert not any("have seq" in p for p in problems), "numbered in order, so only the report check trips"
