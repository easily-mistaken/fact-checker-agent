"""Builders for the offline API tests (spec 0010): stored results by hand, and a store that only raises."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from factcheck.models import (
    Article,
    ArticleEvent,
    ArticleResult,
    ArticleStatus,
    Claim,
    ClaimVerdict,
    ExtractionResult,
    Lease,
    Report,
    UntalliedClaim,
    VerdictCounts,
    Vote,
    VoteTask,
    count_sentence,
)
from factcheck.pipeline.extract import article_id_for
from factcheck.pipeline.voting import tally

BODY = "Ada Lovelace wrote the first program in 1843.\nShe was born in London."
AID = article_id_for(BODY)
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
K = 3


def article(status: ArticleStatus = "queued", **overrides: Any) -> Article:
    fields: dict[str, Any] = {
        "id": AID,
        "body": BODY,
        "status": status,
        "k": K,
        "attempts": 1,
        "available_at": NOW + timedelta(seconds=30),
        "created_at": NOW,
        "updated_at": NOW,
    }
    if status in ("extracting", "verifying", "synthesising"):
        fields |= {"lease_owner": "host-1:4242:abcd", "lease_expires_at": NOW + timedelta(seconds=60)}
    if status == "failed":
        fields |= {"last_error_type": "LLMTimeout", "last_error": "timed out after 60s"}
    return Article.model_validate(fields | overrides)


def extraction(n_claims: int = 2) -> ExtractionResult:
    claims = [
        Claim(
            id=str(uuid.uuid4()),
            article_id=AID,
            idx=i,
            text=f"Claim number {i}.",
            quote="Ada Lovelace wrote the first program" if i == 0 else f"quote {i}",
            span_start=0 if i == 0 else None,
            span_end=36 if i == 0 else None,
            span_match="exact" if i == 0 else "none",
            span_score=100.0 if i == 0 else None,
        )
        for i in range(n_claims)
    ]
    return ExtractionResult(
        article_id=AID,
        claims=claims,
        flags=["no_claims"] if n_claims == 0 else [],
        duplicates_dropped=1,
        invalid_dropped=0,
        prompt_id="extract@v1",
        model="snap-e",
        tokens_in=120,
        tokens_out=40,
        latency_ms=900,
        raw_response='{"claims": "raw extraction output"}',
    )


def ok_vote(claim_id: str, sample_idx: int) -> Vote:
    return Vote(
        claim_id=claim_id,
        sample_idx=sample_idx,
        status="ok",
        verdict="supported",
        self_confidence=0.9,
        reasoning=f"Reason {sample_idx}.",
        prompt_id="verify@v1",
        model="snap-v",
        tokens_in=50,
        tokens_out=10,
        latency_ms=300,
        raw_response='{"verdict": "SUPPORTED", "raw": "vote output"}',
    )


def failed_vote(claim_id: str, sample_idx: int) -> Vote:
    return Vote(
        claim_id=claim_id,
        sample_idx=sample_idx,
        status="failed",
        attempts=2,
        error_type="LLMTimeout",
        error="the provider message, never shown",
        prompt_id="verify@v1",
        model="gpt-6-luna",
        latency_ms=60_000,
    )


def verified(claim: Claim) -> ClaimVerdict:
    return tally(claim.id, [ok_vote(claim.id, i) for i in range(K)], K)


def failed(claim: Claim) -> ClaimVerdict:
    return tally(claim.id, [failed_vote(claim.id, i) for i in range(K)], K)


def report(n_supported: int) -> Report:
    totals = VerdictCounts(supported=n_supported)
    commentary = "Nothing stood out."
    return Report(
        article_id=AID,
        summary=f"{count_sentence(totals)} {commentary}",
        commentary=commentary,
        source="llm",
        totals=totals,
        prompt_id="synth@v1",
        model="snap-s",
        attempts=1,
        tokens_in=200,
        tokens_out=30,
        latency_ms=700,
        raw_response='{"commentary": "raw synth output"}',
    )


def result(
    a: Article,
    ext: ExtractionResult | None = None,
    verdicts: Sequence[ClaimVerdict] = (),
    rep: Report | None = None,
) -> ArticleResult:
    return ArticleResult(article=a, extraction=ext, verdicts=list(verdicts), report=rep)


class DownStore:
    """Implements every `Store` method by raising `error`: a stub for the error mapping, not a fake store."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def create_article(self, body: str, *, k: int) -> tuple[Article, bool]:
        raise self.error

    async def get_article(self, article_id: str) -> Article | None:
        raise self.error

    async def claim_next(self, *, worker_id: str, lease_s: int, max_attempts: int) -> Lease | None:
        raise self.error

    async def transition(self, article_id: str, to: ArticleStatus, *, lease_token: str) -> bool:
        raise self.error

    async def mark_failed(self, article_id: str, *, lease_token: str, error_type: str, error: str) -> None:
        raise self.error

    async def heartbeat(self, article_id: str, *, lease_token: str, lease_s: int) -> bool:
        raise self.error

    async def requeue(
        self, article_id: str, *, lease_token: str, delay_s: float = 0.0, refund_attempt: bool = False
    ) -> None:
        raise self.error

    async def requeue_failed(self, article_id: str) -> bool:
        raise self.error

    async def save_extraction(self, result: ExtractionResult) -> bool:
        raise self.error

    async def vote_tasks(self, article_id: str) -> list[VoteTask]:
        raise self.error

    async def untallied_claims(self, article_id: str) -> list[UntalliedClaim]:
        raise self.error

    async def save_vote(self, vote: Vote) -> bool:
        raise self.error

    async def save_claim_tally(self, verdict: ClaimVerdict) -> bool:
        raise self.error

    async def save_report(self, report: Report) -> bool:
        raise self.error

    async def get_result(self, article_id: str) -> ArticleResult | None:
        raise self.error

    async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
        raise self.error

    async def aclose(self) -> None:
        return None

    async def ping(self) -> None:
        raise self.error
