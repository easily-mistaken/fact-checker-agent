"""Offline unit tests for the chaos harness helpers (spec 0012). No database, no `db` marker: they run everywhere.

The chaos suite is only as good as its helpers. These pin the rules a broken helper would silently weaken:
seeded determinism (AC-8), the kill stage bounds (AC-6), seed selection, the victim hold rules, the call log,
the AC-7 counting rule, and the AC-11 log scanners.
"""

import asyncio
import importlib.util
import io
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
import structlog
from chaos_support import (
    CLAIMS,
    VICTIM_LLM_ATTEMPTS,
    CallEntry,
    ChaosArticle,
    FaultLog,
    FaultPlan,
    FaultyLLM,
    FileCallLog,
    HoldGate,
    MemoryCallLog,
    Snapshot,
    article_index,
    captured_log_problems,
    chaos_articles,
    chaos_fake,
    chaos_settings,
    check_run,
    claim_index,
    expected_verdict,
    json_log_problems,
    llm_verdict,
    read_call_log,
    request_key,
    sentence,
)
from sqlalchemy import create_engine

from factcheck.config import LLMConfig
from factcheck.llm.client import (
    LLMError,
    LLMRateLimited,
    LLMRequestError,
    LLMServerError,
    LLMTimeout,
    Message,
)
from factcheck.models import VerifyAnswer

K = 3
SEEDS = range(1, 301)


def claim_messages(claim: str) -> list[Message]:
    return [Message(role="user", content=f"Judge this.\n<claim>{claim}</claim>")]


def article_messages(article: ChaosArticle) -> list[Message]:
    return [Message(role="system", content="Extract claims."), Message(role="user", content=article.body)]


# Articles, keys, and expected verdicts


def test_each_span_slices_exactly_its_sentence_out_of_the_body() -> None:
    article = chaos_articles(seed=4, count=2)[1]

    for idx, text in enumerate(article.sentences):
        start, end = article.span(idx)
        assert article.body[start:end] == text


def test_every_claim_text_and_article_id_is_unique_across_seeds_and_articles() -> None:
    articles = [a for seed in (1, 2) for a in chaos_articles(seed, count=5)]

    texts = [t for a in articles for t in a.sentences]
    assert len(set(texts)) == len(texts)
    assert len({a.id for a in articles}) == len(articles)


def test_the_expected_verdict_is_the_fakes_answer_lower_cased_and_stable() -> None:
    claim = sentence(seed=7, article=2, claim=1)

    assert expected_verdict(claim) == llm_verdict(claim).lower()
    assert llm_verdict(claim) == llm_verdict(str(claim))


def test_verdicts_spread_over_all_three_answers() -> None:
    answers = {llm_verdict(sentence(1, a, c)) for a in range(1, 30) for c in range(CLAIMS)}

    assert answers == {"SUPPORTED", "REFUTED", "UNVERIFIABLE"}


def test_claim_and_article_indexes_are_read_back_from_the_text() -> None:
    claim = sentence(seed=12, article=4, claim=2)

    assert claim_index(claim) == 2
    assert article_index(claim) == 4


def test_claim_index_rejects_text_that_is_not_a_chaos_claim() -> None:
    with pytest.raises(AssertionError, match="not a chaos claim"):
        claim_index("Grace Hopper built the first compiler in 1952.")


def test_a_verify_request_is_keyed_by_its_claim_text() -> None:
    claim = sentence(seed=3, article=1, claim=2)

    assert request_key("verify", claim_messages(claim)) == claim


@pytest.mark.parametrize("step", ["extract", "synth"])
def test_extract_and_synth_requests_are_keyed_by_the_articles_first_sentence(step: str) -> None:
    article = chaos_articles(seed=3, count=2)[1]

    assert request_key(step, article_messages(article)) == article.sentences[0]


def test_a_request_that_names_no_chaos_article_is_refused() -> None:
    with pytest.raises(AssertionError, match="must name its article"):
        request_key("extract", [Message(role="user", content="Some other article.")])


