"""Domain models, pure Pydantic. The one home for domain types (Claim, Vote, Verdict, ...)."""

from collections.abc import Sequence
from itertools import pairwise
from typing import Literal, Self

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, model_validator

type SpanMethod = Literal["exact", "normalized", "fuzzy", "none"]
type ExtractionFlag = Literal["no_claims", "many_claims"]
type LLMVerdict = Literal["SUPPORTED", "REFUTED", "UNVERIFIABLE"]
type Verdict = Literal["supported", "refuted", "unverifiable"]
"""Domain verdict, lowercase. The LLM's uppercase `LLMVerdict` is mapped to it in code."""
type ConfidenceLabel = Literal["high", "medium", "low"]
type VoteStatus = Literal["ok", "failed"]
type ClaimStatus = Literal["verified", "failed"]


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
    tokens_in: int
    tokens_out: int
    latency_ms: int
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
    attempts: Literal[1, 2] = 1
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
    def of_votes(cls, votes: Sequence["Vote"]) -> "VerdictCounts":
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
