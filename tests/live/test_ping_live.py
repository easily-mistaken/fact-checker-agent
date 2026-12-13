"""Real API check, opt in: `uv run pytest -m live`. Reads OPENAI_API_KEY from the env or .env."""

import pytest

from factcheck.cli import run_pings
from factcheck.config import Settings
from factcheck.llm import build_llm_client
from factcheck.models import PingResult

pytestmark = pytest.mark.live


async def test_ping_returns_a_parsed_ping_result() -> None:
    settings = Settings()
    if settings.openai_api_key is None:
        pytest.fail("OPENAI_API_KEY is not set (environment or .env); the live test needs it")
    client = build_llm_client(settings)
    try:
        (outcome,) = await run_pings(client, settings, all_models=False)
    finally:
        await client.aclose()
    assert outcome.error is None, f"{type(outcome.error).__name__}: {outcome.error}"
    assert outcome.result is not None
    assert isinstance(outcome.result.parsed, PingResult)
    assert outcome.result.prompt_id == "ping@v1"
    assert outcome.result.tokens_in > 0
