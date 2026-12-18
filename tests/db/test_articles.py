"""Articles: create, read, fenced transition and mark failed, on real Postgres (spec 0007 AC-8 to AC-11, spec 0008).

Every status write claims first through the `claim` helper and passes the lease token.
"""

import asyncio
import uuid
from datetime import datetime

import pytest
from db_support import BODY, K, body, claim, extraction, ok_vote, report_for, store_settings, tallied
from sqlalchemy import Engine, text

from factcheck.config import ConfigError
from factcheck.db.store import PostgresStore
from factcheck.models import ArticleStatus
from factcheck.pipeline.extract import article_id_for
from factcheck.store import ArticleNotFound, LeaseLost, StoreUnavailable

pytestmark = pytest.mark.db

OTHER_TOKEN = str(uuid.uuid4())


async def test_create_then_read_back(store: PostgresStore) -> None:
    article, created = await store.create_article(BODY, k=K)
    assert created
    assert article.id == article_id_for(BODY)
    assert (article.body, article.status, article.k, article.attempts) == (BODY, "queued", K, 0)
    assert (article.last_error_type, article.last_error) == (None, None)
    assert (article.lease_owner, article.lease_expires_at) == (None, None)
    assert article.created_at.tzinfo is not None
    assert article.available_at.tzinfo is not None
    assert await store.get_article(article.id) == article


async def test_get_article_missing_is_none(store: PostgresStore) -> None:
    assert await store.get_article("0" * 64) is None


async def test_duplicate_create_returns_the_stored_article_with_its_own_k(store: PostgresStore) -> None:
    lease = await claim(store, BODY, k=3)
    assert await store.transition(lease.article.id, "extracting", lease_token=lease.token)
    again, created = await store.create_article(BODY, k=5)
    assert not created
    assert (again.k, again.status, again.attempts, again.lease_owner) == (3, "extracting", 1, "test-worker")


async def test_ten_concurrent_creates_make_one_row(store: PostgresStore, raw: Engine) -> None:
    results = await asyncio.gather(*(store.create_article(BODY, k=K) for _ in range(10)))
    assert sum(created for _, created in results) == 1
    assert len({a.id for a, _ in results}) == 1
    with raw.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM articles")).scalar_one() == 1


@pytest.mark.parametrize(
    ("text_", "k"),
    [("", 3), ("a\x00b", 3), ("  padded  ", 3), ("crlf\r\nline", 3), ("ok", 2), ("ok", 0), ("ok", 101), ("ok", -1)],
)
async def test_create_rejects_bad_input_and_writes_nothing(
    store: PostgresStore, raw: Engine, text_: str, k: int
) -> None:
    with pytest.raises(ValueError, match=r"body|k"):
        await store.create_article(text_, k=k)
    with raw.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM articles")).scalar_one() == 0


async def test_happy_path_statuses_attempts_and_lease(store: PostgresStore, raw: Engine) -> None:
    lease = await claim(store, BODY, k=1)
    aid, token = lease.article.id, lease.token
    assert (lease.article.status, lease.article.attempts) == ("queued", 1)
    assert await store.transition(aid, "extracting", lease_token=token)
    assert not await store.transition(aid, "verifying", lease_token=token), "guard: no extraction yet"
    ext = extraction(BODY, n_claims=1)
    await store.save_extraction(ext)
    assert await store.transition(aid, "verifying", lease_token=token)
    assert not await store.transition(aid, "synthesising", lease_token=token), "guard: a claim is pending"
    claim_id = ext.claims[0].id
    vote = ok_vote(claim_id, 0)
    await store.save_vote(vote)
    await store.save_claim_tally(tallied(claim_id, [vote], k=1))
    assert await store.transition(aid, "synthesising", lease_token=token)
    assert not await store.transition(aid, "done", lease_token=token), "guard: no report yet"
    await store.save_report(report_for(aid, ["supported"]))
    assert await store.transition(aid, "done", lease_token=token)
    final = await store.get_article(aid)
    assert final is not None
    assert (final.status, final.attempts) == ("done", 1)
    assert (final.lease_owner, final.lease_expires_at) == (None, None)
    assert final.updated_at > final.created_at
    with raw.connect() as conn:
        assert conn.execute(text("SELECT lease_token FROM articles")).scalar_one() is None
    result = await store.get_result(aid)
    assert result is not None
    assert result.extraction == ext


async def test_claim_sets_a_lease_on_the_database_clock(store: PostgresStore, raw: Engine) -> None:
    lease = await claim(store, BODY, worker_id="host-7-ab12", lease_s=90)
    assert lease.article.lease_owner == "host-7-ab12"
    assert lease.article.lease_expires_at is not None
    with raw.connect() as conn:
        row = conn.execute(
            text("SELECT lease_token, lease_expires_at - now() AS left FROM articles WHERE id = :id"),
            {"id": lease.article.id},
        ).one()
    assert str(row.lease_token) == lease.token
    assert 85 < row.left.total_seconds() <= 91


