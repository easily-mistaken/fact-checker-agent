"""The public shapes of the HTTP API (spec 0010), and the one pure mapping from a stored result.

These are not the storage models: each field is chosen, so a lease field, a lease token, raw model
output, tokens, or latency can never reach a client by accident (AC-6). The domain `Literal` types and
`VerdictCounts` are reused as they are.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, NonNegativeInt

from factcheck.models import (
    ArticleResult,
    ArticleStatus,
    ClaimVerdict,
    ConfidenceLabel,
    ExtractionFlag,
    ReportSource,
    SpanMethod,
    Verdict,
    VerdictCounts,
    Vote,
    VoteStatus,
)

type ClaimState = Literal["pending", "verified", "failed"]


class SubmitRequest(BaseModel):
    """`POST /articles` body: the article text. It is canonicalised before it is stored."""

    body: str


class ArticleError(BaseModel):
    type: str
    message: str | None


class ExtractionInfo(BaseModel):
    flags: list[ExtractionFlag]
    duplicates_dropped: NonNegativeInt
    invalid_dropped: NonNegativeInt


class Totals(BaseModel):
    """Claim counts by outcome; `pending` claims have no tally yet."""

    supported: NonNegativeInt
    refuted: NonNegativeInt
    unverifiable: NonNegativeInt
    failed: NonNegativeInt
    pending: NonNegativeInt


class VoteOut(BaseModel):
    sample_idx: NonNegativeInt
    status: VoteStatus
    verdict: Verdict | None
    self_confidence: float | None
    reasoning: str | None
    error_type: str | None
    model: str
    prompt_id: str


class ClaimOut(BaseModel):
    id: str
    idx: NonNegativeInt
    text: str
    quote: str
    span_start: int | None
    """Half open `[span_start, span_end)` into the article `body`."""
    span_end: int | None
    span_match: SpanMethod
    span_score: float | None
    status: ClaimState
    verdict: Verdict | None
    agreement: float | None
    confidence: ConfidenceLabel | None
    justification: str | None
    counts: VerdictCounts | None
    votes: list[VoteOut] | None


class ReportOut(BaseModel):
    summary: str
    commentary: str | None
    source: ReportSource
    totals: VerdictCounts


class ArticleResource(BaseModel):
    """What `GET /articles/{id}` returns. `claims`, `extraction`, and `totals` are null until extracted."""

    id: str
    status: ArticleStatus
    k: int
    attempts: NonNegativeInt
    created_at: datetime
    updated_at: datetime
    next_attempt_at: datetime | None
    """When a `queued` article becomes claimable; null in any other status."""
    error: ArticleError | None
    """The stored error, shown only when the article is `failed`."""
    body: str
    """The canonical text the spans index into."""
    extraction: ExtractionInfo | None
    totals: Totals | None
    claims: list[ClaimOut] | None
    report: ReportOut | None
    """Shown whenever stored, whatever the status: a retried article can be `queued` with a report."""


class SubmittedArticle(ArticleResource):
    """What `POST /articles` returns: the article as stored, and whether this call created it."""

    created: bool


class Health(BaseModel):
    status: Literal["ok"]


def _vote_out(vote: Vote) -> VoteOut:
    return VoteOut(
        sample_idx=vote.sample_idx,
        status=vote.status,
        verdict=vote.verdict,
        self_confidence=vote.self_confidence,
        reasoning=vote.reasoning,
        error_type=vote.error_type,
        model=vote.model,
        prompt_id=vote.prompt_id,
    )


def article_resource(result: ArticleResult) -> ArticleResource:
    """Map a stored result to the public resource (spec 0010, AC-4 and AC-5). Pure."""
    a = result.article
    extraction = result.extraction
    claims: list[ClaimOut] | None = None
    totals: Totals | None = None
    info: ExtractionInfo | None = None
    if extraction is not None:
        tallies: dict[str, ClaimVerdict] = {v.claim_id: v for v in result.verdicts}
        claims = []
        for claim in extraction.claims:
            tally = tallies.get(claim.id)
            claims.append(
                ClaimOut(
                    id=claim.id,
                    idx=claim.idx,
                    text=claim.text,
                    quote=claim.quote,
                    span_start=claim.span_start,
                    span_end=claim.span_end,
                    span_match=claim.span_match,
                    span_score=claim.span_score,
                    status="pending" if tally is None else tally.status,
                    verdict=None if tally is None else tally.verdict,
                    agreement=None if tally is None else tally.agreement,
                    confidence=None if tally is None else tally.confidence,
                    justification=None if tally is None else tally.justification,
                    counts=None if tally is None else tally.counts,
                    votes=None if tally is None else [_vote_out(v) for v in tally.votes],
                )
            )
        counted = VerdictCounts.of_claims(result.verdicts)
        totals = Totals(
            supported=counted.supported,
            refuted=counted.refuted,
            unverifiable=counted.unverifiable,
            failed=counted.failed,
            pending=len(extraction.claims) - len(result.verdicts),
        )
        info = ExtractionInfo(
            flags=list(extraction.flags),
            duplicates_dropped=extraction.duplicates_dropped,
            invalid_dropped=extraction.invalid_dropped,
        )
    report = result.report
    return ArticleResource(
        id=a.id,
        status=a.status,
        k=a.k,
        attempts=a.attempts,
        created_at=a.created_at,
        updated_at=a.updated_at,
        next_attempt_at=a.available_at if a.status == "queued" else None,
        error=(
            ArticleError(type=a.last_error_type, message=a.last_error)
            if a.status == "failed" and a.last_error_type is not None
            else None
        ),
        body=a.body,
        extraction=info,
        totals=totals,
        claims=claims,
        report=(
            None
            if report is None
            else ReportOut(
                summary=report.summary, commentary=report.commentary, source=report.source, totals=report.totals
            )
        ),
    )


def submitted(resource: ArticleResource, *, created: bool) -> SubmittedArticle:
    return SubmittedArticle.model_validate({**resource.model_dump(), "created": created})
