"""Domain models, pure Pydantic. The one home for domain types (Claim, Vote, Verdict, ...)."""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from itertools import pairwise
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    field_validator,
    model_validator,
)

type SpanMethod = Literal["exact", "normalized", "fuzzy", "none"]
type ExtractionFlag = Literal["no_claims", "many_claims"]
type LLMVerdict = Literal["SUPPORTED", "REFUTED", "UNVERIFIABLE"]
type Verdict = Literal["supported", "refuted", "unverifiable"]
"""Domain verdict, lowercase. The LLM's uppercase `LLMVerdict` is mapped to it in code."""
type ConfidenceLabel = Literal["high", "medium", "low"]
type VoteStatus = Literal["ok", "failed"]
type ClaimStatus = Literal["verified", "failed"]
type ReportSource = Literal["llm", "template"]
type ArticleStatus = Literal["queued", "extracting", "verifying", "synthesising", "done", "failed"]


class PingResult(BaseModel):
    """Schema for the `ping@v1` prompt: proves Structured Outputs work end to end."""

    answer: str
    ok: bool


# LLM schemas for `extract@v1`. Their docstrings reach the model as schema descriptions, so they
# speak to the model. No string constraints here: strict Structured Outputs rejects them, so
# emptiness is checked in code.
class ExtractedClaim(BaseModel):
    """One atomic, self contained factual claim and the verbatim article passage it comes from."""

    text: str
    """Self contained claim, pronouns resolved."""
    quote: str
    """Verbatim passage the model copied from the article; the span is located from it in code."""


class ClaimList(BaseModel):
    """Every checkable factual claim in the article, in article order. Empty if there are none."""

    claims: list[ExtractedClaim]


class Claim(BaseModel):
    """A claim after code has stripped it, located its span, and assigned its ID and order."""

    id: str
    """`str(uuid.uuid4())`, set in code."""
    article_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    idx: NonNegativeInt
    text: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    span_start: int | None = None
    """Half open `[span_start, span_end)` into the LF normalized article text."""
    span_end: int | None = None
    span_match: SpanMethod = "none"
    span_score: float | None = None
    """100.0 for exact and normalized, the rapidfuzz score (1 decimal) for fuzzy, None for none."""

    @model_validator(mode="after")
    def _span_is_consistent(self) -> Self:
        if (self.span_start is None) != (self.span_end is None):
            raise ValueError("span_start and span_end must both be set or both be null")
        located = self.span_start is not None
        if self.span_start is not None and self.span_end is not None and not 0 <= self.span_start < self.span_end:
            raise ValueError(f"span must satisfy 0 <= start < end, got [{self.span_start}, {self.span_end})")
        if located == (self.span_match == "none"):
            raise ValueError("span_match is 'none' if and only if the span is null")
        if located != (self.span_score is not None):
            raise ValueError("span_score is set if and only if the span is located")
        return self


class ExtractionResult(BaseModel):
    """Everything one `extract_claims` call produced, with provenance for evals and storage."""

    article_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    claims: list[Claim]
    """Sorted by `idx`, which runs 0..n-1."""
    flags: list[ExtractionFlag] = []
    duplicates_dropped: NonNegativeInt = 0
    invalid_dropped: NonNegativeInt = 0
    prompt_id: str
    model: str
    """Provider snapshot ID from the `LLMResult`."""
    tokens_in: NonNegativeInt
    tokens_out: NonNegativeInt
    latency_ms: NonNegativeInt
    raw_response: str


# LLM schema for `verify@v1`. Field order matters: the verdict comes before the reasoning (BRIEF §5.2).
# No numeric bounds on `confidence` (strict Structured Outputs support varies); code clamps it.
class VerifyAnswer(BaseModel):
    """Your verdict on one claim, how likely you are to be right, and a short reason."""

    verdict: LLMVerdict
    confidence: float
    """Your probability, from 0 to 1, that your verdict is correct."""
    reasoning: str
    """1 to 3 sentences explaining the verdict."""


