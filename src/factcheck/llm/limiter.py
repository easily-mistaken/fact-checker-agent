"""`RateLimiter`: keeps one process under each model's request and token limits (spec 0011, AC-7 to AC-10).

Per model it keeps a sliding window log of the last `WINDOW_S` seconds of sends, a cooldown started by a 429, and a
FIFO admission lock, so calls to one model are admitted in arrival order and only the head of the queue ever sleeps
on a timer. One global semaphore caps requests in flight; it is held only while a request is on the wire, never
during a cooldown, a window wait, or a retry sleep. Different models never block each other.

State lives in memory and resets on restart; the provider's own 429 is the backstop.
"""

import asyncio
import math
import time
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import structlog

from factcheck.config import LLMConfig
from factcheck.llm.client import Message

log = structlog.get_logger(__name__)

WINDOW_S = 60.0
"""Length of the sliding window, in seconds. An entry sent at `t` counts in `[t, t + WINDOW_S)`."""
_THROTTLED_LOG_MS = 1000
"""`llm.throttled` is logged only for waits at least this long."""

type Clock = Callable[[], float]
type Sleep = Callable[[float], Awaitable[None]]


def estimate_tokens(messages: list[Message], max_output_tokens: int) -> int:
    """A rough upper estimate of a request's tokens: a quarter of the input characters plus the output cap."""
    chars = sum(len(m.content) for m in messages)
    return math.ceil(chars / 4) + max_output_tokens


@dataclass
class SendRecord:
    """One admitted request, kept only when the limiter is built with `keep_send_log=True` (tests)."""

    model: str
    sent_at: float
    charged_tokens: int
    """The estimate, replaced by the actual tokens once the request succeeds."""


@dataclass
class _Entry:
    sent_at: float
    charged_tokens: int
    in_window: bool = True


@dataclass
class _ModelState:
    rpm: int
    tpm: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    window: deque[_Entry] = field(default_factory=deque[_Entry])
    token_sum: int = 0
    cooldown_until: float = -math.inf
    cooldown_started_at: float = -math.inf

    def prune(self, now: float) -> None:
        while self.window and self.window[0].sent_at + WINDOW_S <= now:
            entry = self.window.popleft()
            entry.in_window = False
            self.token_sum -= entry.charged_tokens

    def add(self, entry: _Entry) -> None:
        self.window.append(entry)
        self.token_sum += entry.charged_tokens

    def correct(self, entry: _Entry, tokens: int) -> None:
        if entry.in_window:
            self.token_sum += tokens - entry.charged_tokens
        entry.charged_tokens = tokens

    def wait_s(self, estimate: int, now: float) -> float | None:
        """Seconds until a request of `estimate` tokens may be sent, or `None` if it may be sent now."""
        if now < self.cooldown_until:
            return self.cooldown_until - now
        self.prune(now)
        if not self.window:
            return None  # an empty window admits anything, even a request bigger than `tpm`
        need = max(0, len(self.window) + 1 - self.rpm)
        excess = self.token_sum + estimate - self.tpm
        if excess > 0:
            freed = 0
            for count, entry in enumerate(self.window, start=1):
                freed += entry.charged_tokens
                if freed >= excess:
                    need = max(need, count)
                    break
            else:
                need = len(self.window)
        if need == 0:
            return None
        return self.window[need - 1].sent_at + WINDOW_S - now


class Slot:
    """An admitted request. The caller sends at once and may correct the charged tokens after a success."""

    def __init__(self, state: _ModelState, entry: _Entry, record: SendRecord | None) -> None:
        self._state = state
        self._entry = entry
        self._record = record

    @property
    def sent_at(self) -> float:
        return self._entry.sent_at

    def record_actual(self, tokens: int) -> None:
        """Replace the estimate with the tokens the request really used."""
        self._state.correct(self._entry, tokens)
        if self._record is not None:
            self._record.charged_tokens = tokens


class RateLimiter:
    """One per process. Built by `build_llm_client` from `LLMConfig`; tests inject `clock` and `sleep`."""

    def __init__(
        self,
        *,
        max_in_flight: int,
        limits_for: Callable[[str], tuple[int, int]],
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        keep_send_log: bool = False,
    ) -> None:
        self.max_in_flight = max_in_flight
        self._limits_for = limits_for
        self._clock = clock
        self._sleep = sleep
        self._semaphore = asyncio.Semaphore(max_in_flight)
        self._models: dict[str, _ModelState] = {}
        self._keep_send_log = keep_send_log
        self.send_log: list[SendRecord] = []
        """Every admitted request, only when built with `keep_send_log=True`."""
        self.in_flight = 0
        self.in_flight_peak = 0

    @classmethod
    def from_config(
        cls,
        config: LLMConfig,
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        keep_send_log: bool = False,
    ) -> "RateLimiter":
        return cls(
            max_in_flight=config.max_in_flight,
            limits_for=config.limits_for,
            clock=clock,
            sleep=sleep,
            keep_send_log=keep_send_log,
        )

    def _state(self, model: str) -> _ModelState:
        state = self._models.get(model)
        if state is None:
            rpm, tpm = self._limits_for(model)
            state = self._models[model] = _ModelState(rpm=rpm, tpm=tpm)
        return state

    @asynccontextmanager
    async def acquire(self, model: str, estimate: int) -> AsyncGenerator[Slot]:
        """Wait in the model's queue until its cooldown and window admit the request, then hold a slot.

        Raises only `CancelledError`; a cancel at any point releases the queue position and the semaphore.
        """
        state = self._state(model)
        entered = self._clock()
        holding = False
        try:
            async with state.lock:
                while True:
                    while (wait := state.wait_s(estimate, self._clock())) is not None:
                        await self._sleep(wait)
                    await self._semaphore.acquire()
                    holding = True
                    # The cooldown or the window may have changed while this call waited on the semaphore.
                    if state.wait_s(estimate, self._clock()) is None:
                        break
                    self._semaphore.release()
                    holding = False
                now = self._clock()
                entry = _Entry(sent_at=now, charged_tokens=estimate)
                state.add(entry)
            record = None
            if self._keep_send_log:
                record = SendRecord(model=model, sent_at=now, charged_tokens=estimate)
                self.send_log.append(record)
            waited_ms = round((now - entered) * 1000)
            if waited_ms >= _THROTTLED_LOG_MS:
                log.debug("llm.throttled", waited_ms=waited_ms)
            self.in_flight += 1
            self.in_flight_peak = max(self.in_flight_peak, self.in_flight)
            try:
                yield Slot(state, entry, record)
            finally:
                self.in_flight -= 1
        finally:
            if holding:
                self._semaphore.release()

    def start_cooldown(self, model: str, seconds: float) -> None:
        """Hold every request to `model` until `seconds` from now (or later, if a cooldown already runs longer).

        Zero or fewer seconds is no cooldown at all, so it leaves `cooldown_started_at` alone too.
        """
        if not seconds > 0:
            return
        state = self._state(model)
        now = self._clock()
        if now >= state.cooldown_until:
            state.cooldown_started_at = now
        until = now + seconds
        if until > state.cooldown_until:
            state.cooldown_until = until
            log.warning("llm.cooldown", model=model, cooldown_s=seconds)

    def cooldown_started_at(self, model: str) -> float:
        """When the model's current (or last) cooldown began; `-inf` if it never cooled down."""
        state = self._models.get(model)
        return state.cooldown_started_at if state is not None else -math.inf
