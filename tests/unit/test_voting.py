"""The pure tally rule (spec 0003, AC-2 to AC-5)."""

import pytest
from verify_support import failed_vote, ok_vote

from factcheck.models import Verdict, Vote
from factcheck.pipeline.voting import NO_REASONING, tally


def votes(*spec: Verdict | None) -> list[Vote]:
    """`None` is a failed vote; sample indexes follow the order given."""
    return [failed_vote(i) if v is None else ok_vote(i, v, reasoning=f"reason {i}") for i, v in enumerate(spec)]


def test_unanimous_is_high_with_full_agreement() -> None:
    v = tally("claim-0", votes("supported", "supported", "supported"), 3)
    assert (v.status, v.verdict, v.confidence, v.agreement) == ("verified", "supported", "high", 1.0)
    assert v.justification == "reason 0"
    assert (v.counts.supported, v.counts.total) == (3, 3)


def test_two_to_one_is_medium_with_the_lowest_winning_reasoning() -> None:
    v = tally("claim-0", votes("supported", "refuted", "refuted"), 3)
    assert (v.verdict, v.confidence) == ("refuted", "medium")
    assert v.agreement == pytest.approx(2 / 3)
    assert v.justification == "reason 1"


def test_three_way_split_is_unverifiable_low_with_code_written_text() -> None:
    v = tally("claim-0", votes("supported", "refuted", "unverifiable"), 3)
    assert (v.status, v.verdict, v.confidence) == ("verified", "unverifiable", "low")
    assert v.agreement == pytest.approx(1 / 3)
    assert v.justification == "Votes split: 1 supported, 1 refuted, 1 unverifiable"


def test_majority_still_wins_when_another_vote_failed() -> None:
    v = tally("claim-0", votes("supported", None, "supported"), 3)
    assert (v.status, v.verdict, v.confidence) == ("verified", "supported", "medium")
    assert v.agreement == pytest.approx(2 / 3)
    assert v.counts.failed == 1


@pytest.mark.parametrize(
    "spec",
    [("supported", "refuted", None), ("supported", None, None), (None, None, None)],
)
def test_no_majority_with_a_failure_is_failed_with_null_outcome(spec: tuple[Verdict | None, ...]) -> None:
    v = tally("claim-0", votes(*spec), 3)
    assert v.status == "failed"
    assert (v.verdict, v.agreement, v.confidence, v.justification) == (None, None, None, None)
    assert len(v.votes) == 3


def test_k5_two_two_one_split_is_unverifiable_and_omits_zero_counts() -> None:
    v = tally("claim-0", votes("supported", "supported", "refuted", "refuted", "unverifiable"), 5)
    assert (v.verdict, v.confidence) == ("unverifiable", "low")
    assert v.agreement == pytest.approx(2 / 5)
    assert v.justification == "Votes split: 2 supported, 2 refuted, 1 unverifiable"
    two_way = tally("claim-0", votes("supported", "supported", "refuted", "refuted", "refuted"), 5)
    assert two_way.verdict == "refuted"


def test_split_text_omits_zero_counts() -> None:
    split = tally("claim-0", [ok_vote(0, "supported"), ok_vote(1, "refuted")], 2)
    assert split.justification == "Votes split: 1 supported, 1 refuted"


def test_k5_three_supported_plus_two_failed_is_supported() -> None:
    v = tally("claim-0", votes("supported", None, "supported", None, "supported"), 5)
    assert (v.verdict, v.confidence) == ("supported", "medium")
    assert v.agreement == pytest.approx(3 / 5)


def test_empty_reasoning_falls_through_to_the_next_winning_vote() -> None:
    v = tally(
        "claim-0",
        [ok_vote(0, "supported", reasoning="  "), ok_vote(1, "refuted"), ok_vote(2, "supported", reasoning=" next ")],
        3,
    )
    assert v.justification == "next"


def test_all_empty_winning_reasoning_gives_the_placeholder() -> None:
    v = tally("claim-0", [ok_vote(i, "supported", reasoning="") for i in range(3)], 3)
    assert v.justification == NO_REASONING == "No reasoning given."


def test_votes_are_sorted_by_sample_idx() -> None:
    shuffled = [ok_vote(2, "supported"), ok_vote(0, "supported"), ok_vote(1, "supported")]
    assert [v.sample_idx for v in tally("claim-0", shuffled, 3).votes] == [0, 1, 2]


def test_wrong_vote_count_or_mixed_claims_raise() -> None:
    with pytest.raises(ValueError, match="exactly k=3"):
        tally("claim-0", votes("supported", "supported"), 3)
    with pytest.raises(ValueError, match="belong to claim"):
        tally(
            "claim-0", [ok_vote(0, "supported"), ok_vote(1, "supported", claim_id="other"), ok_vote(2, "supported")], 3
        )


def test_exactly_half_is_not_a_majority_for_even_k() -> None:
    # covers: AC-2 (strict majority: count > k / 2, so 2 of 4 does not win)
    v = tally("claim-0", votes("supported", "supported", "refuted", "refuted"), 4)
    assert (v.verdict, v.confidence) == ("unverifiable", "low")
    assert v.justification == "Votes split: 2 supported, 2 refuted"


def test_single_vote_is_a_unanimous_majority() -> None:
    # covers: AC-2 (k=1 edge)
    v = tally("claim-0", votes("refuted"), 1)
    assert (v.verdict, v.confidence, v.agreement) == ("refuted", "high", 1.0)


def test_single_failed_vote_is_a_failed_claim() -> None:
    # covers: AC-4 (k=1 edge)
    assert tally("claim-0", votes(None), 1).status == "failed"
