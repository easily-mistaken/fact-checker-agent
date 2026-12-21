"""The one retry policy for every LLM call (spec 0011): a pure rule table and the client that applies it.

`retry_delay` decides, with no I/O and no clock, whether a failed request is retried and after how long.
`RetryingLLMClient` wraps any `LLMClient`: it admits each request through the `RateLimiter`, retries by
`retry_delay`, and reports how many requests the call took (`LLMResult.attempts`, `LLMError.attempts`).
"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

import structlog
from pydantic import BaseModel

from factcheck.config import Effort, LLMConfig
from factcheck.llm.client import (
    LLMBadOutput,
    LLMClient,
    LLMError,
    LLMRateLimited,
    LLMRefused,
    LLMResult,
    LLMServerError,
    LLMTimeout,
    Message,
)
from factcheck.llm.limiter import RateLimiter, estimate_tokens

log = structlog.get_logger(__name__)

type RetryKind = Literal["bad_output", "refused"]
type GiveUpReason = Literal["max_attempts", "not_retryable", "retry_after_too_long"]


@dataclass(frozen=True)
class Retry:
    delay_s: float
    """Sleep this long, holding no slot, before the next request."""
    kind: RetryKind | None = None
    """Set for the one time retries (bad output, refusal), so the second one gives up."""
    cooldown_s: float | None = None
    """Set for a 429: pause every request to the model this long."""


@dataclass(frozen=True)
class GiveUp:
    reason: GiveUpReason
    cooldown_s: float | None = None
    """Set when the provider asked for a pause too long to wait out: other calls to the model still take it."""


type RetryStep = Retry | GiveUp


def retry_delay(
    error: LLMError,
    *,
    charged: int,
    sent: int,
    retried: frozenset[RetryKind],
    config: LLMConfig,
    rand: Callable[[], float],
) -> RetryStep:
    """Decide what to do after a failed request. The first matching rule wins (spec 0011, AC-5).

    `charged` counts the requests that count against `max_attempts` so far, `sent` every request sent so far.
    """
    match error:
        case LLMBadOutput() | LLMRefused() | LLMRateLimited() | LLMTimeout() | LLMServerError():
            pass
        case _:
            # LLMRequestError (LLMQuotaExceeded included), LLMIncomplete, and any other LLMError.
            return GiveUp("not_retryable")
    if (isinstance(error, LLMBadOutput) and "bad_output" in retried) or (
        isinstance(error, LLMRefused) and "refused" in retried
    ):
        return GiveUp("not_retryable")
    if charged >= config.max_attempts or sent >= 2 * config.max_attempts:
        return GiveUp("max_attempts")

    # Full jitter: a random wait between 0 and the capped exponential.
    cap = min(config.backoff_max_s, config.backoff_base_s * 2 ** max(charged - 1, 0))
    jitter = rand() * cap
    match error:
        case LLMBadOutput():
            return Retry(0.0, kind="bad_output")
        case LLMRefused():
            return Retry(0.0, kind="refused")
        case LLMRateLimited(retry_after=after) if after is not None and after > config.max_retry_after_s:
            # This call stops, but the model is still overloaded: pause it for as long as any call would wait.
            return GiveUp("retry_after_too_long", cooldown_s=config.max_retry_after_s)
        case LLMRateLimited(retry_after=after) if after is not None:
            return Retry(after + jitter, cooldown_s=after)
        case LLMRateLimited():
            # A near zero draw must not cancel the pause: always cool the model for at least the base.
            pause = max(jitter, config.backoff_base_s)
            return Retry(pause, cooldown_s=pause)
        case _:
            return Retry(jitter)


class ClosableLLMClient(LLMClient, Protocol):
    async def aclose(self) -> None: ...


class RetryingLLMClient:
    """The `LLMClient` every caller gets from `build_llm_client`: limits, then retries, one policy for all."""

    def __init__(
        self,
        *,
        inner: ClosableLLMClient,
        limiter: RateLimiter,
        config: LLMConfig,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.inner = inner
        self.limiter = limiter
        self._config = config
        self._sleep = sleep
        self._rand = rand

    async def aclose(self) -> None:
        await self.inner.aclose()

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
        estimate = estimate_tokens(messages, max_output_tokens)
        sent = 0
        charged = 0
        retried: set[RetryKind] = set()
        with structlog.contextvars.bound_contextvars(prompt_id=prompt_id, model=model):
            while True:
                async with self.limiter.acquire(model, estimate) as slot:
                    sent += 1
                    try:
                        result = await self.inner.complete(
                            prompt_id=prompt_id,
                            messages=messages,
                            schema=schema,
                            model=model,
                            reasoning_effort=reasoning_effort,
                            max_output_tokens=max_output_tokens,
                            temperature=temperature,
                            seed=seed,
                        )
                    except LLMError as exc:
                        error = exc
                    else:
                        slot.record_actual(result.tokens_in + result.tokens_out)
                        return result.model_copy(update={"attempts": sent})
                    sent_at = slot.sent_at

                # A 429 on a request already on the wire when another call's 429 began the cooldown is not charged.
                if not (isinstance(error, LLMRateLimited) and sent_at < self.limiter.cooldown_started_at(model)):
                    charged += 1
                step = retry_delay(
                    error, charged=charged, sent=sent, retried=frozenset(retried), config=self._config, rand=self._rand
                )
                match step:
                    case GiveUp(reason=reason, cooldown_s=cooldown_s):
                        if cooldown_s is not None:
                            self.limiter.start_cooldown(model, cooldown_s)
                        log.warning("llm.gave_up", error_type=type(error).__name__, attempts=sent, reason=reason)
                        error.attempts = sent
                        raise error
                    case Retry(delay_s=delay_s, kind=kind, cooldown_s=cooldown_s):
                        if kind is not None:
                            retried.add(kind)
                        if cooldown_s is not None:
                            self.limiter.start_cooldown(model, cooldown_s)
                        fields: dict[str, object] = {}
                        if isinstance(error, LLMRateLimited) and error.retry_after is not None:
                            fields["retry_after"] = error.retry_after
                        if kind is not None:
                            fields["kind"] = kind
                        log.warning(
                            "llm.retry",
                            error_type=type(error).__name__,
                            attempt=sent,
                            delay_s=round(delay_s, 3),
                            **fields,
                        )
                        if delay_s > 0:
                            await self._sleep(delay_s)
