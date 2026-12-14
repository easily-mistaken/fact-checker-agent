"""`Claim` span invariants (spec 0002, Key invariants)."""

from typing import Any

import pytest
from pydantic import ValidationError

from factcheck.models import Claim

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