class Vote(BaseModel):
    """One (claim, sample) verification call. Failed votes are kept, so a claim always has k votes."""

    claim_id: str
    sample_idx: NonNegativeInt
    status: VoteStatus
    verdict: Verdict | None = None
    self_confidence: float | None = Field(default=None, ge=0, le=1)
    """The model's own number, clamped to [0, 1]. A secondary signal; confidence comes from agreement."""
    reasoning: str | None = None
    attempts: PositiveInt = 1
    """Requests the call sent, counting the last one (spec 0011): 1 up to `2 * FACTCHECK_LLM__MAX_ATTEMPTS`."""
    error_type: str | None = None
    error: str | None = None
    prompt_id: str
    model: str
    """Provider snapshot if `ok`, the requested model if `failed`."""
    tokens_in: NonNegativeInt = 0
    tokens_out: NonNegativeInt = 0
    latency_ms: NonNegativeInt
    """Wall time across all attempts."""
    raw_response: str | None = None

    @model_validator(mode="after")
    def _status_is_consistent(self) -> Self:
        answer = (self.verdict, self.self_confidence, self.reasoning)
        if self.status == "ok":
            if any(v is None for v in answer) or self.raw_response is None:
                raise ValueError("an ok vote needs verdict, self_confidence, reasoning, and raw_response")
            if self.error_type is not None or self.error is not None:
                raise ValueError("an ok vote has no error_type or error")
        else:
            if any(v is not None for v in answer):
                raise ValueError("a failed vote has no verdict, self_confidence, or reasoning")
            if self.error_type is None or self.error is None:
                raise ValueError("a failed vote needs error_type and error")
            if self.tokens_in or self.tokens_out:
                raise ValueError("a failed vote records 0 tokens")
        return self


class VerdictCounts(BaseModel):
    """Vote counts on a claim, or claim counts by outcome on a result."""

    supported: NonNegativeInt = 0
    refuted: NonNegativeInt = 0
    unverifiable: NonNegativeInt = 0
    failed: NonNegativeInt = 0

    @property
    def total(self) -> int:
        return self.supported + self.refuted + self.unverifiable + self.failed

    def of(self, verdict: Verdict) -> int:
        match verdict:
            case "supported":
                return self.supported
            case "refuted":
                return self.refuted
            case "unverifiable":
                return self.unverifiable

    @classmethod
    def of_votes(cls, votes: Sequence["Vote | EventVote"]) -> "VerdictCounts":
        ok = [v.verdict for v in votes if v.status == "ok"]
        return cls(
            supported=ok.count("supported"),
            refuted=ok.count("refuted"),
            unverifiable=ok.count("unverifiable"),
            failed=sum(1 for v in votes if v.status == "failed"),
        )

    @classmethod
    def of_claims(cls, verdicts: Sequence["ClaimVerdict"]) -> "VerdictCounts":
        outcomes = [v.verdict if v.status == "verified" else "failed" for v in verdicts]
        return cls(
            supported=outcomes.count("supported"),
            refuted=outcomes.count("refuted"),
            unverifiable=outcomes.count("unverifiable"),
            failed=outcomes.count("failed"),
        )


def count_sentence(totals: VerdictCounts) -> str:
    """The code written first sentence of every LLM summary, counts as digits (spec 0004, AC-3)."""
    n = totals.total
    noun = "claim" if n == 1 else "claims"
    return (
        f"Checked {n} {noun}: {totals.supported} supported, {totals.refuted} refuted,"
        f" {totals.unverifiable} unverifiable."
    )


class ClaimVerdict(BaseModel):
    """The tallied outcome for one claim, with its full vote breakdown."""

    claim_id: str
    status: ClaimStatus
    verdict: Verdict | None = None
    agreement: float | None = Field(default=None, ge=0, le=1)
    """Top verdict count / k."""
    confidence: ConfidenceLabel | None = None
    justification: str | None = None
    counts: VerdictCounts
    votes: list[Vote]
    """Sorted by `sample_idx`."""

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if any(v.claim_id != self.claim_id for v in self.votes):
            raise ValueError("every vote must carry this claim_id")
        indexes = [v.sample_idx for v in self.votes]
        if any(a >= b for a, b in pairwise(indexes)):
            raise ValueError("votes must have unique, ascending sample_idx")
        if self.counts != VerdictCounts.of_votes(self.votes):
            raise ValueError("counts must match the votes")
        outcome = (self.verdict, self.agreement, self.confidence, self.justification)
        if self.status == "verified" and any(v is None for v in outcome):
            raise ValueError("a verified claim needs verdict, agreement, confidence, and justification")
        if self.status == "failed" and any(v is not None for v in outcome):
            raise ValueError("a failed claim has no verdict, agreement, confidence, or justification")
        return self


