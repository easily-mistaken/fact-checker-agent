"""`synthesize_report`, `count_sentence`, and the `Report` rules (spec 0004)."""

import json
from typing import Any

import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs
from synth_support import AID, PROMPT, TEXT, results, synth
from verify_support import make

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
from factcheck.llm.fake import FakeLLMClient, Outcome
from factcheck.models import NO_CLAIMS_SUMMARY, Report, SynthAnswer, VerdictCounts, count_sentence
from factcheck.pipeline.synth import SummaryCheckError, SynthAttemptFailure, synthesize_report
from factcheck.prompts.registry import PromptError, registry

GOOD = "The 1867 birth year was refuted, which undercuts the article's opening."
COUNT = "Two of the claims were refuted."
INVENTED = "The real birth year is 1868."
SENTENCE = "Checked 2 claims: 1 supported, 1 refuted, 0 unverifiable."


async def run(outcomes: list[Outcome], *, verdicts: Any = ("refuted", "supported")) -> tuple[Report, FakeLLMClient]:
    extraction, verification = results(verdicts)
    fake = FakeLLMClient({PROMPT: outcomes})
    report = await synthesize_report(TEXT, extraction, verification, client=fake, settings=make())
    return report, fake


@pytest.mark.parametrize(
    ("counts", "sentence"),
    [
        (
            VerdictCounts(supported=6, refuted=2, unverifiable=1),
            "Checked 9 claims: 6 supported, 2 refuted, 1 unverifiable.",
        ),
        (VerdictCounts(refuted=1), "Checked 1 claim: 0 supported, 1 refuted, 0 unverifiable."),
        (VerdictCounts(), "Checked 0 claims: 0 supported, 0 refuted, 0 unverifiable."),
    ],
)
def test_count_sentence(counts: VerdictCounts, sentence: str) -> None:
    # covers: AC-3 (digits, zeros, singular noun)
    assert count_sentence(counts) == sentence


async def test_happy_path_builds_an_llm_report() -> None:
    # covers: AC-3, AC-4, AC-9
    report, fake = await run([synth(f"  {GOOD}\n")])

    assert report.summary == f"{SENTENCE} {GOOD}"
    assert (report.commentary, report.source, report.attempts) == (GOOD, "llm", 1)
    assert (report.prompt_id, report.model, report.tokens_in, report.tokens_out) == (PROMPT, "snap-s", 40, 12)
    assert report.raw_response == SynthAnswer(commentary=f"  {GOOD}\n").model_dump_json()
    assert report.article_id == AID
    assert report.totals == VerdictCounts(supported=1, refuted=1)

    (call,) = fake.calls
    s = make().synth
    assert (call.schema, call.model, call.reasoning_effort, call.max_output_tokens) == (
        SynthAnswer,
        s.model,
        s.effort,
        s.max_output_tokens,
    )
    assert (call.temperature, call.seed) == (None, None)


async def test_prompt_holds_normalized_article_and_minimal_verdicts() -> None:
    # covers: AC-4 (article text LF normalized and stripped; verdicts_json keys and order; no problems block)
    _, fake = await run([synth(GOOD)])
    (message,) = fake.calls[0].messages
    assert message.role == "user"
    content = message.content
    assert "<article>\nMarie Curie was born in Warsaw in 1867.\nShe won" in content
    assert "\r" not in content
    rows = json.loads(content.split("<verdicts>\n", 1)[1].split("\n</verdicts>", 1)[0])
    assert rows == [
        {"idx": 0, "claim": "Marie Curie was born in Warsaw in 1867.", "verdict": "refuted", "confidence": "high"},
        {
            "idx": 1,
            "claim": "Marie Curie won the Nobel Prize in Physics in 1903.",
            "verdict": "supported",
            "confidence": "high",
        },
    ]
    assert "rejected" not in content


async def test_a_count_gets_one_retry_with_the_problems_fed_back() -> None:
    # covers: AC-6, AC-7
    report, fake = await run([synth(COUNT, tokens_in=40, tokens_out=12), synth(GOOD, tokens_in=50, tokens_out=8)])

    assert report.attempts == 2
    assert (report.tokens_in, report.tokens_out) == (90, 20)
    assert report.commentary == GOOD
    retry = fake.calls[1].messages[0].content
    assert "Your previous answer was rejected for these reasons:\n- commentary states a claim count\n" in retry
    assert retry.endswith("Write it again and follow every rule.")


