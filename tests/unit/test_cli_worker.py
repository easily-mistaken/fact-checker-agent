"""`factcheck worker`, `submit`, and `status` offline (spec 0009, AC-12 to AC-14): checks, exit codes, signals.

The database paths run in `tests/db/test_cli_worker_db.py`. Here `PostgresStore` and `run_worker` are stand ins.
"""

import asyncio
import os
import signal
from pathlib import Path
from typing import Any, Self

import pytest
from typer.testing import CliRunner

import factcheck.cli as cli
from factcheck.config import Settings
from factcheck.llm import build_llm_client
from factcheck.llm.client import LLMRequestError
from factcheck.llm.fake import FakeLLMClient
from factcheck.prompts.registry import PromptError
from factcheck.store import StoreIntegrityError, StoreUnavailable

runner = CliRunner()
DB_URL = "postgresql+psycopg://u:p@localhost:5432/nowhere"


class FakeStore:
    """Stands in for `PostgresStore`: records connects and closes, never touches a database."""

    connects = 0
    closes = 0
    connect_error: Exception | None = None

    @classmethod
    async def connect(cls, settings: Settings) -> Self:
        cls.connects += 1
        if cls.connect_error is not None:
            raise cls.connect_error
        return cls()

    async def aclose(self) -> None:
        type(self).closes += 1


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> type[FakeStore]:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", DB_URL)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    store = type("Store", (FakeStore,), {"connects": 0, "closes": 0, "connect_error": None})
    monkeypatch.setattr(cli, "PostgresStore", store)

    def fake_builder(settings: Settings) -> FakeLLMClient:
        return FakeLLMClient({})

    monkeypatch.setattr(cli, "build_llm_client", fake_builder)
    return store


def stub_run_worker(monkeypatch: pytest.MonkeyPatch, outcome: str | Exception) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def fake_run_worker(**kwargs: Any) -> str:
        seen.append(kwargs)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(cli, "run_worker", fake_run_worker)
    return seen


# AC-12: startup checks, before any connection


