"""The rate limit and retry policy end to end, on virtual time with the fake (spec 0011, AC-10 to AC-17).

The 20 article burst and the failure runs are the feature's Done when: they drive the real `extract_claims`,
`verify_claims`, and `synthesize_report` through `RetryingLLMClient(FakeLLMClient(...))`, and check the limiter's
own send log. No test here really sleeps.
"""

import asyncio
import logging
import random
import re
import time
from collections import Counter
from typing import Any

import pytest
import structlog
from llm_support import VirtualClock, policy, window_violations
from structlog.testing import capture_logs
from synth_support import PROMPT as SYNTH_PROMPT
from synth_support import TEXT as SYNTH_TEXT
from synth_support import results, synth
from verify_support import PROMPT as VERIFY_PROMPT
from verify_support import answer, claim_text_of, make

import factcheck.llm.retry as retry_module
from factcheck.config import LLMConfig, ModelLimits, Settings
from factcheck.llm.client import (
    LLMBadOutput,
    LLMError,
    LLMQuotaExceeded,
    LLMRateLimited,
    LLMServerError,
    LLMTimeout,
)
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome, Responder, fake_result
from factcheck.llm.retry import RetryingLLMClient, RetryStep
from factcheck.models import Claim, ClaimList, ExtractedClaim, VerificationResult, VerifyAnswer
from factcheck.pipeline.extract import article_id_for, extract_claims
from factcheck.pipeline.synth import synthesize_report
from factcheck.pipeline.verify import verify_claims

EXTRACT_PROMPT = "extract@v1"
VERIFY_MODEL = "gpt-6-luna"
ARTICLES = 20
CLAIMS = 20
_FACT = re.compile(r"Fact (\d+)-0 holds\.")


def article(a: int) -> str:
    return " ".join(f"Fact {a}-{i} holds." for i in range(CLAIMS))


def extract_answer(call: FakeCall) -> Outcome:
    """Every sentence of the article in the call is one claim, quoted exactly."""
    found = _FACT.search(call.messages[-1].content) or _FACT.search(call.messages[0].content)
    assert found is not None, "the extract prompt must hold the article"
    a = int(found.group(1))
    items = [ExtractedClaim(text=f"Fact {a}-{i} holds.", quote=f"Fact {a}-{i} holds.") for i in range(CLAIMS)]
    return fake_result(ClaimList(claims=items), prompt_id=EXTRACT_PROMPT, tokens_in=400, tokens_out=300)


def settings(**llm: Any) -> Settings:
    limits = {VERIFY_MODEL: {"rpm": 300, "tpm": 150_000}}
    return make(votes_k=3, llm={"model_limits": limits} | llm)


async def check_articles(client: RetryingLLMClient, s: Settings) -> list[VerificationResult]:
    async def one(a: int) -> VerificationResult:
        extraction = await extract_claims(article(a), client=client, settings=s)
        return await verify_claims(extraction.article_id, extraction.claims, client=client, settings=s)

    return list(await asyncio.gather(*(one(a) for a in range(ARTICLES))))


def fake_on(vc: VirtualClock, verify: Responder) -> FakeLLMClient:
    return FakeLLMClient(
        {EXTRACT_PROMPT: extract_answer, VERIFY_PROMPT: verify}, clock=vc.clock, sleep=vc.sleep, delay_s=1.0
    )


# AC-16: the burst.


async def test_a_burst_of_20_articles_stays_under_the_configured_limits() -> None:
    vc = VirtualClock()
    s = settings()
    fake = fake_on(vc, lambda _call: answer())
    client = policy(fake, vc, s.llm)
    started = time.perf_counter()

    verified = await vc.run(check_articles(client, s))

    votes = [v for result in verified for cv in result.verdicts for v in cv.votes]
    assert len(votes) == ARTICLES * CLAIMS * 3
    assert all(v.status == "ok" and v.attempts == 1 for v in votes)
    log = client.limiter.send_log
    assert Counter(r.model for r in log) == {VERIFY_MODEL: 1200, s.extract.model: 20}
    assert (
        window_violations(log, {VERIFY_MODEL: (300, 150_000), s.extract.model: s.llm.limits_for(s.extract.model)}) == []
    )
    assert client.limiter.in_flight_peak <= s.llm.max_in_flight
    assert vc.now >= 3 * 60  # 1,200 sends at 300 a minute need at least four windows
    assert time.perf_counter() - started < 30, "virtual time: the run must not really sleep"


