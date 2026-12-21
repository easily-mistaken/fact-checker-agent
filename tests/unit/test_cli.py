from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factcheck.cli import app, ping_targets, run_pings
from factcheck.config import Settings
from factcheck.llm.client import LLMError, LLMRequestError, LLMResult
from factcheck.llm.fake import FakeCall, FakeLLMClient, fake_result
from factcheck.models import PingResult

runner = CliRunner()


def make(**kwargs: Any) -> Settings:
    # `_env_file` is a real pydantic-settings init argument that Pyright's model signature does not know.
    return Settings(_env_file=None, **kwargs)  # pyright: ignore[reportCallIssue]


def test_help_runs_without_a_key() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "ping" in result.output


def test_ping_without_key_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    result = runner.invoke(app, ["ping"])
    assert result.exit_code == 2
    assert "OPENAI_API_KEY" in result.output


def test_invalid_config_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACTCHECK_VOTES_K", "2")
    result = runner.invoke(app, ["ping"])
    assert result.exit_code == 2


def test_malformed_model_limits_json_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACTCHECK_LLM__MODEL_LIMITS", '{"gpt-6-luna": {"rpm": 5000')
    result = runner.invoke(app, ["ping"])
    assert result.exit_code == 2
    assert "Invalid configuration" in result.output


def test_all_models_dedupes_and_uses_first_step_effort() -> None:
    s = make(extract={"model": "a", "effort": "low"}, verify={"model": "b"}, synth={"model": "a"})
    targets = ping_targets(s, all_models=True)
    assert [(steps, cfg.model, cfg.effort) for steps, cfg in targets] == [
        (["extract", "synth"], "a", "low"),
        (["verify"], "b", "none"),
        (["judge"], "gpt-6.2-sol", "low"),
    ]
    shared = make(extract={"model": "a"}, verify={"model": "b"}, synth={"model": "a"}, judge={"model": "b"})
    assert [steps for steps, _ in ping_targets(shared, all_models=True)] == [["extract", "synth"], ["verify", "judge"]]
    assert [steps for steps, _ in ping_targets(s, all_models=False)] == [["ping"]]


async def test_run_pings_reports_each_model() -> None:
    s = make(extract={"model": "a"}, verify={"model": "b"}, synth={"model": "c"}, judge={"model": "c"})

    def respond(call: FakeCall) -> LLMResult[PingResult] | LLMError:
        if call.model == "b":
            return LLMRequestError("model not found")
        return fake_result(PingResult(answer="pong", ok=True), prompt_id=call.prompt_id, model=call.model)

    fake = FakeLLMClient({"ping@v1": respond})
    outcomes = await run_pings(fake, s, all_models=True)
    assert [(o.config.model, o.result is not None) for o in outcomes] == [("a", True), ("b", False), ("c", True)]
    assert all(c.prompt_id == "ping@v1" and c.schema is PingResult for c in fake.calls)
    assert {c.model: c.max_output_tokens for c in fake.calls} == {"a": 8000, "b": 1000, "c": 1000}
