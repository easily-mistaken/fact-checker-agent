"""Real API check of `extract@v1` on the sample fixture (spec 0002, AC-2). Opt in: `uv run pytest -m live`."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from factcheck.config import Settings
from factcheck.llm import build_llm_client
from factcheck.pipeline.extract import extract_claims

pytestmark = pytest.mark.live

FIXTURES = Path(__file__).parent.parent / "fixtures" / "articles"
PRONOUNS = ("He", "She", "It", "They", "This", "These", "His", "Her", "Its", "Their")


async def test_sample_article_meets_the_extraction_bar() -> None:
    settings = Settings()
    if settings.openai_api_key is None:
        pytest.fail("OPENAI_API_KEY is not set (environment or .env); the live test needs it")
    article = (FIXTURES / "sample.md").read_text(encoding="utf-8")
    expected: dict[str, Any] = json.loads((FIXTURES / "sample.expected.json").read_text(encoding="utf-8"))

    client = build_llm_client(settings)
    try:
        result = await extract_claims(article, client=client, settings=settings)
    finally:
        await client.aclose()

    report = "\n".join(f"{c.idx} [{c.span_match}] {c.text} <- {c.quote!r}" for c in result.claims)

    for c in result.claims:
        first = re.match(r"\w+", c.text)
        assert first is None or first.group() not in PRONOUNS, f"claim starts with a pronoun: {c.text}\n{report}"

    for sentence in expected["excluded_sentences"]:
        s_start = article.index(sentence)
        s_end = s_start + len(sentence)
        for c in result.claims:
            if c.span_start is not None and c.span_end is not None:
                assert c.span_end <= s_start or c.span_start >= s_end, (
                    f"claim overlaps an excluded sentence {sentence!r}: {c.text}\n{report}"
                )

    assert any(expected["chain_entity"] in c.text for c in result.claims), report
    assert expected["min_claims"] <= len(result.claims) <= expected["max_claims"], report
    located = sum(c.span_start is not None for c in result.claims)
    assert located >= 0.8 * len(result.claims), report
