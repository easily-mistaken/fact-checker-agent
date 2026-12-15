"""Real API check of `verify@v1` on a labelled claim fixture (spec 0003, AC-15). Opt in: `uv run pytest -m live`.

The fixture holds 3 well known true, 3 well known false, and 3 unknowable claims (private, unrecorded facts).
True and false claims are long established facts, nothing near a model's knowledge cutoff.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from factcheck.config import Settings
from factcheck.llm import build_llm_client
from factcheck.models import Claim
from factcheck.pipeline.extract import article_id_for
from factcheck.pipeline.verify import verify_claims

pytestmark = pytest.mark.live

FIXTURE = Path(__file__).parent.parent / "fixtures" / "claims" / "verify_sample.json"


async def test_labelled_claims_meet_the_verification_bar() -> None:
    settings = Settings()
    if settings.openai_api_key is None:
        pytest.fail("OPENAI_API_KEY is not set (environment or .env); the live test needs it")
    raw = FIXTURE.read_text(encoding="utf-8")
    items: list[dict[str, Any]] = json.loads(raw)
    article_id = article_id_for(raw)
    claims = [
        Claim(id=f"fixture-{i}", article_id=article_id, idx=i, text=item["text"], quote=item["text"])
        for i, item in enumerate(items)
    ]

    client = build_llm_client(settings)
    try:
        result = await verify_claims(article_id, claims, client=client, settings=settings)
    finally:
        await client.aclose()

    report = "\n".join(
        f"{item['expected']:>12} -> {v.verdict or v.status:<12} {v.confidence or '':<6} {item['text']}"
        for item, v in zip(items, result.verdicts, strict=True)
    )
    assert result.totals.failed == 0, f"every claim must be verified\n{report}"
    correct = sum(item["expected"] == v.verdict for item, v in zip(items, result.verdicts, strict=True))
    assert correct >= 8, f"only {correct} of 9 verdicts match\n{report}"
