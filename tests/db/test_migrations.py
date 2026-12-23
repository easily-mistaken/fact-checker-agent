"""Migrations against real Postgres: upgrade, current, no drift, downgrade (specs 0007, 0008 AC-3, 0011 AC-14)."""

import hashlib
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from test_constraints import BASE, insert
from typer.testing import CliRunner

from factcheck.cli import app
from factcheck.db.migrate import alembic_config, current_revision, upgrade
from factcheck.models import RUNNING_STATUSES

pytestmark = pytest.mark.db

TABLES = {"articles", "extractions", "claims", "votes", "reports", "article_events"}
LEASE_COLUMNS = {"lease_token", "lease_owner", "lease_expires_at", "available_at"}
LEASE_CHECKS = {
    "ck_articles_lease_all_or_none",
    "ck_articles_lease_running",
    "ck_articles_lease_terminal",
    "ck_articles_lease_owner",
}
HEAD = "0004"
runner = CliRunner()


def test_upgrade_twice_is_a_no_op_and_current_is_the_head(migrated: str) -> None:
    upgrade(migrated)
    upgrade(migrated)
    assert current_revision(migrated) == HEAD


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
    assert current.output.strip() == HEAD


def test_downgrade_drops_the_schema_and_upgrade_restores_it(migrated: str, raw: Engine) -> None:
    config = alembic_config(migrated)
    try:
        command.downgrade(config, "base")
        assert current_revision(migrated) is None
        assert not TABLES & set(inspect(raw).get_table_names())
    finally:
        upgrade(migrated)
    assert set(inspect(raw).get_table_names()) >= TABLES
    assert current_revision(migrated) == HEAD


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


def _insert_vote(raw: Engine, attempts: int) -> None:
    with raw.begin() as conn:
        for table in ("articles", "extractions", "claims"):
            insert(conn, table, BASE[table])
        insert(conn, "votes", BASE["votes"] | {"attempts": attempts})


def _vote_attempts(raw: Engine) -> int:
    with raw.connect() as conn:
        return conn.execute(text("SELECT attempts FROM votes")).scalar_one()


def test_0003_widens_vote_attempts_and_its_downgrade_caps_them(migrated: str, raw: Engine, clean: None) -> None:
    """covers: spec 0011 AC-14 (attempts >= 1 after 0003; the downgrade caps at 2 and restores IN (1, 2))."""
    _insert_vote(raw, 4)
    assert _vote_attempts(raw) == 4
    config = alembic_config(migrated)
    try:
        command.downgrade(config, "0002")
        assert _vote_attempts(raw) == 2
        with pytest.raises(IntegrityError, match="ck_votes_attempts"), raw.begin() as conn:
            conn.execute(text("UPDATE votes SET attempts = 3"))
    finally:
        upgrade(migrated)
    with pytest.raises(IntegrityError, match="ck_votes_attempts"), raw.begin() as conn:
        conn.execute(text("UPDATE votes SET attempts = 0"))


def _event_state(raw: Engine) -> tuple[int, int]:
    with raw.connect() as conn:
        seq = conn.execute(text("SELECT event_seq FROM articles")).scalar_one()
        events = conn.execute(text("SELECT count(*) FROM article_events")).scalar_one()
    return seq, events


def test_0004_keeps_existing_articles_at_event_seq_0_with_no_events(migrated: str, raw: Engine, clean: None) -> None:
    """covers: spec 0014 AC-3 (an article stored before 0004 has event_seq 0 and no events)."""
    config = alembic_config(migrated)
    try:
        command.downgrade(config, "0003")
        with raw.begin() as conn:
            insert(conn, "articles", BASE["articles"])
    finally:
        upgrade(migrated)
    assert _event_state(raw) == (0, 0)


def test_0004_downgrade_drops_the_event_log_and_upgrade_restores_it(migrated: str, raw: Engine, clean: None) -> None:
    """covers: spec 0014 AC-3 (the downgrade removes `article_events` and `articles.event_seq`)."""
    config = alembic_config(migrated)
    try:
        command.downgrade(config, "0003")
        insp = inspect(raw)
        assert "article_events" not in insp.get_table_names()
        assert "event_seq" not in {c["name"] for c in insp.get_columns("articles")}
        assert "ck_articles_event_seq" not in {c["name"] for c in insp.get_check_constraints("articles")}
    finally:
        upgrade(migrated)
    insp = inspect(raw)
    assert {c["name"] for c in insp.get_check_constraints("article_events")} == {
        "ck_article_events_seq",
        "ck_article_events_kind",
        "ck_article_events_data_kind",
    }
    assert insp.get_pk_constraint("article_events")["constrained_columns"] == ["article_id", "seq"]
    assert [ix["name"] for ix in insp.get_indexes("article_events")] == [], "the primary key serves seq > N reads"
    (fk,) = insp.get_foreign_keys("article_events")
    assert (fk["referred_table"], fk.get("options", {}).get("ondelete")) == ("articles", "CASCADE")
