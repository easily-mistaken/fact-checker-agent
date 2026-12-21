from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError
from structlog.testing import capture_logs

from factcheck.config import ConfigError, Settings
from factcheck.llm import build_llm_client
from factcheck.llm.openai_client import OpenAILLMClient
from factcheck.llm.retry import RetryingLLMClient


def make(**kwargs: object) -> Settings:
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(_env_file=None, **kwargs)  # pyright: ignore[reportCallIssue]


def test_defaults_match_spec() -> None:
    s = make()
    assert (s.extract.model, s.extract.effort, s.extract.max_output_tokens) == ("gpt-6.2-sol", "low", 8000)
    assert (s.verify.model, s.verify.effort, s.verify.max_output_tokens) == ("gpt-6-luna", "none", 1000)
    assert (s.synth.model, s.synth.effort, s.synth.max_output_tokens) == ("gpt-6.1-terra", "none", 1000)
    assert s.votes_k == 3
    assert (s.llm.max_in_flight, s.llm.timeout_s, s.llm.rpm, s.llm.tpm) == (16, 60.0, 500, 200_000)
    assert (s.llm.max_attempts, s.llm.backoff_base_s, s.llm.backoff_max_s, s.llm.max_retry_after_s) == (
        4,
        1.0,
        20.0,
        60.0,
    )
    assert s.llm.model_limits == {}
    assert s.allow_unlocked_prompts is False
    assert s.openai_api_key is None


def test_ping_inherits_verify_model_and_effort() -> None:
    s = make(verify={"model": "m-verify", "effort": "low"})
    assert (s.ping.model, s.ping.effort, s.ping.max_output_tokens) == ("m-verify", "low", 200)


def test_ping_can_override_model_and_effort() -> None:
    s = make(ping={"model": "m-ping", "effort": "high"})
    assert (s.ping.model, s.ping.effort) == ("m-ping", "high")


def test_partial_nested_env_override_keeps_other_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_VERIFY__MODEL", "gpt-other")
    monkeypatch.setenv("FACTCHECK_LLM__MAX_IN_FLIGHT", "4")
    s = make()
    assert (s.verify.model, s.verify.effort, s.verify.max_output_tokens) == ("gpt-other", "none", 1000)
    assert s.ping.model == "gpt-other"
    assert s.llm.max_in_flight == 4
    assert s.llm.timeout_s == 60.0


def test_api_key_read_without_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    s = make()
    assert s.openai_api_key is not None
    assert s.openai_api_key.get_secret_value() == "sk-test"
    assert "sk-test" not in repr(s)