# The fault plan (AC-8: one seed drives every choice)


def test_the_same_seed_makes_the_same_fault_decisions() -> None:
    first, again = FaultPlan(seed=5, rate=0.3), FaultPlan(seed=5, rate=0.3)
    keys = [
        (step, sentence(5, a, c), n) for step in ("extract", "verify") for a in (1, 2) for c in (0, 1) for n in (0, 1)
    ]

    assert [first.decide(*key) for key in keys] == [again.decide(*key) for key in keys]


def test_another_seed_makes_different_fault_decisions() -> None:
    keys = [("verify", sentence(1, a, c), n) for a in range(1, 6) for c in range(CLAIMS) for n in range(3)]

    one = [FaultPlan(seed=1, rate=0.3).decide(*key) for key in keys]
    two = [FaultPlan(seed=2, rate=0.3).decide(*key) for key in keys]

    assert one != two


@pytest.mark.parametrize(("rate", "expected"), [(0.0, 0.0), (1.0, 1.0)])
def test_rate_zero_never_faults_and_rate_one_always_faults(rate: float, expected: float) -> None:
    plan = FaultPlan(seed=9, rate=rate)

    decisions = [plan.decide("verify", f"key {i}", 0) for i in range(200)]

    assert sum(d is not None for d in decisions) / len(decisions) == expected


def test_the_fault_rate_is_roughly_the_share_of_faulted_requests() -> None:
    plan = FaultPlan(seed=3, rate=0.2)

    faulted = sum(plan.decide("verify", f"key {i}", 0) is not None for i in range(4000))

    assert 0.17 < faulted / 4000 < 0.23


def test_every_fault_kind_is_injected() -> None:
    plan = FaultPlan(seed=1, rate=1.0)

    kinds = {plan.decide("verify", f"key {i}", 0) for i in range(200)}

    assert kinds == {"rate_limited", "rate_limited_retry_after", "timeout", "server_error"}


def test_the_in_process_rate_stays_between_ten_and_thirty_percent_and_varies() -> None:
    rates = [FaultPlan.in_process_rate(seed) for seed in SEEDS]

    assert all(0.10 <= r <= 0.30 for r in rates)
    assert max(rates) - min(rates) > 0.1


@pytest.mark.parametrize(
    ("kind", "error_type"),
    [
        ("rate_limited", LLMRateLimited),
        ("rate_limited_retry_after", LLMRateLimited),
        ("timeout", LLMTimeout),
        ("server_error", LLMServerError),
    ],
)
def test_each_fault_kind_builds_a_transient_error_that_carries_the_call(kind: Any, error_type: type[LLMError]) -> None:
    error = FaultPlan(seed=1, rate=1.0).error(kind, "verify", "key", 0, prompt_id="verify@v1", model="m")

    assert type(error) is error_type
    assert not isinstance(error, LLMRequestError)  # a request error would stop the worker by design
    assert (error.prompt_id, error.model) == ("verify@v1", "m")


def test_a_429_without_retry_after_has_none_and_with_it_waits_a_few_milliseconds() -> None:
    plan = FaultPlan(seed=1, rate=1.0)

    plain = plan.error("rate_limited", "verify", "key", 0, prompt_id="p", model="m")
    waits = [
        cast(LLMRateLimited, plan.error("rate_limited_retry_after", "verify", f"k{i}", 0, prompt_id="p", model="m"))
        for i in range(100)
    ]

    assert cast(LLMRateLimited, plain).retry_after is None
    assert all(w.retry_after is not None and 0.001 <= w.retry_after <= 0.02 for w in waits)


def test_store_faults_hit_before_or_after_a_write_but_get_result_only_before() -> None:
    plan = FaultPlan(seed=2, rate=0.0)

    sides = {plan.store_fault(0, "save_vote", n, rate=1.0) for n in range(100)}
    reads = {plan.store_fault(0, "get_result", n, rate=1.0) for n in range(100)}

    assert sides == {"before", "after"}
    assert reads == {"before"}
    assert plan.store_fault(0, "save_vote", 0, rate=0.0) is None


