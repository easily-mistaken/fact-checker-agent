"""`extract_claims` with the fake client (spec 0002, AC-1 and AC-3 to AC-11)."""

import uuid
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from factcheck.config import Settings
from factcheck.llm.client import LLMError, LLMIncomplete, LLMRateLimited
from factcheck.llm.fake import FakeLLMClient, fake_result
from factcheck.models import ClaimList, ExtractedClaim
from factcheck.pipeline.extract import ArticleInputError, article_id_for, extract_claims, locate_all
from factcheck.pipeline.spans import normalize_with_map

FIXTURES = Path(__file__).parent.parent / "fixtures" / "articles"
SAMPLE = (FIXTURES / "sample.md").read_text(encoding="utf-8")
PROMPT = "extract@v1"


def make(**kwargs: Any) -> Settings:
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(_env_file=None, **kwargs)  # pyright: ignore[reportCallIssue]


def claims(*pairs: tuple[str, str]) -> ClaimList:
    return ClaimList(claims=[ExtractedClaim(text=t, quote=q) for t, q in pairs])


def fake_for(parsed: ClaimList | LLMError) -> FakeLLMClient:
    outcome = (
        parsed
        if isinstance(parsed, LLMError)
        else fake_result(parsed, prompt_id=PROMPT, model="snap-2026", tokens_in=321, tokens_out=45, latency_ms=678)
    )
    return FakeLLMClient({PROMPT: [outcome]})


SAMPLE_CLAIMS = claims(
    ("Marie Curie was born in Warsaw.", "Marie Curie was born in Warsaw in 1867"),
    ("Marie Curie moved to Paris in 1891.", "She moved to Paris in 1891"),
    ("Marie Curie met Pierre Curie in Paris.", "There she met Pierre Curie"),
    ("Marie Curie and Pierre Curie married in 1895.", "the couple married in 1895"),
)


async def test_happy_path_returns_typed_ordered_claims_with_provenance() -> None:
    settings = make(extract={"model": "m-x", "effort": "high", "max_output_tokens": 1234})
    fake = fake_for(SAMPLE_CLAIMS)
    result = await extract_claims(SAMPLE, client=fake, settings=settings)

    assert result.article_id == article_id_for(SAMPLE)
    assert [c.idx for c in result.claims] == [0, 1, 2, 3]
    assert [c.text for c in result.claims] == [c.text for c in SAMPLE_CLAIMS.claims]
    for c in result.claims:
        assert uuid.UUID(c.id).version == 4
        assert c.article_id == result.article_id
        assert c.span_match == "exact"
        assert c.span_start is not None
        assert SAMPLE[c.span_start : c.span_end] == c.quote
    assert len({c.id for c in result.claims}) == 4
    assert (result.prompt_id, result.model) == (PROMPT, "snap-2026")
    assert (result.tokens_in, result.tokens_out, result.latency_ms) == (321, 45, 678)
    assert result.raw_response == SAMPLE_CLAIMS.model_dump_json()
    assert result.flags == []

    (call,) = fake.calls
    assert (call.prompt_id, call.schema) == (PROMPT, ClaimList)
    assert (call.model, call.reasoning_effort, call.max_output_tokens) == ("m-x", "high", 1234)
    assert SAMPLE.strip() in call.messages[0].content


async def test_claims_are_sorted_by_span_with_unlocated_last_in_model_order() -> None:
    parsed = claims(
        ("Unlocated one.", "this text is nowhere in the article at all"),
        ("Curie won the 1911 Chemistry prize.", "In 1911 she won a second Nobel Prize"),
        ("Unlocated two.", "neither is this passage anywhere in it"),
        ("Curie was born in Warsaw.", "Marie Curie was born in Warsaw"),
    )
    result = await extract_claims(SAMPLE, client=fake_for(parsed), settings=make())
    assert [c.text for c in result.claims] == [
        "Curie was born in Warsaw.",
        "Curie won the 1911 Chemistry prize.",
        "Unlocated one.",
        "Unlocated two.",
    ]
    assert [c.span_match for c in result.claims[2:]] == ["none", "none"]
    assert all(c.span_start is None and c.span_score is None for c in result.claims[2:])


async def test_repeated_name_lands_on_two_occurrences() -> None:
    parsed = claims(
        ("Marie Curie met Pierre Curie.", "Pierre Curie"),
        ("Marie and Pierre Curie married in 1895.", "the couple married in 1895"),
        ("Pierre Curie shared the 1903 Physics prize.", "Pierre Curie"),
    )
    result = await extract_claims(SAMPLE, client=fake_for(parsed), settings=make())
    starts = sorted(c.span_start for c in result.claims if c.quote == "Pierre Curie" and c.span_start is not None)
    first = SAMPLE.index("Pierre Curie")
    assert starts == [first, SAMPLE.index("Pierre Curie", first + 1)]


def test_fuzzy_hit_does_not_move_the_cursor_and_fallback_never_moves_it_back() -> None:
    article = "Bob ran home. Bob ate lunch quickly at noon today. Bob slept."
    norm = normalize_with_map(article)

    def starts(*quotes: str) -> list[int | None]:
        items = [(f"claim {i}", q) for i, q in enumerate(quotes)]
        return [m.start for m in locate_all(article, norm, items, fuzzy_min_score=80, fuzzy_min_quote_chars=20)]

    # Fuzzy hit on the middle sentence, then "Bob" still lands on the first occurrence.
    fuzzy_then_bob = starts("Bob ate lunch slowly at noon today", "Bob")
    assert fuzzy_then_bob == [article.index("Bob ate"), 0]
    # Exact hit on "Bob slept", a whole article fallback hit on "Bob ran", then "Bob" stays after the cursor.
    assert starts("Bob slept", "Bob ran home", "Bob") == [
        article.index("Bob slept"),
        0,
        article.index("Bob slept"),
    ]