# AC-17: failures recover, or fail cleanly.


def flaky(seed: int, special: dict[str, list[Outcome]]) -> Responder:
    """Fail about a third of early requests with a random retryable error, then answer; `special` is scripted."""
    rng = random.Random(seed)
    sent: Counter[str] = Counter()

    def respond(call: FakeCall) -> Outcome:
        text = claim_text_of(call)
        sent[text] += 1
        if text in special:
            script = special[text]
            return script[min(sent[text], len(script)) - 1]
        # At most three failures per claim, so no vote can spend its four charged requests on them.
        if sent[text] <= 3 and rng.random() < 0.33:
            return rng.choice(
                [LLMRateLimited("429", retry_after=2.0), LLMRateLimited("429"), LLMTimeout("t"), LLMServerError("500")]
            )
        return answer()

    return respond


async def test_retryable_failures_recover_and_lasting_ones_fail_cleanly() -> None:
    vc = VirtualClock()
    s = settings()
    special: dict[str, list[Outcome]] = {
        "Fact 0-0 holds.": [LLMTimeout("t")],  # every request times out: 4 attempts, then a failed vote
        "Fact 0-1 holds.": [LLMBadOutput("json")],  # a second bad output: 2 attempts
        "Fact 0-2 holds.": [LLMRateLimited("429", retry_after=120.0)],  # too long to wait: 1 attempt
        "Fact 1-0 holds.": [LLMBadOutput("json"), answer()],  # one bad output: retried at once, then ok
    }
    fake = fake_on(vc, flaky(7, special))
    client = policy(fake, vc, s.llm)

    with capture_logs() as logs:
        verified = await vc.run(check_articles(client, s))

    by_claim = {cv.claim_id: cv for result in verified for cv in result.verdicts}
    texts = claim_texts(verified)
    failed = {texts[cid]: [v.attempts for v in cv.votes] for cid, cv in by_claim.items() if cv.status == "failed"}
    assert failed == {"Fact 0-0 holds.": [4, 4, 4], "Fact 0-1 holds.": [2, 2, 2], "Fact 0-2 holds.": [1, 1, 1]}
    for cid, cv in by_claim.items():
        if texts[cid] not in failed:
            assert all(v.status == "ok" for v in cv.votes)
    bad_once = next(cv for cid, cv in by_claim.items() if texts[cid] == "Fact 1-0 holds.")
    assert sorted(v.attempts for v in bad_once.votes) == [1, 1, 2]
    # Every request the fake answered is counted on exactly one vote.
    verify_calls = [c for c in fake.calls if c.prompt_id == VERIFY_PROMPT]
    assert sum(v.attempts for cv in by_claim.values() for v in cv.votes) == len(verify_calls)
    assert sum(v.attempts > 1 for cv in by_claim.values() for v in cv.votes if v.status == "ok") > 50
    reasons = Counter(e["reason"] for e in logs if e["event"] == "llm.gave_up")
    assert reasons == {"max_attempts": 3, "not_retryable": 3, "retry_after_too_long": 3}
    assert window_violations(client.limiter.send_log, {VERIFY_MODEL: (300, 150_000)}) == []


def claim_texts(verified: list[VerificationResult]) -> dict[str, str]:
    """Claim ID to claim text: verdicts come in claim `idx` order, and claim `i` of article `a` is `Fact a-i holds.`"""
    out: dict[str, str] = {}
    for result in verified:
        a = next(a for a in range(ARTICLES) if article_id_for(article(a)) == result.article_id)
        for i, cv in enumerate(result.verdicts):
            out[cv.claim_id] = f"Fact {a}-{i} holds."
    return out