class VerificationResult(BaseModel):
    """Everything one `verify_claims` call produced, in claim `idx` order."""

    article_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    verdicts: list[ClaimVerdict]
    totals: VerdictCounts
    k: PositiveInt
    prompt_id: str
    model: str
    """Requested model; each vote records the snapshot that answered it."""
    tokens_in: NonNegativeInt
    tokens_out: NonNegativeInt
    """Sums over `ok` votes. Tokens of a malformed first attempt are unknown and not counted."""
    latency_ms: NonNegativeInt
    """Wall clock of the whole call."""

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if any(len(v.votes) != self.k for v in self.verdicts):
            raise ValueError(f"every claim must hold exactly k={self.k} votes")
        if self.totals != VerdictCounts.of_claims(self.verdicts):
            raise ValueError("totals must match the claim outcomes")
        ok = [vote for v in self.verdicts for vote in v.votes if vote.status == "ok"]
        if (self.tokens_in, self.tokens_out) != (sum(v.tokens_in for v in ok), sum(v.tokens_out for v in ok)):
            raise ValueError("token totals must be the sums over ok votes")
        return self


# LLM schema for `synth@v1`. The field docstring is the schema description the model sees, so
# attribute docstrings are switched on here. No string constraints (strict Structured Outputs).
class SynthAnswer(BaseModel):
    """Your commentary on the article's verdicts."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    commentary: str
    """1 to 3 sentences on the most significant refuted or unverifiable claims. No counts, no preamble."""


NO_CLAIMS_SUMMARY = "No checkable factual claims were found in this article."


class Report(BaseModel):
    """The article summary: a code written count sentence plus checked LLM commentary, or the no claims template.

    Exists only when every claim was verified and the commentary passed the check (spec 0004).
    """

    article_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    summary: str = Field(min_length=1)
    commentary: str | None = None
    source: ReportSource
    totals: VerdictCounts
    prompt_id: str | None = None
    model: str | None = None
    """Provider snapshot of the passing attempt."""
    attempts: Literal[0, 1, 2]
    tokens_in: NonNegativeInt = 0
    tokens_out: NonNegativeInt = 0
    """Summed over every attempt; a malformed attempt counts 0."""
    latency_ms: NonNegativeInt = 0
    """Wall time from the first call's start to the last call's end."""
    raw_response: str | None = None

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.totals.failed:
            raise ValueError("a report needs every claim verified (totals.failed == 0)")
        if (self.source == "template") != (self.totals.total == 0):
            raise ValueError("source is 'template' if and only if there are zero claims")
        provenance = (self.commentary, self.prompt_id, self.model, self.raw_response)
        if self.source == "llm":
            if any(v is None for v in provenance):
                raise ValueError("an llm report needs commentary, prompt_id, model, and raw_response")
            if self.attempts not in (1, 2):
                raise ValueError("an llm report takes 1 or 2 attempts")
            if self.summary != f"{count_sentence(self.totals)} {self.commentary}":
                raise ValueError("an llm summary is the count sentence, a space, then the commentary")
        else:
            if any(v is not None for v in provenance):
                raise ValueError("a template report has no commentary, prompt_id, model, or raw_response")
            if (self.attempts, self.tokens_in, self.tokens_out, self.latency_ms) != (0, 0, 0, 0):
                raise ValueError("a template report has 0 attempts, tokens, and latency")
        return self


# Storage (spec 0007). The Store port and Postgres adapter map these to and from the tables.

ALLOWED_FROM: Mapping[ArticleStatus, frozenset[ArticleStatus]] = {
    "queued": frozenset({"extracting", "verifying", "synthesising"}),
    "extracting": frozenset({"queued"}),
    "verifying": frozenset({"queued", "extracting"}),
    "synthesising": frozenset({"queued", "verifying"}),
    "done": frozenset({"synthesising"}),
    "failed": frozenset({"queued", "extracting", "verifying", "synthesising"}),
}
"""For each target status, the statuses an article may move to it from. `done` is terminal.

