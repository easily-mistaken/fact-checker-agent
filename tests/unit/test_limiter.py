"""`RateLimiter` on virtual time: windows, FIFO admission, the in flight cap, cooldowns (spec 0011, AC-6 to AC-9)."""

import asyncio
import math
from collections.abc import Coroutine
from typing import Any

import pytest
from llm_support import VirtualClock, debug_level, messages, policy
from structlog.testing import capture_logs

from factcheck.config import LLMConfig, ModelLimits
from factcheck.llm.client import LLMRateLimited, Message
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome, fake_result
from factcheck.llm.limiter import RateLimiter, estimate_tokens
from factcheck.llm.retry import RetryingLLMClient
from factcheck.models import PingResult

OK = fake_result(PingResult(answer="pong", ok=True), prompt_id="ping@v1")


def limiter(vc: VirtualClock, *, max_in_flight: int = 16, **limits: tuple[int, int]) -> RateLimiter:
    return RateLimiter(
        max_in_flight=max_in_flight,
        limits_for=lambda model: limits.get(model, (1000, 1_000_000)),
        clock=vc.clock,
        sleep=vc.sleep,
        keep_send_log=True,
    )


async def send(lim: RateLimiter, vc: VirtualClock, model: str, estimate: int, *, hold_s: float = 0.0) -> float:
    """Acquire a slot, hold it `hold_s` virtual seconds, and return the stamped send time."""
    async with lim.acquire(model, estimate) as slot:
        if hold_s:
            await vc.sleep(hold_s)
        return slot.sent_at


async def gather[T](*coros: Coroutine[Any, Any, T]) -> list[T]:
    return list(await asyncio.gather(*coros))


def test_estimate_tokens_is_a_quarter_of_the_characters_plus_the_output_cap() -> None:
    assert estimate_tokens(messages(41), 100) == 11 + 100
    assert estimate_tokens(messages(0), 7) == 7


async def test_rpm_admits_three_then_the_fourth_after_the_window() -> None:
    vc = VirtualClock()
    lim = limiter(vc, m=(3, 1_000_000))
    times = await vc.run(gather(*(send(lim, vc, "m", 1) for _ in range(4))))
    assert times == [0.0, 0.0, 0.0, 60.0]


async def test_one_model_is_stamped_in_arrival_order() -> None:
    vc = VirtualClock()
    lim = limiter(vc, m=(2, 1_000_000))
    order: list[int] = []

    async def numbered(i: int) -> float:
        t = await send(lim, vc, "m", 1)
        order.append(i)
        return t

    await vc.run(gather(*(numbered(i) for i in range(7))))
    assert order == list(range(7))
    assert [r.sent_at for r in lim.send_log] == [0, 0, 60, 60, 120, 120, 180]


async def test_tpm_refuses_by_estimate_and_admits_after_expiry() -> None:
    vc = VirtualClock()
    lim = limiter(vc, m=(100, 150))
    times = await vc.run(gather(send(lim, vc, "m", 100), send(lim, vc, "m", 100)))
    assert times == [0.0, 60.0]


async def test_a_lower_actual_lets_the_next_request_in_sooner() -> None:
    vc = VirtualClock()
    lim = limiter(vc, m=(100, 150))
    async with lim.acquire("m", 100) as slot:
        slot.record_actual(10)
    t = await vc.run(send(lim, vc, "m", 100))
    assert t == 0.0
    assert [r.charged_tokens for r in lim.send_log] == [10, 100]


async def test_an_oversize_request_runs_alone_and_is_not_passed_by_smaller_ones() -> None:
    vc = VirtualClock()
    lim = limiter(vc, m=(100, 100))
    order: list[str] = []

    async def tagged(name: str, estimate: int, start: float) -> float:
        await vc.sleep(start)
        t = await send(lim, vc, "m", estimate)
        order.append(name)
        return t

    times = await vc.run(
        gather(
            tagged("small-1", 60, 0.0),
            tagged("big", 500, 1.0),
            tagged("small-2", 10, 2.0),
            tagged("small-3", 10, 3.0),
        )
    )
    assert order == ["small-1", "big", "small-2", "small-3"]
    # big waits for the window to drain, then the small ones wait for big to leave it.
    assert times == [0.0, 60.0, 120.0, 120.0]


async def test_a_full_window_on_one_model_does_not_delay_another() -> None:
    vc = VirtualClock()
    lim = limiter(vc, a=(1, 1_000_000), b=(10, 1_000_000))
    times = await vc.run(gather(send(lim, vc, "a", 1), send(lim, vc, "a", 1), send(lim, vc, "b", 1)))
    assert times == [0.0, 60.0, 0.0]


