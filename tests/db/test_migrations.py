"""Migrations against real Postgres: upgrade, current, no drift, downgrade (spec 0007, AC-1, AC-4, AC-5)."""

import hashlib
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from typer.testing import CliRunner

from factcheck.cli import app
from factcheck.db.migrate import alembic_config, current_revision, upgrade

pytestmark = pytest.mark.db

TABLES = {"articles", "extractions", "claims", "votes", "reports"}
runner = CliRunner()


def test_upgrade_twice_is_a_no_op_and_current_is_0001(migrated: str) -> None:
    upgrade(migrated)
    upgrade(migrated)
    assert current_revision(migrated) == "0001"


def test_no_drift_between_the_schema_and_the_migration(migrated: str) -> None:
    command.check(alembic_config(migrated))  # raises if autogenerate finds a difference


def test_database_is_utf8_so_the_id_hash_matches_python(raw: Engine) -> None:
    with raw.connect() as conn:
        assert conn.execute(text("SHOW server_encoding")).scalar_one() == "UTF8"
        digest = conn.execute(text("SELECT encode(sha256(convert_to('é ✓', 'UTF8')), 'hex')")).scalar_one()
    assert digest == hashlib.sha256("é ✓".encode()).hexdigest()


def test_cli_upgrade_and_current(migrated: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACTCHECK_DATABASE_URL", migrated)
    first = runner.invoke(app, ["db", "upgrade"])
    second = runner.invoke(app, ["db", "upgrade"])
    current = runner.invoke(app, ["db", "current"])
    assert (first.exit_code, second.exit_code, current.exit_code) == (0, 0, 0)
    assert current.output.strip() == "0001"


def test_downgrade_drops_the_schema_and_upgrade_restores_it(migrated: str, raw: Engine) -> None:
    config = alembic_config(migrated)
    try:
        command.downgrade(config, "base")
        assert current_revision(migrated) is None
        assert not TABLES & set(inspect(raw).get_table_names())
    finally:
        upgrade(migrated)
    assert set(inspect(raw).get_table_names()) >= TABLES
    assert current_revision(migrated) == "0001"
