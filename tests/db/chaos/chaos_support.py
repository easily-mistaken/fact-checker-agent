"""Shared pieces of the fault injection suite (spec 0012): articles, faults, logs, snapshots, and the oracle.

Everything random is a hash of the run's seed, so a replay injects the same faults on the same requests.
The oracle (`check_run`) never trusts a worker's own view: it reads stored rows by raw SQL and the call log.
Both layers use this module: the in process tests import it, and `chaos_worker.py` imports it in each child.
"""

import asyncio
import hashlib
import json
import os
import re
import signal
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, Protocol, TextIO

import structlog
from db_support import POOL_SIZE
from pydantic import BaseModel
from sqlalchemy import Engine, text
from worker_support import claim_text_of, extracted, synthesised

from factcheck.config import Effort, LLMConfig, QueueConfig, Settings, WorkerConfig
from factcheck.llm.client import LLMError, LLMRateLimited, LLMResult, LLMServerError, LLMTimeout, Message
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome, fake_result
from factcheck.models import ArticleStatus, LLMVerdict, Verdict, VerifyAnswer, Vote, can_transition
from factcheck.pipeline.extract import article_id_for, canonical_article_text
from factcheck.pipeline.voting import tally

CLAIMS = 3
"""Claims per chaos article."""
_ARTICLE_TAG = re.compile(r"Chaos article (\d+) of seed (\d+)")
_FACT = re.compile(r"Chaos article (\d+) of seed (\d+) states fact (\d+)\.")
_LLM_VERDICTS: tuple[LLMVerdict, ...] = ("SUPPORTED", "REFUTED", "UNVERIFIABLE")
_STORED_VERDICT: dict[LLMVerdict, Verdict] = {
    "SUPPORTED": "supported",
    "REFUTED": "refuted",
    "UNVERIFIABLE": "unverifiable",
}


VICTIM_LLM_ATTEMPTS = 10
"""LLM requests per call for a victim whose kill stage counts ok votes (the most `LLMConfig` allows).

With the default 4, a vote faulted 4 times in a row is stored as failed (about 1 in 10,000 requests at a 10
percent fault rate), and a stage of "c*k + p ok votes" can then never arrive. With 10 it is about 1 in 10^10.
Survivors keep the default, so failed votes and their re-votes stay exercised.
"""


def chaos_settings(url: str, *, llm_max_attempts: int | None = None) -> Settings:
    """The settings every chaos worker runs with: millisecond retries, a 1 s heartbeat, a limiter that never paces."""
    llm = LLMConfig(backoff_base_s=0.005, backoff_max_s=0.02, rpm=100_000, tpm=100_000_000)
    if llm_max_attempts is not None:
        llm = llm.model_copy(update={"max_attempts": llm_max_attempts})
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=url,
        db_pool_size=POOL_SIZE,
        queue=QueueConfig(lease_s=60, heartbeat_s=1, poll_interval_s=0.01, max_attempts=10),
        worker=WorkerConfig(retry_base_s=0.01, retry_max_s=0.05),
        llm=llm,
    )


# Articles and their expected results


def sentence(seed: int, article: int, claim: int) -> str:
    return f"Chaos article {article} of seed {seed} states fact {claim}."


def llm_verdict(claim_text: str) -> LLMVerdict:
    """The fake's answer for a claim: a stable hash of its text (never `hash()`, which differs per process)."""
    digest = hashlib.sha256(claim_text.encode("utf-8")).digest()
    return _LLM_VERDICTS[digest[0] % len(_LLM_VERDICTS)]


def expected_verdict(claim_text: str) -> Verdict:
    return _STORED_VERDICT[llm_verdict(claim_text)]


@dataclass(frozen=True)
class ChaosArticle:
    """Article `index` (from 1) of a seed, and what the oracle expects of it."""

    seed: int
    index: int
    sentences: tuple[str, ...]

    @property
    def body(self) -> str:
        return canonical_article_text("\n".join(self.sentences) + "\n")

    @property
    def id(self) -> str:
        return article_id_for(self.body)

    def span(self, claim: int) -> tuple[int, int]:
        """Computed here from the body, never by the code under test."""
        start = self.body.index(self.sentences[claim])
        return start, start + len(self.sentences[claim])

    def expected(self, claim: int) -> Verdict:
        return expected_verdict(self.sentences[claim])


