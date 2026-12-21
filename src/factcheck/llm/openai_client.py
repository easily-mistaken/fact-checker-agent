"""OpenAI adapter over the Responses API with strict Structured Outputs.

One request per call and no retries: the SDK is built with `max_retries=0`, and `RetryingLLMClient` (spec 0011)
owns every retry, the rate limits, and the in flight cap.
The schema is sent with `text_format`; parsing is done here (`parse_as=None`) so a truncated
answer raises `LLMIncomplete` rather than being misreported as `LLMBadOutput`.
"""

import math
import time
from typing import Any, TypedDict

import openai
import structlog
from pydantic import BaseModel, ValidationError

from factcheck.config import Effort
from factcheck.llm.client import (
    LLMBadOutput,
    LLMIncomplete,
    LLMQuotaExceeded,
    LLMRateLimited,
    LLMRefused,
    LLMRequestError,
    LLMResult,
    LLMServerError,
    LLMTimeout,
    Message,
)

log = structlog.get_logger(__name__)


class _ErrorContext(TypedDict, total=False):
    """The keyword fields every `LLMError` this adapter raises carries."""

    prompt_id: str
    model: str
    raw_response: str


class OpenAILLMClient:
    def __init__(self, client: openai.AsyncOpenAI) -> None:
        self._client = client

    async def aclose(self) -> None:
        await self._client.close()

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
    ) -> LLMResult[T]:
        request: dict[str, Any] = {
            "model": model,
            "input": [m.model_dump() for m in messages],
            "text_format": schema,
            "parse_as": None,
            "max_output_tokens": max_output_tokens,
        }
        if reasoning_effort is not None:
            request["reasoning"] = {"effort": reasoning_effort}
        if temperature is not None:
            request["temperature"] = temperature
        if seed is not None:
            request["extra_body"] = {"seed": seed}

        ids: _ErrorContext = {"prompt_id": prompt_id, "model": model}
        with structlog.contextvars.bound_contextvars(**ids):
            started = time.perf_counter()
            try:
                response = await self._client.responses.parse(**request)
            except openai.APIError as exc:
                err = _map_api_error(exc, ids)
                log.warning("llm.call_failed", error=type(err).__name__, detail=str(err))
                raise err from exc
            latency_ms = round((time.perf_counter() - started) * 1000)

            try:
                result = _to_result(response, schema, prompt_id=prompt_id, requested_model=model, latency_ms=latency_ms)
            except Exception as err:
                log.warning("llm.call_failed", error=type(err).__name__, detail=str(err), latency_ms=latency_ms)
                raise
            log.info(
                "llm.call",
                snapshot=result.model,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                latency_ms=result.latency_ms,
            )
            return result


_BLOCKED_OUTPUT_CODE = "invalid_response"
"""Error body `code` the provider sends with a 400 when it blocks a generated output."""
_BLOCKED_OUTPUT_MESSAGE = "Request blocked."
"""Error body `message` sent with that code (seen 2026-12-15)."""


def _is_blocked_output(body: object) -> bool:
    """True only for the exact error body the provider sends when it blocks a generated output.

    Matching the message too keeps the mapping narrow: any other `invalid_response` 400 stays a request error and
    aborts the run early instead of failing every vote.
    """
    match body:
        case {"code": str(code), "message": str(message)}:
            return code == _BLOCKED_OUTPUT_CODE and message.strip() == _BLOCKED_OUTPUT_MESSAGE
        case _:
            return False


_QUOTA_CODE = "insufficient_quota"
"""Error body `code` of a 429 that means the key is out of credit, not over a rate limit."""


def _is_quota_exceeded(body: object) -> bool:
    """True only for a 429 body whose `code` says the quota or billing limit is used up."""
    match body:
        case {"code": str(code)}:
            return code == _QUOTA_CODE
        case _:
            return False


def _map_api_error(exc: openai.APIError, ids: _ErrorContext) -> Exception:
    msg = f"{type(exc).__name__}: {exc}"
    match exc:
        case openai.RateLimitError() if _is_quota_exceeded(exc.body):
            # Out of credit: retrying cannot help, so it is a request error that stops the run.
            return LLMQuotaExceeded(msg, **ids)
        case openai.RateLimitError():
            return LLMRateLimited(msg, retry_after=_retry_after(exc), **ids)
        case openai.APITimeoutError():
            return LLMTimeout(msg, **ids)
        case openai.APIConnectionError():
            return LLMServerError(msg, **ids)
        case openai.APIStatusError() if exc.status_code >= 500:
            return LLMServerError(msg, **ids)
        case openai.BadRequestError() if _is_blocked_output(exc.body):
            # A 400 that stops one generated output ("Request blocked."): the request was valid and the same
            # prompt succeeds on another try, so it is a refusal, not a request error that would abort a run.
            return LLMRefused(msg, **ids)
        case openai.APIStatusError():
            return LLMRequestError(msg, **ids)
        case _:
            # e.g. APIResponseValidationError: the provider's reply did not match the SDK's own types.
            return LLMBadOutput(msg, **ids)


def _retry_after(exc: openai.APIStatusError) -> float | None:
    """Seconds to wait from `retry-after-ms` or `retry-after`; a value that is not finite or is negative is ignored."""
    headers = exc.response.headers
    for name, scale in (("retry-after-ms", 1000.0), ("retry-after", 1.0)):
        value = headers.get(name)
        if value is None:
            continue
        try:
            seconds = float(value) / scale
        except ValueError:
            continue
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    return None


def _to_result[T: BaseModel](
    response: Any, schema: type[T], *, prompt_id: str, requested_model: str, latency_ms: int
) -> LLMResult[T]:
    raw = response.model_dump_json()
    snapshot = response.model or requested_model
    ctx: _ErrorContext = {"prompt_id": prompt_id, "model": snapshot, "raw_response": raw}

    if response.status == "incomplete":
        reason = getattr(response.incomplete_details, "reason", None)
        if reason == "content_filter":
            raise LLMRefused("stopped by the provider's content filter", **ctx)
        raise LLMIncomplete(f"response incomplete: {reason or 'unknown reason'}", **ctx)
    if response.status == "failed":
        error = getattr(response, "error", None)
        raise LLMServerError(f"response failed: {getattr(error, 'message', None) or 'no detail'}", **ctx)

    texts: list[str] = []
    output: list[Any] = response.output or []
    for item in output:
        if item.type != "message" or getattr(item, "phase", None) not in (None, "final_answer"):
            continue
        contents: list[Any] = item.content or []
        for content in contents:
            if content.type == "refusal":
                raise LLMRefused(f"model refused: {content.refusal}", **ctx)
            if content.type == "output_text" and content.text:
                texts.append(content.text)

    text = "".join(texts)
    if not text:
        raise LLMBadOutput("response has no output text", **ctx)
    try:
        parsed = schema.model_validate_json(text)
    except ValidationError as exc:
        raise LLMBadOutput(f"output does not match {schema.__name__}: {exc}", **ctx) from exc

    usage = response.usage
    return LLMResult[schema](
        parsed=parsed,
        model=snapshot,
        prompt_id=prompt_id,
        tokens_in=usage.input_tokens if usage else 0,
        tokens_out=usage.output_tokens if usage else 0,
        latency_ms=latency_ms,
        raw_response=raw,
    )
