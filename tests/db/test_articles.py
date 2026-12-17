"""Articles: create, read, transition, mark failed, against real Postgres (spec 0007, AC-8 to AC-11)."""

import asyncio
from datetime import datetime

import pytest
from db_support import BODY, K, body, extraction, ok_vote, report_for, store_settings, tallied
from sqlalchemy import Engine, text

from factcheck.config import ConfigError
from factcheck.db.store import PostgresStore
from factcheck.models import ArticleStatus
from factcheck.pipeline.extract import article_id_for
from factcheck.store import ArticleNotFound, StoreUnavailable

pytestmark = pytest.mark.db


async def test_create_then_read_back(store: PostgresStore) -> None:
    article, created = await store.create_article(BODY, k=K)
    assert created
    assert article.id == article_id_for(BODY)
    assert (article.body, article.status, article.k, article.attempts) == (BODY, "queued", K, 0)
    assert (article.last_error_type, article.last_error) == (None, None)
    assert article.created_at.tzinfo is not None
    assert await store.get_article(article.id) == article


async def test_get_article_missing_is_none(store: PostgresStore) -> None:
    assert await store.get_article("0" * 64) is None


async def test_duplicate_create_returns_the_stored_article_with_its_own_k(store: PostgresStore) -> None:
    first, _ = await store.create_article(BODY, k=3)
    assert await store.transition(first.id, "extracting")
    again, created = await store.create_article(BODY, k=5)
    assert not created
    assert (again.k, again.status, again.attempts) == (3, "extracting", 1)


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


async def test_happy_path_statuses_and_attempts(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=1)
    aid = article.id
    assert await store.transition(aid, "extracting")
    assert not await store.transition(aid, "verifying"), "guard: no extraction yet"
    ext = extraction(BODY, n_claims=1)
    await store.save_extraction(ext)
    assert await store.transition(aid, "verifying")
    assert not await store.transition(aid, "synthesising"), "guard: a claim is pending"
    claim_id = ext.claims[0].id
    vote = ok_vote(claim_id, 0)
    await store.save_vote(vote)
    await store.save_claim_tally(tallied(claim_id, [vote], k=1))
    assert await store.transition(aid, "synthesising")
    assert not await store.transition(aid, "done"), "guard: no report yet"
    await store.save_report(report_for(aid, ["supported"]))
    assert await store.transition(aid, "done")
    final = await store.get_article(aid)
    assert final is not None
    assert (final.status, final.attempts) == ("done", 1)
    assert final.updated_at > final.created_at


@pytest.mark.parametrize("to", ["queued", "verifying", "synthesising", "done"])
async def test_illegal_or_self_moves_from_queued_return_false(store: PostgresStore, to: ArticleStatus) -> None:
    article, _ = await store.create_article(BODY, k=K)
    assert not await store.transition(article.id, to)
    after = await store.get_article(article.id)
    assert after is not None
    assert (after.status, after.attempts, after.updated_at) == ("queued", 0, article.updated_at)


async def test_done_is_terminal(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=1)
    await store.save_extraction(extraction(BODY, n_claims=0))
    await store.save_report(report_for(article.id, []))
    assert await store.transition(article.id, "synthesising")
    assert await store.transition(article.id, "done")
    for to in ("queued", "extracting", "verifying", "synthesising", "done"):
        assert not await store.transition(article.id, to)
    assert not await store.mark_failed(article.id, error_type="X", error="y")


async def test_transition_to_failed_is_refused(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=K)
    with pytest.raises(ValueError, match="mark_failed"):
        await store.transition(article.id, "failed")


async def test_transition_and_mark_failed_raise_for_a_missing_article(store: PostgresStore) -> None:
    with pytest.raises(ArticleNotFound) as caught:
        await store.transition("1" * 64, "extracting")
    assert caught.value.article_id == "1" * 64
    with pytest.raises(ArticleNotFound):
        await store.mark_failed("1" * 64, error_type="X", error="y")


async def test_two_racing_starts_give_one_winner_and_one_attempt(store: PostgresStore) -> None:
    for n in range(5):
        article, _ = await store.create_article(body(n), k=K)
        outcomes = await asyncio.gather(*(store.transition(article.id, "extracting") for _ in range(2)))
        assert sorted(outcomes) == [False, True]
        after = await store.get_article(article.id)
        assert after is not None
        assert after.attempts == 1


async def test_mark_failed_truncates_and_requeue_keeps_everything(store: PostgresStore, raw: Engine) -> None:
    article, _ = await store.create_article(BODY, k=1)
    aid = article.id
    assert not await store.mark_failed(aid, error_type="X", error="y"), "queued cannot fail"
    assert await store.transition(aid, "extracting")
    ext = extraction(BODY, n_claims=1)
    await store.save_extraction(ext)
    assert await store.transition(aid, "verifying")
    await store.save_vote(ok_vote(ext.claims[0].id, 0))
    assert await store.mark_failed(aid, error_type="LLMTimeout", error="é" * 1500)
    failed = await store.get_article(aid)
    assert failed is not None
    assert (failed.status, failed.last_error_type, failed.last_error) == ("failed", "LLMTimeout", "é" * 1000)
    assert not await store.mark_failed(aid, error_type="Other", error="again")

    assert await store.transition(aid, "queued")
    requeued = await store.get_article(aid)
    assert requeued is not None
    assert (requeued.status, requeued.attempts) == ("queued", 1)
    assert (requeued.last_error_type, requeued.last_error) == ("LLMTimeout", "é" * 1000)
    with raw.connect() as conn:
        counts = conn.execute(
            text(
                "SELECT (SELECT count(*) FROM extractions), (SELECT count(*) FROM claims), (SELECT count(*) FROM votes)"
            )
        ).one()
    assert tuple(counts) == (1, 1, 1)
    assert await store.transition(aid, "verifying"), "resume skips extraction"
    again = await store.get_article(aid)
    assert again is not None
    assert again.attempts == 2


async def test_updated_at_moves_on_each_change(store: PostgresStore) -> None:
    article, _ = await store.create_article(BODY, k=K)
    stamps: list[datetime] = [article.updated_at]
    for to in ("extracting", "queued", "extracting"):
        assert await store.transition(article.id, to)
        after = await store.get_article(article.id)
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