def chaos_articles(seed: int, count: int) -> list[ChaosArticle]:
    return [
        ChaosArticle(seed=seed, index=a, sentences=tuple(sentence(seed, a, c) for c in range(CLAIMS)))
        for a in range(1, count + 1)
    ]


# Requests: which step, which key


def step_of(prompt_id: str) -> str:
    return prompt_id.split("@", 1)[0]


def _article_tag(messages: Sequence[Message]) -> tuple[int, int]:
    for message in messages:
        found = _ARTICLE_TAG.search(message.content)
        if found is not None:
            return int(found.group(1)), int(found.group(2))
    raise AssertionError("a chaos request must name its article")


def request_key(step: str, messages: Sequence[Message]) -> str:
    """The claim text for verify; the article's first sentence for extract and synth."""
    if step == "verify":
        return claim_text_of(_fake_call(messages))
    article, seed = _article_tag(messages)
    return sentence(seed, article, 0)


def _fake_call(messages: Sequence[Message]) -> FakeCall:
    return FakeCall(
        prompt_id="verify@v1",
        messages=list(messages),
        schema=VerifyAnswer,
        model="",
        reasoning_effort=None,
        max_output_tokens=1,
        temperature=None,
        seed=None,
        started_at=0.0,
    )


def claim_index(claim_text: str) -> int:
    found = _FACT.fullmatch(claim_text)
    assert found is not None, f"not a chaos claim: {claim_text!r}"
    return int(found.group(3))


def article_index(key: str) -> int:
    found = _ARTICLE_TAG.match(key)
    assert found is not None, f"not a chaos key: {key!r}"
    return int(found.group(1))


def chaos_fake() -> FakeLLMClient:
    """Deterministic answers: every sentence is a claim, each claim's verdict is a hash of its text."""

    def extract(call: FakeCall) -> Outcome:
        article, seed = _article_tag(call.messages)
        return extracted([sentence(seed, article, c) for c in range(CLAIMS)])

    def verify(call: FakeCall) -> Outcome:
        claim = claim_text_of(call)
        answer = VerifyAnswer(verdict=llm_verdict(claim), confidence=0.9, reasoning="The chaos record says so.")
        return fake_result(answer, prompt_id="verify@v1", model="chaos-v", tokens_in=30, tokens_out=7)

    return FakeLLMClient({"extract@v1": extract, "verify@v1": verify, "synth@v1": lambda _: synthesised()})


# The fault plan

type FaultKind = Literal["rate_limited", "rate_limited_retry_after", "timeout", "server_error"]
type When = Literal["before", "after"]
_FAULT_KINDS: tuple[FaultKind, ...] = ("rate_limited", "rate_limited_retry_after", "timeout", "server_error")


@dataclass(frozen=True)
class KillParams:
    """Scenario (b) and (d) stages: `claims` (c) full claims, `partial` (p) votes of the next, `more` (m) after."""

    claims: int
    partial: int
    more: int