def test_prompt_id() -> None:
    s = make(extract={"prompt": "v2"})
    assert s.prompt_id("extract") == "extract@v2"
    assert s.prompt_id("ping") == "ping@v1"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"votes_k": 4},
        {"votes_k": 0},
        {"llm": {"max_in_flight": 0}},
        {"llm": {"timeout_s": -1}},
        {"verify": {"effort": "extreme"}},
        {"extract": {"prompt": "1"}},
        {"synth": {"max_output_tokens": 0}},
        {"log_format": "xml"},
    ],
)
def test_invalid_values_fail_when_built(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make(**kwargs)


def test_build_llm_client_needs_a_key() -> None:
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        build_llm_client(make())


# Reads the adapter's private SDK client on purpose: the settings have no other observable effect offline.
async def test_build_llm_client_wraps_the_adapter_in_the_retry_policy() -> None:
    with capture_logs() as logs:
        client = build_llm_client(make(OPENAI_API_KEY="sk-test", llm={"max_in_flight": 3, "timeout_s": 5}))
    try:
        assert isinstance(client, RetryingLLMClient)
        assert isinstance(client.inner, OpenAILLMClient)
        sdk = client.inner._client  # pyright: ignore[reportPrivateUsage]
        assert sdk.timeout == 5
        assert sdk.max_retries == 0
        assert client.limiter.max_in_flight == 3
    finally:
        await client.aclose()
    limits = [e for e in logs if e["event"] == "llm.limits"]
    assert len(limits) == 1
    assert limits[0]["max_in_flight"] == 3
    assert (limits[0]["rpm"], limits[0]["tpm"]) == (500, 200_000)


ENV_EXAMPLE_MODEL_LIMITS = '{"gpt-6-luna": {"rpm": 5000, "tpm": 2000000}}'


def test_env_example_model_limits_json_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    line = next(x for x in Path(".env.example").read_text().splitlines() if "FACTCHECK_LLM__MODEL_LIMITS=" in x)
    assert line.split("=", 1)[1] == f"'{ENV_EXAMPLE_MODEL_LIMITS}'"
    monkeypatch.setenv("FACTCHECK_LLM__MODEL_LIMITS", ENV_EXAMPLE_MODEL_LIMITS)
    s = make()
    assert s.llm.limits_for("gpt-6-luna") == (5000, 2_000_000)
    assert s.llm.limits_for("other") == (500, 200_000)


def test_model_limits_fall_back_per_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_LLM__MODEL_LIMITS", '{"m": {"rpm": 7}}')
    monkeypatch.setenv("FACTCHECK_LLM__TPM", "9000")
    assert make().llm.limits_for("m") == (7, 9000)


@pytest.mark.parametrize(
    "value",
    ['{"gpt-6-luna": {"rpm": 5000', '{"m": {"rpm": 0}}', '{"m": {"tpm": -1}}', '["m"]'],
)
def test_bad_model_limits_are_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("FACTCHECK_LLM__MODEL_LIMITS", value)
    with pytest.raises((ValidationError, SettingsError)):
        make()


def test_backoff_base_above_max_is_refused() -> None:
    with pytest.raises(ValidationError, match=r"FACTCHECK_LLM__BACKOFF_BASE_S.*FACTCHECK_LLM__BACKOFF_MAX_S"):
        make(llm={"backoff_base_s": 30, "backoff_max_s": 20})


@pytest.mark.parametrize("field", [{"max_attempts": 11}, {"max_attempts": 0}, {"rpm": 0}, {"tpm": 0}])
def test_bad_llm_limits_are_refused(field: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        make(llm=field)


def test_stale_sdk_max_retries_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_LLM__SDK_MAX_RETRIES", "2")
    assert not hasattr(make().llm, "sdk_max_retries")


def test_extract_input_and_span_defaults_match_spec() -> None:
    e = make().extract
    assert (e.max_article_chars, e.max_claims_warn, e.fuzzy_min_score, e.fuzzy_min_quote_chars) == (
        50_000,
        50,
        90.0,
        20,
    )


@pytest.mark.parametrize(
    "extract",
    [
        {"max_article_chars": 0},
        {"max_claims_warn": 0},
        {"fuzzy_min_quote_chars": 0},
        {"fuzzy_min_score": 0},
        {"fuzzy_min_score": 0.99},
        {"fuzzy_min_score": 100.1},
    ],
)
def test_invalid_extract_settings_fail_when_built(extract: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make(extract=extract)


@pytest.mark.parametrize("score", [1, 100])
def test_fuzzy_min_score_bounds_are_inclusive(score: float) -> None:
    assert make(extract={"fuzzy_min_score": score}).extract.fuzzy_min_score == score


def test_extract_env_override_keeps_the_other_extract_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_EXTRACT__FUZZY_MIN_SCORE", "85.5")
    e = make().extract
    assert e.fuzzy_min_score == 85.5
    assert (e.model, e.max_article_chars, e.fuzzy_min_quote_chars) == ("gpt-6.2-sol", 50_000, 20)


def test_evals_datasets_dir_default_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    # covers: AC-14
    assert make().evals.datasets_dir == Path("evals/datasets")
    monkeypatch.setenv("FACTCHECK_EVALS__DATASETS_DIR", "/tmp/sets")
    assert make().evals.datasets_dir == Path("/tmp/sets")


def test_judge_defaults_and_env_override_only_touch_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    # spec 0006, AC-18
    j = make().judge
    assert (j.model, j.effort, j.prompt, j.max_output_tokens) == ("gpt-6.2-sol", "low", "v1", 4000)
    assert make().prompt_id("judge") == "judge@v1"
    monkeypatch.setenv("FACTCHECK_JUDGE__MODEL", "judge-x")
    s = make()
    assert s.judge.model == "judge-x"
    assert (s.judge.effort, s.extract.model, s.verify.model) == ("low", "gpt-6.2-sol", "gpt-6-luna")


def test_evals_runs_dir_default_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    # spec 0006, AC-13 and AC-18
    assert make().evals.runs_dir == Path("evals/runs")
    monkeypatch.setenv("FACTCHECK_EVALS__RUNS_DIR", "/tmp/runs")
    assert make().evals.runs_dir == Path("/tmp/runs")


DSN = "postgresql+psycopg://factcheck:s3cret@localhost:5432/factcheck"


def test_database_defaults() -> None:
    s = make()
    assert s.database_url is None
    assert s.db_pool_size == 10


def test_database_url_is_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", DSN)
    s = make()
    assert s.require_database_url() == DSN
    assert "s3cret" not in repr(s)
    assert "s3cret" not in str(s.model_dump())


def test_require_database_url_when_unset_names_the_variable() -> None:
    with pytest.raises(ConfigError, match=r"FACTCHECK_DATABASE_URL.*postgresql\+psycopg://"):
        make().require_database_url()


@pytest.mark.parametrize("url", ["postgresql://u:p@h/db", "sqlite:///x.db", ""])
def test_require_database_url_rejects_other_drivers(url: str) -> None:
    with pytest.raises(ConfigError, match=r"FACTCHECK_DATABASE_URL.*postgresql\+psycopg://"):
        make(database_url=url).require_database_url()


def test_db_pool_size_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        make(db_pool_size=0)


def test_queue_defaults_match_spec_0008() -> None:
    q = make().queue
    assert (q.lease_s, q.heartbeat_s, q.poll_interval_s, q.max_attempts) == (60, 20, 2.0, 3)


def test_queue_reads_nested_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_QUEUE__LEASE_S", "120")
    monkeypatch.setenv("FACTCHECK_QUEUE__MAX_ATTEMPTS", "5")
    q = make().queue
    assert (q.lease_s, q.heartbeat_s, q.max_attempts) == (120, 20, 5)


def test_queue_needs_two_heartbeats_per_lease() -> None:
    with pytest.raises(ValidationError, match=r"FACTCHECK_QUEUE__HEARTBEAT_S.*FACTCHECK_QUEUE__LEASE_S"):
        make(queue={"heartbeat_s": 40, "lease_s": 60})
    assert make(queue={"heartbeat_s": 30, "lease_s": 60}).queue.heartbeat_s == 30


@pytest.mark.parametrize(
    "queue",
    [
        {"lease_s": 0},
        {"lease_s": 86401, "heartbeat_s": 20},
        {"heartbeat_s": 0},
        {"poll_interval_s": 0},
        {"max_attempts": 0},
        {"max_attempts": 101},
    ],
)
def test_queue_rejects_out_of_range_values(queue: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        make(queue=queue)


def test_backoff_base_equal_to_max_is_allowed() -> None:
    # covers: spec 0011 AC-1 (the validator refuses only base > max)
    llm = make(llm={"backoff_base_s": 5, "backoff_max_s": 5}).llm
    assert (llm.backoff_base_s, llm.backoff_max_s) == (5.0, 5.0)


@pytest.mark.parametrize("field", [{"max_retry_after_s": 0}, {"backoff_base_s": 0}, {"timeout_s": -1}])
def test_non_positive_waits_are_refused(field: dict[str, float]) -> None:
    # covers: spec 0011 AC-1
    with pytest.raises(ValidationError):
        make(llm=field)