async def test_the_in_flight_cap_holds_and_is_free_while_waiting() -> None:
    vc = VirtualClock()
    lim = limiter(vc, max_in_flight=3, a=(1, 1_000_000))
    # a's second call waits on a's window until t = 60 without holding a slot, so nine long requests to b
    # keep all three slots busy meanwhile (two slots would push b's last send to t = 30 or later).
    coros = [send(lim, vc, "a", 1, hold_s=1.0), send(lim, vc, "a", 1, hold_s=1.0)]
    coros += [send(lim, vc, "b", 1, hold_s=10.0) for _ in range(9)]
    times = await vc.run(gather(*coros))
    assert lim.in_flight_peak == 3
    assert lim.in_flight == 0
    assert times[:2] == [0.0, 60.0]
    assert sorted(times[2:]) == [0.0, 0.0, 1.0, 10.0, 10.0, 11.0, 20.0, 20.0, 21.0]


async def test_a_cancel_while_queued_releases_the_lock_and_the_semaphore() -> None:
    vc = VirtualClock()
    lim = limiter(vc, max_in_flight=1, m=(1, 1_000_000))
    await vc.run(send(lim, vc, "m", 1))  # fills m's window until t = 60
    waiting = asyncio.ensure_future(send(lim, vc, "m", 1))
    behind = asyncio.ensure_future(send(lim, vc, "m", 1))

    async def cancel_soon() -> None:
        await vc.sleep(5.0)
        waiting.cancel()

    await vc.run(cancel_soon())
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert await vc.run(behind) == 60.0
    # The semaphore was given back: another model gets the one slot at once.
    assert await vc.run(send(lim, vc, "other", 1)) == 60.0
    assert lim.in_flight == 0


async def test_a_cancel_mid_request_keeps_its_estimate_charged() -> None:
    vc = VirtualClock()
    lim = limiter(vc, m=(100, 150))
    inflight = asyncio.ensure_future(send(lim, vc, "m", 100, hold_s=30.0))

    async def cancel_mid_request() -> None:
        await vc.sleep(5.0)
        inflight.cancel()

    await vc.run(cancel_mid_request())
    with pytest.raises(asyncio.CancelledError):
        await inflight
    assert lim.in_flight == 0
    assert await vc.run(send(lim, vc, "m", 100)) == 60.0


# Cooldowns.


async def call(client: RetryingLLMClient, model: str, seed: int | None = None) -> int:
    result = await client.complete(
        prompt_id="ping@v1",
        messages=messages(),
        schema=PingResult,
        model=model,
        reasoning_effort=None,
        max_output_tokens=100,
        seed=seed,
    )
    return result.attempts


async def test_a_429_holds_the_model_while_other_models_go_on() -> None:
    vc = VirtualClock()
    fake = FakeLLMClient(
        {"ping@v1": lambda c: LLMRateLimited("429", retry_after=5.0) if c.started_at == 0.0 and c.model == "a" else OK},
        clock=vc.clock,
        sleep=vc.sleep,
        delay_s=1.0,
    )
    client = policy(fake, vc, rand=0.0)

    async def later(model: str, start: float) -> int:
        await vc.sleep(start)
        return await call(client, model)

    with capture_logs() as logs:
        attempts = await vc.run(gather(later("a", 0.0), later("a", 2.0), later("b", 2.0)))
    assert attempts == [2, 1, 1]
    a_sends = [r.sent_at for r in client.limiter.send_log if r.model == "a"]
    b_sends = [r.sent_at for r in client.limiter.send_log if r.model == "b"]
    # The 429 arrives at t = 1 and cools a until t = 6; b is sent at t = 2 regardless.
    assert sorted(a_sends) == [0.0, 6.0, 6.0]
    assert b_sends == [2.0]
    assert [e["cooldown_s"] for e in logs if e["event"] == "llm.cooldown"] == [5.0]


async def test_a_429_from_a_request_already_on_the_wire_is_not_charged() -> None:
    vc = VirtualClock()
    config = LLMConfig(max_attempts=2, max_in_flight=4)
    sent: dict[int | None, int] = {}

    # Seed 1 always gets a 429; seed 2 gets one on its first two requests. Both first requests go out at t = 0.
    # Seed 1's 429 returns at t = 1 and starts the cooldown; seed 2's returns at t = 2, so it is not charged.
    def answer(c: FakeCall) -> Outcome:
        sent[c.seed] = sent.get(c.seed, 0) + 1
        if c.seed == 1 or sent[c.seed] <= 2:
            return LLMRateLimited("429", retry_after=5.0)
        return OK

    fake = FakeLLMClient(
        {"ping@v1": answer},
        clock=vc.clock,
        sleep=vc.sleep,
        delay_s=lambda c: 1.0 if c.started_at == 0.0 and c.seed == 1 else 2.0,
    )
    client = policy(fake, vc, config, rand=0.0)
    with capture_logs() as logs:
        results = await vc.run(asyncio.gather(call(client, "m", 1), call(client, "m", 2), return_exceptions=True))
    # Seed 1 spends its two charged requests and gives up; seed 2 takes three requests on a budget of two.
    assert isinstance(results[0], LLMRateLimited)
    assert results[0].attempts == 2
    assert results[1] == 3
    gave_up = [e for e in logs if e["event"] == "llm.gave_up"]
    assert [(e["attempts"], e["reason"]) for e in gave_up] == [(2, "max_attempts")]


