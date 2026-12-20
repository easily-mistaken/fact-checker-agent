"""The retry rule table and the `RetryingLLMClient` loop, on virtual time (spec 0011, AC-4 to AC-6)."""

import asyncio
import math

import pytest
from llm_support import VirtualClock, messages, policy

from factcheck.config import LLMConfig
from factcheck.llm.client import (
    LLMBadOutput,
    LLMError,
    LLMIncomplete,
    LLMQuotaExceeded,
    LLMRateLimited,
    LLMRefused,
    LLMRequestError,
    LLMResult,
    LLMServerError,
    LLMTimeout,
)
from factcheck.llm.fake import FakeLLMClient, Outcome, fake_result
from factcheck.llm.retry import GiveUp, Retry, RetryKind, RetryStep, retry_delay
from factcheck.models import PingResult

CFG = LLMConfig()
NONE: frozenset[RetryKind] = frozenset()
OK = fake_result(PingResult(answer="pong", ok=True), prompt_id="ping@v1", tokens_in=30, tokens_out=20)


def decide(
    error: LLMError,
    *,
    charged: int = 1,
    sent: int | None = None,
    retried: frozenset[RetryKind] = NONE,
    rand: float = 0.5,
    config: LLMConfig = CFG,
) -> RetryStep:
    return retry_delay(
        error,
        charged=charged,
        sent=charged if sent is None else sent,
        retried=retried,
        config=config,
        rand=lambda: rand,
    )


@pytest.mark.parametrize(
    ("error", "kwargs", "expected"),
    [
        (LLMRequestError("400"), {}, GiveUp("not_retryable")),
        (LLMRequestError("400"), {"charged": 4}, GiveUp("not_retryable")),
        (LLMQuotaExceeded("quota"), {}, GiveUp("not_retryable")),
        (LLMIncomplete("cut"), {}, GiveUp("not_retryable")),
        (LLMError("other"), {}, GiveUp("not_retryable")),
        (LLMBadOutput("json"), {"retried": frozenset({"bad_output"})}, GiveUp("not_retryable")),
        (LLMRefused("no"), {"retried": frozenset({"refused"})}, GiveUp("not_retryable")),
        (LLMTimeout("t"), {"charged": 4}, GiveUp("max_attempts")),
        (LLMRateLimited("429"), {"charged": 1, "sent": 8}, GiveUp("max_attempts")),
        (LLMBadOutput("json"), {"charged": 4}, GiveUp("max_attempts")),
        (LLMBadOutput("json"), {}, Retry(0.0, kind="bad_output")),
        (LLMBadOutput("json"), {"retried": frozenset({"refused"})}, Retry(0.0, kind="bad_output")),
        (LLMRefused("no"), {}, Retry(0.0, kind="refused")),
        (LLMRateLimited("429", retry_after=120.0), {}, GiveUp("retry_after_too_long")),
        (LLMRateLimited("429", retry_after=5.0), {"rand": 0.5}, Retry(5.5, cooldown_s=5.0)),
        (LLMRateLimited("429"), {"charged": 3, "rand": 0.75}, Retry(3.0, cooldown_s=3.0)),
        (LLMRateLimited("429"), {"rand": 0.0}, Retry(1.0, cooldown_s=1.0)),
        (LLMTimeout("t"), {"charged": 2, "rand": 0.5}, Retry(1.0)),
        (LLMServerError("5xx"), {"charged": 3, "rand": 1.0}, Retry(4.0)),
    ],
)
def test_rule_table(error: LLMError, kwargs: dict[str, object], expected: RetryStep) -> None:
    assert decide(error, **kwargs) == expected  # pyright: ignore[reportArgumentType] - kwargs mirror `decide`


@pytest.mark.parametrize(("charged", "cap"), [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (6, 20), (7, 20)])
def test_jitter_caps_double_then_stop_at_backoff_max(charged: int, cap: float) -> None:
    config = LLMConfig(max_attempts=10)
    assert decide(LLMTimeout("t"), charged=charged, rand=1.0, config=config) == Retry(cap)


def test_retry_after_at_the_limit_is_still_waited() -> None:
    assert decide(LLMRateLimited("429", retry_after=60.0), rand=0.0) == Retry(60.0, cooldown_s=60.0)


# The wrapper loop over a scripted fake.


async def complete(fake: FakeLLMClient, vc: VirtualClock, config: LLMConfig | None = None) -> LLMResult[PingResult]:
    client = policy(fake, vc, config)
    return await vc.run(
        client.complete(
            prompt_id="ping@v1",
            messages=messages(),
            schema=PingResult,
            model="m",
            reasoning_effort=None,
            max_output_tokens=100,
        )
    )


