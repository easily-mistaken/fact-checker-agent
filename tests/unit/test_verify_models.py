"""Validators on the verification models (spec 0003, data model sketch; AC-1, AC-4, AC-12)."""

from typing import Any

import pytest
from pydantic import ValidationError
from verify_support import AID, failed_vote, ok_vote

from factcheck.models import ClaimVerdict, VerdictCounts, VerificationResult, Vote
from factcheck.pipeline.voting import tally


def vote_data(**overrides: Any) -> dict[str, Any]:
    return ok_vote(0, "supported").model_dump() | overrides


@pytest.mark.parametrize(
    "overrides",
    [
        {"error_type": "LLMTimeout"},
        {"verdict": None},
        {"raw_response": None},
        {"self_confidence": 1.5},
        {"attempts": 0},
        {"status": "failed", "error_type": "X", "error": "x"},  # failed but still carries an answer
    ],
)
def test_inconsistent_votes_are_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Vote.model_validate(vote_data(**overrides))


def test_attempts_may_count_every_request_of_a_retried_call() -> None:
    # covers: spec 0011 AC-14 (was 1 or 2; now any positive count)
    assert Vote.model_validate(vote_data(attempts=8)).attempts == 8


def test_failed_vote_needs_an_error_and_zero_tokens() -> None:
    data = failed_vote(0).model_dump()
    with pytest.raises(ValidationError, match="error_type and error"):
        Vote.model_validate(data | {"error": None})
    with pytest.raises(ValidationError, match="0 tokens"):
        Vote.model_validate(data | {"tokens_in": 5})


def test_claim_verdict_rejects_counts_that_disagree_with_votes() -> None:
    good = tally("claim-0", [ok_vote(i, "supported") for i in range(3)], 3)
    with pytest.raises(ValidationError, match="counts must match"):
        ClaimVerdict.model_validate(good.model_dump() | {"counts": VerdictCounts(supported=2, refuted=1).model_dump()})


@pytest.mark.parametrize(
    ("votes", "match"),
    [
        ([ok_vote(1, "supported"), ok_vote(0, "supported")], "ascending sample_idx"),
        ([ok_vote(0, "supported"), ok_vote(0, "supported")], "ascending sample_idx"),
        ([ok_vote(0, "supported"), ok_vote(1, "supported", claim_id="other")], "this claim_id"),
    ],
)
def test_claim_verdict_vote_rules(votes: list[Vote], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        ClaimVerdict(
            claim_id="claim-0",
            status="verified",
            verdict="supported",
            agreement=1.0,
            confidence="high",
            justification="x",
            counts=VerdictCounts.of_votes(votes),
            votes=votes,
        )


def test_claim_verdict_outcome_fields_follow_status() -> None:
    votes = [failed_vote(0)]
    counts = VerdictCounts.of_votes(votes)
    with pytest.raises(ValidationError, match="failed claim has no verdict"):
        ClaimVerdict(claim_id="claim-0", status="failed", verdict="supported", counts=counts, votes=votes)
    with pytest.raises(ValidationError, match="verified claim needs"):
        ClaimVerdict(claim_id="claim-0", status="verified", verdict="supported", counts=counts, votes=votes)


def result_data(**overrides: Any) -> dict[str, Any]:
    verdict = tally("claim-0", [ok_vote(i, "supported") for i in range(3)], 3)
    base: dict[str, Any] = {
        "article_id": AID,
        "verdicts": [verdict.model_dump()],
        "totals": VerdictCounts(supported=1).model_dump(),
        "k": 3,
        "prompt_id": "verify@v1",
        "model": "m",
        "tokens_in": 90,
        "tokens_out": 21,
        "latency_ms": 1,
    }
    return base | overrides


def test_a_consistent_result_round_trips_through_json() -> None:
    result = VerificationResult.model_validate(result_data())
    assert VerificationResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"totals": VerdictCounts(refuted=1).model_dump()}, "totals must match"),
        ({"k": 5}, "exactly k=5"),
        ({"tokens_in": 1}, "token totals"),
        ({"article_id": "nope"}, "pattern"),
    ],
)
def test_inconsistent_results_are_rejected(overrides: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        VerificationResult.model_validate(result_data(**overrides))


def test_counts_helpers() -> None:
    counts = VerdictCounts.of_votes([ok_vote(0, "refuted"), failed_vote(1), ok_vote(2, "refuted")])
    assert (counts.refuted, counts.failed, counts.total, counts.of("refuted")) == (2, 1, 3, 2)
