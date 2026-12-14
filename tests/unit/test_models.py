"""`Claim` span invariants (spec 0002, Key invariants)."""

from typing import Any

import pytest
from pydantic import ValidationError

from factcheck.models import Claim, ExtractionResult

BASE: dict[str, Any] = {"id": "i", "article_id": "a" * 64, "idx": 0, "text": "t", "quote": "q"}


@pytest.mark.parametrize(
    "span",
    [
        {"span_start": 0, "span_end": 3, "span_match": "exact", "span_score": 100.0},
        {"span_start": 4, "span_end": 9, "span_match": "fuzzy", "span_score": 91.5},
        {},
    ],
)
def test_consistent_spans_are_accepted(span: dict[str, Any]) -> None:
    Claim(**BASE, **span)


@pytest.mark.parametrize(
    "span",
    [
        {"span_start": 0, "span_match": "exact", "span_score": 100.0},
        {"span_start": 3, "span_end": 3, "span_match": "exact", "span_score": 100.0},
        {"span_start": -1, "span_end": 3, "span_match": "exact", "span_score": 100.0},
        {"span_start": 0, "span_end": 3, "span_match": "none", "span_score": 100.0},
        {"span_match": "exact"},
        {"span_start": 0, "span_end": 3, "span_match": "exact"},
        {"span_score": 50.0},
    ],
)
def test_inconsistent_spans_are_rejected(span: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Claim(**BASE, **span)


@pytest.mark.parametrize("field", [{"text": ""}, {"quote": ""}, {"article_id": "abc"}, {"idx": -1}])
def test_field_rules(field: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Claim(**{**BASE, **field})


RESULT: dict[str, Any] = {
    "article_id": "b" * 64,
    "claims": [],
    "prompt_id": "extract@v1",
    "model": "snap",
    "tokens_in": 1,
    "tokens_out": 1,
    "latency_ms": 1,
    "raw_response": "{}",
}


def test_extraction_result_defaults_to_no_flags_and_no_drops() -> None:
    r = ExtractionResult(**RESULT)
    assert (r.flags, r.duplicates_dropped, r.invalid_dropped) == ([], 0, 0)


@pytest.mark.parametrize(
    "field",
    [
        {"flags": ["suspicious"]},
        {"duplicates_dropped": -1},
        {"invalid_dropped": -1},
        {"article_id": "B" * 64},
        {"article_id": "b" * 63},
    ],
)
def test_extraction_result_field_rules(field: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ExtractionResult(**{**RESULT, **field})


def test_extraction_result_round_trips_through_json() -> None:
    claim = Claim(**BASE, span_start=0, span_end=1, span_match="exact", span_score=100.0)
    r = ExtractionResult.model_validate({**RESULT, "claims": [claim], "flags": ["many_claims"]})
    assert ExtractionResult.model_validate_json(r.model_dump_json()) == r
