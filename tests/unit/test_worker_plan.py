"""Pure worker planning (spec 0009, AC-1, AC-3 to AC-5, AC-10): config, first step, backoff, failure actions."""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError
from synth_support import results
from verify_support import make

from factcheck.config import WorkerConfig
from factcheck.llm.client import (
    LLMBadOutput,
    LLMIncomplete,
    LLMRateLimited,
    LLMRefused,
    LLMRequestError,
    LLMServerError,
    LLMTimeout,
)
from factcheck.models import NO_CLAIMS_SUMMARY, Article, ArticleResult, Report, Verdict, VerdictCounts
from factcheck.pipeline.extract import ArticleInputError
from factcheck.pipeline.synth import SummaryCheckError
from factcheck.prompts.registry import PromptError
from factcheck.store import (
    ArticleNotFound,
    ClaimNotFound,
    LeaseLost,
    StoreError,
    StoreIntegrityError,
    StoreUnavailable,
)
from factcheck.worker.plan import (
    ClaimsUnverified,
    StepRefused,
    failure_action,
    first_step,
    make_worker_id,
    retry_delay_s,
    verification_from_stored,
)

NOW = datetime(2026, 12, 18, tzinfo=UTC)


def article(aid: str, *, k: int = 3) -> Article:
    return Article(
        id=aid, body="x", status="queued", k=k, attempts=1, lease_owner="w", lease_expires_at=NOW,
        available_at=NOW, created_at=NOW, updated_at=NOW,
    )  # fmt: skip


def stored(outcomes: list[Verdict | None], *, tallied: int | None = None, report: bool = False) -> ArticleResult:
    """A stored result with one claim per outcome (`None` is a failed claim); the first `tallied` have verdicts."""
    extraction, verification = results(outcomes)
    verdicts = verification.verdicts[: len(outcomes) if tallied is None else tallied]
    rep = None
    if report:
        rep = Report(
            article_id=extraction.article_id, summary=NO_CLAIMS_SUMMARY, source="template",
            totals=VerdictCounts(), attempts=0,
        )  # fmt: skip
    return ArticleResult(article=article(extraction.article_id), extraction=extraction, verdicts=verdicts, report=rep)


# AC-1


def test_worker_config_defaults() -> None:
    cfg = WorkerConfig()
    assert (cfg.retry_base_s, cfg.retry_max_s) == (15.0, 300.0)
    assert make().worker == cfg


def test_worker_config_reads_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_WORKER__RETRY_BASE_S", "2")
    monkeypatch.setenv("FACTCHECK_WORKER__RETRY_MAX_S", "8")
    assert (make().worker.retry_base_s, make().worker.retry_max_s) == (2.0, 8.0)


def test_worker_config_rejects_a_base_above_the_max() -> None:
    with pytest.raises(ValidationError, match=r"FACTCHECK_WORKER__RETRY_BASE_S.*FACTCHECK_WORKER__RETRY_MAX_S"):
        WorkerConfig(retry_base_s=301, retry_max_s=300)


