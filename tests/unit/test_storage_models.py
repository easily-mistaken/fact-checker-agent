"""Storage domain types: statuses, transitions, Article, ArticleResult, canonical text (spec 0007, AC-6, AC-7)."""

from datetime import UTC, datetime
from itertools import product
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from factcheck.models import (
    ALLOWED_FROM,
    Article,
    ArticleResult,
    ArticleStatus,
    Claim,
    ClaimVerdict,
    ExtractionResult,
    VerdictCounts,
    can_transition,
)
from factcheck.pipeline.extract import article_id_for, canonical_article_text

STATUSES: tuple[ArticleStatus, ...] = get_args(ArticleStatus.__value__)
NOW = datetime(2026, 12, 16, tzinfo=UTC)
AID = "c" * 64

# Every legal move, from the State transitions table in spec 0007.
LEGAL: set[tuple[ArticleStatus, ArticleStatus]] = {
    ("extracting", "queued"),
    ("verifying", "queued"),
    ("synthesising", "queued"),
    ("failed", "queued"),
    ("queued", "extracting"),
    ("queued", "verifying"),
    ("extracting", "verifying"),
    ("queued", "synthesising"),
    ("verifying", "synthesising"),
    ("synthesising", "done"),
    ("extracting", "failed"),
    ("verifying", "failed"),
    ("synthesising", "failed"),
}


def test_statuses_are_the_six_in_the_spec() -> None:
    assert STATUSES == ("queued", "extracting", "verifying", "synthesising", "done", "failed")
    assert set(ALLOWED_FROM) == set(STATUSES)


@pytest.mark.parametrize(("src", "dst"), list(product(STATUSES, STATUSES)))
def test_can_transition_matches_the_table(src: ArticleStatus, dst: ArticleStatus) -> None:
    assert can_transition(src, dst) == ((src, dst) in LEGAL)


def test_done_is_terminal_and_no_status_moves_to_itself() -> None:
    assert not any(can_transition("done", dst) for dst in STATUSES)
    assert not any(can_transition(s, s) for s in STATUSES)


ARTICLE: dict[str, Any] = {
    "id": AID,
    "body": "Body.",
    "status": "queued",
    "k": 3,
    "attempts": 0,
    "created_at": NOW,
    "updated_at": NOW,
}


def test_article_accepts_a_valid_row() -> None:
    a = Article(**ARTICLE)
    assert (a.last_error_type, a.last_error) == (None, None)


@pytest.mark.parametrize(
    "field",
    [
        {"id": "C" * 64},
        {"id": "c" * 63},
        {"body": ""},
        {"status": "running"},
        {"k": 2},
        {"k": 0},
        {"attempts": -1},
        {"status": "failed"},
    ],
)
def test_article_rejects_bad_fields(field: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Article.model_validate({**ARTICLE, **field})


def test_failed_article_with_an_error_type_is_accepted() -> None:
    Article.model_validate({**ARTICLE, "status": "failed", "last_error_type": "LLMTimeout", "last_error": "timed out"})


@pytest.mark.parametrize("field", ["tokens_in", "tokens_out", "latency_ms"])
def test_extraction_usage_is_non_negative(field: str) -> None:
    base: dict[str, Any] = {
        "article_id": AID,
        "claims": [],
        "prompt_id": "extract@v1",
        "model": "snap",
        "tokens_in": 0,
        "tokens_out": 0,
        "latency_ms": 0,
        "raw_response": "{}",
    }
    ExtractionResult(**base)
    with pytest.raises(ValidationError):
        ExtractionResult.model_validate({**base, field: -1})


def claim(idx: int) -> Claim:
    return Claim(id=f"claim-{idx}", article_id=AID, idx=idx, text=f"Claim {idx}.", quote="q")


def failed_verdict(claim_id: str) -> ClaimVerdict:
    return ClaimVerdict(claim_id=claim_id, status="failed", counts=VerdictCounts(), votes=[])


EXTRACTION = ExtractionResult(
    article_id=AID,
    claims=[claim(0), claim(1), claim(2)],
    prompt_id="extract@v1",
    model="snap",
    tokens_in=1,
    tokens_out=1,
    latency_ms=1,
    raw_response="{}",
)


def test_article_result_without_extraction_has_no_verdicts_or_report() -> None:
    article = Article(**ARTICLE)
    ArticleResult(article=article, extraction=None, verdicts=[], report=None)
    with pytest.raises(ValidationError, match="need an extraction"):
        ArticleResult(article=article, extraction=None, verdicts=[failed_verdict("claim-0")], report=None)


def test_article_result_verdicts_may_skip_pending_claims_but_keep_idx_order() -> None:
    article = Article(**ARTICLE)
    ArticleResult(
        article=article,
        extraction=EXTRACTION,
        verdicts=[failed_verdict("claim-0"), failed_verdict("claim-2")],
        report=None,
    )
    with pytest.raises(ValidationError, match="idx order"):
        ArticleResult(
            article=article,
            extraction=EXTRACTION,
            verdicts=[failed_verdict("claim-2"), failed_verdict("claim-0")],
            report=None,
        )
    with pytest.raises(ValidationError, match="idx order"):
        ArticleResult(
            article=article,
            extraction=EXTRACTION,
            verdicts=[failed_verdict("claim-1"), failed_verdict("claim-1")],
            report=None,
        )


def test_article_result_rejects_a_verdict_for_an_unknown_claim() -> None:
    with pytest.raises(ValidationError, match="belong to a claim"):
        ArticleResult(
            article=Article(**ARTICLE), extraction=EXTRACTION, verdicts=[failed_verdict("other")], report=None
        )


@pytest.mark.parametrize(
    "text",
    ["Hello.", "  Hello.\r\n", "\r\nA\r\nB\rC\n\n", "", "   ", "\r", "tab\t\n", "é ünïcode\r\n"],
)
def test_canonical_text_keeps_the_article_id_and_is_idempotent(text: str) -> None:
    canonical = canonical_article_text(text)
    assert article_id_for(canonical) == article_id_for(text)
    assert canonical_article_text(canonical) == canonical
    assert "\r" not in canonical
    assert canonical == canonical.strip()