def test_worker_needs_a_database_url(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACTCHECK_DATABASE_URL")
    stub_run_worker(monkeypatch, "drained")
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 2
    assert "FACTCHECK_DATABASE_URL is not set" in result.stderr
    assert env.connects == 0


def test_worker_refuses_a_missing_prompt_before_any_claim(
    env: type[FakeStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTCHECK_SYNTH__PROMPT", "v99")
    seen = stub_run_worker(monkeypatch, "drained")
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 2
    assert "synth@v99" in result.stderr
    assert (env.connects, seen) == (0, [])


def test_worker_needs_the_openai_key_before_connecting(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(cli, "build_llm_client", build_llm_client)  # the real one, which checks the key
    seen = stub_run_worker(monkeypatch, "drained")
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 2
    assert "OPENAI_API_KEY is not set" in result.stderr
    assert (env.connects, seen) == (0, [])


def test_the_synth_probe_renders_the_retry_branch() -> None:
    (message,) = cli.render("synth@v1", **cli.PROBE_VARIABLES["synth"])
    assert "Your previous answer was rejected" in message.content


# AC-12: the run and its exit codes


def test_worker_runs_once_and_exits_0(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    seen = stub_run_worker(monkeypatch, "drained")
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 0, result.stderr
    (kwargs,) = seen
    assert kwargs["once"] is True
    assert isinstance(kwargs["stop"], asyncio.Event)
    assert kwargs["worker_id"].count(":") == 2
    assert (env.connects, env.closes) == (1, 1)


def test_worker_without_once_runs_until_stopped(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    seen = stub_run_worker(monkeypatch, "stopped")
    assert runner.invoke(cli.app, ["worker"]).exit_code == 0
    assert seen[0]["once"] is False


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMRequestError("invalid api key"), 1),
        (StoreUnavailable("connection refused"), 1),
        (StoreIntegrityError("nul", constraint=None), 1),
        (PromptError("synth@v1 is not locked"), 2),
    ],
)
def test_worker_maps_errors_to_exit_codes(
    env: type[FakeStore], monkeypatch: pytest.MonkeyPatch, error: Exception, code: int
) -> None:
    stub_run_worker(monkeypatch, error)
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == code
    assert str(error) in result.stderr
    assert env.closes == 1  # closed on every path


def test_a_store_that_cannot_connect_exits_1(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    env.connect_error = StoreUnavailable("connection refused")
    seen = stub_run_worker(monkeypatch, "drained")
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 1
    assert "connection refused" in result.stderr
    assert seen == []


def test_a_bug_in_the_loop_is_logged_as_a_crash(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    stub_run_worker(monkeypatch, RuntimeError("loop bug"))
    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 1
    assert '"event": "worker.crashed"' in result.stderr
    assert '"error_type": "RuntimeError"' in result.stderr
    assert "Traceback" in result.stderr
    assert env.closes == 1


# AC-12: signals


async def test_a_signal_sets_stop_and_a_second_one_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    exits: list[int] = []
    monkeypatch.setattr(cli.os, "_exit", exits.append)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    cli.install_stop_handlers(loop, stop)
    try:
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), timeout=2)
        assert exits == []
        os.kill(os.getpid(), signal.SIGINT)
        for _ in range(100):
            if exits:
                break
            await asyncio.sleep(0.01)
        assert exits == [1]
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)


# AC-13 and AC-14: input checks before any connection


def test_submit_refuses_an_empty_article(env: type[FakeStore], tmp_path: Path) -> None:
    path = tmp_path / "empty.md"
    path.write_text("  \n", encoding="utf-8")
    result = runner.invoke(cli.app, ["submit", str(path)])
    assert result.exit_code == 2
    assert "empty" in result.stderr
    assert env.connects == 0


def test_submit_refuses_an_article_over_the_limit(
    env: type[FakeStore], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS", "10")
    path = tmp_path / "long.md"
    path.write_text("A long enough article body.", encoding="utf-8")
    assert runner.invoke(cli.app, ["submit", str(path)]).exit_code == 2
    assert env.connects == 0


def test_submit_refuses_an_article_with_a_nul_character(env: type[FakeStore], tmp_path: Path) -> None:
    # The store refuses NUL with a ValueError (a caller bug), so submit must check first and exit 2 cleanly.
    path = tmp_path / "nul.md"
    path.write_text("Paris is the capital of France.\x00 It has the Eiffel Tower.", encoding="utf-8")
    result = runner.invoke(cli.app, ["submit", str(path)])
    assert result.exit_code == 2
    assert "the article contains a NUL character" in result.stderr
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert env.connects == 0


def test_submit_needs_a_database_url(env: type[FakeStore], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACTCHECK_DATABASE_URL")
    path = tmp_path / "a.md"
    path.write_text("Grace Hopper was born in 1906.", encoding="utf-8")
    assert runner.invoke(cli.app, ["submit", str(path)]).exit_code == 2


def test_submit_exits_1_when_the_database_is_down(env: type[FakeStore], tmp_path: Path) -> None:
    env.connect_error = StoreUnavailable("connection refused")
    path = tmp_path / "a.md"
    path.write_text("Grace Hopper was born in 1906.", encoding="utf-8")
    result = runner.invoke(cli.app, ["submit", str(path)])
    assert result.exit_code == 1
    assert "connection refused" in result.stderr


@pytest.mark.parametrize("bad", ["abc", "A" * 64, "a" * 63, "g" * 64])
def test_status_refuses_a_malformed_id(env: type[FakeStore], bad: str) -> None:
    result = runner.invoke(cli.app, ["status", bad])
    assert result.exit_code == 2
    assert "Not an article ID" in result.stderr
    assert env.connects == 0


def test_status_needs_a_database_url(env: type[FakeStore], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACTCHECK_DATABASE_URL")
    assert runner.invoke(cli.app, ["status", "a" * 64]).exit_code == 2


def test_status_exits_1_when_the_database_is_down(env: type[FakeStore]) -> None:
    env.connect_error = StoreUnavailable("connection refused")
    assert runner.invoke(cli.app, ["status", "a" * 64]).exit_code == 1
