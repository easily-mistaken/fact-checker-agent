"""`factcheck db upgrade` and `db current` exit codes, offline (spec 0007, AC-5). The live paths are in tests/db/."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from factcheck.cli import app
from factcheck.db.migrate import alembic_config, mask_password

runner = CliRunner()

# Port 1 on localhost refuses at once, so this fails fast without any database.
REFUSED = "postgresql+psycopg://factcheck:hunter2@127.0.0.1:1/factcheck"


@pytest.fixture(autouse=True)
def no_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here


@pytest.mark.parametrize("command", ["upgrade", "current"])
def test_missing_url_exits_2_naming_the_variable(command: str) -> None:
    result = runner.invoke(app, ["db", command])
    assert result.exit_code == 2
    assert "FACTCHECK_DATABASE_URL" in result.output


@pytest.mark.parametrize("command", ["upgrade", "current"])
def test_non_psycopg_url_exits_2(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", "postgresql://u:p@localhost/db")
    result = runner.invoke(app, ["db", command])
    assert result.exit_code == 2
    assert "postgresql+psycopg://" in result.output


@pytest.mark.parametrize("command", ["upgrade", "current"])
def test_connection_failure_exits_1_with_the_type_and_no_password(
    command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", REFUSED)
    result = runner.invoke(app, ["db", command])
    assert result.exit_code == 1
    assert "OperationalError" in result.output
    assert "hunter2" not in result.output


def test_mask_password_hides_every_occurrence() -> None:
    message = f"could not use {REFUSED} (password hunter2)"
    masked = mask_password(message, REFUSED)
    assert "hunter2" not in masked
    assert masked.count("***") == 2
    assert mask_password("no password here", "postgresql+psycopg://u@h/db") == "no password here"


def test_alembic_config_uses_the_packaged_scripts_and_the_given_url() -> None:
    config = alembic_config(REFUSED)
    location = Path(config.get_main_option("script_location") or "")
    assert (location / "env.py").is_file()
    assert (location / "versions" / "0001_initial.py").is_file()
    assert config.attributes["url"] == REFUSED
    assert config.config_file_name is None
