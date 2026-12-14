"""Span location (spec 0002, AC-3 and AC-4): pure functions, no LLM."""

import pytest

from factcheck.pipeline.spans import NO_MATCH, SpanMatch, locate_span, normalize, normalize_with_map


def find(article: str, quote: str, *, cursor: int = 0, min_score: float = 90.0, min_chars: int = 20) -> SpanMatch:
    return locate_span(
        article,
        normalize_with_map(article),
        quote,
        cursor=cursor,
        fuzzy_min_score=min_score,
        fuzzy_min_quote_chars=min_chars,
    )


def covered(article: str, m: SpanMatch) -> str:
    assert m.start is not None
    assert m.end is not None
    return article[m.start : m.end]


def test_exact_quote_gives_exact_with_identical_slice() -> None:
    article = "Ada Lovelace wrote the first program. She died in 1852."
    m = find(article, "She died in 1852")
    assert (m.method, m.score) == ("exact", 100.0)
    assert covered(article, m) == "She died in 1852"


@pytest.mark.parametrize(
    ("article", "quote", "original"),
    [
        ("He said \u201cno way\u201d to them.", 'said "no way"', "said \u201cno way\u201d"),
        ("It is \u2018odd\u2019 indeed.", "is 'odd'", "is \u2018odd\u2019"),
        ("The  river   is long.", "The river is long", "The  river   is long"),
        ("Wait\u2026 then go.", "Wait... then", "Wait\u2026 then"),
        ("A co\u00adoperative was formed.", "A cooperative was formed", "A co\u00adoperative was formed"),
        ("In 1990 the wall fell.", "The wall fell", "the wall fell"),
        ("Pages 10\u201312 are torn.", "Pages 10-12", "Pages 10\u201312"),
        ("A\u00a0B and C.", "A B and C", "A\u00a0B and C"),
    ],
)
def test_normalized_pass_maps_back_to_the_original_text(article: str, quote: str, original: str) -> None:
    m = find(article, quote)
    assert (m.method, m.score) == ("normalized", 100.0)
    assert covered(article, m) == original


def test_one_changed_word_gives_fuzzy_without_edge_spaces() -> None:
    article = "Before. The committee approved the new budget on Tuesday morning. After."
    m = find(article, "The committee approved the new budget on Monday morning")
    assert m.method == "fuzzy"
    assert m.score is not None
    assert m.score >= 90
    text = covered(article, m)
    assert text == text.strip()
    assert "committee approved the new budget" in text


def test_fuzzy_below_threshold_gives_none() -> None:
    article = "The committee approved the new budget on Tuesday morning."
    assert find(article, "A panel rejected an old plan late on Friday evening") == NO_MATCH


def test_short_quote_that_only_fuzzy_matches_gives_none() -> None:
    article = "The cat sat on the mat today."
    assert find(article, "The cat sad") == NO_MATCH  # 11 chars, under the 20 char fuzzy guard


def test_quote_longer_than_the_article_gives_none() -> None:
    assert find("Short.", "This quote is far longer than the whole article text") == NO_MATCH


def test_short_quote_matches_only_on_word_boundaries() -> None:
    assert find("Then the theme changed.", "he") == NO_MATCH
    article = "Then he left."
    m = find(article, "he")
    assert covered(article, m) == "he"
    assert m.start == 5


def test_non_ascii_before_the_quote_keeps_offsets() -> None:
    article = "Zoë and Łukasz met in Kraków 🙂. They opened a café in 2001."
    exact = find(article, "They opened a café in 2001")
    assert exact.method == "exact"
    assert covered(article, exact) == "They opened a café in 2001"
    norm = find(article, "they opened a café in 2001")
    assert norm.method == "normalized"
    assert covered(article, norm) == "They opened a café in 2001"


def test_cursor_picks_the_next_occurrence_of_a_repeated_quote() -> None:
    article = "Pierre Curie met Marie. Later, Pierre Curie died in 1906."
    first = find(article, "Pierre Curie")
    second = find(article, "Pierre Curie", cursor=1)
    assert first.start == 0
    assert second.start == article.rindex("Pierre Curie")


def test_normalized_hit_after_the_cursor_beats_exact_hit_before_it() -> None:
    article = 'First say "go" now. Then say \u201cgo\u201d later.'
    cursor = article.index("Then")
    m = find(article, 'say "go"', cursor=cursor)
    assert m.method == "normalized"
    assert m.start is not None
    assert m.start > cursor
    assert covered(article, m) == "say \u201cgo\u201d"


def test_falls_back_to_the_whole_article_when_nothing_after_the_cursor() -> None:
    article = "Alpha beta gamma. Delta epsilon."
    m = find(article, "Alpha beta", cursor=20)
    assert (m.method, m.start) == ("exact", 0)


def test_non_nfc_article_skips_normalized_and_fuzzy() -> None:
    article = "Café opened in 1990. The owner smiled."  # decomposed é: NFC shortens it
    assert normalize_with_map(article).text == ""
    assert find(article, "the owner smiled") == NO_MATCH
    assert find(article, "The owner smiled").method == "exact"


def test_normalizer_folds_and_keeps_a_monotonic_map() -> None:
    norm = normalize_with_map("A\u2014B \u2026  \u201cC\u201d")
    assert norm.text == 'a-b ... "c"'
    assert list(norm.index_map) == sorted(norm.index_map)
    assert len(norm.index_map) == len(norm.text)
    assert normalize("  The \u2018Quote\u2019  ") == "the 'quote'"


def test_empty_or_invisible_quote_gives_none() -> None:
    assert find("Some text here.", "   ") == NO_MATCH
    assert find("Some text here.", "\u200b\u200b\u200b\u200b") == NO_MATCH
