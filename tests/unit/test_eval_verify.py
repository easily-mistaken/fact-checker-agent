"""The verify step of `run_eval` and its scores (spec 0006, AC-9 to AC-12)."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from eval_run_support import GOLD, load, two_item_root, verdict_result, verify_responder
from verify_support import claim_text_of, make

from factcheck.evals.harness import gold_claims, plan_for, run_eval
from factcheck.evals.scoring import Ratio
from factcheck.evals.store import RunRecord
from factcheck.llm.client import LLMRequestError, LLMServerError, LLMTimeout
from factcheck.llm.fake import FakeCall, FakeLLMClient, Outcome
from factcheck.models import Claim, LLMVerdict, VerificationResult

START = datetime(2026, 12, 16, 14, 5, 12, tzinfo=UTC)


async def run(root: Path, fake: FakeLLMClient, *, item_ids: set[str] | None = None) -> RunRecord:
    return await run_eval(
        load(root),
        run_id="r1",
        started_at=START,
        steps=["verify"],
        item_ids=item_ids,
        client=fake,
        settings=make(),
    )


def cycle(*verdicts: LLMVerdict) -> Callable[[FakeCall], Outcome]:
    """A rule that answers the i-th vote of its claim with `verdicts[i]` (vote order does not matter to a tally)."""
    seen = [0]

    def rule(_call: FakeCall) -> Outcome:
        verdict = verdicts[seen[0] % len(verdicts)]
        seen[0] += 1
        return verdict_result(verdict)

    return rule


def test_gold_claims_carry_the_label_key_text_and_span(tmp_path: Path) -> None:
    item = load(two_item_root(tmp_path)).items[0]
    claims = gold_claims(item)
    assert [c.id for c in claims] == ["born-warsaw", "born-year", "moved-paris", "cat"]
    assert [c.idx for c in claims] == [0, 1, 2, 3]
    first = claims[0]
    assert item.article_text[first.span_start or 0 : first.span_end] == first.quote
    assert (first.span_match, first.span_score, first.article_id) == ("exact", 100.0, item.article_id)


def test_plan_counts_verify_calls_as_claims_times_k(tmp_path: Path) -> None:
    dataset = load(two_item_root(tmp_path))
    plan = plan_for(dataset, ["verify"], None, 3)
    assert (plan.items, plan.extract, plan.judge, plan.verify, plan.total) == (2, 0, 0, 21, 21)
    assert plan_for(dataset, ["verify"], {"newton"}, 5).verify == 15


async def test_a_perfect_verifier_scores_one(tmp_path: Path) -> None:
    fake = FakeLLMClient({"verify@v1": verify_responder()})
    record = await run(two_item_root(tmp_path), fake)
    assert len(fake.calls) == 21
    assert {claim_text_of(c) for c in fake.calls} == {t for t in GOLD if "Paris is" not in t and "Lyon" not in t}
    assert record.complete
    assert not record.filtered
    assert record.aborted is None
    v = record.verification
    assert v is not None
    assert v.accuracy == Ratio.of(7, 7)
    assert (v.items, v.claims, v.verified, v.failed, v.k) == (2, 7, 7, 0, 3)
    assert v.labelled_unverifiable_rate == Ratio.of(2, 7)
    assert v.mean_agreement == 1.0
    assert [i.item_id for i in record.items] == ["curie", "newton"]
    assert record.items[0].verification is not None
    assert [cv.claim_id for cv in record.items[0].verification.verdicts] == [
        "born-warsaw",
        "born-year",
        "moved-paris",
        "cat",
    ]
    assert record.prompts == {"verify": "verify@v1"}
    assert record.models == {"verify": "gpt-6-luna"}
    assert record.k == 3
    assert record.steps == ["verify"]
    assert record.settings == {"verify": {"effort": "none", "max_output_tokens": 1000}}
    assert (record.tokens_in, record.tokens_out) == (21 * 30, 21 * 7)


async def test_confusion_levels_failed_claims_and_seed_kinds(tmp_path: Path) -> None:
    fake = FakeLLMClient(
        {
            "verify@v1": verify_responder(
                {
                    "Marie Curie was born in 1869.": "SUPPORTED",  # seeded date, missed
                    "Odile Marchand owned a grey cat.": cycle("UNVERIFIABLE", "UNVERIFIABLE", "SUPPORTED"),
                    "Isaac Newton was born in Woolsthorpe.": cycle("SUPPORTED", "SUPPORTED", "REFUTED"),
                    "Tobias Wren kept bees.": LLMTimeout("slow"),
                }
            )
        }
    )
    record = await run(two_item_root(tmp_path), fake)
    v = record.verification
    assert v is not None
    # 7 claims: 1 failed (bees), 6 verified, 5 correct (the 1869 seed is wrong).
    assert (v.claims, v.verified, v.failed) == (7, 6, 1)
    assert v.accuracy == Ratio.of(5, 6)
    assert v.failure_rate == Ratio.of(1, 7)
    assert v.unverifiable_rate == Ratio.of(1, 6)
    assert v.confusion == {
        "supported": {"supported": 3, "refuted": 0, "unverifiable": 0, "failed": 0},
        "refuted": {"supported": 1, "refuted": 1, "unverifiable": 0, "failed": 0},
        "unverifiable": {"supported": 0, "refuted": 0, "unverifiable": 1, "failed": 1},
    }
    assert [(lv.level, lv.top, lv.k, lv.accuracy) for lv in v.by_agreement] == [
        ("3/3", 3, 3, Ratio.of(3, 4)),
        ("2/3", 2, 3, Ratio.of(2, 2)),
    ]
    assert v.refuted_by_seed_kind == {"date": Ratio.of(1, 2)}
    assert v.mean_agreement == pytest.approx((4 * 1 + 2 * 2 / 3) / 6)
    # A failed claim is a normal result, not a step failure.
    assert record.complete
    assert all(i.verification_error is None for i in record.items)


async def test_one_item_failing_never_stops_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import factcheck.evals.harness as harness

    real = harness.verify_claims

    async def flaky(article_id: str, claims: Sequence[Claim], **kwargs: Any) -> VerificationResult:
        if claims[0].id == "newton-born":
            raise ValueError("bad claims")
        return await real(article_id, claims, **kwargs)

    monkeypatch.setattr(harness, "verify_claims", flaky)
    fake = FakeLLMClient({"verify@v1": verify_responder()})
    record = await run(two_item_root(tmp_path), fake)
    assert not record.complete
    assert record.aborted is None
    newton = record.items[1]
    assert newton.verification is None
    assert newton.verification_error is not None
    assert (newton.verification_error.step, newton.verification_error.error_type) == ("verify", "ValueError")
    v = record.verification
    assert v is not None
    assert v.items == 1
    assert v.claims == 4


async def test_request_error_aborts_the_run(tmp_path: Path) -> None:
    fake = FakeLLMClient(
        {"verify@v1": verify_responder({"Tobias Wren kept bees.": LLMRequestError("model not found")})}
    )
    record = await run(two_item_root(tmp_path), fake)
    assert record.aborted is not None
    assert (record.aborted.step, record.aborted.error_type, record.aborted.message) == (
        "verify",
        "LLMRequestError",
        "model not found",
    )
    assert not record.complete
    assert "newton" not in [i.item_id for i in record.items]
    if record.items:
        assert record.verification is not None
        assert record.verification.items == len(record.items)
    else:
        assert record.verification is None


async def test_transient_errors_are_failed_votes_not_aborts(tmp_path: Path) -> None:
    fake = FakeLLMClient({"verify@v1": verify_responder({"Tobias Wren kept bees.": LLMServerError("503")})})
    record = await run(two_item_root(tmp_path), fake)
    assert record.aborted is None
    assert record.complete
    assert record.verification is not None
    assert record.verification.failed == 1


async def test_item_filter_runs_only_those_items_and_is_not_complete(tmp_path: Path) -> None:
    fake = FakeLLMClient({"verify@v1": verify_responder()})
    record = await run(two_item_root(tmp_path), fake, item_ids={"newton"})
    assert len(fake.calls) == 9
    assert [i.item_id for i in record.items] == ["newton"]
    assert record.filtered
    assert not record.complete
    assert record.item_filter == ["newton"]