def scripted(*outcomes: Outcome) -> FakeLLMClient:
    return FakeLLMClient({"ping@v1": list(outcomes)})


async def test_429_then_ok_waits_out_retry_after() -> None:
    vc = VirtualClock()
    fake = scripted(LLMRateLimited("429", retry_after=5.0), OK)
    result = await complete(fake, vc)
    assert result.attempts == 2
    assert result.parsed == OK.parsed
    assert vc.now >= 5.0


async def test_timeouts_then_ok_takes_four_attempts() -> None:
    fake = scripted(LLMTimeout("t"), LLMTimeout("t"), LLMTimeout("t"), OK)
    assert (await complete(fake, VirtualClock())).attempts == 4


async def test_four_timeouts_give_up_with_attempts_set() -> None:
    last = LLMTimeout("last")
    fake = scripted(LLMTimeout("t"), LLMTimeout("t"), LLMTimeout("t"), last)
    with pytest.raises(LLMTimeout) as exc:
        await complete(fake, VirtualClock())
    assert exc.value is last
    assert exc.value.attempts == 4
    assert len(fake.calls) == 4


async def test_second_bad_output_gives_up_after_two() -> None:
    fake = scripted(LLMBadOutput("json"), LLMBadOutput("json again"))
    with pytest.raises(LLMBadOutput) as exc:
        await complete(fake, VirtualClock())
    assert exc.value.attempts == 2


async def test_bad_output_retries_at_once() -> None:
    vc = VirtualClock()
    result = await complete(scripted(LLMBadOutput("json"), OK), vc)
    assert (result.attempts, vc.now) == (2, 0.0)


async def test_refused_then_ok() -> None:
    assert (await complete(scripted(LLMRefused("no"), OK), VirtualClock())).attempts == 2


@pytest.mark.parametrize("error", [LLMIncomplete("cut"), LLMRequestError("400"), LLMQuotaExceeded("quota")])
async def test_not_retryable_errors_raise_after_one_request(error: LLMError) -> None:
    fake = scripted(error)
    with pytest.raises(type(error)) as exc:
        await complete(fake, VirtualClock())
    assert exc.value.attempts == 1
    assert len(fake.calls) == 1


async def test_retry_after_too_long_gives_up_after_one_request() -> None:
    fake = scripted(LLMRateLimited("429", retry_after=120.0))
    with pytest.raises(LLMRateLimited) as exc:
        await complete(fake, VirtualClock())
    assert exc.value.attempts == 1


async def test_other_exceptions_propagate_without_retry() -> None:
    def boom(_: object) -> Outcome:
        raise KeyError("bug")

    fake = FakeLLMClient({"ping@v1": boom})
    with pytest.raises(KeyError):
        await complete(fake, VirtualClock())
    assert len(fake.calls) == 1


async def test_success_corrects_the_window_to_actual_tokens() -> None:
    vc = VirtualClock()
    fake = scripted(OK)
    client = policy(fake, vc)
    await vc.run(
        client.complete(
            prompt_id="ping@v1",
            messages=messages(40),
            schema=PingResult,
            model="m",
            reasoning_effort=None,
            max_output_tokens=100,
        )
    )
    assert [r.charged_tokens for r in client.limiter.send_log] == [50]


async def test_cancel_during_the_retry_sleep_propagates_and_holds_no_slot() -> None:
    vc = VirtualClock()
    fake = scripted(LLMRateLimited("429", retry_after=30.0), OK)
    client = policy(fake, vc, LLMConfig(max_in_flight=1))
    call = asyncio.ensure_future(
        client.complete(
            prompt_id="ping@v1",
            messages=messages(),
            schema=PingResult,
            model="m",
            reasoning_effort=None,
            max_output_tokens=100,
        )
    )

    async def cancel_while_sleeping() -> None:
        await vc.sleep(10.0)
        call.cancel()

    await vc.run(cancel_while_sleeping())
    with pytest.raises(asyncio.CancelledError):
        await call
    assert client.limiter.in_flight == 0
    assert len(fake.calls) == 1
    # The one slot is free: a new call to another model is admitted at once.
    other = FakeLLMClient({"ping@v1": [OK]})
    client.inner = other
    result = await vc.run(
        client.complete(
            prompt_id="ping@v1",
            messages=messages(),
            schema=PingResult,
            model="other",
            reasoning_effort=None,
            max_output_tokens=100,
        )
    )
    assert result.attempts == 1
    assert math.isclose(vc.now, 10.0)
