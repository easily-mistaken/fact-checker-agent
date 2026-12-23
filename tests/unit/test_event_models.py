"""The event models (spec 0014, AC-4): the validators, the discriminated union, and the reductions from domain types."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from factcheck.models import (
    ArticleEvent,
    ClaimsExtracted,
    ClaimTallied,
    EventData,
    EventVote,
    ReportSaved,
    StatusChanged,
    VerdictCounts,
    Vote,
)

AT = datetime(2026, 12, 23, tzinfo=UTC)
AID = "a" * 64


def ok(sample_idx: int) -> Vote:
    return Vote(
        claim_id="c",
        sample_idx=sample_idx,
        status="ok",
        verdict="supported",
        self_confidence=0.9,
        reasoning="r",
        prompt_id="verify@v1",
        model="snap",
        tokens_in=5,
        tokens_out=2,
        latency_ms=10,
        raw_response="{}",
    )


def test_a_failed_status_needs_both_error_fields() -> None:
    StatusChanged(status="failed", attempts=1, available_at=AT, error_type="Boom", error="bad")
    with pytest.raises(ValidationError, match="needs error_type and error"):
        StatusChanged(status="failed", attempts=1, available_at=AT, error_type="Boom")


@pytest.mark.parametrize("fields", [{"error_type": "Boom"}, {"error": "bad"}])
def test_only_a_failed_status_has_error_fields(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="only a failed status"):
        StatusChanged(status="queued", attempts=0, available_at=AT, **fields)


def test_event_vote_keeps_only_the_public_vote_fields() -> None:
    vote = EventVote.of(ok(0))
    assert set(vote.model_dump()) == {
        "sample_idx",
        "status",
        "verdict",
        "self_confidence",
        "reasoning",
        "error_type",
        "model",
        "prompt_id",
    }


def tally_fields(**changes: Any) -> dict[str, Any]:
    votes = [EventVote.of(ok(i)) for i in range(3)]
    base: dict[str, Any] = {
        "claim": {"id": "c", "article_id": AID, "idx": 0, "text": "t", "quote": "q"},
        "status": "verified",
        "verdict": "supported",
        "agreement": 1.0,
        "confidence": "high",
        "justification": "j",
        "counts": VerdictCounts(supported=3),
        "votes": votes,
    }
    return base | changes


def test_claim_tallied_accepts_a_consistent_tally() -> None:
    ClaimTallied.model_validate(tally_fields())


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"counts": VerdictCounts(supported=2)}, "counts must match"),
        ({"votes": [EventVote.of(ok(1)), EventVote.of(ok(0)), EventVote.of(ok(2))]}, "ascending"),
        ({"verdict": None}, "verified claim needs"),
        ({"status": "failed"}, "failed claim has no"),
    ],
)
def test_claim_tallied_refuses_an_inconsistent_tally(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ClaimTallied.model_validate(tally_fields(**changes))


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        ({"kind": "status", "status": "queued", "attempts": 0, "available_at": AT.isoformat()}, StatusChanged),
        (
            {"kind": "extraction", "flags": [], "duplicates_dropped": 0, "invalid_dropped": 0, "claims": []},
            ClaimsExtracted,
        ),
        ({"kind": "report", "summary": "s", "commentary": None, "source": "template", "totals": {}}, ReportSaved),
    ],
)
def test_event_data_picks_its_type_by_kind(data: dict[str, Any], kind: type) -> None:
    assert isinstance(TypeAdapter[EventData](EventData).validate_python(data), kind)


def test_event_data_refuses_an_unknown_kind() -> None:
    with pytest.raises(ValidationError):
        ArticleEvent.model_validate({"article_id": AID, "seq": 1, "data": {"kind": "vote"}, "created_at": AT})


def test_an_event_seq_starts_at_1() -> None:
    data = {"kind": "status", "status": "queued", "attempts": 0, "available_at": AT}
    with pytest.raises(ValidationError):
        ArticleEvent.model_validate({"article_id": AID, "seq": 0, "data": data, "created_at": AT})


def test_a_status_event_round_trips_through_json() -> None:
    event = ArticleEvent(
        article_id=AID, seq=3, data=StatusChanged(status="queued", attempts=1, available_at=AT), created_at=AT
    )
    assert ArticleEvent.model_validate_json(event.model_dump_json()) == event
