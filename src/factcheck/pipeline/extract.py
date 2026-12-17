"""Claim extraction (spec 0002): one `extract@v1` call, then code strips, locates spans, orders, and flags.

The LLM only returns `text` and `quote`. IDs, order, and spans are computed here.
"""

import hashlib
import uuid
from collections import Counter

import structlog

from factcheck.config import Settings
from factcheck.llm.client import LLMClient, LLMError, LLMResult
from factcheck.models import Claim, ClaimList, ExtractionFlag, ExtractionResult
from factcheck.pipeline.spans import (
    NormalizedText,
    SpanMatch,
    locate_span,
    nfc_changes_length,
    normalize,
    normalize_with_map,
)
from factcheck.prompts.registry import render

log = structlog.get_logger(__name__)


class ArticleInputError(Exception):
    """The article is empty or too long. Raised before any LLM call (CLI exit code 2).

    Based on `Exception`, not `ValueError`, so no `except ValueError` swallows it.
    """


def normalize_line_endings(text: str) -> str:
    """CRLF and CR to LF. Spans index into this text, and it is what the model sees."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def canonical_article_text(text: str) -> str:
    """The stored form of an article: LF line endings, no leading or trailing whitespace.

    `article_id_for(t) == article_id_for(canonical_article_text(t))`, and this is idempotent.
    Spans from `extract_claims` on a canonical body index into that body.
    """
    return normalize_line_endings(text).strip()


def article_id_for(text: str) -> str:
    """sha256 hex of the LF normalized text, stripped of leading and trailing whitespace, UTF-8 encoded."""
    return hashlib.sha256(normalize_line_endings(text).strip().encode("utf-8")).hexdigest()


def validate_article(text: str, *, max_chars: int) -> None:
    if not text.strip():
        raise ArticleInputError("the article is empty")
    if len(text) > max_chars:
        raise ArticleInputError(
            f"the article has {len(text):,} characters, more than the {max_chars:,} limit "
            "(FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS)"
        )


type _Item = tuple[str, str]
"""A stripped `(text, quote)` pair from the model."""


def strip_and_drop_invalid(parsed: ClaimList) -> tuple[list[_Item], int]:
    """Strip `text` and `quote`; drop items where either is empty. Returns the kept items and the drop count."""
    kept: list[_Item] = []
    for item in parsed.claims:
        text, quote = item.text.strip(), item.quote.strip()
        if text and quote:
            kept.append((text, quote))
    return kept, len(parsed.claims) - len(kept)


def dedup_key(text: str) -> str:
    return normalize(text).casefold()


def drop_duplicates(items: list[_Item]) -> tuple[list[_Item], int]:
    """Keep the first item per dedup key (normalized, casefolded `text`). Returns kept items and the drop count."""
    seen: set[str] = set()
    kept: list[_Item] = []
    for item in items:
        key = dedup_key(item[0])
        if key not in seen:
            seen.add(key)
            kept.append(item)
    return kept, len(items) - len(kept)


def locate_all(
    article: str,
    norm: NormalizedText,
    items: list[_Item],
    *,
    fuzzy_min_score: float,
    fuzzy_min_quote_chars: int,
) -> list[SpanMatch]:
    """Locate spans in model order. Only exact and normalized hits move the cursor, and never backward."""
    cursor = 0
    matches: list[SpanMatch] = []
    for _, quote in items:
        match = locate_span(
            article,
            norm,
            quote,
            cursor=cursor,
            fuzzy_min_score=fuzzy_min_score,
            fuzzy_min_quote_chars=fuzzy_min_quote_chars,
        )
        if match.start is not None and match.method in ("exact", "normalized"):
            cursor = max(cursor, match.start)
        matches.append(match)
    return matches


def build_claims(article_id: str, items: list[_Item], matches: list[SpanMatch]) -> list[Claim]:
    """Located claims by `span_start` (stable), then unlocated ones in model order; assign `idx` and IDs."""
    pairs = list(zip(items, matches, strict=True))
    located = sorted((p for p in pairs if p[1].start is not None), key=lambda p: p[1].start or 0)
    unlocated = [p for p in pairs if p[1].start is None]
    return [
        Claim(
            id=str(uuid.uuid4()),
            article_id=article_id,
            idx=idx,
            text=text,
            quote=quote,
            span_start=m.start,
            span_end=m.end,
            span_match=m.method,
            span_score=m.score,
        )
        for idx, ((text, quote), m) in enumerate(located + unlocated)
    ]


async def extract_claims(article_text: str, *, client: LLMClient, settings: Settings) -> ExtractionResult:
    """Extract the article's claims with exactly one LLM call.

    Raises `ArticleInputError` before any call for empty or oversize input. Any `LLMError` propagates
    unchanged with no partial result; zero claims is a flagged success, never retried.
    """
    cfg = settings.extract
    article_text = normalize_line_endings(article_text)
    validate_article(article_text, max_chars=cfg.max_article_chars)
    article_id = article_id_for(article_text)
    prompt_id = settings.prompt_id("extract")

    with structlog.contextvars.bound_contextvars(article_id=article_id, prompt_id=prompt_id, model=cfg.model):
        log.info("extract.started", chars=len(article_text))
        messages = render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, article_text=article_text)
        try:
            result: LLMResult[ClaimList] = await client.complete(
                prompt_id=prompt_id,
                messages=messages,
                schema=ClaimList,
                model=cfg.model,
                reasoning_effort=cfg.effort,
                max_output_tokens=cfg.max_output_tokens,
            )
        except LLMError as exc:
            log.error("extract.failed", error=type(exc).__name__)
            raise

        items, invalid_dropped = strip_and_drop_invalid(result.parsed)
        if invalid_dropped:
            log.warning("extract.invalid_dropped", count=invalid_dropped)

        items, duplicates_dropped = drop_duplicates(items)
        if duplicates_dropped:
            log.warning("extract.duplicates_dropped", count=duplicates_dropped)

        if nfc_changes_length(article_text):
            log.warning("extract.article_not_nfc")
        norm = normalize_with_map(article_text)
        matches = locate_all(
            article_text,
            norm,
            items,
            fuzzy_min_score=cfg.fuzzy_min_score,
            fuzzy_min_quote_chars=cfg.fuzzy_min_quote_chars,
        )
        claims = build_claims(article_id, items, matches)

        flags: list[ExtractionFlag] = []
        if not claims:
            flags.append("no_claims")
            log.warning("extract.no_claims")
        if len(claims) > cfg.max_claims_warn:
            flags.append("many_claims")
            log.warning("extract.many_claims", claims=len(claims), threshold=cfg.max_claims_warn)

        log.info(
            "extract.completed",
            claims=len(claims),
            spans=dict(Counter(c.span_match for c in claims)),
            duplicates_dropped=duplicates_dropped,
            invalid_dropped=invalid_dropped,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            latency_ms=result.latency_ms,
        )
        return ExtractionResult(
            article_id=article_id,
            claims=claims,
            flags=flags,
            duplicates_dropped=duplicates_dropped,
            invalid_dropped=invalid_dropped,
            prompt_id=result.prompt_id,
            model=result.model,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            latency_ms=result.latency_ms,
            raw_response=result.raw_response,
        )
