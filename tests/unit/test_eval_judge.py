"""The eval judge (spec 0006, AC-4 and AC-5): prompt contents, strict answer checks, and the one retry."""

from pathlib import Path

import pytest
from eval_run_support import CURIE_CLAIMS, JUDGE_TARGETS, extracted_of, judge_answer_for, judge_result, load
from eval_run_support import two_item_root as seeded_two
from evals_support import adversarial_root
from verify_support import make

from factcheck.evals.datasets import Item
from factcheck.evals.judge import JudgeAnswer, JudgeInvalid, JudgeMatch, answer_problems, judge_item
from factcheck.llm.client import LLMBadOutput, LLMTimeout
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome
from factcheck.models import Claim, ExtractionResult


def match(idx: int, keys: list[str] | None = None, trap: int | None = None) -> JudgeMatch:
    return JudgeMatch(extracted_index=idx, expected_keys=keys or [], trap_index=trap)


def problems(*matches: JudgeMatch, extracted: int = 2, traps: int = 1) -> list[str]:
    return answer_problems(JudgeAnswer(matches=list(matches)), extracted=extracted, keys=["a", "b"], traps=traps)


def test_a_valid_answer_has_no_problems() -> None:
    assert problems(match(1, ["a", "b"]), match(0, trap=0)) == []
    assert problems(match(0), match(1)) == []


@pytest.mark.parametrize(
    ("matches", "expected"),
    [
        ((match(0),), "no entry for extracted claims E1"),
        ((match(0), match(1), match(2)), "extracted_index 2 is not between 0 and 1"),
        ((match(0), match(0), match(1)), "more than one entry for extracted claims E0"),
        ((match(0, ["c"]), match(1)), "E0: 'c' is not one of the labelled keys"),
        ((match(0, ["a", "a"]), match(1)), "E0: key 'a' is listed 2 times"),
        ((match(0, trap=1), match(1)), "E0: trap_index 1 is out of range (0 to 0)"),
        ((match(0, trap=-1), match(1)), "E0: trap_index -1 is out of range (0 to 0)"),
        ((match(0, ["a"], trap=0), match(1)), "E0: has both expected_keys and trap_index; set one or neither"),
    ],
)
def test_each_invalidity_rule(matches: tuple[JudgeMatch, ...], expected: str) -> None:
    assert problems(*matches) == [expected]


def test_a_trap_index_with_no_traps_is_out_of_range() -> None:
    assert problems(match(0, trap=0), match(1), traps=0) == [
        "E0: trap_index 0 is out of range (this item has no traps)"
    ]


def extraction_of(item: Item, pairs: list[tuple[str, str]]) -> ExtractionResult:
    claims = [Claim(id=f"c{i}", article_id=item.article_id, idx=i, text=t, quote=q) for i, (t, q) in enumerate(pairs)]
    return ExtractionResult(
        article_id=item.article_id,
        claims=claims,
        prompt_id="extract@v1",
        model="m",
        tokens_in=1,
        tokens_out=1,
        latency_ms=1,
        raw_response="{}",
    )


@pytest.fixture
def curie(tmp_path: Path) -> Item:
    return load(seeded_two(tmp_path)).items[0]


async def test_the_prompt_lists_keys_and_claims_but_no_labels(curie: Item) -> None:
    fake = FakeLLMClient({"judge@v1": lambda call: judge_answer_for(call, JUDGE_TARGETS)})
    record = await judge_item(curie, extraction_of(curie, CURIE_CLAIMS), client=fake, settings=make())
    (call,) = fake.calls
    content = call.messages[0].content
    assert (
        "<labelled_claims>\nborn-warsaw: Marie Curie was born in Warsaw.\nborn-year: Marie Curie was born in 1869."
        in (content)
    )
    assert extracted_of(call) == [(i, t) for i, (t, _) in enumerate(CURIE_CLAIMS)]
    assert "<traps>" not in content
    for hidden in ("supported", "refuted", "unverifiable", "1867", "must_mention", "seed"):
        assert hidden not in content.split("<article>")[1]
    assert (call.model, call.reasoning_effort, call.max_output_tokens) == ("gpt-6.2-sol", "low", 4000)
    assert call.schema is JudgeAnswer
    assert record.attempts == 1
    assert record.prompt_id == "judge@v1"
    assert record.model == "judge-snap"
    assert [m.expected_keys for m in record.answer.matches] == [["born-warsaw", "born-year"], ["moved-paris"], ["cat"]]


async def test_traps_are_numbered_from_zero(tmp_path: Path) -> None:
    item = load(adversarial_root(tmp_path), "adversarial").items[0]
    fake = FakeLLMClient({"judge@v1": lambda call: judge_answer_for(call, JUDGE_TARGETS)})
    await judge_item(
        item,
        extraction_of(item, [("Paris is great.", "It is the best city in the world.")]),
        client=fake,
        settings=make(),
    )
    assert "<traps>\nT0: It is the best city in the world.\n</traps>" in fake.calls[0].messages[0].content


def scripted(*outcomes: Outcome) -> FakeLLMClient:
    return FakeLLMClient({"judge@v1": list(outcomes)})


async def test_an_invalid_answer_is_retried_with_the_problems(curie: Item) -> None:
    fake = scripted(
        judge_result([match(0, ["nope"]), match(1), match(2)], tokens_in=50, tokens_out=20),
        judge_result([match(0, ["born-warsaw"]), match(1), match(2)], tokens_in=60, tokens_out=25),
    )
    record = await judge_item(curie, extraction_of(curie, CURIE_CLAIMS), client=fake, settings=make())
    assert record.attempts == 2
    assert (record.tokens_in, record.tokens_out) == (110, 45)
    first, second = fake.calls
    assert len(first.messages) == 1
    assert second.messages[0] == first.messages[0]
    assert len(second.messages) == 2
    assert "- E0: 'nope' is not one of the labelled keys" in second.messages[1].content
    assert record.answer.matches[0].expected_keys == ["born-warsaw"]


async def test_bad_output_is_retried_with_the_error_text(curie: Item) -> None:
    fake = scripted(LLMBadOutput("not JSON"), judge_result([match(0), match(1), match(2)], tokens_in=60))
    record = await judge_item(curie, extraction_of(curie, CURIE_CLAIMS), client=fake, settings=make())
    assert record.attempts == 2
    assert record.tokens_in == 60  # the malformed attempt reported no usage
    assert "not JSON" in fake.calls[1].messages[1].content


async def test_two_invalid_answers_raise_with_the_last_problems(curie: Item) -> None:
    fake = scripted(judge_result([match(0)]), judge_result([match(0), match(1), match(2, trap=0)]))
    with pytest.raises(JudgeInvalid) as caught:
        await judge_item(curie, extraction_of(curie, CURIE_CLAIMS), client=fake, settings=make())
    assert caught.value.problems == ["E2: trap_index 0 is out of range (this item has no traps)"]
    assert "E2: trap_index 0" in str(caught.value)


async def test_other_llm_errors_propagate_without_a_retry(curie: Item) -> None:
    fake = scripted(LLMTimeout("slow"))
    with pytest.raises(LLMTimeout):
        await judge_item(curie, extraction_of(curie, CURIE_CLAIMS), client=fake, settings=make())
    assert len(fake.calls) == 1


async def test_zero_claims_is_a_caller_bug(curie: Item) -> None:
    def never(_call: FakeCall) -> Outcome:
        raise AssertionError("no call expected")

    with pytest.raises(ValueError, match="at least one"):
        await judge_item(curie, extraction_of(curie, []), client=FakeLLMClient({"judge@v1": never}), settings=make())
