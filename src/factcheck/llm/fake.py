"""`FakeLLMClient`: a scripted stand in for tests and fault injection.

`script` maps a `prompt_id` to either a queue of outcomes (`LLMResult` or `LLMError`, popped in
order) or a callable `(call) -> LLMResult | LLMError`. Every call is recorded in `.calls`.
An optional semaphore caps its own concurrency, and optional `clock` and `sleep` put `started_at` and
`delay_s` on the same virtual time as a test's `RateLimiter` (spec 0011, AC-10).
"""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from factcheck.config import Effort
from factcheck.llm.client import LLMError, LLMResult, Message

# `LLMResult[Any]`: one script holds results of different schemas, checked per call below.
type Outcome = LLMResult[Any] | LLMError
type Responder = Callable[[FakeCall], Outcome]
type Delay = float | Callable[[FakeCall], float]


@dataclass(frozen=True)
class FakeCall:
    prompt_id: str
    messages: list[Message]
    schema: type[BaseModel]
    model: str
    reasoning_effort: Effort | None
    max_output_tokens: int
    temperature: float | None
    seed: int | None
    started_at: float
    """The client's `clock()` (default `time.monotonic()`) once the call holds the semaphore."""


class FakeLLMClient:
    def __init__(
        self,
        script: Mapping[str, Sequence[Outcome] | Responder],
        *,
        semaphore: asyncio.Semaphore | None = None,
        delay_s: Delay = 0.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._script: dict[str, deque[Outcome] | Responder] = {
            pid: entry if callable(entry) else deque(entry) for pid, entry in script.items()
        }
        self._semaphore = semaphore or asyncio.Semaphore(1_000_000)
        self._delay = delay_s
        self._clock = clock
        self._sleep = sleep
        self.calls: list[FakeCall] = []
        self.in_flight = 0
        self.max_in_flight_seen = 0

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
        async with self._semaphore:
            call = FakeCall(
                prompt_id=prompt_id,
                messages=list(messages),
                schema=schema,
                model=model,
                reasoning_effort=reasoning_effort,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
                seed=seed,
                started_at=self._clock(),
            )
            self.calls.append(call)
            self.in_flight += 1
            self.max_in_flight_seen = max(self.max_in_flight_seen, self.in_flight)
            try:
                delay = self._delay(call) if callable(self._delay) else self._delay
                if delay > 0:
                    await self._sleep(delay)
                outcome = self._next(call)
            finally:
                self.in_flight -= 1

        if isinstance(outcome, LLMError):
            raise outcome
        if not isinstance(outcome.parsed, schema):
            raise TypeError(
                f"scripted result for {prompt_id!r} holds {type(outcome.parsed).__name__}, "
                f"but the call asked for {schema.__name__}"
            )
        return outcome

    async def aclose(self) -> None:
        """No op, so the fake can stand in for `build_llm_client` in CLI tests."""

    def _next(self, call: FakeCall) -> Outcome:
        entry = self._script.get(call.prompt_id)
        if entry is None:
            raise LookupError(f"FakeLLMClient has no script for prompt {call.prompt_id!r}")
        if callable(entry):
            return entry(call)
        if not entry:
            raise LookupError(f"FakeLLMClient script for prompt {call.prompt_id!r} is used up")
        return entry.popleft()


def fake_result[T: BaseModel](
    parsed: T,
    *,
    prompt_id: str,
    model: str = "fake-model",
    tokens_in: int = 10,
    tokens_out: int = 5,
    latency_ms: int = 1,
) -> LLMResult[T]:
    """Build an `LLMResult` for a script, with `raw_response` taken from the parsed object."""
    return LLMResult[type(parsed)](
        parsed=parsed,
        model=model,
        prompt_id=prompt_id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        latency_ms=latency_ms,
        raw_response=parsed.model_dump_json(),
    )