def test_duplicate_triggers_are_one_or_two_distinct_early_requests_on_the_last_two_articles() -> None:
    counts: set[int] = set()
    for seed in SEEDS:
        triggers = FaultPlan(seed, 0.2).duplicate_triggers(articles=5, k=K)

        counts.add(len(triggers))
        assert len(set(triggers)) == len(triggers)
        assert all(article in (4, 5) and 0 <= n < K for article, n in triggers)

    assert counts == {1, 2}


@pytest.mark.parametrize("scenario", ["b", "d"])
def test_kill_stages_stay_inside_the_spec_bounds(scenario: str) -> None:
    for seed in SEEDS:
        p = FaultPlan(seed, 0.1).kill_params(scenario, K)

        assert p.claims in (1, 2)
        assert 0 <= p.partial < K
        assert 1 <= p.more <= 3


def test_the_double_kill_always_leaves_the_second_victim_short_of_the_last_vote() -> None:
    for seed in SEEDS:
        p = FaultPlan(seed, 0.1).kill_params("d", K)

        # Otherwise the second victim finishes verify, and its kill stage never arrives (AC-6 (d)).
        assert p.claims * K + p.partial + p.more < CLAIMS * K


def test_kill_stages_vary_across_seeds() -> None:
    stages = {FaultPlan(seed, 0.1).kill_params("b", K) for seed in SEEDS}

    assert {s.claims for s in stages} == {1, 2}
    assert {s.partial for s in stages} == set(range(K))


# Seed selection: --chaos-seed and --chaos-runs (AC-8)