`failed -> queued` is not here: only `Store.requeue_failed` takes that path (spec 0008).

The stored state guards (an extraction exists, every claim verified, a report exists) live in the
Store's `transition` SQL, because they read rows.
"""


RUNNING_STATUSES: frozenset[ArticleStatus] = frozenset({"extracting", "verifying", "synthesising"})
"""Statuses a worker is driving; an article in one always holds a lease (spec 0008)."""


def can_transition(src: ArticleStatus, dst: ArticleStatus) -> bool:
    """Whether `src -> dst` is a legal status move, ignoring the stored state guards."""
    return src in ALLOWED_FROM[dst]


def _odd_k(value: int) -> int:
    if value % 2 == 0:
        raise ValueError(f"k must be odd so a vote cannot tie, got {value}")
    return value


class Article(BaseModel):
    """One stored article. Its ID is the sha256 of its canonical body, so identical text shares one article."""

    id: str = Field(pattern=r"^[0-9a-f]{64}$")
    body: str = Field(min_length=1)
    """Canonical text (`canonical_article_text`); spans index into it."""
    status: ArticleStatus
    k: Annotated[PositiveInt, AfterValidator(_odd_k)]
    """Votes per claim, fixed when the article is created."""
    attempts: NonNegativeInt
    """Claims so far: incremented on each claim, minus refunded voluntary requeues (spec 0008)."""
    last_error_type: str | None = None
    last_error: str | None = None
    lease_owner: str | None = Field(default=None, min_length=1, max_length=200)
    """The worker holding the lease, for logs only. The lease token is never on `Article`."""
    lease_expires_at: datetime | None = None
    available_at: datetime
    """Claimable once the database clock reaches this."""
    created_at: datetime
    updated_at: datetime
    event_seq: NonNegativeInt = 0
    """The newest event's `seq` (spec 0014); 0 for an article stored before the event log."""

    @model_validator(mode="after")
    def _failed_has_error(self) -> Self:
        if self.status == "failed" and self.last_error_type is None:
            raise ValueError("a failed article needs last_error_type")
        return self

    @model_validator(mode="after")
    def _lease_matches_status(self) -> Self:
        leased = self.lease_owner is not None
        if leased != (self.lease_expires_at is not None):
            raise ValueError("lease_owner and lease_expires_at must be both set or both None")
        if self.status in RUNNING_STATUSES and not leased:
            raise ValueError(f"a {self.status} article needs a lease")
        if self.status in ("done", "failed") and leased:
            raise ValueError(f"a {self.status} article holds no lease")
        return self


class Lease(BaseModel):
    """A claimed article and its lease token, the capability for its status writes. Never log the token."""

    article: Article
    token: str = Field(repr=False)

    @field_validator("token")
    @classmethod
    def _canonical_uuid(cls, value: str) -> str:
        if not is_canonical_uuid(value):
            raise ValueError("token must be a canonical lowercase UUID")
        return value

    @model_validator(mode="after")
    def _article_is_leased(self) -> Self:
        if self.article.lease_owner is None:
            raise ValueError("a leased article needs lease_owner")
        return self


def is_canonical_uuid(value: str) -> bool:
    """Whether `value` is a UUID in its canonical lowercase hyphenated form."""
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


class VoteTask(BaseModel):
    """One (claim, sample) verification call still owed: no ok vote is stored for it."""

    claim: Claim
    sample_idx: NonNegativeInt


class UntalliedClaim(BaseModel):
    """A pending or failed claim with all k votes stored, so its tally is owed."""

    claim: Claim
    votes: list[Vote]
    """Exactly the stored votes, in `sample_idx` order."""


class ArticleResult(BaseModel):
    """Everything stored for one article: the article row, its extraction, tallied claims, and report."""

    article: Article
    extraction: ExtractionResult | None
    verdicts: list[ClaimVerdict]
    """One per tallied (verified or failed) claim, in claim `idx` order. Pending claims are not here."""
    report: Report | None
    """No rule ties this to `article.status`: a requeue after the report was saved keeps it."""

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.extraction is None:
            if self.verdicts or self.report is not None:
                raise ValueError("verdicts and report need an extraction")
            return self
        order = {c.id: c.idx for c in self.extraction.claims}
        if any(v.claim_id not in order for v in self.verdicts):
            raise ValueError("every verdict must belong to a claim of the extraction")
        positions = [order[v.claim_id] for v in self.verdicts]
        if any(a >= b for a, b in pairwise(positions)):
            raise ValueError("verdicts must be unique and in claim idx order")
        return self