async def test_two_check_failures_raise_summary_check_error() -> None:
    # covers: AC-7 (exactly two failures, counts only in the message)
    with pytest.raises(SummaryCheckError) as caught:
        await run([synth(INVENTED), synth(f" {INVENTED} ")])

    assert caught.value.attempts == [
        SynthAttemptFailure(commentary=INVENTED, error_type=None, problems=("1868 is not in any claim",)),
        SynthAttemptFailure(commentary=INVENTED, error_type=None, problems=("1868 is not in any claim",)),
    ]
    assert str(caught.value) == "summary rejected twice: 2 check failures, 0 bad outputs"
    assert "1868" not in str(caught.value)


async def test_bad_output_then_check_failure_is_a_mixed_double_failure() -> None:
    # covers: AC-7 (bad output retries with identical messages, and shares the one retry)
    extraction, verification = results(("refuted", "supported"))
    fake = FakeLLMClient({PROMPT: [LLMBadOutput("junk"), synth(INVENTED)]})
    with pytest.raises(SummaryCheckError) as caught:
        await synthesize_report(TEXT, extraction, verification, client=fake, settings=make())

    assert [(a.error_type, a.problems) for a in caught.value.attempts] == [
        ("LLMBadOutput", ()),
        (None, ("1868 is not in any claim",)),
    ]
    assert caught.value.attempts[0].commentary is None
    assert str(caught.value) == "summary rejected twice: 1 check failure, 1 bad output"
    assert fake.calls[0].messages == fake.calls[1].messages


async def test_bad_output_then_pass_counts_zero_tokens_for_the_bad_attempt() -> None:
    # covers: AC-9 (a LLMBadOutput attempt counts 0 tokens)
    report, _ = await run([LLMBadOutput("junk"), synth(GOOD)])
    assert (report.attempts, report.tokens_in, report.tokens_out) == (2, 40, 12)


async def test_empty_commentary_is_rejected() -> None:
    with pytest.raises(SummaryCheckError) as caught:
        await run([synth("  "), synth("")])
    assert [a.problems for a in caught.value.attempts] == [("commentary is empty",)] * 2


@pytest.mark.parametrize(
    "error",
    [
        LLMTimeout("t"),
        LLMIncomplete("cap"),
        LLMRequestError("bad key"),
        LLMRateLimited("slow down"),
        LLMServerError("500"),
        LLMRefused("no"),
    ],
    ids=lambda e: type(e).__name__,
)
@pytest.mark.parametrize("on_retry", [False, True], ids=["first_attempt", "retry"])
async def test_other_llm_errors_propagate_unchanged_without_a_retry_in_code(error: LLMError, on_retry: bool) -> None:
    # covers: AC-8 (the same exception object, no extra call after it)
    extraction, verification = results(("refuted", "supported"))
    outcomes: list[Outcome] = [synth(COUNT), error] if on_retry else [error]
    fake = FakeLLMClient({PROMPT: outcomes})

    with pytest.raises(type(error)) as caught:
        await synthesize_report(TEXT, extraction, verification, client=fake, settings=make())

    assert caught.value is error
    assert len(fake.calls) == (2 if on_retry else 1)


async def test_zero_claims_is_the_template_with_no_call() -> None:
    # covers: AC-2
    report, fake = await run([], verdicts=())
    assert fake.calls == []
    assert report.summary == NO_CLAIMS_SUMMARY
    assert (report.source, report.attempts, report.commentary, report.prompt_id, report.model) == (
        "template",
        0,
        None,
        None,
        None,
    )
    assert (report.tokens_in, report.tokens_out, report.latency_ms, report.raw_response) == (0, 0, 0, None)


async def test_preconditions_raise_before_any_call() -> None:
    # covers: AC-1
    fake = FakeLLMClient({PROMPT: [synth(GOOD)]})
    settings = make()
    extraction, verification = results(("refuted", "supported"))

    other = verification.model_copy(update={"article_id": "b" * 64})
    fewer = extraction.model_copy(update={"claims": extraction.claims[:1]})
    with pytest.raises(ValueError, match="different articles"):
        await synthesize_report(TEXT, extraction, other, client=fake, settings=settings)
    with pytest.raises(ValueError, match="article_text"):
        await synthesize_report(TEXT + " more", extraction, verification, client=fake, settings=settings)
    with pytest.raises(ValueError, match="exactly the extracted claims"):
        await synthesize_report(TEXT, fewer, verification, client=fake, settings=settings)
    failed_extraction, failed_verification = results(("refuted", None))
    with pytest.raises(ValueError, match="failed claims"):
        await synthesize_report(TEXT, failed_extraction, failed_verification, client=fake, settings=settings)
    assert fake.calls == []


