"""Alembic environment: online migrations with a sync psycopg engine (spec 0007, AC-4).

The URL comes from `config.attributes["url"]` (set by `factcheck db upgrade` and the test fixture),
and falls back to `Settings().require_database_url()` only for the bare `alembic` command.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from factcheck.config import Settings
from factcheck.db.schema import metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _url() -> str:
    url: object = config.attributes.get("url")
    if isinstance(url, str):
        return url
    return Settings().require_database_url()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("offline (--sql) migrations are not supported; run against a database")
run_migrations_online()
