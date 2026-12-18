"""Claim verification by voting (spec 0003): k `verify@v1` calls per claim, then a pure tally per claim.

Every (claim, sample) pair is its own task, all started together; the client's semaphore is the only cap on
calls in flight. Transient failures become failed votes, never exceptions, so one bad call cannot cancel the
rest. `LLMRequestError` (bad key, unknown model) is not transient: it cancels the run and propagates.

`run_vote_tasks` (spec 0009) runs only the (claim, sample) pairs a worker still owes and hands each vote to a
callback the moment it lands, so a stored vote survives a crash later in the pass.
"""

import asyncio
import math
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Final, Literal

import structlog

from factcheck.config import Settings
from factcheck.llm.client import LLMBadOutput, LLMClient, LLMError, LLMRequestError, Message
from factcheck.models import (
    Claim,
    LLMVerdict,
    Verdict,
    VerdictCounts,
    VerificationResult,
    VerifyAnswer,
    Vote,
    VoteTask,
)
from factcheck.pipeline.voting import tally
from factcheck.prompts.registry import render

log = structlog.get_logger(__name__)

BAD_OUTPUT_RETRIES: Final[Literal[0, 1]] = 1
"""Interim: one immediate retry on malformed output (BRIEF §6). #12 replaces this with the shared policy.

Only 0 or 1 is allowed: `_ATTEMPTS` and `Vote.attempts` stop at 2, so Pyright rejects a larger value here.
"""

_ATTEMPTS: tuple[Literal[1, 2], ...] = (1, 2)
_ARTICLE_ID = re.compile(r"[0-9a-f]{64}")
_VERDICT: dict[LLMVerdict, Verdict] = {
    "SUPPORTED": "supported",
    "REFUTED": "refuted",
    "UNVERIFIABLE": "unverifiable",
}


def validate_claims(article_id: str, claims: Sequence[Claim]) -> None:
    """Caller bugs, caught before any spend: a malformed or mismatched article ID, a repeated claim `id` or `idx`."""
    if not _ARTICLE_ID.fullmatch(article_id):
        raise ValueError(f"article_id must be 64 lowercase hex characters, got {article_id!r}")
    if any(c.article_id != article_id for c in claims):
        raise ValueError("every claim must belong to the given article_id")
    if len({c.id for c in claims}) != len(claims):
        raise ValueError("claim ids must be unique")
    if len({c.idx for c in claims}) != len(claims):
        raise ValueError("claim idx values must be unique")


def clamp_confidence(value: float) -> float:
    """Clamp the model's self reported confidence into [0, 1]; NaN becomes 0.0."""
    if math.isnan(value):
        return 0.0
    return min(max(value, 0.0), 1.0)


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def _vote(
    claim: Claim,
    sample_idx: int,
    messages: list[Message],
    *,
    client: LLMClient,
    settings: Settings,
    prompt_id: str,
) -> Vote:
    """One vote: returns an ok or failed `Vote`, or raises `LLMRequestError` to abort the run."""
    cfg = settings.verify
    attempts = _ATTEMPTS[: 1 + BAD_OUTPUT_RETRIES]
    with structlog.contextvars.bound_contextvars(claim_id=claim.id, sample_idx=sample_idx):
        started = time.perf_counter()
        for attempt in attempts:
            try:
                result = await client.complete(
                    prompt_id=prompt_id,
                    messages=messages,
                    schema=VerifyAnswer,
                    model=cfg.model,
                    reasoning_effort=cfg.effort,
                    max_output_tokens=cfg.max_output_tokens,
                )
            except LLMRequestError:
                raise
            except LLMError as exc:
                if isinstance(exc, LLMBadOutput) and attempt < attempts[-1]:
                    log.info("verify.bad_output_retry")
                    continue
                log.warning("verify.vote_failed", error_type=type(exc).__name__, attempts=attempt)
                return Vote(
                    claim_id=claim.id,
                    sample_idx=sample_idx,
                    status="failed",
                    attempts=attempt,
                    error_type=type(exc).__name__,
                    error=str(exc),
                    prompt_id=prompt_id,
                    model=cfg.model,
                    latency_ms=_elapsed_ms(started),
                    raw_response=exc.raw_response,
                )

            answer = result.parsed
            confidence = clamp_confidence(answer.confidence)
            if confidence != answer.confidence:  # NaN never equals itself, so a NaN is logged too.
                log.warning("verify.confidence_clamped", raw_value=answer.confidence)
            return Vote(
                claim_id=claim.id,
                sample_idx=sample_idx,
                status="ok",
                verdict=_VERDICT[answer.verdict],
                self_confidence=confidence,
                reasoning=answer.reasoning.strip(),
                attempts=attempt,
                prompt_id=result.prompt_id,
                model=result.model,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                latency_ms=_elapsed_ms(started),
                raw_response=result.raw_response,
            )
    raise AssertionError("unreachable: every attempt returns, continues, or raises")


def _first_request_error(group: BaseExceptionGroup[LLMRequestError]) -> LLMRequestError:
    first = group.exceptions[0]
    return first if isinstance(first, LLMRequestError) else _first_request_error(first)


