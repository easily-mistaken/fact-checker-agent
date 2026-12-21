"""Builders for the `db` tests: canonical articles, extractions with real UUIDs, votes, tallies, and reports."""

import uuid
from collections.abc import Sequence

from sqlalchemy import Engine, text

from factcheck.config import Settings
from factcheck.models import (
    Claim,
    ClaimVerdict,
    ExtractionResult,
    Lease,
    Report,
    Verdict,
    VerdictCounts,
    Vote,
    count_sentence,
)
from factcheck.pipeline.extract import article_id_for, canonical_article_text
from factcheck.pipeline.voting import tally
from factcheck.store import Store

K = 3
POOL_SIZE = 12
"""At least 12 connections, so ten racing claimers never queue on the pool (spec 0008, AC-8)."""


def store_settings(url: str) -> Settings:
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(_env_file=None, database_url=url, db_pool_size=POOL_SIZE)  # pyright: ignore[reportCallIssue]


def expire_lease(raw: Engine, article_id: str) -> None:
    """Make one leased row's lease expired, by raw SQL scoped to it; tests never sleep (spec 0008, AC-15)."""
    with raw.begin() as conn:
        changed = conn.execute(
            text(
                "UPDATE articles SET lease_expires_at = now() - interval '1 second'"
                " WHERE id = :id AND lease_token IS NOT NULL"
            ),
            {"id": article_id},
        ).rowcount
    assert changed == 1, "no lease to expire"


def expire_lease_if_owned(raw: Engine, article_id: str, worker_id: str) -> bool:
    """Expire the lease only if `worker_id` still holds it. `False` (and no change) when it does not.

    The chaos suite (spec 0012) races real workers, so a lease may already be gone (`done` and `requeue`
    clear the owner); plain `expire_lease` would assert there.
    """
    with raw.begin() as conn:
        changed = conn.execute(
            text(
                "UPDATE articles SET lease_expires_at = now() - interval '1 second'"
                " WHERE id = :id AND lease_token IS NOT NULL AND lease_owner = :owner"
            ),
            {"id": article_id, "owner": worker_id},
        ).rowcount
    return changed == 1


def make_available(raw: Engine, article_id: str) -> None:
    """Move one row's `available_at` into the past, as if its requeue delay had run out."""
    with raw.begin() as conn:
        conn.execute(
            text("UPDATE articles SET available_at = now() - interval '1 second' WHERE id = :id"), {"id": article_id}
        )


async def claim(
    store: Store, body: str, *, k: int = K, worker_id: str = "test-worker", lease_s: int = 60, max_attempts: int = 3
) -> Lease:
    """Create the article and claim it (spec 0008, AC-16). Fails the test if another article was claimed."""
    article, _ = await store.create_article(body, k=k)
    lease = await store.claim_next(worker_id=worker_id, lease_s=lease_s, max_attempts=max_attempts)
    assert lease is not None, "nothing was claimable"
    assert lease.article.id == article.id, "claimed a different article; is another one still queued?"
    return lease


BODY = canonical_article_text("Marie Curie was born in Warsaw in 1867.\nShe won the Nobel Prize in Physics in 1903.\n")


def body(n: int = 0) -> str:
    """A distinct canonical body per `n`."""
    return BODY if n == 0 else f"{BODY}\nArticle {n}."


def extraction(text: str = BODY, n_claims: int = 2) -> ExtractionResult:
    aid = article_id_for(text)
    claims = [
        Claim(
            id=str(uuid.uuid4()),
            article_id=aid,
            idx=i,
            text=f"Claim number {i}.",
            quote="Marie Curie was born in Warsaw" if i == 0 else f"quote {i}",
            span_start=0 if i == 0 else None,
            span_end=30 if i == 0 else None,
            span_match="exact" if i == 0 else "none",
            span_score=100.0 if i == 0 else None,
        )
        for i in range(n_claims)
    ]
    return ExtractionResult(
        article_id=aid,
        claims=claims,
        flags=["no_claims"] if n_claims == 0 else [],
        duplicates_dropped=1,
        invalid_dropped=0,
        prompt_id="extract@v1",
        model="snap-e",
        tokens_in=120,
        tokens_out=40,
        latency_ms=900,
        raw_response='{"claims": [] , "raw": "kept \\u00e9 verbatim"}',
    )


def ok_vote(claim_id: str, sample_idx: int, verdict: Verdict = "supported") -> Vote:
    return Vote(
        claim_id=claim_id,
        sample_idx=sample_idx,
        status="ok",
        verdict=verdict,
        self_confidence=0.1 + 0.2,  # a float that is not exactly representable as a short decimal
        reasoning=f"Reason {sample_idx}.",
        attempts=1,
        prompt_id="verify@v1",
        model="snap-v",
        tokens_in=50,
        tokens_out=10,
        latency_ms=300 + sample_idx,
        raw_response=f'{{"verdict": "SUPPORTED", "sample": {sample_idx}}}',
    )


def failed_vote(claim_id: str, sample_idx: int, error: str = "timed out") -> Vote:
    return Vote(
        claim_id=claim_id,
        sample_idx=sample_idx,
        status="failed",
        attempts=2,
        error_type="LLMTimeout",
        error=error,
        prompt_id="verify@v1",
        model="gpt-6-luna",
        latency_ms=60_000,
    )


def tallied(claim_id: str, votes: Sequence[Vote], k: int = K) -> ClaimVerdict:
    return tally(claim_id, sorted(votes, key=lambda v: v.sample_idx), k)


def report_for(aid: str, verdicts: Sequence[Verdict]) -> Report:
    if not verdicts:
        return Report(
            article_id=aid,
            summary="No checkable factual claims were found in this article.",
            source="template",
            totals=VerdictCounts(),
            attempts=0,
        )
    totals = VerdictCounts(
        supported=list(verdicts).count("supported"),
        refuted=list(verdicts).count("refuted"),
        unverifiable=list(verdicts).count("unverifiable"),
    )
    commentary = "Nothing stood out."
    return Report(
        article_id=aid,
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
        raw_response='{"commentary": "Nothing stood out."}',
    )
