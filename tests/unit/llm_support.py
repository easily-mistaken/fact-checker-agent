"""Virtual time for the rate limiter and retry tests (spec 0011): no test here ever really sleeps.

`VirtualClock.sleep` registers a wake time and parks the task. `VirtualClock.run` drives a coroutine: it lets every
ready task run until all are blocked, then jumps the clock to the earliest wake time and wakes those sleepers.
"""

import asyncio
import heapq
import itertools
import logging
from collections.abc import Awaitable, Generator
from contextlib import contextmanager

import structlog

from factcheck.config import LLMConfig
from factcheck.llm.client import Message
from factcheck.llm.fake import FakeLLMClient
from factcheck.llm.limiter import WINDOW_S, RateLimiter, SendRecord
from factcheck.llm.retry import RetryingLLMClient

_MAX_SETTLE_ROUNDS = 100_000


class Deadlock(Exception):
    """Every task is blocked and nothing is asleep: the driven coroutine can never finish."""


class VirtualClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self._sleepers: list[tuple[float, int, asyncio.Future[None]]] = []
        self._seq = itertools.count()

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        if delay <= 0:
            await asyncio.sleep(0)
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._sleepers, (self.now + delay, next(self._seq), fut))
        await fut

    async def run[T](self, coro: Awaitable[T]) -> T:
        task = asyncio.ensure_future(coro)
        while True:
            await _settle()
            if task.done():
                return task.result()
            if not self._wake_next():
                task.cancel()
                raise Deadlock(f"every task is blocked at virtual t={self.now} and nothing is asleep")

    def _wake_next(self) -> bool:
        while self._sleepers and self._sleepers[0][2].cancelled():
            heapq.heappop(self._sleepers)
        if not self._sleepers:
            return False
        wake = self._sleepers[0][0]
        self.now = max(self.now, wake)
        while self._sleepers and self._sleepers[0][0] <= self.now:
            _, _, fut = heapq.heappop(self._sleepers)
            if not fut.done():
                fut.set_result(None)
        return True


async def _settle() -> None:
    """Yield until no callback is ready, i.e. every task is blocked on a future."""
    loop = asyncio.get_running_loop()
    for _ in range(_MAX_SETTLE_ROUNDS):
        await asyncio.sleep(0)
        # The loop's ready queue is the only exact signal that every task is blocked; asyncio has no public one.
        if not loop._ready:  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
            return
    raise RuntimeError("tasks kept running without ever blocking")


def policy(
    fake: FakeLLMClient,
    vc: VirtualClock,
    config: LLMConfig | None = None,
    *,
    rand: float = 0.5,
) -> RetryingLLMClient:
    """A `RetryingLLMClient` over `fake`, its limiter and sleeps on `vc`, with a fixed random draw."""
    cfg = config or LLMConfig()
    limiter = RateLimiter.from_config(cfg, clock=vc.clock, sleep=vc.sleep, keep_send_log=True)
    return RetryingLLMClient(inner=fake, limiter=limiter, config=cfg, sleep=vc.sleep, rand=lambda: rand)


def messages(chars: int = 40) -> list[Message]:
    """User messages whose content is `chars` long, so `estimate_tokens` is `ceil(chars / 4) + max_output_tokens`."""
    return [Message(role="user", content="x" * chars)]


def window_violations(log: list[SendRecord], limits: dict[str, tuple[int, int]]) -> list[str]:
    """Every `[t, t + 60)` window, for each recorded `sent_at` t, that holds more sends or tokens than allowed."""
    problems: list[str] = []
    for model, (rpm, tpm) in limits.items():
        sends = sorted((r for r in log if r.model == model), key=lambda r: r.sent_at)
        for i, first in enumerate(sends):
            inside = [r for r in sends[i:] if r.sent_at < first.sent_at + WINDOW_S]
            tokens = sum(r.charged_tokens for r in inside)
            if len(inside) > rpm or (tokens > tpm and len(inside) > 1):
                problems.append(f"{model} at t={first.sent_at}: {len(inside)} sends, {tokens} tokens")
    return problems


@contextmanager
def debug_level() -> Generator[None]:
    """Let debug events through for the block: an earlier CLI test may have set structlog to filter below info."""
    saved = structlog.get_config()
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG))
    try:
        yield
    finally:
        structlog.configure(**saved)
