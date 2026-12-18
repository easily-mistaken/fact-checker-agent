"""Storage domain types: statuses, transitions, Article, Lease, ArticleResult, canonical text (specs 0007, 0008)."""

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
    Lease,
    VerdictCounts,
    can_transition,
)
from factcheck.pipeline.extract import article_id_for, canonical_article_text

STATUSES: tuple[ArticleStatus, ...] = get_args(ArticleStatus.__value__)
NOW = datetime(2026, 12, 16, tzinfo=UTC)
AID = "c" * 64

# Every legal move, from spec 0007's table as amended by spec 0008: `failed -> queued` is
# `requeue_failed` only, and a claimed `queued` article may fail.
LEGAL: set[tuple[ArticleStatus, ArticleStatus]] = {
    ("extracting", "queued"),
    ("verifying", "queued"),
    ("synthesising", "queued"),
    ("queued", "extracting"),
    ("queued", "verifying"),
    ("extracting", "verifying"),
    ("queued", "synthesising"),
    ("verifying", "synthesising"),
    ("synthesising", "done"),
    ("queued", "failed"),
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
    "available_at": NOW,
    "created_at": NOW,
    "updated_at": NOW,
}
LEASED: dict[str, Any] = {"lease_owner": "host-1-abc", "lease_expires_at": NOW}
TOKEN = "0b9f6c2e-4a1d-4e8b-9c3f-2d7a5e6f1b40"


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


def test_available_at_is_required() -> None:
    row = {k: v for k, v in ARTICLE.items() if k != "available_at"}
    with pytest.raises(ValidationError, match="available_at"):
        Article.model_validate(row)


@pytest.mark.parametrize("status", ["queued", "extracting", "verifying", "synthesising"])
def test_leased_article_is_accepted_when_queued_or_running(status: ArticleStatus) -> None:
    a = Article.model_validate({**ARTICLE, **LEASED, "status": status})
    assert a.lease_owner == "host-1-abc"


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"status": "verifying"}, "needs a lease"),
        ({"status": "extracting"}, "needs a lease"),
        ({"status": "done", **LEASED}, "holds no lease"),
        ({"status": "failed", "last_error_type": "X", **LEASED}, "holds no lease"),
        ({"lease_owner": "host"}, "both set or both None"),
        ({"lease_expires_at": NOW}, "both set or both None"),
        ({**LEASED, "lease_owner": ""}, "at least 1 character"),
        ({**LEASED, "lease_owner": "x" * 201}, "at most 200 characters"),
    ],
)
def test_article_lease_must_match_status(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Article.model_validate({**ARTICLE, **fields})


def test_lease_accepts_a_canonical_token_and_hides_it_from_repr() -> None:
    lease = Lease(article=Article.model_validate({**ARTICLE, **LEASED}), token=TOKEN)
    assert lease.token == TOKEN
    assert TOKEN not in repr(lease)


@pytest.mark.parametrize("token", [TOKEN.upper(), TOKEN.replace("-", ""), "{" + TOKEN + "}", "not-a-uuid", ""])
def test_lease_rejects_a_non_canonical_token(token: str) -> None:
    with pytest.raises(ValidationError, match="canonical"):
        Lease(article=Article.model_validate({**ARTICLE, **LEASED}), token=token)


def test_lease_needs_a_leased_article() -> None:
    with pytest.raises(ValidationError, match="lease_owner"):
        Lease(article=Article(**ARTICLE), token=TOKEN)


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
