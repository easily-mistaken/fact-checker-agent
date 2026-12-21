"""The OpenAI adapter's request shape and result/error mapping, with the SDK call stubbed out."""

import json
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest

from factcheck.config import Effort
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
    Message,
)
from factcheck.llm.openai_client import OpenAILLMClient
from factcheck.models import PingResult

MSG = [Message(role="user", content="ping")]
REQ = httpx2.Request("POST", "https://api.openai.com/v1/responses")


class FakeResponse(SimpleNamespace):
    def model_dump_json(self) -> str:
        return json.dumps({"id": "resp_1", "status": self.status})


def text_msg(text: str, phase: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(type="message", phase=phase, content=[SimpleNamespace(type="output_text", text=text)])


def response(output: list[Any], status: str = "completed", reason: str | None = None) -> FakeResponse:
    return FakeResponse(
        status=status,
        model="gpt-x-2026-11-01",
        output=output,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        error=None,
        usage=SimpleNamespace(input_tokens=12, output_tokens=7),
    )


class StubResponses:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.requests: list[dict[str, Any]] = []

    async def parse(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def adapter(outcome: Any) -> tuple[OpenAILLMClient, StubResponses]:
    stub = StubResponses(outcome)
    sdk = SimpleNamespace(responses=stub)
    return OpenAILLMClient(sdk), stub  # type: ignore[arg-type]


async def run(
    client: OpenAILLMClient,
    *,
    reasoning_effort: Effort | None = None,
    temperature: float | None = None,
    seed: int | None = None,
) -> LLMResult[PingResult]:
    return await client.complete(
        prompt_id="ping@v1",
        messages=MSG,
        schema=PingResult,
        model="gpt-x",
        reasoning_effort=reasoning_effort,
        max_output_tokens=100,
        temperature=temperature,
        seed=seed,
    )


async def test_success_maps_every_field() -> None:
    client, _ = adapter(response([text_msg('{"answer":"pong","ok":true}')]))
    result = await run(client)
    assert result.parsed == PingResult(answer="pong", ok=True)
    assert result.model == "gpt-x-2026-11-01"
    assert result.prompt_id == "ping@v1"
    assert (result.tokens_in, result.tokens_out) == (12, 7)
    assert result.latency_ms >= 0
    assert json.loads(result.raw_response)["id"] == "resp_1"


async def test_request_shape_omits_unset_options() -> None:
    client, stub = adapter(response([text_msg('{"answer":"pong","ok":true}')]))
    await run(client)
    (req,) = stub.requests
    assert req["model"] == "gpt-x"
    assert req["input"] == [{"role": "user", "content": "ping"}]
    assert req["text_format"] is PingResult
    assert req["parse_as"] is None
    assert req["max_output_tokens"] == 100
    assert not {"reasoning", "temperature", "extra_body"} & req.keys()


async def test_request_shape_with_options() -> None:
    client, stub = adapter(response([text_msg('{"answer":"pong","ok":true}')]))
    await run(client, reasoning_effort="low", temperature=0.5, seed=3)
    (req,) = stub.requests
    assert req["reasoning"] == {"effort": "low"}
    assert req["temperature"] == 0.5
    assert req["extra_body"] == {"seed": 3}


async def test_commentary_phase_is_ignored() -> None:
    out = [text_msg("thinking out loud", phase="commentary"), text_msg('{"answer":"pong","ok":true}', "final_answer")]
    client, _ = adapter(response(out))
    assert (await run(client)).parsed.ok is True


@pytest.mark.parametrize(
    ("resp", "error"),
    [
        (response([text_msg('{"answer":"po')], status="incomplete", reason="max_output_tokens"), LLMIncomplete),
        (response([], status="incomplete", reason="content_filter"), LLMRefused),
        (
            response(
                [SimpleNamespace(type="message", phase=None, content=[SimpleNamespace(type="refusal", refusal="no")])]
            ),
            LLMRefused,
        ),
        (response([text_msg("not json")]), LLMBadOutput),
        (response([text_msg('{"answer":"pong"}')]), LLMBadOutput),
        (response([]), LLMBadOutput),
        (response([], status="failed"), LLMServerError),
    ],
)
async def test_bad_responses_raise_the_right_error(resp: FakeResponse, error: type[LLMError]) -> None:
    client, _ = adapter(resp)
    with pytest.raises(error) as exc:
        await run(client)
    assert exc.value.prompt_id == "ping@v1"
    assert exc.value.raw_response is not None


def status_error(
    cls: type[openai.APIStatusError], code: int, headers: dict[str, str] | None = None, body: object | None = None
):
    return cls("boom", response=httpx2.Response(code, request=REQ, headers=headers or {}), body=body)


# What the provider sent on 2026-12-15 (request req_fe92140f787948258102c0c4fbfa2d13): a 400 that blocks one generated
# output, while the same prompt succeeds on other samples. The request is fine; the output was stopped.
BLOCKED_OUTPUT = {
    "code": "invalid_response",
    "message": "Request blocked.",
    "param": None,
    "type": "invalid_request_error",
}


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (status_error(openai.RateLimitError, 429, {"retry-after": "2"}), LLMRateLimited),
        (openai.APITimeoutError(request=REQ), LLMTimeout),
        (openai.APIConnectionError(request=REQ), LLMServerError),
        (status_error(openai.InternalServerError, 503), LLMServerError),
        (status_error(openai.NotFoundError, 404), LLMRequestError),
        (status_error(openai.BadRequestError, 400), LLMRequestError),
        (status_error(openai.BadRequestError, 400, body={"code": "invalid_value", "message": "x"}), LLMRequestError),
        (status_error(openai.BadRequestError, 400, body=BLOCKED_OUTPUT), LLMRefused),
        (
            status_error(openai.BadRequestError, 400, body={**BLOCKED_OUTPUT, "message": "Something else."}),
            LLMRequestError,
        ),
        (status_error(openai.AuthenticationError, 401), LLMRequestError),
    ],
)
async def test_sdk_errors_are_mapped(exc: Exception, error: type[LLMError]) -> None:
    client, _ = adapter(exc)
    with pytest.raises(error) as raised:
        await run(client)
    assert raised.value.__cause__ is exc
    assert (raised.value.prompt_id, raised.value.model) == ("ping@v1", "gpt-x")


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after": "2"}, 2.0),
        ({"retry-after-ms": "1500"}, 1.5),
        ({}, None),
        ({"retry-after": "0"}, 0.0),
        ({"retry-after": "nan"}, None),
        ({"retry-after": "inf"}, None),
        ({"retry-after": "-3"}, None),
        ({"retry-after-ms": "nan", "retry-after": "4"}, 4.0),  # a bad ms value falls back to the seconds header
    ],
)
async def test_retry_after(headers: dict[str, str], expected: float | None) -> None:
    client, _ = adapter(status_error(openai.RateLimitError, 429, headers))
    with pytest.raises(LLMRateLimited) as exc:
        await run(client)
    assert exc.value.retry_after == expected