def _root_conftest() -> ModuleType:
    """`tests/conftest.py`, loaded under its own name: plain `import conftest` is ambiguous beside tests/db's."""
    path = Path(__file__).parents[2] / "conftest.py"
    spec = importlib.util.spec_from_file_location("root_conftest", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Options:
    def __init__(self, seed: int | None = None, runs: int | None = None) -> None:
        self._values = {"--chaos-seed": seed, "--chaos-runs": runs}

    def getoption(self, name: str) -> int | None:
        return self._values[name]


@pytest.mark.parametrize(
    ("seed", "runs", "default_runs", "expected"),
    [
        (None, None, 5, [1, 2, 3, 4, 5]),
        (None, None, 1, [1]),
        (3, None, 5, [3]),
        (None, 2, 5, [1, 2]),
        (7, 3, 5, [7, 8, 9]),
    ],
)
def test_seed_options_pick_the_seeds_to_run(
    seed: int | None, runs: int | None, default_runs: int, expected: list[int]
) -> None:
    conftest = _root_conftest()

    seeds = conftest.chaos_seeds(cast(pytest.Config, _Options(seed, runs)), default_runs=default_runs)

    assert seeds == expected


@pytest.mark.parametrize("runs", [0, -1])
def test_fewer_than_one_chaos_run_is_a_usage_error(runs: int) -> None:
    conftest = _root_conftest()

    with pytest.raises(pytest.UsageError, match="at least 1"):
        conftest.pytest_configure(cast(pytest.Config, _Options(runs=runs)))


# Victim hold rules (AC-6)


def test_die_on_kills_on_that_step_and_answers_the_others() -> None:
    gate = HoldGate(die_on="synth", hold_claims=None)

    assert gate.verb("synth", "any") == "die"
    assert gate.verb("extract", "any") == "answer"
    assert gate.verb("verify", sentence(1, 1, 0)) == "answer"


def test_hold_claims_answers_c_claims_and_p_votes_of_the_next_then_holds() -> None:
    gate = HoldGate(die_on=None, hold_claims=1, hold_partial=2)

    full = [gate.verb("verify", sentence(1, 1, 0)) for _ in range(5)]
    partial = [gate.verb("verify", sentence(1, 1, 1)) for _ in range(3)]
    later = gate.verb("verify", sentence(1, 1, 2))

    assert full == ["answer"] * 5  # retries of a full claim are still answered
    assert partial == ["answer", "answer", "hold"]
    assert later == "hold"
    assert gate.verb("synth", "any") == "answer"


def test_a_partial_of_zero_holds_every_request_of_the_next_claim() -> None:
    gate = HoldGate(die_on=None, hold_claims=2, hold_partial=0)

    assert gate.verb("verify", sentence(1, 1, 2)) == "hold"


def test_hold_after_answers_m_verify_requests_in_this_process_then_holds() -> None:
    gate = HoldGate(die_on=None, hold_claims=None, hold_after=2)

    verbs = [gate.verb("verify", sentence(1, 1, c)) for c in (2, 0, 1)]

    assert verbs == ["answer", "answer", "hold"]
    assert gate.verb("extract", "any") == "answer"


def test_a_gate_with_no_rules_answers_everything() -> None:
    gate = HoldGate(die_on=None, hold_claims=None)

    assert {gate.verb(step, sentence(1, 1, 0)) for step in ("extract", "verify", "synth")} == {"answer"}


# FaultyLLM: fault first, then the gate


def _faulty(rate: float, gate: HoldGate | None = None) -> tuple[FaultyLLM, MemoryCallLog, FaultLog]:
    calls, faults = MemoryCallLog(), FaultLog()
    llm = FaultyLLM(
        chaos_fake(),
        plan=FaultPlan(seed=1, rate=rate),
        worker_id="w",
        counts=Counter(),
        calls=calls,
        faults=faults,
        gate=gate,
    )
    return llm, calls, faults


async def _verify(llm: FaultyLLM, claim: str) -> VerifyAnswer:
    result = await llm.complete(
        prompt_id="verify@v1",
        messages=claim_messages(claim),
        schema=VerifyAnswer,
        model="m",
        reasoning_effort=None,
        max_output_tokens=10,
    )
    return result.parsed


async def test_an_answered_request_gets_the_stable_verdict_and_is_logged_with_its_sample() -> None:
    llm, calls, _ = _faulty(rate=0.0)
    claim = sentence(1, 1, 0)

    with structlog.contextvars.bound_contextvars(sample_idx=2):
        answer = await _verify(llm, claim)

    assert answer.verdict == llm_verdict(claim)
    assert calls.entries == [CallEntry("w", calls.entries[0].pid, "verify@v1", claim, 0, "answered", 2)]


async def test_a_faulted_request_raises_and_is_logged_as_a_fault() -> None:
    llm, calls, faults = _faulty(rate=1.0)

    with pytest.raises((LLMRateLimited, LLMTimeout, LLMServerError)):
        await _verify(llm, sentence(1, 1, 0))

    assert calls.entries[0].outcome not in ("answered", "held", "killed")
    assert len(faults.events) == 1


async def test_repeated_requests_for_one_key_count_up() -> None:
    llm, calls, _ = _faulty(rate=0.0)
    claim = sentence(1, 1, 0)

    for _ in range(3):
        await _verify(llm, claim)

    assert [e.n for e in calls.entries] == [0, 1, 2]


async def test_a_faulted_request_is_never_held_so_it_counts_toward_no_hold_rule() -> None:
    gate = HoldGate(die_on=None, hold_claims=None, hold_after=1)
    llm, calls, _ = _faulty(rate=1.0, gate=gate)

    with pytest.raises(LLMError):
        await _verify(llm, sentence(1, 1, 0))

    assert gate.verb("verify", sentence(1, 1, 0)) == "answer"  # the faulted request did not use up m
    assert calls.entries[0].outcome != "held"


async def test_a_held_request_stays_in_flight_and_is_logged_as_held() -> None:
    llm, calls, _ = _faulty(rate=0.0, gate=HoldGate(die_on=None, hold_claims=0, hold_partial=0))

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(_verify(llm, sentence(1, 1, 0)), timeout=0.05)

    assert [e.outcome for e in calls.entries] == ["held"]


# The call log


def test_the_file_call_log_writes_a_line_readable_before_the_file_is_closed(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    entry = CallEntry("victim-1", 42, "verify@v1", sentence(1, 1, 0), 3, "timeout", 1)

    with path.open("a", encoding="utf-8") as handle:
        FileCallLog(handle).append(entry)
        read_back = read_call_log(path)  # still open: it must already be flushed, as after a SIGKILL

    assert read_back == [entry]
    assert read_back[0].step == "verify"


def test_reading_a_call_log_that_was_never_written_gives_nothing(tmp_path: Path) -> None:
    assert read_call_log(tmp_path / "missing.jsonl") == []


def test_each_file_call_log_entry_is_one_json_line() -> None:
    handle = io.StringIO()
    log = FileCallLog(handle)

    log.append(CallEntry("w", 1, "extract@v1", "k", 0, "answered"))
    log.append(CallEntry("w", 1, "synth@v1", "k", 0, "killed"))

    lines = handle.getvalue().splitlines()
    assert [json.loads(line)["outcome"] for line in lines] == ["answered", "killed"]


# The AC-7 counting rule, offline: with no articles to check, check_run never touches the database


def _snapshot(ok_counts: tuple[int, ...] | None, mark: int = 0) -> Snapshot:
    """A snapshot whose ok votes sit on the lowest samples: (3, 1, 0) means {0, 1, 2}, {0}, {}."""
    article = chaos_articles(seed=1, count=1)[0]
    samples = None if ok_counts is None else tuple(frozenset(range(n)) for n in ok_counts)
    return Snapshot(article=article, ok_samples=samples, tallied=0, report=False, mark=mark, label="test")


def _snapshot_with_samples(ok_samples: tuple[set[int], ...]) -> Snapshot:
    article = chaos_articles(seed=1, count=1)[0]
    samples = tuple(frozenset(s) for s in ok_samples)
    return Snapshot(article=article, ok_samples=samples, tallied=0, report=False, mark=0, label="test")


def _answered(claim_idx: int, sample: int | None, step: str = "verify") -> CallEntry:
    key = sentence(1, 1, claim_idx if step == "verify" else 0)
    return CallEntry("w", 1, f"{step}@v1", key, 0, "answered", sample)


def _ac7(snap: Snapshot, calls: list[CallEntry]) -> list[str]:
    never_connected = create_engine("sqlite://")
    return check_run(never_connected, [], calls, [snap], K)


def test_a_complete_claim_answered_again_after_the_snapshot_is_reported() -> None:
    problems = _ac7(_snapshot((3, 0, 0)), [_answered(0, 0)])

    assert len(problems) == 1
    assert problems[0].startswith("AC-7: article 1 claim 0 was verified again")


def test_answers_to_owed_samples_only_are_fine() -> None:
    calls = [_answered(1, 1), _answered(1, 2), _answered(2, 2)]  # claim 1 held {0}, claim 2 held {0, 1}

    assert _ac7(_snapshot((3, 1, 2)), calls) == []


def test_two_answers_to_one_owed_sample_count_once() -> None:
    # Duplicate delivery, or an abandoned attempt that paid but never stored: not a re-verification.
    calls = [_answered(2, 2), _answered(2, 2)]  # claim 2 held {0, 1}: sample 2 was owed

    assert _ac7(_snapshot((3, 3, 2)), calls) == []


def test_answers_before_the_snapshot_mark_do_not_count() -> None:
    calls = [_answered(0, 0), _answered(0, 1)]

    assert _ac7(_snapshot((3, 3, 3), mark=2), calls) == []


def test_a_request_with_no_known_sample_counts_on_its_own() -> None:
    calls = [_answered(1, None), _answered(1, None)]

    problems = _ac7(_snapshot((0, 2, 0)), calls)

    assert any("claim 1" in p for p in problems)


def test_extracting_again_after_a_stored_extraction_is_reported() -> None:
    problems = _ac7(_snapshot((0, 0, 0)), [_answered(0, None, step="extract")])

    assert any("extracted again" in p for p in problems)


def test_extracting_when_nothing_was_stored_is_fine() -> None:
    assert _ac7(_snapshot(None), [_answered(0, None, step="extract")]) == []


# Hidden trouble in logs (AC-11)


def test_captured_logs_report_tracebacks_and_failed_articles() -> None:
    logs: list[dict[str, Any]] = [
        {"event": "worker.claimed"},
        {"event": "worker.heartbeat_failed", "exc_info": ValueError("boom")},
        {"event": "worker.article_failed", "error_type": "ClaimsUnverified"},
    ]

    problems = captured_log_problems(logs)

    assert len(problems) == 2
    assert problems[0].startswith("AC-11: traceback logged")
    assert problems[1].startswith("AC-11: an article failed")


def test_clean_captured_logs_report_nothing() -> None:
    assert captured_log_problems([{"event": "worker.article_done"}, {"event": "llm.retry"}]) == []


def test_child_json_logs_report_tracebacks_failed_articles_and_uncaught_errors() -> None:
    lines = [
        json.dumps({"event": "worker.claimed"}),
        json.dumps({"event": "worker.retry_scheduled", "exception": "Traceback ..."}),
        json.dumps({"event": "worker.article_failed"}),
        "Traceback (most recent call last):",
    ]

    problems = json_log_problems("survivor-1", lines)

    assert len(problems) == 3
    assert all(p.startswith("AC-11: survivor-1") for p in problems)


def test_child_logs_ignore_lines_that_are_not_json_objects() -> None:
    lines = ["a stdlib warning line", "[1, 2]", "", json.dumps({"event": "worker.stopped"})]

    assert json_log_problems("w", lines) == []


# Regression tests for the review minors (docs/reviews/2026-12-21-feat-fault-injection-suite.md)


def test_re_asking_a_stored_sample_is_reported_even_when_another_owed_sample_ended_failed() -> None:
    # Claim 0 had ok votes on samples 0 and 1, sample 2 owed. Sample 2 later ends as a failed vote (no request
    # answered), and sample 0 is asked again: one distinct sample, within k - had, yet it is a re-verification.
    snap = _snapshot_with_samples(({0, 1}, set(), set()))

    problems = _ac7(snap, [_answered(0, 0)])

    assert any(p.startswith("AC-7: article 1 claim 0") for p in problems)


def test_a_torn_last_line_after_a_sigkill_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    whole = CallEntry("victim-1", 1, "verify@v1", sentence(1, 1, 0), 0, "answered", 0)
    path.write_text(json.dumps(asdict(whole)) + "\n" + '{"worker_id": "victim-1", "pid"', encoding="utf-8")

    assert read_call_log(path) == [whole]


def test_a_broken_line_before_the_last_still_fails_loudly(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    whole = json.dumps(asdict(CallEntry("w", 1, "verify@v1", "k", 0, "answered")))
    path.write_text("not json\n" + whole + "\n", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        read_call_log(path)


def test_a_victim_gets_ten_llm_attempts_and_other_workers_keep_the_default() -> None:
    # A victim's vote that ran out of retries would be stored as failed, and its ok vote stage would never come.
    victim = chaos_settings("postgresql+psycopg://u:p@localhost/x_test", llm_max_attempts=VICTIM_LLM_ATTEMPTS)
    other = chaos_settings("postgresql+psycopg://u:p@localhost/x_test")

    assert victim.llm.max_attempts == VICTIM_LLM_ATTEMPTS == 10
    assert other.llm.max_attempts == LLMConfig().max_attempts
    assert victim.llm.backoff_max_s == other.llm.backoff_max_s
