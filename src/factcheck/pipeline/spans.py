"""Locate a claim's quote in the article. Pure functions: spans are computed in code, never by the LLM.

Matching order (spec 0002): exact from the cursor, normalized from the cursor, exact over the whole
article, normalized over the whole article, then fuzzy (rapidfuzz) over the whole article.
"""

import unicodedata
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass

from rapidfuzz import fuzz

from factcheck.models import SpanMethod

_SINGLE_QUOTES = frozenset("\u2018\u2019\u201a\u201b\u2032")
_DOUBLE_QUOTES = frozenset("\u201c\u201d\u201e\u201f\u2033")
_DASHES = frozenset("\u2010\u2011\u2012\u2013\u2014\u2015\u2212")
_ELLIPSIS = "\u2026"
_DROPPED = frozenset("\u200b\u200c\u200d\ufeff\u00ad")
SHORT_QUOTE_CHARS = 4
"""Quotes shorter than this only match on word boundaries, and never fuzzy."""


@dataclass(frozen=True)
class NormalizedText:
    text: str
    index_map: tuple[int, ...]
    """`index_map[i]` is the original offset of `text[i]`. Non decreasing (an ellipsis yields 3 chars)."""


@dataclass(frozen=True)
class SpanMatch:
    start: int | None
    end: int | None
    method: SpanMethod
    score: float | None


NO_MATCH = SpanMatch(None, None, "none", None)
_EMPTY = NormalizedText("", ())


def _normalize_chars(text: str) -> tuple[str, tuple[int, ...]]:
    """Fold quotes, dashes, ellipsis, spaces, and case; drop zero width chars; keep each char's source offset."""
    out: list[str] = []
    index_map: list[int] = []

    def emit(chars: str, offset: int) -> None:
        for ch in chars:
            out.append(ch)
            index_map.append(offset)

    for i, c in enumerate(text):
        if c in _DROPPED:
            continue
        if c in _SINGLE_QUOTES:
            emit("'", i)
        elif c in _DOUBLE_QUOTES:
            emit('"', i)
        elif c in _DASHES:
            emit("-", i)
        elif c == _ELLIPSIS:
            emit("...", i)
        elif c.isspace():
            if not out or out[-1] != " ":
                emit(" ", i)
        else:
            lower = c.lower()
            emit(lower if len(lower) == 1 else c, i)
    return "".join(out), tuple(index_map)


def nfc_changes_length(text: str) -> bool:
    """True when NFC would shift offsets; the normalized and fuzzy passes are then skipped for that article."""
    return len(unicodedata.normalize("NFC", text)) != len(text)


def normalize_with_map(text: str) -> NormalizedText:
    """Normalize the article with an offset map. Empty when NFC changes its length (only exact matching runs)."""
    if nfc_changes_length(text):
        return _EMPTY
    chars, index_map = _normalize_chars(unicodedata.normalize("NFC", text))
    return NormalizedText(chars, index_map)


def normalize(text: str) -> str:
    """The same normalization without the map, for quotes and the dedup key. Edge spaces are trimmed."""
    return _normalize_chars(unicodedata.normalize("NFC", text))[0].strip(" ")


def _on_word_boundary(article: str, start: int, end: int) -> bool:
    before_ok = start == 0 or not article[start - 1].isalnum()
    after_ok = end >= len(article) or not article[end].isalnum()
    return before_ok and after_ok


def _find_all(haystack: str, needle: str, start: int) -> Iterator[int]:
    pos = haystack.find(needle, start)
    while pos >= 0:
        yield pos
        pos = haystack.find(needle, pos + 1)


def _map_back(norm: NormalizedText, start: int, end: int) -> tuple[int, int]:
    """A normalized window `[start, end)` to original offsets."""
    return norm.index_map[start], norm.index_map[end - 1] + 1


def _exact(article: str, quote: str, start_at: int, *, short: bool) -> SpanMatch | None:
    for pos in _find_all(article, quote, start_at):
        end = pos + len(quote)
        if not short or _on_word_boundary(article, pos, end):
            return SpanMatch(pos, end, "exact", 100.0)
    return None


def _normalized(article: str, norm: NormalizedText, nq: str, cursor: int, *, short: bool) -> SpanMatch | None:
    if not nq:
        return None
    for pos in _find_all(norm.text, nq, bisect_left(norm.index_map, cursor)):
        start, end = _map_back(norm, pos, pos + len(nq))
        if not short or _on_word_boundary(article, start, end):
            return SpanMatch(start, end, "normalized", 100.0)
    return None


def _fuzzy(norm: NormalizedText, nq: str, *, min_score: float, min_chars: int) -> SpanMatch | None:
    if len(nq) < min_chars or len(nq) > len(norm.text):
        return None
    hit = fuzz.partial_ratio_alignment(nq, norm.text, score_cutoff=min_score)
    if hit is None:
        return None
    start, end = hit.dest_start, hit.dest_end
    while start < end and norm.text[start] == " ":
        start += 1
    while end > start and norm.text[end - 1] == " ":
        end -= 1
    if start == end:
        return None
    span_start, span_end = _map_back(norm, start, end)
    return SpanMatch(span_start, span_end, "fuzzy", round(hit.score, 1))


def locate_span(
    article: str,
    norm: NormalizedText,
    quote: str,
    *,
    cursor: int,
    fuzzy_min_score: float,
    fuzzy_min_quote_chars: int,
) -> SpanMatch:
    """Find `quote` in `article` (whose normalization is `norm`); a miss is `NO_MATCH`.

    Exact and normalized are tried from `cursor` first, then over the whole article; fuzzy last.
    """
    quote = quote.strip()
    if not quote:
        return NO_MATCH
    short = len(quote) < SHORT_QUOTE_CHARS
    nq = normalize(quote)
    for start_at in (cursor, 0):
        hit = _exact(article, quote, start_at, short=short) or _normalized(article, norm, nq, start_at, short=short)
        if hit:
            return hit
    if short:
        return NO_MATCH
    return _fuzzy(norm, nq, min_score=fuzzy_min_score, min_chars=fuzzy_min_quote_chars) or NO_MATCH
