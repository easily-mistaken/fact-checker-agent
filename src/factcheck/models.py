"""Domain models, pure Pydantic. The one home for domain types (Claim, Vote, Verdict, ...)."""

from typing import Literal, Self

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

type SpanMethod = Literal["exact", "normalized", "fuzzy", "none"]
type ExtractionFlag = Literal["no_claims", "many_claims"]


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
