"""The schema metadata, checked offline (spec 0007, AC-3).

`alembic check` and the constraint tests cover the live database. These pin the rules a reader of
`schema.py` relies on without a database: six tables, every CHECK named once by the convention,
no anonymous constraints, and no native ENUM types.
"""

import re

import pytest
from sqlalchemy import CheckConstraint, Enum, ForeignKeyConstraint, PrimaryKeyConstraint, UniqueConstraint

from factcheck.db.schema import NAMING_CONVENTION, metadata

# covers: AC-3 (CHECK counts per table from the spec's CHECK constraints list; spec 0008 adds four lease CHECKs;
# spec 0014 adds ck_articles_event_seq and the three article_events CHECKs)
CHECKS_PER_TABLE = {"articles": 12, "extractions": 3, "claims": 10, "votes": 7, "reports": 5, "article_events": 3}


def test_metadata_holds_exactly_the_six_tables() -> None:
    # covers: AC-3
    assert set(metadata.tables) == set(CHECKS_PER_TABLE)


def test_metadata_uses_the_specced_naming_convention() -> None:
    # covers: AC-3
    assert dict(metadata.naming_convention) == {
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "ix": "ix_%(table_name)s_%(column_0_name)s",
    }
    assert dict(metadata.naming_convention) == NAMING_CONVENTION


@pytest.mark.parametrize("table", sorted(CHECKS_PER_TABLE))
def test_each_table_has_the_specced_number_of_checks(table: str) -> None:
    # covers: AC-3
    checks = [c for c in metadata.tables[table].constraints if isinstance(c, CheckConstraint)]
    assert len(checks) == CHECKS_PER_TABLE[table]


@pytest.mark.parametrize("table", sorted(CHECKS_PER_TABLE))
def test_every_check_is_named_once_by_the_convention(table: str) -> None:
    # covers: AC-3 (short names only, so the prefix appears exactly once)
    for check in (c for c in metadata.tables[table].constraints if isinstance(c, CheckConstraint)):
        name = str(check.name)
        assert re.fullmatch(rf"ck_{table}_[a-z0-9_]+", name), name
        assert name.count("ck_") == 1, f"{name} was declared with its full name, so the prefix doubled"


def test_check_names_are_unique_across_the_schema() -> None:
    # covers: AC-3
    names = [str(c.name) for t in metadata.tables.values() for c in t.constraints if isinstance(c, CheckConstraint)]
    assert len(names) == len(set(names)) == sum(CHECKS_PER_TABLE.values())


@pytest.mark.parametrize("table", sorted(CHECKS_PER_TABLE))
def test_keys_follow_the_convention(table: str) -> None:
    # covers: AC-3
    for constraint in metadata.tables[table].constraints:
        name = str(constraint.name)
        if isinstance(constraint, PrimaryKeyConstraint):
            assert name == f"pk_{table}"
        elif isinstance(constraint, ForeignKeyConstraint):
            assert name.startswith(f"fk_{table}_"), name
        elif isinstance(constraint, UniqueConstraint):
            assert name.startswith(f"uq_{table}_"), name


def test_no_column_uses_a_native_enum() -> None:
    # covers: AC-3 (statuses and verdicts are text with CHECKs, never Postgres ENUM types)
    enums = [f"{t.name}.{c.name}" for t in metadata.tables.values() for c in t.columns if isinstance(c.type, Enum)]
    assert enums == []


def test_articles_has_the_queue_lease_checks_and_partial_indexes() -> None:
    # covers: spec 0008 AC-3
    articles = metadata.tables["articles"]
    checks = {str(c.name) for c in articles.constraints if isinstance(c, CheckConstraint)}
    assert checks >= {
        "ck_articles_lease_all_or_none",
        "ck_articles_lease_running",
        "ck_articles_lease_terminal",
        "ck_articles_lease_owner",
    }
    indexes = {str(ix.name): ix for ix in articles.indexes}
    assert [c.name for c in indexes["ix_articles_claimable"].columns] == ["available_at", "created_at"]
    assert [c.name for c in indexes["ix_articles_lease_expires_at"].columns] == ["lease_expires_at"]
    assert all(ix.dialect_options["postgresql"]["where"] is not None for ix in indexes.values())
