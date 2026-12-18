"""Migrations against real Postgres: upgrade, current, no drift, downgrade (spec 0007, spec 0008 AC-3)."""

import hashlib
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from typer.testing import CliRunner

from factcheck.cli import app
from factcheck.db.migrate import alembic_config, current_revision, upgrade
from factcheck.models import RUNNING_STATUSES

pytestmark = pytest.mark.db

TABLES = {"articles", "extractions", "claims", "votes", "reports"}
LEASE_COLUMNS = {"lease_token", "lease_owner", "lease_expires_at", "available_at"}
LEASE_CHECKS = {
    "ck_articles_lease_all_or_none",
    "ck_articles_lease_running",
    "ck_articles_lease_terminal",
    "ck_articles_lease_owner",
}
runner = CliRunner()


def test_upgrade_twice_is_a_no_op_and_current_is_0002(migrated: str) -> None:
    upgrade(migrated)
    upgrade(migrated)
    assert current_revision(migrated) == "0002"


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
    assert current.output.strip() == "0002"


def test_downgrade_drops_the_schema_and_upgrade_restores_it(migrated: str, raw: Engine) -> None:
    config = alembic_config(migrated)
    try:
        command.downgrade(config, "base")
        assert current_revision(migrated) is None
        assert not TABLES & set(inspect(raw).get_table_names())
    finally:
        upgrade(migrated)
    assert set(inspect(raw).get_table_names()) >= TABLES
    assert current_revision(migrated) == "0002"


def test_0002_adds_the_lease_columns_checks_and_indexes(migrated: str, raw: Engine) -> None:
    insp = inspect(raw)
    assert {c["name"] for c in insp.get_columns("articles")} >= LEASE_COLUMNS
    assert {c["name"] for c in insp.get_check_constraints("articles")} >= LEASE_CHECKS
    indexes = {ix["name"]: ix for ix in insp.get_indexes("articles")}
    assert indexes["ix_articles_claimable"]["column_names"] == ["available_at", "created_at"]
    assert indexes["ix_articles_lease_expires_at"]["column_names"] == ["lease_expires_at"]


@pytest.mark.parametrize("status", sorted(RUNNING_STATUSES))
def test_0002_moves_rows_stranded_in_a_running_state_to_queued(
    migrated: str, raw: Engine, clean: None, status: str
) -> None:
    """covers: AC-3 (the stranded row UPDATE runs for every running status, keeps attempts, moves updated_at)."""
    config = alembic_config(migrated)
    body = "Stranded by older code."
    try:
        command.downgrade(config, "0001")
        assert not LEASE_COLUMNS & {c["name"] for c in inspect(raw).get_columns("articles")}
        with raw.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO articles (id, body, status, k, attempts, created_at, updated_at)"
                    " VALUES (encode(sha256(convert_to(:b, 'UTF8')), 'hex'), :b, :s, 3, 2,"
                    " now() - interval '1 hour', now() - interval '1 hour')"
                ),
                {"b": body, "s": status},
            )
    finally:
        upgrade(migrated)
    with raw.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, attempts, lease_token, lease_owner, lease_expires_at, available_at,"
                " now() - updated_at AS since_update FROM articles"
            )
        ).one()
    assert row.status == "queued"
    assert row.attempts == 2, "the migration keeps attempts"
    assert (row.lease_token, row.lease_owner, row.lease_expires_at) == (None, None, None)
    assert row.available_at is not None
    assert row.since_update.total_seconds() < 60, "updated_at moves to the migration time"
