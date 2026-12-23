"""The Store port and its errors, checked offline (spec 0007, AC-8; spec 0008, AC-4).

`PostgresStore` is the only implementation; these tests pin that it offers exactly the port's
methods with the same signatures, so the worker and API can depend on `Store` alone.
"""

import inspect

import pytest

from factcheck.db.store import PostgresStore
from factcheck.store import (
    ArticleNotFound,
    ClaimNotFound,
    LeaseLost,
    Store,
    StoreError,
    StoreIntegrityError,
    StoreUnavailable,
)

# covers: AC-8 (the API surface, plus aclose), with the queue methods of spec 0008 AC-4
PORT_METHODS = {
    "create_article",
    "get_article",
    "claim_next",
    "transition",
    "mark_failed",
    "heartbeat",
    "requeue",
    "requeue_failed",
    "save_extraction",
    "vote_tasks",
    "untallied_claims",
    "save_vote",
    "save_claim_tally",
    "save_report",
    "get_result",
    "aclose",
    "ping",  # spec 0010, AC-3
    "events_after",  # spec 0014, AC-10
}


# Pyright strict fails this file if PostgresStore stops satisfying the Store protocol.
_IMPLEMENTS_PORT: type[Store] = PostgresStore


def _declared(cls: type) -> set[str]:
    return {name for name, value in vars(cls).items() if not name.startswith("_") and inspect.isfunction(value)}


def test_the_port_declares_exactly_the_specced_methods() -> None:
    # covers: AC-8
    assert _declared(Store) == PORT_METHODS


@pytest.mark.parametrize("name", sorted(PORT_METHODS))
def test_every_port_method_is_async(name: str) -> None:
    # covers: AC-8
    assert inspect.iscoroutinefunction(getattr(Store, name))


@pytest.mark.parametrize("name", sorted(PORT_METHODS))
def test_postgres_store_implements_each_method_with_the_same_signature(name: str) -> None:
    # covers: AC-8
    implementation = getattr(PostgresStore, name)
    assert inspect.iscoroutinefunction(implementation)
    port = inspect.signature(getattr(Store, name))
    actual = inspect.signature(implementation)

    def shape(sig: inspect.Signature) -> list[tuple[str, str]]:
        return [(p.name, p.kind.name) for p in sig.parameters.values()]

    assert shape(actual) == shape(port)


def test_postgres_store_adds_no_other_public_instance_methods() -> None:
    # covers: AC-8 (connect is the one extra: the async constructor)
    assert _declared(PostgresStore) - PORT_METHODS == set()
    assert inspect.ismethod(PostgresStore.connect)


@pytest.mark.parametrize("error", [StoreUnavailable, ArticleNotFound, ClaimNotFound, StoreIntegrityError, LeaseLost])
def test_every_store_error_is_a_store_error(error: type[Exception]) -> None:
    # covers: AC-8 (callers catch StoreError at one boundary)
    assert issubclass(error, StoreError)
    assert issubclass(StoreError, Exception)


def test_not_found_errors_carry_their_ids() -> None:
    # covers: AC-8
    assert ArticleNotFound("a" * 64).article_id == "a" * 64
    assert ClaimNotFound("c1").claim_id == "c1"
    lost = LeaseLost("b" * 64)
    assert lost.article_id == "b" * 64
    assert "no longer holds the lease" in str(lost)


@pytest.mark.parametrize("name", ["transition", "mark_failed"])
def test_status_writes_require_a_keyword_lease_token(name: str) -> None:
    # covers: spec 0008 AC-4 (no status write without a token, except create_article and requeue_failed)
    token = inspect.signature(getattr(Store, name)).parameters["lease_token"]
    assert token.kind is inspect.Parameter.KEYWORD_ONLY
    assert token.default is inspect.Parameter.empty


def test_mark_failed_returns_none() -> None:
    # covers: spec 0008 AC-4
    assert inspect.signature(Store.mark_failed).return_annotation in (None, "None")


def test_integrity_error_carries_the_constraint_or_none() -> None:
    # covers: AC-8 (a constraint error names it; a data error, like a NUL character, has none)
    assert StoreIntegrityError("rejected", constraint="ck_votes_verdict").constraint == "ck_votes_verdict"
    assert StoreIntegrityError("bad value", constraint=None).constraint is None
