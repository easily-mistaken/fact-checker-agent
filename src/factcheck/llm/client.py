"""The LLM contract the pipeline depends on: messages, typed results, the client protocol, errors.

The pipeline imports only this module from `factcheck.llm`. It never sees the OpenAI SDK.
"""

from typing import Literal, Protocol

from pydantic import BaseModel, PositiveInt

from factcheck.config import Effort


class Message(BaseModel):
    role: Literal["system", "user"]
    content: str


class LLMResult[T: BaseModel](BaseModel):
    parsed: T
    """The validated Pydantic object."""
    model: str
    """Snapshot ID the provider reports (`response.model`), not the requested alias."""
    prompt_id: str
    """Echoed from the call, e.g. `verify@v1`."""
    tokens_in: int
    tokens_out: int
    """Includes reasoning tokens."""
    latency_ms: int
    raw_response: str
    """`response.model_dump_json()`, stored on votes later."""
    attempts: PositiveInt = 1
    """Requests the call sent, counting the last one. Set by `RetryingLLMClient`; the adapter sends one."""


class LLMClient(Protocol):
    async def complete[T: BaseModel](
        self,
        *,
        prompt_id: str,
        messages: list[Message],
        schema: type[T],
        model: str,
        reasoning_effort: Effort | None,
        max_output_tokens: int,
        temperature: float | None = None,
        seed: int | None = None,
    ) -> LLMResult[T]: ...


class LLMError(Exception):
    """Base of every LLM failure. A call either returns a full `LLMResult` or raises one of these."""

    def __init__(
        self,
        message: str,
        *,
        prompt_id: str | None = None,
        model: str | None = None,
        raw_response: str | None = None,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.prompt_id = prompt_id
        self.model = model
        self.raw_response = raw_response
        self.attempts = attempts
        """Requests the call sent before it gave up, counting the last one. Set by `RetryingLLMClient`."""


class LLMRateLimited(LLMError):
    """HTTP 429. `retry_after` is in seconds when the provider sent it."""

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        prompt_id: str | None = None,
        model: str | None = None,
        raw_response: str | None = None,
        attempts: int = 1,
    ) -> None:
        super().__init__(message, prompt_id=prompt_id, model=model, raw_response=raw_response, attempts=attempts)
        self.retry_after = retry_after


class LLMTimeout(LLMError):
    """The request timed out."""


class LLMServerError(LLMError):
    """Provider side failure: 5xx, a failed response, or the provider was unreachable."""


class LLMRequestError(LLMError):
    """The provider rejected the request (4xx other than 429): bad key, unknown model, unsupported parameter.

    Not transient: retrying the same request will fail the same way.
    """


class LLMQuotaExceeded(LLMRequestError):
    """A 429 whose body says `insufficient_quota`: the key is out of credit or over its billing limit.

    A request error, so it is never retried and it stops a run at once.
    """


class LLMBadOutput(LLMError):
    """The output was missing, not JSON, or did not match the schema."""


class LLMRefused(LLMError):
    """The model refused, or the provider's content filter stopped the output."""


class LLMIncomplete(LLMError):
    """The model stopped at `max_output_tokens` (reasoning tokens count against it)."""
