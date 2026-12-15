"""`verify_claims` with the fake client (spec 0003, AC-1, AC-6 to AC-13, AC-17)."""

import asyncio
import math

import pytest
import structlog
from structlog.testing import capture_logs
from verify_support import AID, PROMPT, answer, claim, make, per_claim_responder

from factcheck.llm.client import (
    LLMBadOutput,
    LLMError,
    LLMIncomplete,
    LLMRateLimited,
    LLMRefused,
    LLMRequestError,
    LLMServerError,
    LLMTimeout,
)
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome
from factcheck.models import Claim, VerifyAnswer
from factcheck.pipeline.verify import verify_claims
from factcheck.prompts.registry import PromptError

WITH_CONTEXT = [structlog.contextvars.merge_contextvars]


async def test_happy_path_one_verdict_per_claim_in_idx_order_with_provenance() -> None:
    settings = make(verify={"model": "luna-x", "effort": "low", "max_output_tokens": 321})
    fake = FakeLLMClient({PROMPT: [answer(reasoning="  Well known.  ", model="snap-7")] * 9})
    claims = [claim(2), claim(0), claim(1)]

    result = await verify_claims(AID, claims, client=fake, settings=settings)

    assert [v.claim_id for v in result.verdicts] == ["claim-0", "claim-1", "claim-2"]
    for v in result.verdicts:
        assert (v.status, v.verdict, v.confidence, v.agreement) == ("verified", "supported", "high", 1.0)
        assert v.justification == "Well known."
        assert [vote.sample_idx for vote in v.votes] == [0, 1, 2]
        for vote in v.votes:
            assert (vote.status, vote.attempts, vote.model, vote.prompt_id) == ("ok", 1, "snap-7", PROMPT)
            assert (vote.tokens_in, vote.tokens_out, vote.self_confidence) == (30, 7, 0.9)
            assert vote.reasoning == "Well known."
            assert vote.raw_response is not None
            assert "Well known." in vote.raw_response
    assert (result.totals.supported, result.totals.total) == (3, 3)
    assert (result.k, result.prompt_id, result.model) == (3, PROMPT, "luna-x")
    assert (result.tokens_in, result.tokens_out) == (9 * 30, 9 * 7)
    assert result.article_id == AID

    assert len(fake.calls) == 9
    for call in fake.calls:
        assert (call.prompt_id, call.schema) == (PROMPT, VerifyAnswer)
        assert (call.model, call.reasoning_effort, call.max_output_tokens) == ("luna-x", "low", 321)
        assert (call.temperature, call.seed) == (None, None)
    texts = sorted(call.messages[0].content for call in fake.calls)
    assert sum("<claim>Claim number 1.</claim>" in t for t in texts) == 3


async def test_votes_respect_the_client_semaphore_and_all_complete() -> None:
    fake = FakeLLMClient({PROMPT: [answer()] * 9}, semaphore=asyncio.Semaphore(2), delay_s=0.01)
    result = await verify_claims(AID, [claim(i) for i in range(3)], client=fake, settings=make())
    assert fake.max_in_flight_seen == 2
    assert sum(len(v.votes) for v in result.verdicts) == 9


async def test_bad_output_then_success_is_an_ok_vote_after_two_attempts() -> None:
    def slow(call: FakeCall) -> float:
        return 0.02

    fake = FakeLLMClient(
        {PROMPT: per_claim_responder({"Claim number 0.": [LLMBadOutput("not json"), answer()]}, default=answer())},
        delay_s=slow,
    )
    with capture_logs() as logs:
        result = await verify_claims(AID, [claim(0)], client=fake, settings=make(votes_k=1))
    (vote,) = result.verdicts[0].votes
    assert (vote.status, vote.attempts) == ("ok", 2)
    assert vote.latency_ms >= 30  # covers both attempts, not only the last
    assert any(e["event"] == "verify.bad_output_retry" for e in logs)


@pytest.mark.parametrize(
    ("second", "error_type"),
    [(LLMBadOutput("still bad", raw_response="{oops"), "LLMBadOutput"), (LLMTimeout("slow"), "LLMTimeout")],
)
async def test_bad_output_then_another_failure_is_failed_after_two_attempts(second: LLMError, error_type: str) -> None:
    fake = FakeLLMClient({PROMPT: per_claim_responder({"Claim number 0.": [LLMBadOutput("first"), second]})})
    result = await verify_claims(AID, [claim(0)], client=fake, settings=make(votes_k=1))
    (vote,) = result.verdicts[0].votes
    assert (vote.status, vote.attempts, vote.error_type) == ("failed", 2, error_type)
    assert vote.error == str(second)
    assert vote.raw_response == second.raw_response
    assert result.verdicts[0].status == "failed"