async def test_claim_next_with_nothing_queued_is_none(store: PostgresStore) -> None:
    assert await store.claim_next(worker_id="w", lease_s=60, max_attempts=3) is None
    lease = await claim(store, BODY)
    assert await store.claim_next(worker_id="w", lease_s=60, max_attempts=3) is None, "already leased"
    assert lease.article.attempts == 1


async def test_claim_next_takes_the_oldest_available_first(store: PostgresStore, raw: Engine) -> None:
    ids = [(await store.create_article(body(n), k=K))[0].id for n in range(3)]
    with raw.begin() as conn:
        conn.execute(
            text("UPDATE articles SET available_at = now() - interval '1 hour' WHERE id = :id"), {"id": ids[2]}
        )
    order = [await store.claim_next(worker_id="w", lease_s=60, max_attempts=3) for _ in range(3)]
    assert [lease.article.id for lease in order if lease is not None] == [ids[2], ids[0], ids[1]]


async def test_claim_next_breaks_an_available_at_tie_by_created_at(store: PostgresStore, raw: Engine) -> None:
    """covers: AC-7 (`ORDER BY available_at, created_at`): equal availability falls back to the older row."""
    ids = [(await store.create_article(body(n), k=K))[0].id for n in range(3)]
    with raw.begin() as conn:
        conn.execute(text("UPDATE articles SET available_at = now() - interval '1 hour'"))
        for hours_old, aid in ((3, ids[1]), (2, ids[2]), (1, ids[0])):
            conn.execute(
                text("UPDATE articles SET created_at = now() - make_interval(hours => :h) WHERE id = :id"),
                {"h": hours_old, "id": aid},
            )
    order = [await store.claim_next(worker_id="w", lease_s=60, max_attempts=3) for _ in range(3)]
    assert [lease.article.id for lease in order if lease is not None] == [ids[1], ids[2], ids[0]]


async def test_every_claim_issues_a_fresh_token_and_stores_it(store: PostgresStore, raw: Engine) -> None:
    """covers: AC-7 (a new `uuid4()` per claim, written to the row, equal to `Lease.token`)."""
    tokens: list[str] = []
    lease = await claim(store, BODY)
    for _ in range(3):
        with raw.connect() as conn:
            stored = conn.execute(
                text("SELECT lease_token FROM articles WHERE id = :id"), {"id": lease.article.id}
            ).scalar_one()
        assert str(stored) == lease.token
        tokens.append(lease.token)
        await store.requeue(lease.article.id, lease_token=lease.token)
        again = await store.claim_next(worker_id="w", lease_s=60, max_attempts=10)
        assert again is not None
        lease = again
    assert len(set(tokens)) == len(tokens), "no two claims share a token"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"worker_id": ""},
        {"worker_id": "   "},
        {"worker_id": "x" * 201},
        {"worker_id": "a\x00b"},
        {"lease_s": 0},
        {"lease_s": 86401},
        {"max_attempts": 0},
        {"max_attempts": 101},
    ],
)
async def test_claim_next_rejects_bad_arguments_and_writes_nothing(
    store: PostgresStore, kwargs: dict[str, object]
) -> None:
    article, _ = await store.create_article(BODY, k=K)
    args: dict[str, object] = {"worker_id": "w", "lease_s": 60, "max_attempts": 3} | kwargs
    with pytest.raises(ValueError, match=r"worker_id|lease_s|max_attempts"):
        await store.claim_next(**args)  # pyright: ignore[reportArgumentType] -- values vary per case on purpose
    assert await store.get_article(article.id) == article


@pytest.mark.parametrize("to", ["verifying", "synthesising", "done"])
async def test_illegal_moves_from_a_claimed_article_return_false(store: PostgresStore, to: ArticleStatus) -> None:
    lease = await claim(store, BODY)
    assert not await store.transition(lease.article.id, to, lease_token=lease.token)
    after = await store.get_article(lease.article.id)
    assert after == lease.article


@pytest.mark.parametrize("to", ["queued", "failed"])
async def test_transition_to_queued_or_failed_is_refused(store: PostgresStore, to: ArticleStatus) -> None:
    lease = await claim(store, BODY)
    with pytest.raises(ValueError, match=r"mark_failed|requeue"):
        await store.transition(lease.article.id, to, lease_token=lease.token)


@pytest.mark.parametrize("token", ["not-a-uuid", OTHER_TOKEN.upper(), ""])
async def test_status_writes_reject_a_non_canonical_token(store: PostgresStore, token: str) -> None:
    lease = await claim(store, BODY)
    with pytest.raises(ValueError, match="canonical"):
        await store.transition(lease.article.id, "extracting", lease_token=token)
    with pytest.raises(ValueError, match="canonical"):
        await store.mark_failed(lease.article.id, lease_token=token, error_type="X", error="y")