# The event log (spec 0014). Each stored change appends one `ArticleEvent`, numbered 1, 2, 3 per article.
# Event data never holds a lease field, raw LLM output, tokens, latency, or a vote's error message.

type EventKind = Literal["status", "extraction", "claim", "report"]


class StatusChanged(BaseModel):
    """The article's status after a write, with the row's attempts and availability then."""

    kind: Literal["status"] = "status"
    status: ArticleStatus
    attempts: NonNegativeInt
    available_at: datetime
    error_type: str | None = None
    error: str | None = None
    """The stored message, already cut to 1000 characters by the store."""

    @model_validator(mode="after")
    def _error_only_when_failed(self) -> Self:
        has_type, has_error = self.error_type is not None, self.error is not None
        if self.status == "failed" and not (has_type and has_error):
            raise ValueError("a failed status event needs error_type and error")
        if self.status != "failed" and (has_type or has_error):
            raise ValueError("only a failed status event has error_type or error")
        return self


class ClaimsExtracted(BaseModel):
    """The stored extraction: its flags and counts, and every claim in `idx` order."""

    kind: Literal["extraction"] = "extraction"
    flags: list[ExtractionFlag]
    duplicates_dropped: NonNegativeInt
    invalid_dropped: NonNegativeInt
    claims: list[Claim]


class EventVote(BaseModel):
    """A vote as an event shows it: the public fields only (no error message, raw output, or usage)."""

    sample_idx: NonNegativeInt
    status: VoteStatus
    verdict: Verdict | None
    self_confidence: float | None
    reasoning: str | None
    error_type: str | None
    model: str
    prompt_id: str

    @classmethod
    def of(cls, vote: Vote) -> "EventVote":
        return cls.model_validate(vote.model_dump(include=set(cls.model_fields)))


class ClaimTallied(BaseModel):
    """A claim's stored tally, with the claim itself and its votes."""

    kind: Literal["claim"] = "claim"
    claim: Claim
    status: ClaimStatus
    verdict: Verdict | None = None
    agreement: float | None = Field(default=None, ge=0, le=1)
    confidence: ConfidenceLabel | None = None
    justification: str | None = None
    counts: VerdictCounts
    votes: list[EventVote]
    """Sorted by `sample_idx`."""

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        indexes = [v.sample_idx for v in self.votes]
        if any(a >= b for a, b in pairwise(indexes)):
            raise ValueError("votes must have unique, ascending sample_idx")
        if self.counts != VerdictCounts.of_votes(self.votes):
            raise ValueError("counts must match the votes")
        outcome = (self.verdict, self.agreement, self.confidence, self.justification)
        if self.status == "verified" and any(v is None for v in outcome):
            raise ValueError("a verified claim needs verdict, agreement, confidence, and justification")
        if self.status == "failed" and any(v is not None for v in outcome):
            raise ValueError("a failed claim has no verdict, agreement, confidence, or justification")
        return self

    @classmethod
    def of(cls, claim: Claim, verdict: ClaimVerdict) -> "ClaimTallied":
        if claim.id != verdict.claim_id:
            raise ValueError("the verdict belongs to another claim")
        return cls(
            claim=claim,
            status=verdict.status,
            verdict=verdict.verdict,
            agreement=verdict.agreement,
            confidence=verdict.confidence,
            justification=verdict.justification,
            counts=verdict.counts,
            votes=[EventVote.of(v) for v in verdict.votes],
        )


class ReportSaved(BaseModel):
    """The stored report's public part."""

    kind: Literal["report"] = "report"
    summary: str
    commentary: str | None
    source: ReportSource
    totals: VerdictCounts


type EventData = Annotated[StatusChanged | ClaimsExtracted | ClaimTallied | ReportSaved, Field(discriminator="kind")]


class ArticleEvent(BaseModel):
    """One stored event: `seq` runs 1..`Article.event_seq` per article with no gap, in commit order."""

    article_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    seq: PositiveInt
    data: EventData
    created_at: datetime
