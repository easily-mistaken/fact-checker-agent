"""Builders for the worker `db` tests (spec 0009): scripted LLM answers, worker settings, and a hookable store.

`HookedStore` is a real `PostgresStore` with an optional async hook before and after chosen methods, so a test
can raise a store error, record a call, or set a stop event at an exact point without sleeping out lease times.
"""

import re
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from factcheck.config import QueueConfig, Settings
from factcheck.db.store import PostgresStore
from factcheck.llm.client import LLMError
from factcheck.llm.fake import Delay, FakeCall, FakeLLMClient, Outcome, Responder, fake_result
from factcheck.models import (
    ArticleResult,
    ArticleStatus,
    ClaimList,
    ClaimVerdict,
    ExtractedClaim,
    ExtractionResult,
    Lease,
    LLMVerdict,
    Report,
    SynthAnswer,
    VerifyAnswer,
    Vote,
)
from factcheck.pipeline.extract import canonical_article_text
from factcheck.store import Store
from factcheck.worker.article import ArticleOutcome, process_article

ARTICLE = canonical_article_text(
    "Grace Hopper joined the Navy reserve in 1943.\nGrace Hopper built the first compiler in 1952.\n"
)
SENTENCES = ("Grace Hopper joined the Navy reserve in 1943.", "Grace Hopper built the first compiler in 1952.")
COMMENTARY = "The checked claims held up."
_CLAIM_TAG = re.compile(r"<claim>(.*?)</claim>", re.DOTALL)

type Hook = Callable[..., Awaitable[None]]


def worker_settings(url: str, **kwargs: Any) -> Settings:
    """Settings for worker tests: the test database, a fast poll, and any overrides."""
    kwargs.setdefault("queue", QueueConfig(lease_s=60, heartbeat_s=20, poll_interval_s=0.01, max_attempts=3))
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(_env_file=None, database_url=url, db_pool_size=12, **kwargs)  # pyright: ignore[reportCallIssue]


def extracted(texts: Sequence[str] = SENTENCES) -> Outcome:
    claims = [ExtractedClaim(text=t, quote=t) for t in texts]
    return fake_result(ClaimList(claims=claims), prompt_id="extract@v1", model="snap-x")


def verdict(v: LLMVerdict = "SUPPORTED") -> Outcome:
    parsed = VerifyAnswer(verdict=v, confidence=0.9, reasoning="Because the record says so.")
    return fake_result(parsed, prompt_id="verify@v1", model="snap-v", tokens_in=30, tokens_out=7)


def synthesised(commentary: str = COMMENTARY) -> Outcome:
    return fake_result(SynthAnswer(commentary=commentary), prompt_id="synth@v1", model="snap-s")


def claim_text_of(call: FakeCall) -> str:
    found = _CLAIM_TAG.search(call.messages[0].content)
    assert found is not None, "the verify prompt must wrap the claim in <claim> tags"
    return found.group(1)


def per_claim(outcomes: Mapping[str, Sequence[Outcome]], *, default: Outcome) -> Responder:
    """Answer verify calls from a script per claim text, in call order; then `default`."""
    seen: defaultdict[str, int] = defaultdict(int)

    def respond(call: FakeCall) -> Outcome:
        text = claim_text_of(call)
        n = seen[text]
        seen[text] += 1
        script = outcomes.get(text, ())
        return script[n] if n < len(script) else default

    return respond


def fake_llm(
    *,
    extract: Outcome | Responder | None = None,
    verify: Outcome | Responder | None = None,
    synth: Outcome | Responder | None = None,
    delay_s: Delay = 0.0,
) -> FakeLLMClient:
    """A client that answers every step the same way unless told otherwise."""

    def always(outcome: Outcome | Responder | None, fallback: Outcome) -> Responder:
        if outcome is None:
            return lambda _: fallback
        if isinstance(outcome, LLMError) or not callable(outcome):
            return lambda _: outcome
        return outcome

    return FakeLLMClient(
        {
            "extract@v1": always(extract, extracted()),
            "verify@v1": always(verify, verdict()),
            "synth@v1": always(synth, synthesised()),
        },
        delay_s=delay_s,
    )


def calls(fake: FakeLLMClient) -> Counter[str]:
    return Counter(c.prompt_id for c in fake.calls)