async def test_a_wall_of_429s_starts_one_cooldown_and_charges_only_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    vc = VirtualClock()
    config = LLMConfig(max_in_flight=4)
    charged: list[int] = []
    real = retry_module.retry_delay

    def spy(error: LLMError, **kwargs: Any) -> RetryStep:
        charged.append(kwargs["charged"])
        return real(error, **kwargs)

    monkeypatch.setattr(retry_module, "retry_delay", spy)
    # All four requests go out at t = 0 and all come back as 429s at t = 1; the first handled starts the cooldown.
    fake = FakeLLMClient(
        {VERIFY_PROMPT: lambda c: LLMRateLimited("429", retry_after=5.0) if c.started_at == 0.0 else answer()},
        clock=vc.clock,
        sleep=vc.sleep,
        delay_s=1.0,
    )
    client = policy(fake, vc, config)

    async def one(seed: int) -> int:
        result = await client.complete(
            prompt_id=VERIFY_PROMPT,
            messages=[],
            schema=VerifyAnswer,
            model=VERIFY_MODEL,
            reasoning_effort=None,
            max_output_tokens=100,
            seed=seed,
        )
        return result.attempts

    with capture_logs() as logs:
        attempts = await vc.run(asyncio.gather(*(one(seed) for seed in range(4))))

    assert attempts == [2, 2, 2, 2]
    assert charged == [1, 0, 0, 0]
    assert len([e for e in logs if e["event"] == "llm.cooldown"]) == 1


async def test_an_exhausted_quota_aborts_verify_and_starts_no_more_calls() -> None:
    vc = VirtualClock()
    s = settings(model_limits={VERIFY_MODEL: {"rpm": 10}})
    quota_at: list[float] = []

    def respond(call: FakeCall) -> Outcome:
        if claim_text_of(call) == "Claim number 3.":
            quota_at.append(vc.now)
            return LLMQuotaExceeded("insufficient_quota")
        return answer()

    fake = FakeLLMClient({VERIFY_PROMPT: respond}, clock=vc.clock, sleep=vc.sleep, delay_s=1.0)
    client = policy(fake, vc, s.llm)
    aid = "a" * 64
    claims = [Claim(id=f"c{i}", article_id=aid, idx=i, text=f"Claim number {i}.", quote="q") for i in range(20)]

    with pytest.raises(LLMQuotaExceeded):
        await vc.run(verify_claims(aid, claims, client=client, settings=s))

    assert len(quota_at) == 1
    assert len(fake.calls) == 10  # the first window's worth; the queued 50 are cancelled
    assert all(c.started_at <= quota_at[0] for c in fake.calls)
    assert client.limiter.in_flight == 0


# AC-12, AC-13: the steps get the retries with no code of their own.


async def test_extract_recovers_from_bad_output_and_timeouts_through_the_client() -> None:
    for first in ([LLMBadOutput("json")], [LLMTimeout("t"), LLMTimeout("t")]):
        vc = VirtualClock()
        script: list[Outcome] = [*first, extract_answer_for(0)]
        fake = FakeLLMClient({EXTRACT_PROMPT: script})
        client = policy(fake, vc)
        result = await vc.run(extract_claims(article(0), client=client, settings=make()))
        assert len(result.claims) == CLAIMS
        assert len(fake.calls) == len(script)


def extract_answer_for(a: int) -> Outcome:
    items = [ExtractedClaim(text=f"Fact {a}-{i} holds.", quote=f"Fact {a}-{i} holds.") for i in range(CLAIMS)]
    return fake_result(ClaimList(claims=items), prompt_id=EXTRACT_PROMPT)


async def test_synth_bad_output_is_retried_by_the_client_and_is_not_a_commentary_round() -> None:
    vc = VirtualClock()
    good = "Every claim was checked against the article."
    fake = FakeLLMClient({SYNTH_PROMPT: [LLMBadOutput("json"), synth(good)]})
    extraction, verification = results(("refuted", "supported"))
    report = await vc.run(
        synthesize_report(SYNTH_TEXT, extraction, verification, client=policy(fake, vc), settings=make())
    )
    assert (report.attempts, report.commentary) == (1, good)
    assert len(fake.calls) == 2


