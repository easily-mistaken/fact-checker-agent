"""Real API run of extract, verify, and synthesise on the sample article (spec 0004, AC-16).

Opt in: `uv run pytest -m live`. The built in synthesis retry is allowed; the test itself never reruns.
"""

from pathlib import Path

import pytest

from factcheck.config import Settings
from factcheck.llm import build_llm_client
from factcheck.models import count_sentence
from factcheck.pipeline.extract import extract_claims
from factcheck.pipeline.synth import synthesize_report
from factcheck.pipeline.verify import verify_claims

pytestmark = pytest.mark.live

SAMPLE = Path(__file__).parent.parent / "fixtures" / "articles" / "sample.md"


async def test_sample_article_gets_a_checked_llm_summary() -> None:
    settings = Settings()
    if settings.openai_api_key is None:
        pytest.fail("OPENAI_API_KEY is not set (environment or .env); the live test needs it")
    text = SAMPLE.read_text(encoding="utf-8")

    client = build_llm_client(settings)
    try:
        extraction = await extract_claims(text, client=client, settings=settings)
        verification = await verify_claims(extraction.article_id, extraction.claims, client=client, settings=settings)
        assert verification.totals.failed == 0, f"every claim must be verified, got {verification.totals}"
        report = await synthesize_report(text, extraction, verification, client=client, settings=settings)
    finally:
        await client.aclose()

    assert report.source == "llm", report
    assert report.summary.startswith(count_sentence(verification.totals))
    print(f"\n{report.summary}\n(attempts {report.attempts}, model {report.model})")
