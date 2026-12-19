"""Pure planning for the worker (spec 0009): which step is owed, how long to wait, what a failure means.

No I/O here. `process_article` asks these functions and does what they say.
"""

import os
import secrets
import socket
from typing import Literal

from factcheck.config import Settings, WorkerConfig
from factcheck.llm.client import LLMRequestError
from factcheck.models import ArticleResult, ArticleStatus, VerdictCounts, VerificationResult
from factcheck.pipeline.extract import ArticleInputError
from factcheck.prompts.registry import PromptError
from factcheck.store import LeaseLost, StoreUnavailable

type Step = Literal["extract", "verify", "synthesise", "finish"]
type FailureAction = Literal["fail_now", "retry", "stop_worker", "abandon", "lost"]

FIRST_STATUS: dict[Step, ArticleStatus] = {
    "extract": "extracting",
    "verify": "verifying",
    "synthesise": "synthesising",
    "finish": "synthesising",
}
"""The status a claimed (`queued`) article moves to first, by the first step owed (AC-6)."""

MAX_HOST_CHARS = 150
"""Keeps `make_worker_id` within the 200 character `worker_id` limit of spec 0008 for any real PID."""


class ClaimsUnverified(Exception):
    """Some claims are still not verified after the verify pass: too many of their votes failed."""

    def __init__(self, unverified: int, total: int, attempts: int) -> None:
        super().__init__(f"{unverified} of {total} claims unverified after attempt {attempts}")
        self.unverified = unverified
        self.total = total


class StepRefused(Exception):
    """A status move under a held lease was refused by the stored state guards. It means a bug."""

    def __init__(self, article_id: str, to: ArticleStatus) -> None:
        super().__init__(f"article {article_id} refused the move to {to}")
        self.article_id = article_id
        self.to = to


def _verified(result: ArticleResult) -> int:
    return sum(1 for v in result.verdicts if v.status == "verified")


def first_step(result: ArticleResult) -> Step:
    """The first step still owed, read from what is stored (never from the status)."""
    if result.extraction is None:
        return "extract"
    if _verified(result) < len(result.extraction.claims):
        return "verify"
    if result.report is None:
        return "synthesise"
    return "finish"


def verification_from_stored(result: ArticleResult, settings: Settings) -> VerificationResult:
    """The synthesis input, built from stored rows. Raises `ValueError` if any claim is not verified."""
    if result.extraction is None:
        raise ValueError("no extraction is stored")
    verified = {v.claim_id for v in result.verdicts if v.status == "verified"}
    missing = [c.id for c in result.extraction.claims if c.id not in verified]
    if missing:
        raise ValueError(f"{len(missing)} extracted claims have no verified verdict")
    ok = [vote for v in result.verdicts for vote in v.votes if vote.status == "ok"]
    return VerificationResult(
        article_id=result.article.id,
        verdicts=result.verdicts,
        totals=VerdictCounts.of_claims(result.verdicts),
        k=result.article.k,
        prompt_id=settings.prompt_id("verify"),
        model=settings.verify.model,
        tokens_in=sum(v.tokens_in for v in ok),
        tokens_out=sum(v.tokens_out for v in ok),
        latency_ms=0,
    )


def retry_delay_s(attempts: int, cfg: WorkerConfig) -> float:
    """`retry_base_s` doubled per attempt after the first, capped at `retry_max_s`."""
    if attempts < 1:
        raise ValueError(f"attempts must be at least 1, got {attempts}")
    # The exponent is capped so a huge attempt count cannot overflow a float; 2**64 is far past any cap.
    return min(cfg.retry_base_s * 2.0 ** min(attempts - 1, 64), cfg.retry_max_s)


def failure_action(exc: Exception) -> FailureAction:
    """What the worker does about an exception from a step (AC-5)."""
    match exc:
        case ArticleInputError():
            return "fail_now"
        case LLMRequestError() | PromptError():
            return "stop_worker"
        case LeaseLost():
            return "lost"
        case StoreUnavailable():
            return "abandon"
        case _:
            return "retry"


def make_worker_id() -> str:
    """`<host>:<pid>:<6 hex>`, for `lease_owner` and logs."""
    return f"{socket.gethostname()[:MAX_HOST_CHARS]}:{os.getpid()}:{secrets.token_hex(3)}"
