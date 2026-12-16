"""Run the packaged Alembic migrations from code (spec 0007, AC-5). No ini file, works from any directory."""

from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import create_engine, make_url, pool
from sqlalchemy.exc import SQLAlchemyError

import factcheck.db.migrations


class MigrationError(Exception):
    """A connection or migration failure. The message names the original exception, password masked."""


def mask_password(message: str, url: str) -> str:
    """Replace the URL's password with `***` anywhere in `message`."""
    password = make_url(url).password
    return message.replace(str(password), "***") if password else message


def alembic_config(url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(factcheck.db.migrations.__file__).parent))
    config.attributes["url"] = url
    return config


def _failure(exc: Exception, url: str) -> MigrationError:
    return MigrationError(f"{type(exc).__name__}: {mask_password(str(exc), url)}")


def upgrade(url: str) -> None:
    """`alembic upgrade head`. A second run is a no op."""
    try:
        command.upgrade(alembic_config(url), "head")
    except (SQLAlchemyError, psycopg.Error, CommandError, OSError) as exc:
        raise _failure(exc, url) from exc


def current_revision(url: str) -> str | None:
    """The revision the database is at, or None before the first upgrade."""
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    except (SQLAlchemyError, psycopg.Error, OSError) as exc:
        raise _failure(exc, url) from exc
    finally:
        engine.dispose()