async def test_insufficient_quota_429_is_a_quota_error() -> None:
    # The SDK hands the exception the inner `error` object of the body, as for BLOCKED_OUTPUT above.
    body = {"message": "You exceeded your current quota.", "type": "insufficient_quota", "code": "insufficient_quota"}
    client, _ = adapter(status_error(openai.RateLimitError, 429, {"retry-after": "2"}, body=body))
    with pytest.raises(LLMQuotaExceeded) as exc:
        await run(client)
    assert isinstance(exc.value, LLMRequestError)
    assert (exc.value.prompt_id, exc.value.model) == ("ping@v1", "gpt-x")


async def test_plain_429_stays_a_rate_limit() -> None:
    body = {"message": "Rate limit reached.", "type": "requests", "code": "rate_limit_exceeded"}
    client, _ = adapter(status_error(openai.RateLimitError, 429, {}, body=body))
    with pytest.raises(LLMRateLimited) as exc:
        await run(client)
    assert not isinstance(exc.value, LLMQuotaExceeded)


@pytest.mark.parametrize(
    "body",
    [
        None,
        {"message": "Slow down.", "type": "insufficient_quota"},  # the type alone is not the quota code
        {"message": "Slow down.", "type": "requests", "code": None},
        "insufficient_quota",  # not an error object at all
    ],
    ids=["no_body", "type_only", "null_code", "string_body"],
)
async def test_only_the_quota_code_makes_a_429_a_quota_error(body: object) -> None:
    # covers: spec 0011 AC-3 (a narrow match on the body code; everything else stays retryable)
    client, _ = adapter(status_error(openai.RateLimitError, 429, {"retry-after": "3"}, body=body))
    with pytest.raises(LLMRateLimited) as exc:
        await run(client)
    assert not isinstance(exc.value, LLMQuotaExceeded)
    assert exc.value.retry_after == 3.0