class FaultPlan:
    """Every random choice of a run, as a hash of (seed, parts), so the same request always gets the same fate."""

    def __init__(self, seed: int, rate: float) -> None:
        self.seed = seed
        self.rate = rate

    @staticmethod
    def in_process_rate(seed: int) -> float:
        """The in process layer's LLM fault rate for a seed, in [0.10, 0.30]."""
        return 0.10 + 0.20 * FaultPlan(seed, 0.0).unit("rate")

    def unit(self, *parts: object) -> float:
        """A number in [0, 1) from the seed and `parts`."""
        digest = hashlib.sha256("|".join(map(str, (self.seed, *parts))).encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") / 2**64

    def decide(self, step: str, key: str, n: int) -> FaultKind | None:
        if self.unit("llm", step, key, n) >= self.rate:
            return None
        return _FAULT_KINDS[int(self.unit("llm-kind", step, key, n) * len(_FAULT_KINDS))]

    def error(self, kind: FaultKind, step: str, key: str, n: int, *, prompt_id: str, model: str) -> LLMError:
        match kind:
            case "rate_limited":
                return LLMRateLimited("injected 429", retry_after=None, prompt_id=prompt_id, model=model)
            case "rate_limited_retry_after":
                after = 0.001 + 0.019 * self.unit("retry-after", step, key, n)
                return LLMRateLimited("injected 429", retry_after=after, prompt_id=prompt_id, model=model)
            case "timeout":
                return LLMTimeout("injected timeout", prompt_id=prompt_id, model=model)
            case "server_error":
                return LLMServerError("injected 503", prompt_id=prompt_id, model=model)

    def store_fault(self, worker: int, method: str, n: int, *, rate: float) -> When | None:
        """Whether the `n`th call to `method` on worker `worker` faults, and on which side of the write."""
        if self.unit("store", worker, method, n) >= rate:
            return None
        if method == "get_result":
            return "before"
        return "before" if self.unit("store-when", worker, method, n) < 0.5 else "after"

    def duplicate_triggers(self, articles: int, k: int) -> list[tuple[int, int]]:
        """1 or 2 (article index, verify request number in the holder) points, among the last two articles.

        The last articles are the ones a second worker can claim at once: a swept lease sorts behind every
        older queued article, so an early article would wait behind the whole queue.
        """
        count = 1 + int(self.unit("dup-count") * 2)
        first = max(1, articles - 1)
        triggers: list[tuple[int, int]] = []
        for i in range(count):
            article = first + int(self.unit("dup-article", i) * (articles - first + 1))
            n = int(self.unit("dup-n", i) * k)
            if (article, n) not in triggers:
                triggers.append((article, n))
        return triggers

    def kill_params(self, scenario: str, k: int) -> KillParams:
        claims = 1 + int(self.unit("kill-c", scenario) * 2)
        partial_range = k
        if scenario == "d":
            # The second victim must stop short of the last vote, so at least two votes stay owed after (b).
            partial_range = min(k, CLAIMS * k - claims * k - 1)
        partial = int(self.unit("kill-p", scenario) * partial_range)
        remaining = CLAIMS * k - (claims * k + partial)
        more = 1 + int(self.unit("kill-m", scenario) * max(1, min(3, remaining - 1)))
        return KillParams(claims=claims, partial=partial, more=more)


# Logs of what happened

type CallOutcome = Literal["answered", "held", "killed"] | FaultKind


@dataclass(frozen=True)
class CallEntry:
    """One request as `FaultyLLM` saw it, logged before it is answered, faulted, held, or killed on."""

    worker_id: str
    pid: int
    prompt_id: str
    key: str
    n: int
    outcome: CallOutcome
    sample_idx: int | None = None

    @property
    def step(self) -> str:
        return step_of(self.prompt_id)

    def describe(self) -> str:
        sample = "" if self.sample_idx is None else f" sample {self.sample_idx}"
        return f"{self.worker_id} {self.step}{sample} n={self.n} {self.key!r}: {self.outcome}"


class CallLog(Protocol):
    def append(self, entry: CallEntry) -> None: ...


@dataclass
class MemoryCallLog:
    entries: list[CallEntry] = field(default_factory=list[CallEntry])

    def append(self, entry: CallEntry) -> None:
        self.entries.append(entry)


class FileCallLog:
    """One JSON line per request, flushed before the request goes on, so it survives a SIGKILL."""

    def __init__(self, handle: TextIO) -> None:
        self._handle = handle

    def append(self, entry: CallEntry) -> None:
        self._handle.write(json.dumps(asdict(entry)) + "\n")
        self._handle.flush()


def read_call_log(path: Path) -> list[CallEntry]:
    """Every entry in a call log. A torn last line (the process was killed mid write) is skipped.

    Only the last line can be torn, and it is skipped the same way at a snapshot's mark and in the final read,
    so the marks stay consistent. A broken line anywhere else is real corruption and still raises.
    """
    if not path.exists():
        return []
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    entries: list[CallEntry] = []
    for i, line in enumerate(lines):
        try:
            fields = json.loads(line)
        except json.JSONDecodeError:
            if i == len(lines) - 1:
                break
            raise
        entries.append(CallEntry(**fields))
    return entries


@dataclass
class FaultLog:
    """Every injected fault, kill, and lease expiry, in order, for the failure message (AC-9)."""

    events: list[str] = field(default_factory=list[str])

    def add(self, event: str) -> None:
        self.events.append(event)


# The faulty client

type Verb = Literal["answer", "hold", "die"]


class Gate(Protocol):
    """What happens to a request that was not faulted: answer it (after `pause`), hold it forever, or die."""

    def verb(self, step: str, key: str) -> Verb: ...

    async def pause(self, worker_id: str, step: str, key: str) -> None: ...


class HoldGate:
    """A victim's rules (AC-6): die on the first answered request of a step, or answer some verify requests and
    hold the rest. Only answered requests count, since `FaultyLLM` checks for a fault first.

    `hold_claims` (c) answers every verify request of claims below index c and `hold_partial` (p) of claim c;
    `hold_after` (m) answers the first m verify requests of this process. Anything else on verify is held.
    """

    def __init__(
        self, *, die_on: str | None, hold_claims: int | None, hold_partial: int = 0, hold_after: int | None = None
    ) -> None:
        self._die_on = die_on
        self._hold_claims = hold_claims
        self._hold_partial = hold_partial
        self._hold_after = hold_after
        self._partial_answered = 0
        self._answered = 0

    def verb(self, step: str, key: str) -> Verb:
        if step == self._die_on:
            return "die"
        if step != "verify":
            return "answer"
        if self._hold_claims is not None:
            idx = claim_index(key)
            if idx < self._hold_claims:
                return "answer"
            if idx == self._hold_claims and self._partial_answered < self._hold_partial:
                self._partial_answered += 1
                return "answer"
            return "hold"
        if self._hold_after is not None:
            if self._answered < self._hold_after:
                self._answered += 1
                return "answer"
            return "hold"
        return "answer"

    async def pause(self, worker_id: str, step: str, key: str) -> None:
        return None


class FaultyLLM:
    """An `LLMClient` under `RetryingLLMClient` that injects transient faults decided by a `FaultPlan`.

    It never raises `LLMRequestError` or `LLMQuotaExceeded`: those stop a worker by design (specs 0009, 0011).
    The fault check runs first, so a faulted request never counts toward a gate's hold rules.
    """

    def __init__(
        self,
        inner: FakeLLMClient,
        *,
        plan: FaultPlan,
        worker_id: str,
        counts: Counter[tuple[str, str]],
        calls: CallLog,
        faults: FaultLog,
        gate: Gate | None = None,
    ) -> None:
        self.inner = inner
        self.worker_id = worker_id
        self._plan = plan
        self._counts = counts
        self._calls = calls
        self._faults = faults
        self._gate = gate

    async def aclose(self) -> None:
        await self.inner.aclose()

    async def complete[T: BaseModel](
        self,
        *,
        prompt_id: str,
        messages: list[Message],
        schema: type[T],
        model: str,
        reasoning_effort: Effort | None,
        max_output_tokens: int,
        temperature: float | None = None,
        seed: int | None = None,
    ) -> LLMResult[T]:
        step = step_of(prompt_id)
        key = request_key(step, messages)
        n = self._counts[(step, key)]
        self._counts[(step, key)] += 1
        # The worker binds the vote's sample while it calls; reading it here touches no code under test.
        sample = structlog.contextvars.get_contextvars().get("sample_idx")

        def log(outcome: CallOutcome) -> CallEntry:
            entry = CallEntry(self.worker_id, os.getpid(), prompt_id, key, n, outcome, sample)
            self._calls.append(entry)
            return entry

        kind = self._plan.decide(step, key, n)
        if kind is not None:
            self._faults.add(f"llm fault: {log(kind).describe()}")
            raise self._plan.error(kind, step, key, n, prompt_id=prompt_id, model=model)

        verb: Verb = "answer" if self._gate is None else self._gate.verb(step, key)
        if verb != "answer":
            log("killed" if verb == "die" else "held")
            if verb == "die":
                os.kill(os.getpid(), signal.SIGKILL)
            await asyncio.Event().wait()  # never set: in flight until the SIGKILL
        if self._gate is not None:
            await self._gate.pause(self.worker_id, step, key)
        log("answered")
        result = await self.inner.complete(
            prompt_id=prompt_id,
            messages=messages,
            schema=schema,
            model=model,
            reasoning_effort=reasoning_effort,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            seed=seed,
        )
        return self.transform(step, n, result)

    def transform[T: BaseModel](self, step: str, n: int, result: LLMResult[T]) -> LLMResult[T]:
        """The answer as given. The oracle self test overrides it to break the fake on purpose (AC-12)."""
        return result


# Snapshots and the oracle


@dataclass(frozen=True)
class Snapshot:
    """One article's state right after a kill or a janitor expiry (AC-7). `mark` is the call log length then."""

    article: ChaosArticle
    ok_samples: tuple[frozenset[int], ...] | None
    """The sample indexes with an ok vote, per claim by claim index; `None` when no extraction was stored."""
    tallied: int
    report: bool
    mark: int
    label: str

    @property
    def ok_counts(self) -> tuple[int, ...] | None:
        """Ok votes per claim, by claim index; `None` when no extraction was stored."""
        return None if self.ok_samples is None else tuple(len(s) for s in self.ok_samples)

    @property
    def extraction_stored(self) -> bool:
        return self.ok_samples is not None

    def describe(self) -> str:
        counts = "no extraction" if self.ok_counts is None else f"ok votes {list(self.ok_counts)}"
        return (
            f"snapshot {self.label}: article {self.article.index}, {counts}, {self.tallied} tallied, "
            f"report {'stored' if self.report else 'missing'}, call mark {self.mark}"
        )


def ok_vote_samples(raw: Engine, article_id: str) -> tuple[frozenset[int], ...] | None:
    """The sample indexes holding an ok vote, per claim by claim index; `None` when no extraction is stored."""
    with raw.connect() as conn:
        stored = (
            conn.execute(text("SELECT 1 FROM extractions WHERE article_id = :id"), {"id": article_id}).first()
            is not None
        )
        if not stored:
            return None
        rows = conn.execute(
            text(
                "SELECT c.idx, coalesce(array_agg(v.sample_idx) FILTER (WHERE v.status = 'ok'), '{}') FROM claims c"
                " LEFT JOIN votes v ON v.claim_id = c.id WHERE c.article_id = :id GROUP BY c.idx ORDER BY c.idx"
            ),
            {"id": article_id},
        ).all()
    return tuple(frozenset(int(i) for i in samples) for _, samples in rows)


def ok_vote_counts(raw: Engine, article_id: str) -> tuple[int, ...] | None:
    samples = ok_vote_samples(raw, article_id)
    return None if samples is None else tuple(len(s) for s in samples)


def stored_ok_votes(raw: Engine, article_id: str) -> int:
    counts = ok_vote_counts(raw, article_id)
    return 0 if counts is None else sum(counts)


def snapshot(raw: Engine, article: ChaosArticle, *, mark: int, label: str) -> Snapshot:
    samples = ok_vote_samples(raw, article.id)
    with raw.connect() as conn:
        tallied = conn.execute(
            text("SELECT count(*) FROM claims WHERE article_id = :id AND status = 'verified'"), {"id": article.id}
        ).scalar_one()
        report = (
            conn.execute(text("SELECT 1 FROM reports WHERE article_id = :id"), {"id": article.id}).first() is not None
        )
    return Snapshot(article=article, ok_samples=samples, tallied=int(tallied), report=report, mark=mark, label=label)


def _votes_of(raw: Engine, claim_ids: Sequence[Any]) -> dict[str, list[Vote]]:
    found: dict[str, list[Vote]] = {str(cid): [] for cid in claim_ids}
    if not claim_ids:
        return found
    with raw.connect() as conn:
        rows = conn.execute(
            text("SELECT * FROM votes WHERE claim_id = ANY(:ids) ORDER BY claim_id, sample_idx"),
            {"ids": list(claim_ids)},
        ).mappings()
        for row in rows:
            fields = {name: row[name] for name in Vote.model_fields} | {"claim_id": str(row["claim_id"])}
            found[str(row["claim_id"])].append(Vote.model_validate(fields))
    return found


def _check_article(raw: Engine, article: ChaosArticle, k: int) -> list[str]:
    where = f"article {article.index}"
    problems: list[str] = []
    with raw.connect() as conn:
        status = conn.execute(text("SELECT status FROM articles WHERE id = :id"), {"id": article.id}).scalar_one()
        claim_rows = (
            conn.execute(
                text(
                    "SELECT id, idx, text, span_start, span_end, span_match, status, verdict, agreement,"
                    " confidence, justification FROM claims WHERE article_id = :id ORDER BY idx"
                ),
                {"id": article.id},
            )
            .mappings()
            .all()
        )
        report = (
            conn.execute(
                text("SELECT summary, supported, refuted, unverifiable FROM reports WHERE article_id = :id"),
                {"id": article.id},
            )
            .mappings()
            .one_or_none()
        )
    if status != "done":
        problems.append(f"AC-1: {where} ended {status}, not done")

    texts = [str(r["text"]) for r in claim_rows]
    if texts != list(article.sentences):
        problems.append(f"AC-2: {where} stored claims {texts}, expected {list(article.sentences)}")
        return problems

    votes = _votes_of(raw, [r["id"] for r in claim_rows])
    for row in claim_rows:
        idx = int(row["idx"])
        claim = f"{where} claim {idx}"
        start, end = article.span(idx)
        if (row["span_start"], row["span_end"], row["span_match"]) != (start, end, "exact"):
            problems.append(
                f"AC-2: {claim} span {row['span_start']}..{row['span_end']} ({row['span_match']}),"
                f" expected {start}..{end} (exact)"
            )
        claim_votes = votes[str(row["id"])]
        samples = sorted(v.sample_idx for v in claim_votes)
        if samples != list(range(k)):
            problems.append(f"AC-3: {claim} has vote rows for samples {samples}, expected one each of 0..{k - 1}")
        expected = article.expected(idx)
        wrong = [v.sample_idx for v in claim_votes if v.status == "ok" and v.verdict != expected]
        if wrong:
            problems.append(f"AC-2: {claim} ok votes {wrong} disagree with the expected verdict {expected}")
        if row["status"] != "verified" or row["verdict"] != expected:
            problems.append(f"AC-2: {claim} stored {row['status']} {row['verdict']}, expected verified {expected}")
        if len(claim_votes) == k:
            want = tally(str(row["id"]), claim_votes, k)
            got = (row["status"], row["verdict"], row["agreement"], row["confidence"], row["justification"])
            if got != (want.status, want.verdict, want.agreement, want.confidence, want.justification):
                problems.append(f"AC-2: {claim} stored tally {got} differs from the tally of its stored votes")

    if report is None:
        problems.append(f"AC-2: {where} has no report")
    else:
        verdicts = [str(r["verdict"]) for r in claim_rows]
        want_counts = tuple(verdicts.count(v) for v in ("supported", "refuted", "unverifiable"))
        got_counts = (report["supported"], report["refuted"], report["unverifiable"])
        if got_counts != want_counts:
            problems.append(f"AC-2: {where} report counts {got_counts}, the claim verdicts give {want_counts}")
        if not str(report["summary"]).strip():
            problems.append(f"AC-2: {where} report has an empty summary")
    return problems


def _check_snapshot(snap: Snapshot, calls: Sequence[CallEntry], k: int) -> list[str]:
    """AC-7: after the snapshot, no claim is paid for past k, and an extraction stored then is never redone.

    Two rules per claim. No answered request may name a sample that held an ok vote at the snapshot: that is a
    re-verification, whatever happened to the other samples. And the distinct samples answered after it are at
    most k minus its ok votes then (this bounds requests whose sample is unknown).

    Two answers to one owed sample are tolerated by design, not a re-verification: an abandon cancels votes in
    flight, so a later attempt pays again for answers never stored, and duplicate delivery (AC-4) has both
    workers ask for the same owed sample. So paying twice for an owed sample is not caught here.
    """
    problems: list[str] = []
    later = calls[snap.mark :]
    article = snap.article
    if snap.extraction_stored:
        redone = [c for c in later if c.step == "extract" and c.key == article.sentences[0]]
        if redone:
            problems.append(
                f"AC-7: article {article.index} was extracted again after {snap.label}: {len(redone)} requests"
            )
    for idx, claim in enumerate(article.sentences):
        stored = frozenset[int]() if snap.ok_samples is None else snap.ok_samples[idx]
        had = len(stored)
        answered = [c for c in later if c.step == "verify" and c.key == claim and c.outcome == "answered"]
        reasked = sorted({c.sample_idx for c in answered if c.sample_idx in stored})
        if reasked:
            problems.append(
                f"AC-7: article {article.index} claim {idx} was verified again after {snap.label}: samples"
                f" {reasked} already held ok votes"
            )
            continue
        # A request without a known sample counts on its own, so an unknown never hides a repeat.
        samples = {c.sample_idx if c.sample_idx is not None else f"unknown {i}" for i, c in enumerate(answered)}
        if len(samples) > k - had:
            problems.append(
                f"AC-7: article {article.index} claim {idx} was verified again after {snap.label}: it had {had} ok"
                f" votes, then {len(samples)} distinct samples were answered (at most {k - had} allowed)"
            )
    return problems


EXTRA_MOVES: frozenset[tuple[ArticleStatus, ArticleStatus]] = frozenset({("failed", "queued"), ("queued", "queued")})
"""Status moves the log may show beside `can_transition`: `requeue_failed`, and a requeue or sweep of a
claimed article that had not moved yet (spec 0014, State transitions)."""


def _check_events(raw: Engine, article: ChaosArticle) -> list[str]:
    """The article's event log is complete and true to its rows (spec 0014, AC-21).

    Reads only `article_events`, `articles`, `claims`, and `reports`. Every chaos article is created by the
    run on a fresh database, so its log starts at seq 1. `claim` events are never ordered against `status`
    events: a tally is not lease fenced, so a stale worker's tally can land after a requeue. An extraction
    counts as stored when the article has claim rows (every chaos article has claims).
    """
    where = f"article {article.index} events"
    problems: list[str] = []
    with raw.connect() as conn:
        row = (
            conn.execute(text("SELECT status, event_seq FROM articles WHERE id = :id"), {"id": article.id})
            .mappings()
            .one()
        )
        events = (
            conn.execute(
                text("SELECT seq, kind, data FROM article_events WHERE article_id = :id ORDER BY seq"),
                {"id": article.id},
            )
            .mappings()
            .all()
        )
        claims = {
            str(r["id"]): (r["status"], r["verdict"])
            for r in conn.execute(
                text("SELECT id, status, verdict FROM claims WHERE article_id = :id"), {"id": article.id}
            ).mappings()
        }
        has_report = (
            conn.execute(text("SELECT 1 FROM reports WHERE article_id = :id"), {"id": article.id}).first() is not None
        )

    seqs = [int(e["seq"]) for e in events]
    if seqs != list(range(1, int(row["event_seq"]) + 1)):
        problems.append(f"AC-21: {where} have seq {seqs}, expected 1..{row['event_seq']} with no gap")
    statuses: list[ArticleStatus] = [e["data"]["status"] for e in events if e["kind"] == "status"]
    if not events or events[0]["kind"] != "status" or events[0]["data"]["status"] != "queued":
        problems.append(f"AC-21: {where} do not start with status queued")
    for a, b in pairwise(statuses):
        if not (can_transition(a, b) or (a, b) in EXTRA_MOVES):
            problems.append(f"AC-21: {where} show an illegal move {a} -> {b}")
    if statuses and statuses[-1] != row["status"]:
        problems.append(f"AC-21: {where} end with status {statuses[-1]}, the row is {row['status']}")
    done_at = [i for i, e in enumerate(events) if e["kind"] == "status" and e["data"]["status"] == "done"]
    if done_at and done_at != [len(events) - 1]:
        problems.append(f"AC-21: {where} have a done status event that is not the last event")

    kinds = [str(e["kind"]) for e in events]
    extraction_at = [i for i, kind in enumerate(kinds) if kind == "extraction"]
    claim_at = [i for i, kind in enumerate(kinds) if kind == "claim"]
    if len(extraction_at) != (1 if claims else 0):
        problems.append(f"AC-21: {where} hold {len(extraction_at)} extraction events, {len(claims)} claims stored")
    elif claim_at and claim_at[0] < extraction_at[0]:
        problems.append(f"AC-21: {where} have a claim event before the extraction")

    last_claim: dict[str, tuple[str, str | None]] = {}
    verified: Counter[str] = Counter()
    for i in claim_at:
        data = events[i]["data"]
        claim_id = str(data["claim"]["id"])
        last_claim[claim_id] = (data["status"], data["verdict"])
        if data["status"] == "verified":
            verified[claim_id] += 1
    for claim_id, n in verified.items():
        if n > 1:
            problems.append(f"AC-21: {where} hold {n} verified events for claim {claim_id}")
    for claim_id, (status, verdict) in claims.items():
        if status == "pending" and claim_id not in last_claim:
            continue
        if last_claim.get(claim_id) != (status, verdict):
            problems.append(
                f"AC-21: {where} last show claim {claim_id} as {last_claim.get(claim_id)}, stored {status} {verdict}"
            )

    report_at = [i for i, kind in enumerate(kinds) if kind == "report"]
    if len(report_at) != (1 if has_report else 0):
        problems.append(f"AC-21: {where} hold {len(report_at)} report events, report stored: {has_report}")
    elif report_at and claim_at and report_at[0] < claim_at[-1]:
        problems.append(f"AC-21: {where} have the report event before the last claim event")
    return problems


def check_run(
    raw: Engine, articles: Sequence[ChaosArticle], calls: Sequence[CallEntry], snapshots: Sequence[Snapshot], k: int
) -> list[str]:
    """Every problem with the run (AC-1 to AC-3, AC-7, and spec 0014's AC-21), from stored rows and the call log only.

    Empty: passed.
    """
    problems: list[str] = []
    for article in articles:
        problems.extend(_check_article(raw, article, k))
        problems.extend(_check_events(raw, article))
    for snap in snapshots:
        problems.extend(_check_snapshot(snap, calls, k))
    return problems


# Hidden trouble in logs (AC-11)


def captured_log_problems(logs: Iterable[Mapping[str, Any]]) -> list[str]:
    """Tracebacks and failed articles in logs captured in process with `structlog.testing.capture_logs`."""
    problems: list[str] = []
    for entry in logs:
        if "exc_info" in entry:
            problems.append(f"AC-11: traceback logged: {_brief(entry)}")
        if entry.get("event") == "worker.article_failed":
            problems.append(f"AC-11: an article failed: {_brief(entry)}")
    return problems


def json_log_problems(worker_id: str, lines: Iterable[str]) -> list[str]:
    """The same checks over a child's JSON log lines, plus any uncaught Python traceback on its stderr."""
    problems: list[str] = []
    for line in lines:
        if line.startswith("Traceback"):
            problems.append(f"AC-11: {worker_id} printed an uncaught traceback")
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        fields: dict[str, Any] = entry  # pyright: ignore[reportUnknownVariableType] - a JSON object from our own renderer
        if "exception" in fields:
            problems.append(f"AC-11: {worker_id} logged a traceback: {_brief(fields)}")
        if fields.get("event") == "worker.article_failed":
            problems.append(f"AC-11: {worker_id} failed an article: {_brief(fields)}")
    return problems


def _brief(entry: Mapping[str, Any]) -> str:
    keep = ("event", "article_id", "error_type", "error")
    return ", ".join(f"{name}={entry[name]!r}" for name in keep if name in entry)[:300]


# The failure message (AC-9)


def article_states(raw: Engine, articles: Sequence[ChaosArticle]) -> list[str]:
    lines: list[str] = []
    with raw.connect() as conn:
        for article in articles:
            row = (
                conn.execute(
                    text("SELECT status, attempts, last_error_type FROM articles WHERE id = :id"), {"id": article.id}
                )
                .mappings()
                .one_or_none()
            )
            claims = (
                conn.execute(
                    text(
                        "SELECT c.idx, c.status, c.verdict,"
                        " count(v.claim_id) FILTER (WHERE v.status = 'ok') AS ok,"
                        " count(v.claim_id) FILTER (WHERE v.status = 'failed') AS failed"
                        " FROM claims c LEFT JOIN votes v ON v.claim_id = c.id"
                        " WHERE c.article_id = :id GROUP BY c.idx, c.status, c.verdict ORDER BY c.idx"
                    ),
                    {"id": article.id},
                )
                .mappings()
                .all()
            )
            state = "missing" if row is None else f"{row['status']}, attempts {row['attempts']}"
            if row is not None and row["last_error_type"]:
                state += f", last error {row['last_error_type']}"
            lines.append(f"article {article.index} ({article.id[:12]}): {state}")
            stored = {int(c["idx"]): c for c in claims}
            for idx in range(len(article.sentences)):
                got = stored.get(idx)
                have = (
                    "not extracted"
                    if got is None
                    else (f"stored {got['status']} {got['verdict']}, votes ok {got['ok']} failed {got['failed']}")
                )
                lines.append(f"  claim {idx}: expected {article.expected(idx)}, {have}")
    return lines


def failure_message(
    *,
    seed: int,
    replay: str,
    problems: Sequence[str],
    faults: Sequence[str],
    states: Sequence[str],
    extra: Sequence[str] = (),
) -> str:
    sections = [
        f"chaos seed {seed} failed with {len(problems)} problems",
        f"replay: {replay}",
        "problems:",
        *(f"  {p}" for p in problems),
        f"faults injected ({len(faults)}):",
        *(f"  {f}" for f in faults),
        "articles:",
        *(f"  {s}" for s in states),
        *extra,
    ]
    return "\n".join(sections)