async def test_bad_output_then_request_error_aborts() -> None:
    fake = FakeLLMClient(
        {PROMPT: per_claim_responder({"Claim number 0.": [LLMBadOutput("x"), LLMRequestError("bad key")]})}
    )
    with pytest.raises(LLMRequestError):
        await verify_claims(AID, [claim(0)], client=fake, settings=make(votes_k=1))


@pytest.mark.parametrize(
    "error",
    [
        LLMRateLimited("429", retry_after=2.0),
        LLMTimeout("timeout"),
        LLMServerError("500"),
        LLMRefused("refused"),
        LLMIncomplete("cap"),
        LLMError("an LLMError subclass the code does not name"),
    ],
)
async def test_transient_failure_is_a_failed_vote_and_leaves_others_alone(error: LLMError) -> None:
    fake = FakeLLMClient({PROMPT: per_claim_responder({"Claim number 1.": [error]}, default=answer())})
    result = await verify_claims(AID, [claim(0), claim(1), claim(2)], client=fake, settings=make())

    hit = result.verdicts[1]
    failed = [v for v in hit.votes if v.status == "failed"]
    assert len(failed) == 1
    assert (failed[0].attempts, failed[0].error_type, failed[0].error) == (1, type(error).__name__, str(error))
    assert (failed[0].tokens_in, failed[0].tokens_out, failed[0].model) == (0, 0, make().verify.model)
    assert (hit.status, hit.verdict, hit.confidence) == ("verified", "supported", "medium")
    for other in (result.verdicts[0], result.verdicts[2]):
        assert (other.confidence, other.counts.failed) == ("high", 0)
    assert len(fake.calls) == 9  # no retry in code for these


async def test_failed_claim_is_counted_in_totals() -> None:
    fake = FakeLLMClient(
        {
            PROMPT: per_claim_responder(
                {"Claim number 0.": [answer("SUPPORTED"), answer("REFUTED"), LLMTimeout("t")]}, default=answer()
            )
        },
        semaphore=asyncio.Semaphore(1),
    )
    with capture_logs() as logs:
        result = await verify_claims(AID, [claim(0), claim(1)], client=fake, settings=make())
    assert result.verdicts[0].status == "failed"
    assert (result.totals.failed, result.totals.supported) == (1, 1)
    (event,) = [e for e in logs if e["event"] == "verify.claim_failed"]
    assert (event["claim_id"], event["failed_votes"], event["log_level"]) == ("claim-0", 1, "warning")


async def test_request_error_cancels_the_rest_and_raises_bare() -> None:
    count = 0

    def respond(call: FakeCall) -> Outcome:
        nonlocal count
        count += 1
        return LLMRequestError("unknown model") if count == 2 else answer()

    fake = FakeLLMClient({PROMPT: respond}, semaphore=asyncio.Semaphore(2), delay_s=0.01)
    with capture_logs() as logs, pytest.raises(LLMRequestError, match="unknown model"):
        await verify_claims(AID, [claim(i) for i in range(3)], client=fake, settings=make())
    assert len(fake.calls) < 9
    assert fake.in_flight == 0
    assert any(e["event"] == "verify.aborted" and e["error_type"] == "LLMRequestError" for e in logs)


async def test_empty_claim_list_makes_no_calls_and_needs_no_prompt() -> None:
    fake = FakeLLMClient({})
    with capture_logs() as logs:
        result = await verify_claims(AID, [], client=fake, settings=make(verify={"prompt": "v99"}))
    assert (result.verdicts, result.totals.total, result.tokens_in) == ([], 0, 0)
    assert fake.calls == []
    assert [e["event"] for e in logs] == ["verify.started", "verify.completed"]


@pytest.mark.parametrize(
    ("article_id", "claims", "match"),
    [
        ("A" * 64, [], "64 lowercase hex"),
        ("abc", [], "64 lowercase hex"),
        (AID, [claim(0, article_id="b" * 64)], "belong to the given article_id"),
        (AID, [claim(0), claim(0).model_copy(update={"idx": 1})], "ids must be unique"),
        (AID, [claim(0), claim(1).model_copy(update={"idx": 0})], "idx values must be unique"),
    ],
)
async def test_bad_input_raises_value_error_before_any_call(article_id: str, claims: list[Claim], match: str) -> None:
    fake = FakeLLMClient({PROMPT: [answer()] * 9})
    with pytest.raises(ValueError, match=match):
        await verify_claims(article_id, claims, client=fake, settings=make())
    assert fake.calls == []


