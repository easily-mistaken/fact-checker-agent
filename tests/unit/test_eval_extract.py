"""Extraction matching, scores, and the extract step of `run_eval` (spec 0006, AC-4 to AC-8, AC-11, AC-12, AC-20)."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import structlog
from eval_run_support import JUDGE_TARGETS, full_script, judge_answer_for, judge_result, load, two_item_root
from evals_support import ADVERSARIAL_ARTICLE, write_item, write_set
from structlog.testing import LogCapture
from structlog.typing import EventDict
from verify_support import make

from factcheck.config import Settings
from factcheck.evals.datasets import Dataset
from factcheck.evals.harness import plan_for, run_eval
from factcheck.evals.judge import JudgeAnswer, JudgeMatch
from factcheck.evals.scoring import EvalStep, ItemRun, Ratio, extraction_scores, match_claims
from factcheck.evals.store import RunRecord
from factcheck.llm.client import LLMRequestError, LLMTimeout
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome
from factcheck.models import Claim, ExtractionResult

# Pure scoring on hand built matches (AC-6 to AC-8).

LABELS_WITH_OPTIONAL = """\
category = "opinion_as_fact"

[[claims]]
key = "paris-capital"
text = "Paris is the capital of France."
quote = "Paris is the capital of France."
verdict = "supported"

[[claims]]
key = "lyon-rhone"
text = "Lyon lies on the Rhône."
quote = "Lyon lies on the Rhône."
verdict = "supported"

[[claims]]
key = "lyon-city"
text = "Lyon is a city."
quote = "Lyon lies on the Rhône."
verdict = "supported"
tier = "optional"

