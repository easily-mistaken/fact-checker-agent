"""LLM access. The pipeline imports only `factcheck.llm.client`; edges build the client here.

Imports of `openai` stay inside `build_llm_client`, because importing `factcheck.llm.client`
runs this file first and the pipeline must never load the SDK.
"""

from typing import TYPE_CHECKING

from factcheck.config import ConfigError, Settings

if TYPE_CHECKING:
    from factcheck.llm.openai_client import OpenAILLMClient


def build_llm_client(settings: Settings) -> "OpenAILLMClient":
    """Build the OpenAI adapter with one shared concurrency cap.

    Raises `ConfigError` when `OPENAI_API_KEY` is missing, before any request is made.
    """
    import asyncio

    import openai

    from factcheck.llm.openai_client import OpenAILLMClient

    key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
    if not key.strip():
        raise ConfigError("OPENAI_API_KEY is not set. Add it to your environment or to .env (see .env.example).")
    client = openai.AsyncOpenAI(
        api_key=key,
        timeout=settings.llm.timeout_s,
        max_retries=settings.llm.sdk_max_retries,
    )
    return OpenAILLMClient(client, asyncio.Semaphore(settings.llm.max_in_flight))
