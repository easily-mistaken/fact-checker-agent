"""Locate a claim's quote in the article. Pure functions: spans are computed in code, never by the LLM."""

from dataclasses import dataclass

from factcheck.models import SpanMethod


@dataclass(frozen=True)
class SpanMatch:
    start: int | None
    end: int | None
    method: SpanMethod
    score: float | None


NO_MATCH = SpanMatch(None, None, "none", None)


def locate_span(article: str, quote: str, *, cursor: int) -> SpanMatch:
    """Exact match from the cursor, then over the whole article."""
    for start_at in (cursor, 0):
        start = article.find(quote, start_at)
        if start >= 0:
            return SpanMatch(start, start + len(quote), "exact", 100.0)
    return NO_MATCH