async def test_verify_takes_attempts_from_the_client() -> None:
    vc = VirtualClock()
    fake = FakeLLMClient({VERIFY_PROMPT: [LLMBadOutput("json"), answer()]})
    aid = "b" * 64
    claims = [Claim(id="c0", article_id=aid, idx=0, text="Claim number 0.", quote="q")]
    result = await vc.run(verify_claims(aid, claims, client=policy(fake, vc), settings=make(votes_k=1)))
    (vote,) = result.verdicts[0].votes
    assert (vote.status, vote.attempts) == ("ok", 2)


# AC-10: the fake on virtual time.


async def test_the_fake_runs_on_virtual_time() -> None:
    vc = VirtualClock(start=100.0)
    fake = FakeLLMClient({VERIFY_PROMPT: [answer(), answer()]}, clock=vc.clock, sleep=vc.sleep, delay_s=2.0)
    client = policy(fake, vc)
    started = time.perf_counter()

    async def two() -> None:
        for _ in range(2):
            await client.complete(
                prompt_id=VERIFY_PROMPT,
                messages=[],
                schema=VerifyAnswer,
                model="m",
                reasoning_effort=None,
                max_output_tokens=10,
            )

    await vc.run(two())
    assert [c.started_at for c in fake.calls] == [100.0, 102.0]
    assert vc.now == 104.0
    assert time.perf_counter() - started < 1.0


# AC-15: logs carry types, counts, and delays, never text.


async def test_policy_logs_carry_fields_and_no_text() -> None:
    vc = VirtualClock()
    secret_claim = "Zanzibar quokkas audit the 1789 ledger."
    script: list[Outcome] = [
        LLMRateLimited("429", retry_after=2.0),
        LLMRateLimited("429"),
        LLMTimeout("t"),
        LLMBadOutput("json"),
    ]
    fake = FakeLLMClient(
        {VERIFY_PROMPT: [*script, answer(), LLMBadOutput("json"), LLMBadOutput("json again")]},
        clock=vc.clock,
        sleep=vc.sleep,
    )
    config = LLMConfig(max_attempts=10, model_limits={VERIFY_MODEL: ModelLimits(rpm=1)})
    client = policy(fake, vc, config, rand=0.5)
    s = make(votes_k=1)
    aid = "c" * 64
    claims = [Claim(id="c0", article_id=aid, idx=0, text=secret_claim, quote="q")]

    # Debug level on: an earlier CLI test may have configured structlog to filter below info.
    saved = structlog.get_config()
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG))
    try:
        with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
            await vc.run(verify_claims(aid, claims, client=client, settings=s))
            await vc.run(verify_claims(aid, claims, client=client, settings=s))
    finally:
        structlog.configure(**saved)

    retries = [e for e in logs if e["event"] == "llm.retry"]
    assert [e["error_type"] for e in retries] == [
        "LLMRateLimited",
        "LLMRateLimited",
        "LLMTimeout",
        "LLMBadOutput",
        "LLMBadOutput",
    ]
    assert retries[0]["retry_after"] == 2.0
    assert "retry_after" not in retries[1]
    assert retries[3]["kind"] == "bad_output"
    assert "kind" not in retries[2]
    assert all({"attempt", "delay_s", "prompt_id", "model"} <= e.keys() for e in retries)
    (gave_up,) = [e for e in logs if e["event"] == "llm.gave_up"]
    assert (gave_up["error_type"], gave_up["attempts"], gave_up["reason"]) == ("LLMBadOutput", 2, "not_retryable")
    cooldowns = [e for e in logs if e["event"] == "llm.cooldown"]
    assert [(e["model"], e["log_level"]) for e in cooldowns] == [(VERIFY_MODEL, "warning")] * 2
    throttled = [e for e in logs if e["event"] == "llm.throttled"]
    assert throttled
    assert all(e["waited_ms"] >= 1000 and e["log_level"] == "debug" for e in throttled)
    dumped = repr([e for e in logs if str(e["event"]).startswith("llm.")])
    for text in (secret_claim, "quokkas", "Because."):
        assert text not in dumped
