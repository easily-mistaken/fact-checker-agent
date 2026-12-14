"""Span location (spec 0002, AC-3 and AC-4): pure functions, no LLM."""

import pytest
from rapidfuzz import fuzz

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


def test_a_four_char_quote_is_not_short_and_matches_inside_a_word() -> None:
    # covers: AC-3 (the word boundary rule is for quotes under 4 chars only)
    article = "She lived in Athens for years."
    m = find(article, "then")
    assert (m.method, covered(article, m)) == ("exact", "then")


def test_short_quote_word_boundary_also_applies_to_normalized_hits() -> None:
    # covers: AC-3
    article = "The theatre said “He” left."
    m = find(article, "he")
    assert m.method == "normalized"
    assert covered(article, m) == "He"


def test_short_quote_skips_non_boundary_hits_after_the_cursor_and_falls_back() -> None:
    # covers: AC-3, AC-4
    article = "he said. Then they went."
    m = find(article, "he", cursor=5)
    assert (m.method, m.start) == ("exact", 0)


def test_cursor_past_the_end_of_the_article_falls_back_to_the_whole_article() -> None:
    # covers: AC-4
    article = "Alpha beta gamma."
    exact = find(article, "beta", cursor=500)
    normalized = find(article, "BETA gamma", cursor=500)
    assert (exact.method, exact.start) == ("exact", 6)
    assert (normalized.method, normalized.start) == ("normalized", 6)


FUZZY_ARTICLE = "The committee approved the new budget on Tuesday morning."
FUZZY_QUOTE = "committee approved the old budget"


def test_fuzzy_runs_when_the_normalized_quote_is_exactly_the_minimum_length() -> None:
    # covers: AC-3 (guard is `len(nq) >= fuzzy_min_quote_chars`)
    min_chars = len(normalize(FUZZY_QUOTE))
    assert find(FUZZY_ARTICLE, FUZZY_QUOTE, min_score=80, min_chars=min_chars).method == "fuzzy"
    assert find(FUZZY_ARTICLE, FUZZY_QUOTE, min_score=80, min_chars=min_chars + 1) == NO_MATCH


def test_fuzzy_length_guard_counts_the_normalized_quote_not_the_raw_one() -> None:
    # covers: AC-3. Extra spaces make the raw quote long enough, but they collapse when normalized.
    padded = FUZZY_QUOTE.replace(" ", "    ")
    min_chars = len(normalize(FUZZY_QUOTE)) + 1
    assert len(padded) >= min_chars
    assert find(FUZZY_ARTICLE, padded, min_score=80, min_chars=min_chars) == NO_MATCH


def test_fuzzy_accepts_a_score_exactly_at_the_threshold() -> None:
    # covers: AC-3 (accepts at score `>= fuzzy_min_score`)
    raw = fuzz.partial_ratio_alignment(normalize(FUZZY_QUOTE), normalize_with_map(FUZZY_ARTICLE).text)
    assert raw is not None
    at = find(FUZZY_ARTICLE, FUZZY_QUOTE, min_score=raw.score, min_chars=20)
    above = find(FUZZY_ARTICLE, FUZZY_QUOTE, min_score=raw.score + 0.01, min_chars=20)
    assert at.method == "fuzzy"
    assert at.score == round(raw.score, 1)
    assert above == NO_MATCH


def test_normalizer_drops_invisible_chars_and_keeps_offsets_of_the_rest() -> None:
    norm = normalize_with_map("a​b­c")
    assert (norm.text, norm.index_map) == ("abc", (0, 2, 4))


def test_normalizer_maps_each_ellipsis_char_and_a_space_run_to_one_source_offset() -> None:
    assert normalize_with_map("a…b").index_map == (0, 1, 1, 1, 2)
    norm = normalize_with_map("a \t\n b")
    assert (norm.text, norm.index_map) == ("a b", (0, 1, 5))


def test_normalizer_keeps_chars_whose_lowercase_is_longer_so_offsets_stay_aligned() -> None:
    # "İ".lower() is two code points; folding it would shift every later offset.
    norm = normalize_with_map("İstanbul")
    assert norm.text == "İstanbul"
    assert norm.index_map == tuple(range(8))