def test_limits_come_from_the_config_per_model() -> None:
    config = LLMConfig(rpm=10, tpm=1000, model_limits={"fast": ModelLimits(rpm=50)})
    lim = RateLimiter.from_config(config)
    assert lim.max_in_flight == config.max_in_flight
    assert config.limits_for("fast") == (50, 1000)


def test_estimate_tokens_counts_every_message() -> None:
    # covers: AC-7 (all message contents, rounded up, plus the output cap)
    msgs = [Message(role="system", content="s" * 10), Message(role="user", content="u" * 3)]
    assert estimate_tokens(msgs, 50) == 4 + 50


async def test_a_cooldown_that_starts_while_waiting_on_the_semaphore_still_holds() -> None:
    # covers: AC-7 step 4, AC-8 (check again after the semaphore; give the slot back while cooling down)
    vc = VirtualClock()
    lim = limiter(vc, max_in_flight=1)

    async def cool_a_at_5() -> None:
        await vc.sleep(5.0)
        lim.start_cooldown("a", 20.0)

    async def later(model: str, start: float) -> float:
        await vc.sleep(start)
        return await send(lim, vc, model, 1)

    # a1 holds the one slot until t = 10; a2 waits on it from t = 1; b waits on it from t = 6.
    times = await vc.run(gather(send(lim, vc, "a", 1, hold_s=10.0), later("a", 1.0), later("b", 6.0), cool_a_at_5()))
    assert times[:3] == [0.0, 25.0, 10.0]
    assert lim.in_flight_peak == 1


def test_a_shorter_cooldown_never_shortens_a_longer_one() -> None:
    # covers: AC-9 (cooldown_until = max(current, now + s); the start time stays while it runs)
    vc = VirtualClock()
    lim = limiter(vc)
    with capture_logs() as logs:
        lim.start_cooldown("m", 10.0)
        vc.now = 2.0
        lim.start_cooldown("m", 3.0)  # until 5, inside the running cooldown until 10: no change, no log
        vc.now = 4.0
        lim.start_cooldown("m", 8.0)  # until 12: extends it, logs again, keeps the start time
    assert lim.cooldown_started_at("m") == 0.0
    assert [e["cooldown_s"] for e in logs if e["event"] == "llm.cooldown"] == [10.0, 8.0]


async def test_a_new_cooldown_after_expiry_gets_a_new_start_time() -> None:
    # covers: AC-9 (cooldown_started_at moves only when the model was not cooling down)
    vc = VirtualClock()
    lim = limiter(vc)
    lim.start_cooldown("m", 5.0)
    vc.now = 7.0
    lim.start_cooldown("m", 5.0)
    assert lim.cooldown_started_at("m") == 7.0
    assert await vc.run(send(lim, vc, "m", 1)) == 12.0


def test_a_model_that_never_cooled_down_has_no_start_time() -> None:
    # covers: AC-6 (so every 429 on it is charged)
    assert limiter(VirtualClock()).cooldown_started_at("never") == -math.inf


async def test_a_cooldown_on_one_model_leaves_others_alone() -> None:
    # covers: AC-9
    vc = VirtualClock()
    lim = limiter(vc)
    lim.start_cooldown("a", 30.0)
    assert await vc.run(gather(send(lim, vc, "b", 1), send(lim, vc, "a", 1))) == [0.0, 30.0]


async def test_throttled_is_logged_only_for_waits_of_a_second_or_more() -> None:
    # covers: AC-15 (debug, waited_ms from entering acquire to the stamp, only at 1000 ms or more)
    vc = VirtualClock()
    lim = limiter(vc)
    with debug_level(), capture_logs() as logs:
        lim.start_cooldown("short", 0.5)
        lim.start_cooldown("long", 1.5)
        await vc.run(gather(send(lim, vc, "short", 1), send(lim, vc, "long", 1), send(lim, vc, "free", 1)))
    throttled = [e for e in logs if e["event"] == "llm.throttled"]
    assert [(e["waited_ms"], e["log_level"]) for e in throttled] == [(1500, "debug")]


async def test_the_send_log_is_kept_only_when_asked() -> None:
    # covers: AC-8 (production never keeps it)
    vc = VirtualClock()
    lim = RateLimiter(max_in_flight=2, limits_for=lambda _m: (10, 1000), clock=vc.clock, sleep=vc.sleep)
    await vc.run(send(lim, vc, "m", 1))
    assert lim.send_log == []
    assert lim.in_flight_peak == 1


@pytest.mark.parametrize("seconds", [0.0, -1.0, float("nan")])
def test_a_cooldown_of_no_time_changes_nothing(seconds: float) -> None:
    # covers: review finding (a zero Retry-After must not reset cooldown_started_at and uncharge other 429s)
    vc = VirtualClock(start=5.0)
    lim = limiter(vc)
    with capture_logs() as logs:
        lim.start_cooldown("m", seconds)
    assert lim.cooldown_started_at("m") == -math.inf
    assert [e for e in logs if e["event"] == "llm.cooldown"] == []