async def test_missing_prompt_raises_prompt_error_with_no_call() -> None:
    # covers: AC-4 (render before the call)
    extraction, verification = results(("supported",))
    fake = FakeLLMClient({})
    settings = make(synth={"prompt": "v99"})
    with pytest.raises(PromptError):
        await synthesize_report(TEXT, extraction, verification, client=fake, settings=settings)
    assert fake.calls == []


def _llm_report(**overrides: Any) -> dict[str, Any]:
    totals = VerdictCounts(supported=1)
    fields: dict[str, Any] = {
        "article_id": AID,
        "summary": f"{count_sentence(totals)} Fine.",
        "commentary": "Fine.",
        "source": "llm",
        "totals": totals,
        "prompt_id": PROMPT,
        "model": "snap-s",
        "attempts": 1,
        "raw_response": "{}",
    }
    return fields | overrides


@pytest.mark.parametrize(
    "overrides",
    [
        {"totals": VerdictCounts(supported=1, failed=1)},
        {"summary": "Checked 1 claims: wrong. Fine."},
        {"commentary": None},
        {"model": None},
        {"attempts": 0},
        {"source": "template"},
        {"totals": VerdictCounts(), "summary": NO_CLAIMS_SUMMARY},
    ],
)
def test_report_validator_rejects_inconsistent_llm_reports(overrides: dict[str, Any]) -> None:
    # covers: AC-9 (Report validators enforce the data model rules)
    Report.model_validate(_llm_report())
    with pytest.raises(ValidationError):
        Report.model_validate(_llm_report(**overrides))


def test_template_report_must_carry_no_provenance() -> None:
    base = {
        "article_id": AID,
        "summary": NO_CLAIMS_SUMMARY,
        "source": "template",
        "totals": VerdictCounts(),
        "attempts": 0,
    }
    Report.model_validate(base)
    for extra in ({"prompt_id": PROMPT}, {"tokens_in": 1}, {"attempts": 1}, {"commentary": "x"}):
        with pytest.raises(ValidationError):
            Report.model_validate(base | extra)


def test_synth_answer_schema_carries_the_commentary_description() -> None:
    # covers: AC-10
    schema = SynthAnswer.model_json_schema()
    assert schema["properties"]["commentary"]["description"] == (
        "1 to 3 sentences on the most significant refuted or unverifiable claims. No counts, no preamble."
    )


async def test_logs_carry_counts_and_types_never_text() -> None:
    # covers: AC-15
    with capture_logs() as logs:
        await run([synth(COUNT), synth(GOOD)])
    events = [e["event"] for e in logs]
    assert events == ["synth.started", "synth.retry", "synth.completed"]
    started, retry, completed = logs
    assert started["claims"] == 2
    assert (retry["reason"], retry["problem_count"]) == ("check_failed", 2)
    assert (completed["source"], completed["attempts"], completed["tokens_in"]) == ("llm", 2, 80)
    dumped = repr(logs)
    assert all(text not in dumped for text in (COUNT, GOOD, "Marie Curie"))


async def test_failure_logs() -> None:
    with capture_logs() as logs, pytest.raises(SummaryCheckError):
        await run([LLMBadOutput("junk"), synth(INVENTED)])
    assert [(e["event"], e["log_level"]) for e in logs][-1] == ("synth.check_failed", "warning")
    assert logs[1]["reason"] == "bad_output"

    with capture_logs() as logs, pytest.raises(LLMTimeout):
        await run([LLMTimeout("slow")])
    (failed,) = [e for e in logs if e["event"] == "synth.failed"]
    assert (failed["error_type"], failed["attempt"], failed["log_level"]) == ("LLMTimeout", 1, "error")

    with capture_logs() as logs:
        await run([], verdicts=())
    assert [e["event"] for e in logs] == ["synth.template"]