@pytest.mark.parametrize("values", [{"retry_base_s": 0}, {"retry_max_s": -1}, {"retry_max_s": 86401}])
def test_worker_config_bounds(values: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        WorkerConfig(**values)


def test_env_example_lists_the_worker_settings() -> None:
    text = (Path(__file__).parents[2] / ".env.example").read_text(encoding="utf-8")
    assert "# FACTCHECK_WORKER__RETRY_BASE_S=15.0" in text
    assert "# FACTCHECK_WORKER__RETRY_MAX_S=300.0" in text


# AC-3


def test_first_step_extract_when_nothing_is_stored() -> None:
    result = stored(["supported"])
    no_extraction = ArticleResult(article=result.article, extraction=None, verdicts=[], report=None)
    assert first_step(no_extraction) == "extract"


@pytest.mark.parametrize(
    ("outcomes", "tallied", "report", "step"),
    [
        (["supported", "refuted"], 0, False, "verify"),
        (["supported", "refuted"], 1, False, "verify"),
        (["supported", None], None, False, "verify"),  # a failed claim still owes verification
        (["supported", "refuted"], None, False, "synthesise"),
        ([], None, False, "synthesise"),  # zero claims counts as every claim verified
        ([], None, True, "finish"),
    ],
)
def test_first_step_from_stored_rows(
    outcomes: list[Verdict | None], tallied: int | None, report: bool, step: str
) -> None:
    assert first_step(stored(outcomes, tallied=tallied, report=report)) == step


def test_verification_from_stored_builds_the_synthesis_input() -> None:
    result = stored(["supported", "refuted", "unverifiable"])
    settings = make()
    v = verification_from_stored(result, settings)
    assert v.verdicts == result.verdicts
    assert v.totals == VerdictCounts(supported=1, refuted=1, unverifiable=1)
    assert (v.k, v.prompt_id, v.model, v.latency_ms) == (3, "verify@v1", settings.verify.model, 0)
    ok = [vote for cv in result.verdicts for vote in cv.votes if vote.status == "ok"]
    assert (v.tokens_in, v.tokens_out) == (sum(x.tokens_in for x in ok), sum(x.tokens_out for x in ok))
    assert v.article_id == result.article.id


def test_verification_from_stored_uses_the_article_k() -> None:
    result = stored([])
    result = result.model_copy(update={"article": article(result.article.id, k=5)})
    assert verification_from_stored(result, make(votes_k=3)).k == 5


@pytest.mark.parametrize(("outcomes", "tallied"), [(["supported", "refuted"], 1), (["supported", None], None)])
def test_verification_from_stored_refuses_an_unverified_claim(
    outcomes: list[Verdict | None], tallied: int | None
) -> None:
    with pytest.raises(ValueError, match="no verified verdict"):
        verification_from_stored(stored(outcomes, tallied=tallied), make())


# AC-4


@pytest.mark.parametrize(("attempts", "delay"), [(1, 15.0), (2, 30.0), (3, 60.0), (5, 240.0), (6, 300.0), (99, 300.0)])
def test_retry_delay_doubles_to_the_cap(attempts: int, delay: float) -> None:
    assert retry_delay_s(attempts, WorkerConfig()) == delay


def test_retry_delay_never_overflows() -> None:
    assert retry_delay_s(10**6, WorkerConfig(retry_base_s=1, retry_max_s=86400)) == 86400


@pytest.mark.parametrize("attempts", [0, -1])
def test_retry_delay_refuses_attempts_below_one(attempts: int) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        retry_delay_s(attempts, WorkerConfig())


# AC-5


@pytest.mark.parametrize(
    ("exc", "action"),
    [
        (ArticleInputError("too long"), "fail_now"),
        (LLMRequestError("bad key"), "stop_worker"),
        (PromptError("missing"), "stop_worker"),
        (LeaseLost("a" * 64), "lost"),
        (StoreUnavailable("down"), "abandon"),
        (StoreIntegrityError("nul", constraint=None), "retry"),
        (ArticleNotFound("a" * 64), "retry"),
        (ClaimNotFound("c"), "retry"),
        (StoreError("other"), "retry"),
        (LLMRateLimited("429"), "retry"),
        (LLMTimeout("slow"), "retry"),
        (LLMServerError("500"), "retry"),
        (LLMBadOutput("junk"), "retry"),
        (LLMRefused("no"), "retry"),
        (LLMIncomplete("cap"), "retry"),
        (SummaryCheckError([]), "retry"),
        (ClaimsUnverified(1, 2, 1), "retry"),
        (StepRefused("a" * 64, "done"), "retry"),
        (ValueError("bug"), "retry"),
        (KeyError("bug"), "retry"),
    ],
)
def test_failure_action(exc: Exception, action: str) -> None:
    assert failure_action(exc) == action


def test_claims_unverified_message_holds_counts_only() -> None:
    exc = ClaimsUnverified(2, 5, 3)
    assert str(exc) == "2 of 5 claims unverified after attempt 3"
    assert (exc.unverified, exc.total) == (2, 5)


def test_step_refused_names_the_article_and_target() -> None:
    exc = StepRefused("a" * 64, "synthesising")
    assert (exc.article_id, exc.to) == ("a" * 64, "synthesising")
    assert "synthesising" in str(exc)


# AC-10


def test_make_worker_id_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "h" * 300)
    worker_id = make_worker_id()
    host, pid, suffix = worker_id.split(":")
    assert host == "h" * 150
    assert pid.isdigit()
    assert re.fullmatch(r"[0-9a-f]{6}", suffix)
    assert len(worker_id) <= 200
    assert make_worker_id() != worker_id