async def test_missing_prompt_raises_before_any_call() -> None:
    fake = FakeLLMClient({PROMPT: [answer()] * 3})
    with pytest.raises(PromptError):
        await verify_claims(AID, [claim(0)], client=fake, settings=make(verify={"prompt": "v99"}))
    assert fake.calls == []


@pytest.mark.parametrize(("raw", "clamped"), [(1.7, 1.0), (-0.2, 0.0), (math.nan, 0.0)])
async def test_out_of_range_confidence_is_clamped_and_logged(raw: float, clamped: float) -> None:
    fake = FakeLLMClient({PROMPT: [answer(confidence=raw)]})
    with capture_logs() as logs:
        result = await verify_claims(AID, [claim(0)], client=fake, settings=make(votes_k=1))
    assert result.verdicts[0].votes[0].self_confidence == clamped
    (event,) = [e for e in logs if e["event"] == "verify.confidence_clamped"]
    assert event["raw_value"] == raw or (math.isnan(raw) and math.isnan(event["raw_value"]))


async def test_in_range_confidence_is_not_logged() -> None:
    with capture_logs() as logs:
        await verify_claims(
            AID, [claim(0)], client=FakeLLMClient({PROMPT: [answer(confidence=0.0)]}), settings=make(votes_k=1)
        )
    assert not any(e["event"] == "verify.confidence_clamped" for e in logs)


async def test_logs_carry_context_and_never_claim_text_reasoning_or_messages() -> None:
    secret = "Zanzibar secret claim text."
    fake = FakeLLMClient(
        {
            PROMPT: per_claim_responder(
                {secret: [LLMTimeout("message echoing Zanzibar"), answer(reasoning="Zanzibar reasoning")]},
                default=answer(reasoning="Zanzibar reasoning"),
            )
        },
        semaphore=asyncio.Semaphore(1),
    )
    with capture_logs(processors=WITH_CONTEXT) as logs:
        await verify_claims(AID, [claim(0, secret)], client=fake, settings=make())

    (failed,) = [e for e in logs if e["event"] == "verify.vote_failed"]
    assert (failed["claim_id"], failed["sample_idx"], failed["error_type"], failed["attempts"]) == (
        "claim-0",
        0,
        "LLMTimeout",
        1,
    )
    assert (failed["article_id"], failed["prompt_id"]) == (AID, PROMPT)
    completed = next(e for e in logs if e["event"] == "verify.completed")
    assert {
        "supported",
        "refuted",
        "unverifiable",
        "failed",
        "tokens_in",
        "tokens_out",
        "latency_ms",
    } <= completed.keys()
    assert "Zanzibar" not in repr(logs)


async def test_several_request_errors_still_raise_one_bare_error() -> None:
    # covers: AC-10 (any one of several LLMRequestErrors, never an ExceptionGroup)
    fake = FakeLLMClient({PROMPT: per_claim_responder({}, default=LLMRequestError("bad key"))})
    with pytest.raises(LLMRequestError, match="bad key"):
        await verify_claims(AID, [claim(i) for i in range(3)], client=fake, settings=make())


async def test_a_bug_in_a_vote_task_propagates_as_an_exception_group() -> None:
    # covers: AC-10 (a non LLMError exception is not swallowed or unwrapped)
    def broken(call: FakeCall) -> Outcome:
        raise RuntimeError("bug")

    fake = FakeLLMClient({PROMPT: broken})
    with pytest.raises(ExceptionGroup) as raised:
        await verify_claims(AID, [claim(0)], client=fake, settings=make())
    assert raised.group_contains(RuntimeError, match="bug")


async def test_started_log_reports_claims_k_and_planned_calls() -> None:
    # covers: AC-17
    fake = FakeLLMClient({PROMPT: [answer()] * 10})
    with capture_logs() as logs:
        await verify_claims(AID, [claim(0), claim(1)], client=fake, settings=make(votes_k=5))
    (started,) = [e for e in logs if e["event"] == "verify.started"]
    assert (started["claims"], started["k"], started["planned_calls"]) == (2, 5, 10)


async def test_locked_prompt_renders_without_allowing_unlocked_prompts() -> None:
    # covers: AC-13, AC-16 (verify@v1 is locked, so production settings can render it)
    fake = FakeLLMClient({PROMPT: [answer()]})
    result = await verify_claims(AID, [claim(0)], client=fake, settings=make(allow_unlocked_prompts=False, votes_k=1))
    assert result.verdicts[0].status == "verified"