async def test_check_failure_then_bad_output_keeps_both_failures_in_order() -> None:
    # covers: AC-7 (either kind of rejection can come second; the retry still carries attempt 1's problems)
    extraction, verification = results(("refuted", "supported"))
    fake = FakeLLMClient({PROMPT: [synth(INVENTED), LLMBadOutput("junk")]})

    with pytest.raises(SummaryCheckError) as caught:
        await synthesize_report(TEXT, extraction, verification, client=fake, settings=make())

    assert [(a.error_type, a.problems) for a in caught.value.attempts] == [
        (None, ("1868 is not in any claim",)),
        ("LLMBadOutput", ()),
    ]
    assert "- 1868 is not in any claim\n" in fake.calls[1].messages[0].content


async def test_two_bad_outputs_raise_with_no_problems_and_identical_messages() -> None:
    # covers: AC-7
    extraction, verification = results(("refuted", "supported"))
    fake = FakeLLMClient({PROMPT: [LLMBadOutput("a"), LLMBadOutput("b")]})

    with pytest.raises(SummaryCheckError) as caught:
        await synthesize_report(TEXT, extraction, verification, client=fake, settings=make())

    assert str(caught.value) == "summary rejected twice: 0 check failures, 2 bad outputs"
    assert all(a == SynthAttemptFailure(None, "LLMBadOutput", ()) for a in caught.value.attempts)
    assert fake.calls[0].messages == fake.calls[1].messages


async def test_a_passing_retry_takes_provenance_from_the_second_attempt() -> None:
    # covers: AC-9 (model and raw_response from the passing attempt, tokens summed)
    report, _ = await run(
        [synth(INVENTED, model="snap-a", tokens_in=7, tokens_out=3), synth(GOOD, model="snap-b", tokens_in=11)]
    )
    assert (report.model, report.attempts) == ("snap-b", 2)
    assert report.raw_response == SynthAnswer(commentary=GOOD).model_dump_json()
    assert (report.tokens_in, report.tokens_out) == (18, 15)


async def test_latency_spans_every_attempt() -> None:
    # covers: AC-9 (perf_counter wall time from the first call's start to the last call's end)
    extraction, verification = results(("refuted", "supported"))
    fake = FakeLLMClient({PROMPT: [synth(COUNT), synth(GOOD)]}, delay_s=0.03)

    report = await synthesize_report(TEXT, extraction, verification, client=fake, settings=make())

    assert report.latency_ms >= 60


async def test_commentary_may_quote_numbers_from_supported_claims_too() -> None:
    # covers: AC-6 (allowed numbers come from every claim, not only refuted ones)
    report, fake = await run([synth("The 1903 prize held up, so only the 1867 birth year was wrong.")])
    assert report.attempts == 1
    assert len(fake.calls) == 1


async def test_a_single_claim_uses_the_singular_noun() -> None:
    # covers: AC-3
    report, _ = await run([synth(GOOD)], verdicts=("refuted",))
    assert report.summary.startswith("Checked 1 claim: 0 supported, 1 refuted, 0 unverifiable. ")


async def test_unlocked_prompt_is_refused_unless_settings_allow_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-4 (rendering passes settings.allow_unlocked_prompts through)
    no_lock: dict[str, str] = {}
    monkeypatch.setattr(registry, "load_lock", lambda: no_lock)
    extraction, verification = results(("supported",))
    fake = FakeLLMClient({PROMPT: [synth("The checked claims held up.")]})

    with pytest.raises(PromptError, match="no lock entry"):
        await synthesize_report(
            TEXT, extraction, verification, client=fake, settings=make(allow_unlocked_prompts=False)
        )
    assert fake.calls == []


def test_synth_prompt_is_locked_and_renders_without_allow_unlocked() -> None:
    # covers: AC-10
    assert "synth@v1" in registry.load_lock()
    (message,) = registry.render("synth@v1", article_text="A.", verdicts_json="[]", problems=[])
    assert message.content.startswith("You are a fact-checking editor writing a summary of findings.")
    assert message.content.endswith("<verdicts>\n[]\n</verdicts>")


async def test_retry_failure_logs_attempt_2_and_failures_log_no_text() -> None:
    # covers: AC-15
    with capture_logs() as logs, pytest.raises(LLMTimeout):
        await run([synth(INVENTED), LLMTimeout("secret detail")])
    (failed,) = [e for e in logs if e["event"] == "synth.failed"]
    assert failed["attempt"] == 2

    with capture_logs() as logs, pytest.raises(SummaryCheckError):
        await run([synth(INVENTED), synth(INVENTED)])
    dumped = repr(logs)
    assert all(text not in dumped for text in (INVENTED, "1868", "Marie Curie", "secret detail"))