async def test_a_wrong_token_or_no_lease_raises_lease_lost(store: PostgresStore) -> None:
    lease = await claim(store, BODY)
    with pytest.raises(LeaseLost) as caught:
        await store.transition(lease.article.id, "extracting", lease_token=OTHER_TOKEN)
    assert caught.value.article_id == lease.article.id
    with pytest.raises(LeaseLost):
        await store.mark_failed(lease.article.id, lease_token=OTHER_TOKEN, error_type="X", error="y")
    unleased, _ = await store.create_article(body(1), k=K)
    with pytest.raises(LeaseLost):
        await store.transition(unleased.id, "extracting", lease_token=OTHER_TOKEN)
    assert await store.get_article(lease.article.id) == lease.article


async def test_done_is_terminal_and_repeats_raise_lease_lost(store: PostgresStore) -> None:
    lease = await claim(store, BODY, k=1)
    aid, token = lease.article.id, lease.token
    await store.save_extraction(extraction(BODY, n_claims=0))
    await store.save_report(report_for(aid, []))
    assert await store.transition(aid, "synthesising", lease_token=token)
    assert await store.transition(aid, "done", lease_token=token)
    for to in ("extracting", "verifying", "synthesising", "done"):
        with pytest.raises(LeaseLost):
            await store.transition(aid, to, lease_token=token)
    with pytest.raises(LeaseLost):
        await store.mark_failed(aid, lease_token=token, error_type="X", error="y")


async def test_transition_and_mark_failed_raise_for_a_missing_article(store: PostgresStore) -> None:
    with pytest.raises(ArticleNotFound) as caught:
        await store.transition("1" * 64, "extracting", lease_token=OTHER_TOKEN)
    assert caught.value.article_id == "1" * 64
    with pytest.raises(ArticleNotFound):
        await store.mark_failed("1" * 64, lease_token=OTHER_TOKEN, error_type="X", error="y")


async def test_transition_no_longer_counts_attempts(store: PostgresStore) -> None:
    lease = await claim(store, BODY)
    outcomes = await asyncio.gather(
        *(store.transition(lease.article.id, "extracting", lease_token=lease.token) for _ in range(2))
    )
    assert sorted(outcomes) == [False, True]
    after = await store.get_article(lease.article.id)
    assert after is not None
    assert (after.status, after.attempts) == ("extracting", 1)


async def test_a_claimed_article_that_never_started_can_fail(store: PostgresStore) -> None:
    lease = await claim(store, BODY)
    await store.mark_failed(lease.article.id, lease_token=lease.token, error_type="Rejected", error="too long")
    failed = await store.get_article(lease.article.id)
    assert failed is not None
    assert (failed.status, failed.last_error_type, failed.lease_owner) == ("failed", "Rejected", None)


async def test_mark_failed_truncates_clears_the_lease_and_keeps_rows(store: PostgresStore, raw: Engine) -> None:
    lease = await claim(store, BODY, k=1)
    aid, token = lease.article.id, lease.token
    assert await store.transition(aid, "extracting", lease_token=token)
    ext = extraction(BODY, n_claims=1)
    await store.save_extraction(ext)
    assert await store.transition(aid, "verifying", lease_token=token)
    await store.save_vote(ok_vote(ext.claims[0].id, 0))
    assert await store.mark_failed(aid, lease_token=token, error_type="LLMTimeout", error="é" * 1500) is None
    failed = await store.get_article(aid)
    assert failed is not None
    assert (failed.status, failed.last_error_type, failed.last_error) == ("failed", "LLMTimeout", "é" * 1000)
    assert (failed.lease_owner, failed.lease_expires_at, failed.attempts) == (None, None, 1)
    with pytest.raises(LeaseLost):
        await store.mark_failed(aid, lease_token=token, error_type="Other", error="again")
    with raw.connect() as conn:
        counts = conn.execute(
            text(
                "SELECT (SELECT count(*) FROM extractions), (SELECT count(*) FROM claims), (SELECT count(*) FROM votes)"
            )
        ).one()
    assert tuple(counts) == (1, 1, 1)


async def test_updated_at_moves_on_each_change(store: PostgresStore) -> None:
    lease = await claim(store, BODY, k=1)
    aid, token = lease.article.id, lease.token
    stamps: list[datetime] = [lease.article.updated_at]
    await store.save_extraction(extraction(BODY, n_claims=0))
    for to in ("extracting", "verifying", "synthesising"):
        assert await store.transition(aid, to, lease_token=token)
        after = await store.get_article(aid)
        assert after is not None
        stamps.append(after.updated_at)
    assert stamps == sorted(stamps)
    assert len(set(stamps)) == len(stamps)


async def test_connect_needs_a_url() -> None:
    with pytest.raises(ConfigError, match="FACTCHECK_DATABASE_URL"):
        await PostgresStore.connect(store_settings(""))


async def test_connect_to_a_closed_port_is_unavailable() -> None:
    with pytest.raises(StoreUnavailable):
        await PostgresStore.connect(store_settings("postgresql+psycopg://factcheck:pw@127.0.0.1:1/factcheck"))
