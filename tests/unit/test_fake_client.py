import asyncio

import pytest

from factcheck.config import Effort
from factcheck.llm.client import LLMClient, LLMRateLimited, LLMResult, LLMTimeout, Message
from factcheck.llm.fake import FakeCall, FakeLLMClient, fake_result
from factcheck.models import PingResult

MSG = [Message(role="user", content="ping")]
PONG = PingResult(answer="pong", ok=True)


async def call(
    client: LLMClient,
    prompt_id: str = "ping@v1",
    *,
    model: str = "m",
    reasoning_effort: Effort | None = "none",
    temperature: float | None = None,
    seed: int | None = None,
) -> LLMResult[PingResult]:
    return await client.complete(
        prompt_id=prompt_id,
        messages=MSG,
        schema=PingResult,
        model=model,
        reasoning_effort=reasoning_effort,
        max_output_tokens=50,
        temperature=temperature,
        seed=seed,
    )


async def test_queue_is_popped_in_order_and_errors_are_raised() -> None:
    fake = FakeLLMClient(
        {
            "ping@v1": [
                fake_result(PONG, prompt_id="ping@v1"),
                LLMTimeout("slow"),
                fake_result(PONG, prompt_id="ping@v1", model="m2"),
            ]
        }
    )
    assert (await call(fake)).parsed == PONG
    with pytest.raises(LLMTimeout):
        await call(fake)
    assert (await call(fake)).model == "m2"
    with pytest.raises(LookupError, match="used up"):
        await call(fake)


async def test_callable_responder_sees_the_call() -> None:
    def respond(c: FakeCall):
        if c.seed == 7:
            return LLMRateLimited("429", retry_after=1.5)
        return fake_result(PingResult(answer=c.model, ok=True), prompt_id=c.prompt_id)

    fake = FakeLLMClient({"ping@v1": respond})
    assert (await call(fake, model="abc")).parsed.answer == "abc"
    with pytest.raises(LLMRateLimited) as exc:
        await call(fake, seed=7)
    assert exc.value.retry_after == 1.5


async def test_calls_are_recorded() -> None:
    fake = FakeLLMClient({"ping@v1": [fake_result(PONG, prompt_id="ping@v1")]})
    await call(fake, temperature=0.3, seed=1)
    (c,) = fake.calls
    assert (c.prompt_id, c.model, c.reasoning_effort, c.max_output_tokens) == ("ping@v1", "m", "none", 50)
    assert (c.temperature, c.seed, c.schema, c.messages) == (0.3, 1, PingResult, MSG)
    assert c.started_at > 0


async def test_unscripted_prompt_and_wrong_schema_fail_loudly() -> None:
    fake = FakeLLMClient({"ping@v1": [fake_result(Message(role="user", content="x"), prompt_id="ping@v1")]})
    with pytest.raises(LookupError, match="no script"):
        await call(fake, prompt_id="other@v1")
    with pytest.raises(TypeError, match="PingResult"):
        await call(fake)


async def test_semaphore_caps_concurrency() -> None:
    fake = FakeLLMClient(
        {"ping@v1": lambda c: fake_result(PONG, prompt_id=c.prompt_id)},
        semaphore=asyncio.Semaphore(2),
        delay_s=0.02,
    )
    async with asyncio.TaskGroup() as tg:
        for _ in range(8):
            tg.create_task(call(fake))
    assert len(fake.calls) == 8
    assert fake.max_in_flight_seen == 2
    assert fake.in_flight == 0


async def test_per_call_delay_lets_timeouts_be_tested() -> None:
    fake = FakeLLMClient(
        {"ping@v1": lambda c: fake_result(PONG, prompt_id=c.prompt_id)},
        delay_s=lambda c: 1.0 if c.model == "slow" else 0.0,
    )
    await call(fake, model="fast")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await call(fake, model="slow")
    assert fake.in_flight == 0


async def test_aclose_is_a_no_op_that_keeps_the_fake_usable() -> None:
    fake = FakeLLMClient({"ping@v1": [fake_result(PONG, prompt_id="ping@v1")]})
    await fake.aclose()
    assert (await call(fake)).parsed == PONG
