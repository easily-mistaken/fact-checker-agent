"""Fixtures for the `db` tests (spec 0007, AC-20): a migrated test database, truncated before each test.

The URL comes from FACTCHECK_TEST_DATABASE_URL (env or `.env`), read once at import, before the
root `isolated_env` fixture clears `FACTCHECK_` variables. Unset, every `db` test is skipped.
"""

import logging
from collections.abc import AsyncIterator, Iterator

import pytest
import structlog
from db_support import store_settings
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Engine, create_engine, pool, text

from factcheck.db.migrate import upgrade
from factcheck.db.store import PostgresStore


class TestDatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FACTCHECK_", env_file=".env", extra="ignore")

    test_database_url: str | None = None


TEST_DATABASE_URL = TestDatabaseSettings().test_database_url


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if TEST_DATABASE_URL:
        return
    skip = pytest.mark.skip(reason="FACTCHECK_TEST_DATABASE_URL not set")
    for item in items:
        if item.get_closest_marker("db"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def database_url() -> str:
    assert TEST_DATABASE_URL, "db tests run only when FACTCHECK_TEST_DATABASE_URL is set"
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
def migrated(database_url: str) -> str:
    """`upgrade head` once per session, against the test URL only (passed through config.attributes)."""
    upgrade(database_url)
    return database_url


@pytest.fixture(scope="session")
def raw(migrated: str) -> Iterator[Engine]:
    """A sync engine for raw SQL that bypasses the Store."""
    engine = create_engine(migrated, poolclass=pool.NullPool)
    yield engine
    engine.dispose()


@pytest.fixture
def clean(raw: Engine) -> None:
    with raw.begin() as conn:
        conn.execute(text("TRUNCATE articles CASCADE"))


@pytest.fixture
async def store(migrated: str, clean: None) -> AsyncIterator[PostgresStore]:
    s = await PostgresStore.connect(store_settings(migrated))
    yield s
    await s.aclose()


@pytest.fixture(autouse=True)
def all_levels() -> Iterator[None]:
    """Let debug events through in every `db` test, whatever ran before it.

    A CLI test configures structlog at INFO for the rest of the session, which would hide debug events
    (`store.vote_saved` for a failed vote, `queue.heartbeat`) from `capture_logs` and make the logging
    tests depend on test order. The saved config is restored after each test.
    """
    saved = structlog.get_config()
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG))
    yield
    structlog.configure(**saved)
