"""LLM access. The pipeline imports only `factcheck.llm.client`; edges build the client here.

Imports of `openai` stay inside `build_llm_client`, because importing `factcheck.llm.client`
runs this file first and the pipeline must never load the SDK.
"""

from typing import TYPE_CHECKING

import structlog

from factcheck.config import ConfigError, Settings

if TYPE_CHECKING:
    from factcheck.llm.retry import RetryingLLMClient

log = structlog.get_logger(__name__)


def build_llm_client(settings: Settings) -> "RetryingLLMClient":
    """Build the OpenAI adapter behind the shared rate limit and retry policy (spec 0011).

    The SDK never retries (`max_retries=0`); `RetryingLLMClient` owns every retry, the per model limits, and the
    in flight cap. Raises `ConfigError` when `OPENAI_API_KEY` is missing, before any request is made.
    """
    import openai

    from factcheck.llm.limiter import RateLimiter
    from factcheck.llm.openai_client import OpenAILLMClient
    from factcheck.llm.retry import RetryingLLMClient

    key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
    if not key.strip():
        raise ConfigError("OPENAI_API_KEY is not set. Add it to your environment or to .env (see .env.example).")
    llm = settings.llm
    client = openai.AsyncOpenAI(api_key=key, timeout=llm.timeout_s, max_retries=0)
    log.info(
        "llm.limits",
        max_in_flight=llm.max_in_flight,
        rpm=llm.rpm,
        tpm=llm.tpm,
        model_limits={name: limits.model_dump() for name, limits in llm.model_limits.items()},
    )
    return RetryingLLMClient(inner=OpenAILLMClient(client), limiter=RateLimiter.from_config(llm), config=llm)
