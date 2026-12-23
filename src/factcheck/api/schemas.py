"""The public shapes of the HTTP API (spec 0010), and the one pure mapping from a stored result.

These are not the storage models: each field is chosen, so a lease field, a lease token, raw model
output, tokens, or latency can never reach a client by accident (AC-6). The domain `Literal` types and
`VerdictCounts` are reused as they are.

The event stream (spec 0014) reuses these shapes: a `claim` event is a `ClaimOut`, built by the same
`claim_out` as the snapshot, so the two cannot drift.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, NonNegativeInt, PositiveInt

from factcheck.models import (
    ArticleEvent,
    ArticleResult,
    ArticleStatus,
    Claim,
    ClaimsExtracted,
    ClaimTallied,
    ClaimVerdict,
    ConfidenceLabel,
    EventVote,
    ExtractionFlag,
    ExtractionResult,
    Report,
    ReportSaved,
    ReportSource,
    SpanMethod,
    StatusChanged,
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
    max_article_chars: PositiveInt
    """The longest article `POST /articles` accepts, in characters (spec 0015, AC-1)."""


class StatusEvent(BaseModel):
    """`event: status`: the article's status after a change, with the same rules as `ArticleResource`."""

    status: ArticleStatus
    attempts: NonNegativeInt
    next_attempt_at: datetime | None
    """When a `queued` article becomes claimable; null in any other status."""
    error: ArticleError | None
    """The stored error, only when `failed`."""


class ExtractionEvent(BaseModel):
    """`event: extraction`: the extraction and every claim, all `pending`."""

    extraction: ExtractionInfo
    claims: list[ClaimOut]


class EndEvent(BaseModel):
    """`event: end`: the stream is over and the article is final. It carries no `id`."""

    status: Literal["done", "failed"]


type EventOut = StatusEvent | ExtractionEvent | ClaimOut | ReportOut


def _vote_out(vote: Vote | EventVote) -> VoteOut:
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


def claim_out(claim: Claim, tally: ClaimVerdict | ClaimTallied | None) -> ClaimOut:
    """One claim as the API shows it: `pending` with no tally, else the tally's status. Pure.

    The snapshot (`article_resource`) and the `claim` event both build claims here.
    """
    return ClaimOut(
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


def _article_error(status: ArticleStatus, error_type: str | None, message: str | None) -> ArticleError | None:
    return ArticleError(type=error_type, message=message) if status == "failed" and error_type is not None else None


def _report_out(report: Report | ReportSaved) -> ReportOut:
    return ReportOut(summary=report.summary, commentary=report.commentary, source=report.source, totals=report.totals)


def _extraction_info(extraction: ExtractionResult | ClaimsExtracted) -> ExtractionInfo:
    return ExtractionInfo(
        flags=list(extraction.flags),
        duplicates_dropped=extraction.duplicates_dropped,
        invalid_dropped=extraction.invalid_dropped,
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
        claims = [claim_out(claim, tallies.get(claim.id)) for claim in extraction.claims]
        counted = VerdictCounts.of_claims(result.verdicts)
        totals = Totals(
            supported=counted.supported,
            refuted=counted.refuted,
            unverifiable=counted.unverifiable,
            failed=counted.failed,
            pending=len(extraction.claims) - len(result.verdicts),
        )
        info = _extraction_info(extraction)
    return ArticleResource(
        id=a.id,
        status=a.status,
        k=a.k,
        attempts=a.attempts,
        created_at=a.created_at,
        updated_at=a.updated_at,
        next_attempt_at=a.available_at if a.status == "queued" else None,
        error=_article_error(a.status, a.last_error_type, a.last_error),
        body=a.body,
        extraction=info,
        totals=totals,
        claims=claims,
        report=None if result.report is None else _report_out(result.report),
    )


def event_out(event: ArticleEvent) -> EventOut:
    """The public shape of a stored event, sent as its `data` (spec 0014, AC-12). Pure."""
    match event.data:
        case StatusChanged() as status:
            return StatusEvent(
                status=status.status,
                attempts=status.attempts,
                next_attempt_at=status.available_at if status.status == "queued" else None,
                error=_article_error(status.status, status.error_type, status.error),
            )
        case ClaimsExtracted() as extracted:
            return ExtractionEvent(
                extraction=_extraction_info(extracted), claims=[claim_out(c, None) for c in extracted.claims]
            )
        case ClaimTallied() as tallied:
            return claim_out(tallied.claim, tallied)
        case ReportSaved() as report:
            return _report_out(report)


def submitted(resource: ArticleResource, *, created: bool) -> SubmittedArticle:
    return SubmittedArticle.model_validate({**resource.model_dump(), "created": created})
