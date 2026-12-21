"""The retry rule table and the `RetryingLLMClient` loop, on virtual time (spec 0011, AC-4 to AC-6)."""

import asyncio
import math

import pytest
from llm_support import VirtualClock, messages, policy
from pydantic import ValidationError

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
        (LLMRateLimited("429", retry_after=120.0), {}, GiveUp("retry_after_too_long", cooldown_s=60.0)),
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


def test_a_zero_retry_after_waits_only_the_jitter() -> None:
    # covers: AC-5 (Retry-After of 0 is still a Retry-After: no minimum pause, cooldown of 0)
    assert decide(LLMRateLimited("429", retry_after=0.0), rand=0.5) == Retry(0.5, cooldown_s=0.0)


def test_a_refusal_still_gets_its_retry_after_a_bad_output_retry() -> None:
    # covers: AC-5 (each one time kind has its own retry)
    assert decide(LLMRefused("no"), retried=frozenset({"bad_output"})) == Retry(0.0, kind="refused")


async def test_bad_output_then_refusal_then_ok_takes_three_attempts() -> None:
    # covers: AC-4, AC-6
    assert (await complete(scripted(LLMBadOutput("json"), LLMRefused("no"), OK), VirtualClock())).attempts == 3


async def test_a_429_without_retry_after_cools_the_model_for_at_least_the_base() -> None:
    # covers: AC-5, AC-9 (a zero random draw cannot cancel the pause)
    vc = VirtualClock()
    fake = scripted(LLMRateLimited("429"), OK)
    client = policy(fake, vc, rand=0.0)
    await vc.run(
        client.complete(
            prompt_id="ping@v1",
            messages=messages(),
            schema=PingResult,
            model="m",
            reasoning_effort=None,
            max_output_tokens=100,
        )
    )
    assert [r.sent_at for r in client.limiter.send_log] == [0.0, 1.0]
    assert client.limiter.cooldown_started_at("m") == 0.0


async def test_the_returned_result_carries_the_inner_parsed_object_and_tokens() -> None:
    # covers: AC-4 (only attempts changes; latency is the last request's)
    result = await complete(scripted(LLMTimeout("t"), OK), VirtualClock())
    assert (result.parsed, result.tokens_in, result.tokens_out, result.latency_ms) == (
        OK.parsed,
        OK.tokens_in,
        OK.tokens_out,
        OK.latency_ms,
    )
    assert OK.attempts == 1  # the inner result is not changed in place


async def test_aclose_closes_the_inner_client() -> None:
    # covers: AC-2
    closed: list[bool] = []

    class Inner(FakeLLMClient):
        async def aclose(self) -> None:
            closed.append(True)

    client = policy(Inner({}), VirtualClock())
    await client.aclose()
    assert closed == [True]


# The contract fields the wrapper fills in (AC-4).


def test_attempts_default_to_one_request() -> None:
    assert OK.attempts == 1
    assert LLMTimeout("t").attempts == 1
    assert LLMRateLimited("429", retry_after=1.5).attempts == 1


def test_errors_accept_attempts_as_a_keyword() -> None:
    err = LLMRateLimited("429", retry_after=1.5, prompt_id="p", model="m", raw_response="{}", attempts=3)
    assert (err.attempts, err.retry_after, err.prompt_id, err.model, err.raw_response) == (3, 1.5, "p", "m", "{}")
    assert LLMServerError("500", attempts=2).attempts == 2


def test_a_result_needs_at_least_one_attempt() -> None:
    with pytest.raises(ValidationError):
        LLMResult[PingResult].model_validate(OK.model_dump() | {"attempts": 0})


async def test_a_retry_after_too_long_still_pauses_the_model_for_other_calls() -> None:
    # covers: review finding (a give up on a long Retry-After starts a cooldown capped at max_retry_after_s)
    vc = VirtualClock()
    fake = scripted(LLMRateLimited("429", retry_after=120.0), OK)
    client = policy(fake, vc)

    async def call() -> int:
        result = await client.complete(
            prompt_id="ping@v1",
            messages=messages(),
            schema=PingResult,
            model="m",
            reasoning_effort=None,
            max_output_tokens=100,
        )
        return result.attempts

    with pytest.raises(LLMRateLimited):
        await vc.run(call())
    assert await vc.run(call()) == 1
    assert [r.sent_at for r in client.limiter.send_log] == [0.0, 60.0]