class HookedStore(PostgresStore):
    """A `PostgresStore` that runs `before[name](*args)` and `after[name](result, *args)` around a method."""

    before: dict[str, Hook]
    after: dict[str, Hook]
    log: list[tuple[str, tuple[Any, ...]]]

    def _ready(self) -> None:
        if not hasattr(self, "before"):
            self.before, self.after, self.log = {}, {}, []

    async def _around(self, name: str, call: Callable[[], Awaitable[Any]], *args: Any) -> Any:
        self._ready()
        self.log.append((name, args))
        if name in self.before:
            await self.before[name](*args)
        result = await call()
        if name in self.after:
            await self.after[name](result, *args)
        return result

    def hook_before(self, name: str, hook: Hook) -> None:
        self._ready()
        self.before[name] = hook

    def hook_after(self, name: str, hook: Hook) -> None:
        self._ready()
        self.after[name] = hook

    def calls_to(self, *names: str) -> list[tuple[str, tuple[Any, ...]]]:
        self._ready()
        return [entry for entry in self.log if entry[0] in names]

    async def claim_next(self, *, worker_id: str, lease_s: int, max_attempts: int) -> Lease | None:
        return await self._around(
            "claim_next", lambda: super(HookedStore, self).claim_next(
                worker_id=worker_id, lease_s=lease_s, max_attempts=max_attempts
            )
        )  # fmt: skip

    refused_moves: frozenset[ArticleStatus] = frozenset()
    """`transition` to one of these answers `False` without touching the database, as a failed guard would."""
    hidden_result: bool = False
    """When set, `get_result` answers `None`, as if the article had vanished."""

    async def transition(self, article_id: str, to: ArticleStatus, *, lease_token: str) -> bool:
        async def call() -> bool:
            if to in self.refused_moves:
                return False
            return await super(HookedStore, self).transition(article_id, to, lease_token=lease_token)

        return await self._around("transition", call, to)

    async def mark_failed(self, article_id: str, *, lease_token: str, error_type: str, error: str) -> None:
        await self._around(
            "mark_failed",
            lambda: super(HookedStore, self).mark_failed(
                article_id, lease_token=lease_token, error_type=error_type, error=error
            ),
            error_type,
        )

    forced_heartbeat: bool | None = None
    """When set, `heartbeat` answers this without touching the database (after any `before` hook)."""

    async def heartbeat(self, article_id: str, *, lease_token: str, lease_s: int) -> bool:
        async def call() -> bool:
            if self.forced_heartbeat is not None:
                return self.forced_heartbeat
            return await super(HookedStore, self).heartbeat(article_id, lease_token=lease_token, lease_s=lease_s)

        return await self._around("heartbeat", call)

    async def requeue(
        self, article_id: str, *, lease_token: str, delay_s: float = 0.0, refund_attempt: bool = False
    ) -> None:
        await self._around(
            "requeue",
            lambda: super(HookedStore, self).requeue(
                article_id, lease_token=lease_token, delay_s=delay_s, refund_attempt=refund_attempt
            ),
            delay_s,
            refund_attempt,
        )

    async def save_extraction(self, result: ExtractionResult) -> bool:
        return await self._around("save_extraction", lambda: super(HookedStore, self).save_extraction(result), result)

    async def save_vote(self, vote: Vote) -> bool:
        return await self._around("save_vote", lambda: super(HookedStore, self).save_vote(vote), vote)

    async def save_claim_tally(self, verdict: ClaimVerdict) -> bool:
        return await self._around("save_claim_tally", lambda: super(HookedStore, self).save_claim_tally(verdict))

    async def save_report(self, report: Report) -> bool:
        return await self._around("save_report", lambda: super(HookedStore, self).save_report(report))

    async def get_result(self, article_id: str) -> ArticleResult | None:
        async def call() -> ArticleResult | None:
            if self.hidden_result:
                return None
            return await super(HookedStore, self).get_result(article_id)

        return await self._around("get_result", call)


async def work(
    store: Store,
    client: FakeLLMClient,
    settings: Settings,
    lease: Lease,
    *,
    heartbeat_interval_s: float = 0.02,
    lease_started_at: float | None = None,
) -> ArticleOutcome:
    return await process_article(
        lease,
        store=store,
        client=client,
        settings=settings,
        heartbeat_interval_s=heartbeat_interval_s,
        lease_started_at=time.monotonic() if lease_started_at is None else lease_started_at,
    )