[[must_not_extract]]
quote = "It is the best city in the world."
kind = "opinion"
"""


@pytest.fixture
def adversarial(tmp_path: Path) -> Dataset:
    write_set(tmp_path, "adversarial")
    write_item(tmp_path, "best-city", set_name="adversarial", article=ADVERSARIAL_ARTICLE, labels=LABELS_WITH_OPTIONAL)
    return load(tmp_path, "adversarial")


def extraction(article_id: str, claims: list[tuple[str, bool]]) -> ExtractionResult:
    """Claims by text; the bool says whether the span was located."""
    built = [
        Claim(
            id=f"c{i}",
            article_id=article_id,
            idx=i,
            text=text,
            quote="q",
            span_start=0 if located else None,
            span_end=1 if located else None,
            span_match="exact" if located else "none",
            span_score=100.0 if located else None,
        )
        for i, (text, located) in enumerate(claims)
    ]
    return ExtractionResult(
        article_id=article_id,
        claims=built,
        prompt_id="extract@v1",
        model="m",
        tokens_in=0,
        tokens_out=0,
        latency_ms=0,
        raw_response="{}",
    )


def answer(*targets: list[str] | int | None) -> JudgeAnswer:
    return JudgeAnswer(
        matches=[
            JudgeMatch(
                extracted_index=i,
                expected_keys=t if isinstance(t, list) else [],
                trap_index=t if isinstance(t, int) else None,
            )
            for i, t in enumerate(targets)
        ]
    )


def test_match_kinds_atomicity_and_optional_hits(adversarial: Dataset) -> None:
    item = adversarial.items[0]
    result = extraction(
        item.article_id,
        [
            ("Paris is the capital of France.", True),
            ("Paris is the best city in the world.", True),
            ("Lyon is a city on the Rhône.", True),
            ("France grows wine.", False),
        ],
    )
    matches = match_claims(item, result, answer(["paris-capital"], 0, ["lyon-rhone", "lyon-city"], None))
    assert [(m.kind, m.atomic, m.trap_index, m.coref_ok) for m in matches] == [
        ("expected", True, None, None),
        ("trap", None, 0, None),
        ("expected", False, None, None),
        ("extra", None, None, None),
    ]
    run = ItemRun(
        item_id=item.id, article_id=item.article_id, category=item.category, extraction=result, matches=matches
    )
    scores = extraction_scores([run], adversarial)
    assert scores.recall == Ratio.of(2, 2)
    assert scores.precision == Ratio.of(2, 4)
    assert scores.trap_rate == Ratio.of(1, 4)
    assert scores.atomicity == Ratio.of(1, 2)
    assert scores.coreference == Ratio.of(0, 0)
    assert scores.coreference.value is None
    assert scores.span_located_rate == Ratio.of(3, 4)
    counts = (scores.extracted, scores.expected, scores.traps, scores.extras, scores.duplicate_matches)
    assert counts == (4, 2, 1, 1, 0)
    assert (scores.required_keys, scores.optional_keys_matched, scores.items) == (2, 1, 1)
    assert list(scores.by_category) == ["opinion_as_fact"]
    assert scores.by_category["opinion_as_fact"].precision == Ratio.of(2, 4)


def test_zero_extracted_claims_count_their_required_keys(adversarial: Dataset) -> None:
    item = adversarial.items[0]
    run = ItemRun(
        item_id=item.id, article_id=item.article_id, category=item.category, extraction=extraction(item.article_id, [])
    )
    scores = extraction_scores([run], adversarial)
    assert scores.recall == Ratio.of(0, 2)
    assert scores.precision.value is None
    assert scores.trap_rate.value is None
    assert scores.atomicity.value is None
    assert scores.span_located_rate.value is None
    assert (scores.items, scores.extracted, scores.required_keys) == (1, 0, 2)


def test_failed_items_are_left_out(adversarial: Dataset) -> None:
    from factcheck.evals.scoring import StepError

    item = adversarial.items[0]
    run = ItemRun(
        item_id=item.id,
        article_id=item.article_id,
        category=item.category,
        extraction=extraction(item.article_id, [("x", True)]),
        extraction_error=StepError(step="judge", error_type="JudgeInvalid", message="bad"),
    )
    scores = extraction_scores([run], adversarial)
    assert (scores.items, scores.required_keys, scores.extracted) == (0, 0, 0)
    assert scores.by_category == {}


# The extract step end to end with a fake client (AC-4, AC-9, AC-11, AC-12).

START = datetime(2026, 12, 16, 14, 5, 12, tzinfo=UTC)


async def run(
    dataset: Dataset, fake: FakeLLMClient, *, steps: list[EvalStep] | None = None, settings: Settings | None = None
) -> RunRecord:
    return await run_eval(
        dataset,
        run_id="r1",
        started_at=START,
        steps=["extract", "verify"] if steps is None else steps,
        item_ids=None,
        client=fake,
        settings=settings or make(),
    )


def test_plan_counts_extract_and_judge_once_per_item(tmp_path: Path) -> None:
    plan = plan_for(load(two_item_root(tmp_path)), ["extract", "verify"], None, 3)
    assert (plan.items, plan.extract, plan.judge, plan.verify, plan.total) == (2, 2, 2, 21, 25)


async def test_extract_and_verify_score_together(tmp_path: Path) -> None:
    fake = FakeLLMClient(full_script())
    record = await run(load(two_item_root(tmp_path)), fake)
    assert record.complete
    e = record.extraction
    assert e is not None
    # curie: compound (2 keys), a failed must_mention, the cat. newton: a duplicate, an extra with no span, bees missed.
    assert e.recall == Ratio.of(6, 7)
    assert e.precision == Ratio.of(6, 7)
    assert e.trap_rate == Ratio.of(0, 7)
    assert e.atomicity == Ratio.of(5, 6)
    assert e.coreference == Ratio.of(1, 2)
    assert e.span_located_rate == Ratio.of(6, 7)
    assert (e.extracted, e.expected, e.extras, e.duplicate_matches, e.required_keys, e.items) == (7, 6, 1, 1, 7, 2)
    assert e.by_category == {}
    assert record.verification is not None
    assert record.verification.accuracy == Ratio.of(7, 7)
    assert record.prompts == {"extract": "extract@v1", "judge": "judge@v1", "verify": "verify@v1"}
    assert record.models == {"extract": "gpt-6.2-sol", "judge": "gpt-6.2-sol", "verify": "gpt-6-luna"}
    assert record.settings["extract"] == {
        "effort": "low",
        "max_output_tokens": 8000,
        "fuzzy_min_score": 90.0,
        "fuzzy_min_quote_chars": 20,
    }
    assert record.settings["judge"] == {"effort": "low", "max_output_tokens": 4000}
    curie = record.items[0]
    assert curie.judge is not None
    assert curie.judge.attempts == 1
    assert [m.kind for m in curie.matches] == ["expected", "expected", "expected"]
    # tokens: 2 extracts (100/40), 2 judges (50/20), 21 votes (30/7)
    assert (record.tokens_in, record.tokens_out) == (2 * 100 + 2 * 50 + 21 * 30, 2 * 40 + 2 * 20 + 21 * 7)


async def test_extract_step_alone_makes_no_verify_call(tmp_path: Path) -> None:
    fake = FakeLLMClient(full_script())
    record = await run(load(two_item_root(tmp_path)), fake, steps=["extract"])
    assert {c.prompt_id for c in fake.calls} == {"extract@v1", "judge@v1"}
    assert record.verification is None
    assert record.k is None
    assert "verify" not in record.prompts


async def test_zero_claims_skip_the_judge_and_count_as_unmatched(tmp_path: Path) -> None:
    fake = FakeLLMClient(full_script(extract={"Isaac Newton": []}))
    record = await run(load(two_item_root(tmp_path)), fake, steps=["extract"])
    assert len([c for c in fake.calls if c.prompt_id == "judge@v1"]) == 1
    newton = record.items[1]
    assert newton.judge is None
    assert newton.matches == []
    assert newton.extract_completed
    e = record.extraction
    assert e is not None
    assert e.recall == Ratio.of(4, 7)
    assert e.items == 2


async def test_an_extraction_failure_leaves_verify_running(tmp_path: Path) -> None:
    fake = FakeLLMClient(full_script(extract={"Isaac Newton": LLMTimeout("slow")}))
    record = await run(load(two_item_root(tmp_path)), fake)
    assert not record.complete
    newton = record.items[1]
    assert newton.extraction is None
    assert newton.extraction_error is not None
    assert (newton.extraction_error.step, newton.extraction_error.error_type) == ("extract", "LLMTimeout")
    assert newton.verify_completed
    assert record.extraction is not None
    assert record.extraction.items == 1
    assert record.verification is not None
    assert record.verification.items == 2


async def test_two_bad_judge_answers_fail_only_that_items_extract_step(tmp_path: Path) -> None:
    def bad(_call: FakeCall) -> Outcome:
        return judge_result([JudgeMatch(extracted_index=0, expected_keys=["nope"], trap_index=None)])

    fake = FakeLLMClient(full_script(judge={"Isaac Newton": bad}))
    record = await run(load(two_item_root(tmp_path)), fake)
    newton = record.items[1]
    assert newton.extraction is not None  # kept, though the step failed
    assert newton.extraction_error is not None
    assert newton.extraction_error.step == "judge"
    assert newton.extraction_error.error_type == "JudgeInvalid"
    assert "'nope' is not one of the labelled keys" in newton.extraction_error.message
    assert len([c for c in fake.calls if c.prompt_id == "judge@v1"]) == 3
    assert not record.complete


async def test_a_judge_request_error_aborts_at_the_judge(tmp_path: Path) -> None:
    def rejected(_call: FakeCall) -> Outcome:
        return LLMRequestError("unknown model")

    fake = FakeLLMClient(full_script(judge={"Isaac Newton": rejected}))
    record = await run(load(two_item_root(tmp_path)), fake, steps=["extract"])
    assert record.aborted is not None
    assert (record.aborted.step, record.aborted.error_type) == ("judge", "LLMRequestError")
    assert "newton" not in [i.item_id for i in record.items]


async def test_adversarial_scores_split_by_category(tmp_path: Path) -> None:
    from evals_support import adversarial_root

    fake = FakeLLMClient(full_script())
    record = await run(load(adversarial_root(tmp_path), "adversarial"), fake, steps=["extract"])
    e = record.extraction
    assert e is not None
    assert e.trap_rate == Ratio.of(1, 3)
    assert e.by_category["opinion_as_fact"].trap_rate == Ratio.of(1, 3)
    assert record.items[0].matches[1].trap_index == 0


# Failures other than LLM errors are item step failures too (AC-11).


async def test_an_article_over_the_limit_fails_only_its_extract_step(tmp_path: Path) -> None:
    # covers: AC-11 (ArticleInputError from extract_claims)
    dataset = load(two_item_root(tmp_path))
    curie, newton = dataset.items
    assert len(newton.article_text) < len(curie.article_text)
    settings = make(extract={"max_article_chars": len(curie.article_text) - 1})
    fake = FakeLLMClient(full_script())
    record = await run(dataset, fake, settings=settings)
    failed = record.items[0]
    assert failed.extraction_error is not None
    assert (failed.extraction_error.step, failed.extraction_error.error_type) == ("extract", "ArticleInputError")
    assert failed.verify_completed
    assert not any("Marie Curie" in c.messages[0].content for c in fake.calls if c.prompt_id == "extract@v1")
    assert record.items[1].extract_completed
    assert record.extraction is not None
    assert record.extraction.items == 1
    assert not record.complete
    assert record.aborted is None


async def test_a_judge_prompt_that_cannot_render_fails_the_extract_step(tmp_path: Path) -> None:
    # covers: AC-11 (PromptError from rendering)
    fake = FakeLLMClient(full_script())
    record = await run(load(two_item_root(tmp_path)), fake, steps=["extract"], settings=make(judge={"prompt": "v99"}))
    assert record.aborted is None
    for item in record.items:
        assert item.extraction is not None
        assert item.extraction_error is not None
        # error_type is the class name: UnknownPrompt, a PromptError
        assert (item.extraction_error.step, item.extraction_error.error_type) == ("judge", "UnknownPrompt")
        assert "judge@v99" in item.extraction_error.message
    assert all(c.prompt_id == "extract@v1" for c in fake.calls)
    assert record.extraction is None
    assert not record.complete


# Log events (AC-20).


@pytest.fixture
def logs() -> Iterator[LogCapture]:
    """Capture structlog events with the bound context vars merged in, then restore the config."""
    capture = LogCapture()
    saved = structlog.get_config()
    structlog.configure(processors=[structlog.contextvars.merge_contextvars, capture])
    try:
        yield capture
    finally:
        structlog.configure(**saved)


def events(capture: LogCapture, name: str) -> list[EventDict]:
    return [e for e in capture.entries if e["event"] == name]


async def test_a_run_logs_its_start_failures_retries_and_finish(tmp_path: Path, logs: LogCapture) -> None:
    # covers: AC-20
    calls = {"n": 0}

    def unknown_key_once(call: FakeCall) -> Outcome:
        calls["n"] += 1
        if calls["n"] == 1:
            return judge_result([JudgeMatch(extracted_index=0, expected_keys=["nope"], trap_index=None)])
        return judge_answer_for(call, JUDGE_TARGETS)

    fake = FakeLLMClient(
        full_script(extract={"Isaac Newton": LLMTimeout("slow")}, judge={"Marie Curie": unknown_key_once})
    )
    record = await run(load(two_item_root(tmp_path)), fake)

    (started,) = events(logs, "evals.run_started")
    plan = (started["items"], started["extract_calls"], started["judge_calls"], started["verify_calls"])
    assert plan == (2, 2, 2, 21)
    assert started["run_id"] == "r1"
    (retry,) = events(logs, "evals.judge_retry")
    assert retry["run_id"] == "r1"
    assert retry["article_id"] == record.items[0].article_id
    assert retry["prompt_id"] == "judge@v1"
    assert retry["model"] == "gpt-6.2-sol"
    (failed,) = events(logs, "evals.item_step_failed")
    assert (failed["step"], failed["error_type"]) == ("extract", "LLMTimeout")
    assert failed["article_id"] == record.items[1].article_id
    (finished,) = events(logs, "evals.run_finished")
    assert finished["complete"] is False
    assert (finished["tokens_in"], finished["tokens_out"]) == (record.tokens_in, record.tokens_out)
    assert "latency_ms" in finished
    assert events(logs, "evals.run_aborted") == []


async def test_an_abort_is_logged_with_its_step(tmp_path: Path, logs: LogCapture) -> None:
    # covers: AC-20, AC-12
    fake = FakeLLMClient(full_script(extract={"Isaac Newton": LLMRequestError("bad key")}))
    record = await run(load(two_item_root(tmp_path)), fake, steps=["extract"])
    assert record.aborted is not None
    (aborted,) = events(logs, "evals.run_aborted")
    assert (aborted["step"], aborted["error_type"], aborted["run_id"]) == ("extract", "LLMRequestError", "r1")
    assert len(events(logs, "evals.run_finished")) == 1