async def test_zero_claims_is_a_flagged_success_with_one_call() -> None:
    fake = fake_for(claims())
    with capture_logs() as logs:
        result = await extract_claims(SAMPLE, client=fake, settings=make())
    assert result.claims == []
    assert result.flags == ["no_claims"]
    assert len(fake.calls) == 1
    assert any(e["event"] == "extract.no_claims" and e["log_level"] == "warning" for e in logs)


async def test_every_item_dropped_is_also_no_claims() -> None:
    result = await extract_claims(SAMPLE, client=fake_for(claims((" ", "x"), ("y", ""))), settings=make())
    assert (result.flags, result.invalid_dropped) == (["no_claims"], 2)


async def test_many_claims_keeps_all_and_flags() -> None:
    parsed = claims(*[(f"Fact number {i}.", f"quote {i}") for i in range(51)])
    with capture_logs() as logs:
        result = await extract_claims(SAMPLE, client=fake_for(parsed), settings=make())
    assert len(result.claims) == 51
    assert result.flags == ["many_claims"]
    assert any(e["event"] == "extract.many_claims" for e in logs)


async def test_invalid_and_duplicate_items_are_dropped_and_counted() -> None:
    parsed = claims(
        ("Marie Curie was born in Warsaw.", "Marie Curie was born in Warsaw"),
        ("Curie moved to Paris.", "   "),
        ("  MARIE CURIE  was born in  Warsaw.", "born in Warsaw in 1867"),
        ("Curie moved to Paris in 1891.", "She moved to Paris in 1891"),
    )
    with capture_logs() as logs:
        result = await extract_claims(SAMPLE, client=fake_for(parsed), settings=make())
    assert (result.invalid_dropped, result.duplicates_dropped) == (1, 1)
    assert [c.text for c in result.claims] == ["Marie Curie was born in Warsaw.", "Curie moved to Paris in 1891."]
    warnings = {e["event"]: e["count"] for e in logs if e["event"].endswith("_dropped")}
    assert warnings == {"extract.invalid_dropped": 1, "extract.duplicates_dropped": 1}


async def test_claim_text_and_quote_are_stripped() -> None:
    result = await extract_claims(
        SAMPLE,
        client=fake_for(claims(("  Curie was born in Warsaw.\n", "  Marie Curie was born in Warsaw "))),
        settings=make(),
    )
    (c,) = result.claims
    assert (c.text, c.quote, c.span_match) == ("Curie was born in Warsaw.", "Marie Curie was born in Warsaw", "exact")


@pytest.mark.parametrize("text", ["", "   \n\t  ", "\r\n"])
async def test_empty_input_raises_before_any_call(text: str) -> None:
    fake = fake_for(claims())
    with pytest.raises(ArticleInputError):
        await extract_claims(text, client=fake, settings=make())
    assert fake.calls == []


async def test_oversize_input_raises_before_any_call_and_the_limit_itself_is_fine() -> None:
    settings = make(extract={"max_article_chars": 20})
    fake = fake_for(claims())
    with pytest.raises(ArticleInputError, match="21"):
        await extract_claims("x" * 21, client=fake, settings=settings)
    assert fake.calls == []
    # CRLF counts as one character once normalized: 10 lines of "a\r\n" is 20 chars after normalization.
    await extract_claims("a\r\n" * 10, client=fake, settings=settings)
    assert len(fake.calls) == 1


@pytest.mark.parametrize("error", [LLMIncomplete("cap hit"), LLMRateLimited("slow down", retry_after=2.0)])
async def test_llm_errors_propagate_unchanged(error: LLMError) -> None:
    with capture_logs() as logs, pytest.raises(type(error)) as caught:
        await extract_claims(SAMPLE, client=fake_for(error), settings=make())
    assert caught.value is error
    assert any(e["event"] == "extract.failed" and e["error"] == type(error).__name__ for e in logs)


def test_article_id_ignores_line_endings_and_edge_whitespace() -> None:
    assert article_id_for("a\r\nb\n") == article_id_for("a\nb") == article_id_for("a\rb")
    assert len(article_id_for("a")) == 64
    assert article_id_for("a\nb") != article_id_for("a\n\nb")


async def test_crlf_article_spans_index_the_lf_text_sent_to_the_model() -> None:
    crlf = SAMPLE.replace("\n", "\r\n")
    fake = fake_for(claims(("Curie moved to Paris in 1891.", "She moved to Paris in 1891")))
    result = await extract_claims(crlf, client=fake, settings=make())
    lf = SAMPLE
    assert "\r" not in fake.calls[0].messages[0].content
    assert lf.strip() in fake.calls[0].messages[0].content
    (c,) = result.claims
    assert lf[c.span_start : c.span_end] == "She moved to Paris in 1891"
    assert result.article_id == article_id_for(lf)


async def test_curly_quotes_in_the_fixture_are_located_by_the_normalized_pass() -> None:
    quote = 'she was "the only one whom fame has not corrupted."'
    result = await extract_claims(SAMPLE, client=fake_for(claims(("Einstein praised Curie.", quote))), settings=make())
    (c,) = result.claims
    assert c.span_match == "normalized"
    assert SAMPLE[c.span_start : c.span_end] == "she was \u201cthe only one whom fame has not corrupted.\u201d"
