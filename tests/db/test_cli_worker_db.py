"""`factcheck submit`, `status`, and `worker --once` against real Postgres (spec 0009, AC-12 to AC-14, AC-17)."""

import json
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from typer.testing import CliRunner
from worker_support import ARTICLE, fake_llm

import factcheck.cli as cli
from factcheck.config import Settings, get_settings
from factcheck.llm.fake import FakeLLMClient
from factcheck.pipeline.extract import article_id_for

pytestmark = pytest.mark.db

runner = CliRunner()
AID = article_id_for(ARTICLE)


@pytest.fixture
def article_file(migrated: str, clean: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("FACTCHECK_LOG_FORMAT", "json")
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", migrated)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    path = tmp_path / "article.md"
    path.write_text("\r\n" + ARTICLE.replace("\n", "\r\n") + "\r\n\r\n", encoding="utf-8")  # canonicalised on submit
    return path


def submit(*args: str) -> dict[str, object]:
    result = runner.invoke(cli.app, ["submit", *args, "--json"])
    assert result.exit_code == 0, result.stderr
    return json.loads(result.stdout)


def fail_article(raw: Engine) -> None:
    with raw.begin() as conn:
        conn.execute(
            text(
                "UPDATE articles SET status = 'failed', attempts = 3, last_error_type = 'LLMTimeout',"
                " last_error = 'request timed out' WHERE id = :id"
            ),
            {"id": AID},
        )


def test_submit_twice_returns_the_same_article(article_file: Path) -> None:
    first = submit(str(article_file))
    assert first == {"article_id": AID, "created": True, "status": "queued", "attempts": 0, "k": 3}
    second = submit(str(article_file))
    assert second == first | {"created": False}


def test_submit_reads_stdin(article_file: Path) -> None:
    result = runner.invoke(cli.app, ["submit", "-"], input=ARTICLE)
    assert result.exit_code == 0, result.stderr
    assert AID in result.stdout
    assert "created true · status queued · attempts 0 · k 3" in result.stdout


def test_submit_notes_a_stored_k_that_differs(article_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    submit(str(article_file))
    monkeypatch.setenv("FACTCHECK_VOTES_K", "5")
    get_settings.cache_clear()  # a real second run is a new process
    result = runner.invoke(cli.app, ["submit", str(article_file), "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["k"] == 3
    assert "stored with k=3" in result.stderr


def test_a_failed_article_gets_a_hint_then_is_queued_with_retry_failed(article_file: Path, raw: Engine) -> None:
    submit(str(article_file))
    fail_article(raw)

    result = runner.invoke(cli.app, ["submit", str(article_file), "--json"])
    assert json.loads(result.stdout)["status"] == "failed"
    assert "--retry-failed" in result.stderr

    again = submit(str(article_file), "--retry-failed")
    assert (again["status"], again["attempts"], again["created"]) == ("queued", 0, False)


def test_status_of_an_unknown_article_exits_2(article_file: Path) -> None:
    result = runner.invoke(cli.app, ["status", "f" * 64])
    assert result.exit_code == 2
    assert "No article with id" in result.stderr


def test_status_shows_a_failed_article_and_its_error(article_file: Path, raw: Engine) -> None:
    submit(str(article_file))
    fail_article(raw)
    result = runner.invoke(cli.app, ["status", AID])
    assert result.exit_code == 0, result.stderr
    assert "status failed · attempts 3" in result.stdout
    assert "last error LLMTimeout: request timed out" in result.stdout
    assert "claims: not extracted yet" in result.stdout


def test_worker_once_runs_a_submitted_article_to_done(article_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[FakeLLMClient] = []

    def builder(settings: Settings) -> FakeLLMClient:
        built.append(fake_llm())
        return built[-1]

    monkeypatch.setattr(cli, "build_llm_client", builder)
    submit(str(article_file))

    result = runner.invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 0, result.stderr
    assert '"event": "worker.stopped"' in result.stderr

    status = runner.invoke(cli.app, ["status", AID])
    assert status.exit_code == 0, status.stderr
    assert "status done · attempts 1" in status.stdout
    assert "lease owner none" in status.stdout
    assert "claims 2 · supported 2 · refuted 0 · unverifiable 0 · failed 0 · pending 0" in status.stdout
    assert "Checked 2 claims: 2 supported, 0 refuted, 0 unverifiable." in status.stdout

    as_json = runner.invoke(cli.app, ["status", AID, "--json"])
    payload = json.loads(as_json.stdout)
    assert payload["article"]["status"] == "done"
    assert payload["report"]["source"] == "llm"
    assert "token" not in as_json.stdout.replace("tokens_in", "").replace("tokens_out", "")