async def verify_claims(
    article_id: str,
    claims: Sequence[Claim],
    *,
    client: LLMClient,
    settings: Settings,
) -> VerificationResult:
    """Verify every claim with `settings.votes_k` votes and tally each one.

    Raises `ValueError` (bad input) or `PromptError` before any call, and `LLMRequestError` (after cancelling
    the remaining votes) if the provider rejects a request. Every other LLM failure is a failed vote.
    """
    started = time.perf_counter()
    validate_claims(article_id, claims)
    k = settings.votes_k
    prompt_id = settings.prompt_id("verify")
    model = settings.verify.model
    ordered = sorted(claims, key=lambda c: c.idx)

    with structlog.contextvars.bound_contextvars(article_id=article_id, prompt_id=prompt_id, model=model):
        prompts = [
            render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, claim_text=c.text) for c in ordered
        ]
        log.info("verify.started", claims=len(ordered), k=k, planned_calls=len(ordered) * k)

        try:
            async with asyncio.TaskGroup() as group:
                tasks = [
                    [
                        group.create_task(
                            _vote(claim, i, messages, client=client, settings=settings, prompt_id=prompt_id)
                        )
                        for i in range(k)
                    ]
                    for claim, messages in zip(ordered, prompts, strict=True)
                ]
        except* LLMRequestError as aborted:
            error = _first_request_error(aborted)
            log.error("verify.aborted", error_type=type(error).__name__)
            raise error from aborted

        verdicts = [tally(c.id, [t.result() for t in row], k) for c, row in zip(ordered, tasks, strict=True)]
        for verdict in verdicts:
            if verdict.status == "failed":
                log.warning("verify.claim_failed", claim_id=verdict.claim_id, failed_votes=verdict.counts.failed)

        totals = VerdictCounts.of_claims(verdicts)
        ok = [vote for v in verdicts for vote in v.votes if vote.status == "ok"]
        tokens_in = sum(v.tokens_in for v in ok)
        tokens_out = sum(v.tokens_out for v in ok)
        latency_ms = _elapsed_ms(started)
        log.info(
            "verify.completed",
            supported=totals.supported,
            refuted=totals.refuted,
            unverifiable=totals.unverifiable,
            failed=totals.failed,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
        )
        return VerificationResult(
            article_id=article_id,
            verdicts=verdicts,
            totals=totals,
            k=k,
            prompt_id=prompt_id,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
        )


def _check_tasks(tasks: Sequence[VoteTask]) -> None:
    """Caller bugs, caught before any spend: a repeated (claim, sample) pair, or tasks from several articles."""
    keys = {(t.claim.id, t.sample_idx) for t in tasks}
    if len(keys) != len(tasks):
        raise ValueError("vote tasks must not repeat a (claim, sample_idx) pair")
    if len({t.claim.article_id for t in tasks}) > 1:
        raise ValueError("vote tasks must all belong to one article")


def _task_failure(tasks: Sequence[asyncio.Task[Vote]], group: ExceptionGroup[Exception]) -> Exception:
    """The one failure to raise: an `LLMRequestError` if any task hit one, else the earliest failed task's error."""
    failures = [e for t in tasks if t.done() and not t.cancelled() and isinstance(e := t.exception(), Exception)]
    for failure in failures:
        if isinstance(failure, LLMRequestError):
            return failure
    if failures:
        return failures[0]
    return group  # unreachable in practice: a failed group always has a failed task


async def run_vote_tasks(
    tasks: Sequence[VoteTask],
    *,
    on_vote: Callable[[Vote], Awaitable[object]],
    client: LLMClient,
    settings: Settings,
) -> list[Vote]:
    """Run exactly these (claim, sample) votes, all at once, and `await on_vote(vote)` as each one lands.

    Returns the votes in task order. Raises `ValueError` (bad input) or `PromptError` before any call. When any
    task raises (an `LLMRequestError`, or whatever `on_vote` raises), the rest are cancelled and one exception
    is raised: an `LLMRequestError` if any, else the earliest task's. Transient LLM failures are failed votes.
    """
    _check_tasks(tasks)
    if not tasks:
        return []
    article_id = tasks[0].claim.article_id
    prompt_id = settings.prompt_id("verify")
    model = settings.verify.model

    with structlog.contextvars.bound_contextvars(article_id=article_id, prompt_id=prompt_id, model=model):
        prompts: dict[str, list[Message]] = {}
        for task in tasks:
            if task.claim.id not in prompts:
                prompts[task.claim.id] = render(
                    prompt_id, allow_unlocked=settings.allow_unlocked_prompts, claim_text=task.claim.text
                )
        log.info("verify.tasks_started", tasks=len(tasks), claims=len(prompts))

        async def one(task: VoteTask) -> Vote:
            messages = prompts[task.claim.id]
            vote = await _vote(
                task.claim, task.sample_idx, messages, client=client, settings=settings, prompt_id=prompt_id
            )
            await on_vote(vote)
            return vote

        running: list[asyncio.Task[Vote]] = []
        try:
            async with asyncio.TaskGroup() as group:
                for task in tasks:
                    running.append(group.create_task(one(task)))
        # Not blind: every failure is turned into exactly one raised exception below.
        except* Exception as failed:  # noqa: BLE001
            error = _task_failure(running, failed)
            log.error("verify.tasks_aborted", error_type=type(error).__name__)
            raise error from None

        votes = [t.result() for t in running]
        ok = [v for v in votes if v.status == "ok"]
        log.info(
            "verify.tasks_completed",
            ok=len(ok),
            failed=len(votes) - len(ok),
            tokens_in=sum(v.tokens_in for v in ok),
            tokens_out=sum(v.tokens_out for v in ok),
        )
        return votes
