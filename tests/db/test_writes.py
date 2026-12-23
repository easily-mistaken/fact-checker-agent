"""Idempotent writes and reads: extraction, votes, tallies, report, get_result (spec 0007, AC-12 to AC-17)."""

import asyncio
import uuid

import pytest
from db_support import BODY, K, body, extraction, failed_vote, ok_vote, report_for, tallied
from db_support import claim as claim_article
from sqlalchemy import Engine, text

from factcheck.db.store import PostgresStore
from factcheck.models import Claim, ClaimVerdict, ExtractionResult, Verdict, VerdictCounts, VoteTask
from factcheck.pipeline.extract import article_id_for
from factcheck.store import ArticleNotFound, ClaimNotFound, StoreIntegrityError

pytestmark = pytest.mark.db


async def stored(store: PostgresStore, n_claims: int = 2, k: int = K, n: int = 0) -> ExtractionResult:
    text_ = body(n)
    await store.create_article(text_, k=k)
    ext = extraction(text_, n_claims=n_claims)
    assert await store.save_extraction(ext)
    return ext


def count(raw: Engine, table: str) -> int:
    with raw.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


# Extraction (AC-12)


async def test_second_extraction_is_ignored_and_the_first_claims_stay(store: PostgresStore, raw: Engine) -> None:
    first = await stored(store)
    second = extraction(BODY, n_claims=3)
    assert not await store.save_extraction(second)
    assert count(raw, "claims") == 2
    result = await store.get_result(first.article_id)
    assert result is not None
    assert result.extraction == first


async def test_concurrent_extractions_store_one(store: PostgresStore, raw: Engine) -> None:
    await store.create_article(BODY, k=K)
    outcomes = await asyncio.gather(*(store.save_extraction(extraction(BODY, n_claims=2)) for _ in range(5)))
    assert sorted(outcomes) == [False] * 4 + [True]
    assert count(raw, "claims") == 2


async def test_zero_claim_extraction_counts_as_done(store: PostgresStore) -> None:
    lease = await claim_article(store, BODY, k=K)
    ext = extraction(BODY, n_claims=0)
    assert await store.save_extraction(ext)
    assert await store.vote_tasks(ext.article_id) == []
    assert await store.transition(ext.article_id, "verifying", lease_token=lease.token)
    result = await store.get_result(ext.article_id)
    assert result is not None
    assert result.extraction == ext


async def test_extraction_needs_its_article(store: PostgresStore) -> None:
    with pytest.raises(ArticleNotFound):
        await store.save_extraction(extraction(BODY))


def _with_claims(ext: ExtractionResult, claims: list[Claim]) -> ExtractionResult:
    return ext.model_copy(update={"claims": claims})


@pytest.mark.parametrize("problem", ["other_article", "idx_gap", "idx_order", "not_uuid", "upper_uuid"])
async def test_bad_extraction_is_refused_before_writing(store: PostgresStore, raw: Engine, problem: str) -> None:
    await store.create_article(BODY, k=K)
    ext = extraction(BODY, n_claims=2)
    a, b = ext.claims
    claims = {
        "other_article": [a, b.model_copy(update={"article_id": article_id_for("other")})],
        "idx_gap": [a, b.model_copy(update={"idx": 2})],
        "idx_order": [b.model_copy(update={"idx": 0}), a.model_copy(update={"idx": 1})][::-1],
        "not_uuid": [a.model_copy(update={"id": "claim-0"}), b],
        "upper_uuid": [a.model_copy(update={"id": a.id.upper()}), b],
    }[problem]
    with pytest.raises(ValueError, match="claim"):
        await store.save_extraction(_with_claims(ext, claims))
    assert count(raw, "extractions") == 0


# Vote tasks and untallied claims (AC-13)


async def test_vote_tasks_list_every_missing_or_failed_sample_in_order(store: PostgresStore) -> None:
    ext = await stored(store)
    c0, c1 = ext.claims
    assert await store.vote_tasks(ext.article_id) == [
        VoteTask(claim=c, sample_idx=i) for c in (c0, c1) for i in range(K)
    ]
    await store.save_vote(ok_vote(c0.id, 1))
    await store.save_vote(failed_vote(c0.id, 2))
    tasks = await store.vote_tasks(ext.article_id)
    assert [(t.claim.id, t.sample_idx) for t in tasks] == [(c0.id, 0), (c0.id, 2), (c1.id, 0), (c1.id, 1), (c1.id, 2)]
    assert tasks[0].claim == c0, "claims come back field for field"


async def test_vote_tasks_and_untallied_need_an_article(store: PostgresStore) -> None:
    with pytest.raises(ArticleNotFound):
        await store.vote_tasks("2" * 64)
    with pytest.raises(ArticleNotFound):
        await store.untallied_claims("2" * 64)
    await store.create_article(BODY, k=K)
    assert await store.vote_tasks(article_id_for(BODY)) == []
    assert await store.untallied_claims(article_id_for(BODY)) == []


async def test_untallied_lists_claims_with_all_k_votes(store: PostgresStore) -> None:
    ext = await stored(store)
    c0, c1 = ext.claims
    votes = [ok_vote(c0.id, 2), failed_vote(c0.id, 0), ok_vote(c0.id, 1)]
    for v in votes:
        await store.save_vote(v)
    await store.save_vote(ok_vote(c1.id, 0))
    untallied = await store.untallied_claims(ext.article_id)
    assert len(untallied) == 1
    assert untallied[0].claim == c0
    assert untallied[0].votes == sorted(votes, key=lambda v: v.sample_idx)


# Votes (AC-14)


async def test_an_ok_vote_is_final_byte_for_byte(store: PostgresStore, raw: Engine) -> None:
    ext = await stored(store)
    claim_id = ext.claims[0].id
    first = ok_vote(claim_id, 0, "supported")
    assert await store.save_vote(first)
    with raw.connect() as conn:
        before = conn.execute(text("SELECT * FROM votes")).one()
    assert not await store.save_vote(ok_vote(claim_id, 0, "refuted"))
    assert not await store.save_vote(failed_vote(claim_id, 0))
    with raw.connect() as conn:
        after = conn.execute(text("SELECT * FROM votes")).one()
    assert after == before


async def test_a_failed_vote_is_replaced_by_ok_or_a_newer_failure(store: PostgresStore) -> None:
    ext = await stored(store)
    claim_id = ext.claims[0].id
    assert await store.save_vote(failed_vote(claim_id, 0, "first"))
    assert await store.save_vote(failed_vote(claim_id, 0, "second"))
    untallied = await store.untallied_claims(ext.article_id)
    assert untallied == []
    for i in (1, 2):
        await store.save_vote(ok_vote(claim_id, i))
    [owed] = await store.untallied_claims(ext.article_id)
    assert owed.votes[0].error == "second"
    assert await store.save_vote(ok_vote(claim_id, 0))
    [owed] = await store.untallied_claims(ext.article_id)
    assert [v.status for v in owed.votes] == ["ok", "ok", "ok"]


async def test_vote_checks_claim_and_sample_range(store: PostgresStore, raw: Engine) -> None:
    ext = await stored(store)
    with pytest.raises(ClaimNotFound) as caught:
        await store.save_vote(ok_vote(str(uuid.uuid4()), 0))
    assert caught.value.claim_id
    with pytest.raises(ClaimNotFound):
        await store.save_vote(ok_vote("not-a-uuid", 0))
    with pytest.raises(ValueError, match="sample_idx"):
        await store.save_vote(ok_vote(ext.claims[0].id, K))
    assert count(raw, "votes") == 0


async def test_a_nul_in_claim_text_is_a_store_integrity_error_and_writes_nothing(
    store: PostgresStore, raw: Engine
) -> None:
    # covers: AC-8 (a psycopg DataError maps to StoreIntegrityError with no constraint; the transaction rolls back)
    await store.create_article(BODY, k=K)
    ext = extraction(BODY, n_claims=2)
    bad = ext.model_copy(update={"claims": [ext.claims[0], ext.claims[1].model_copy(update={"text": "a\x00b"})]})
    with pytest.raises(StoreIntegrityError) as caught:
        await store.save_extraction(bad)
    assert caught.value.constraint is None
    assert (count(raw, "extractions"), count(raw, "claims")) == (0, 0)
    assert await store.save_extraction(ext), "the failed write left nothing behind, so a clean retry inserts"


async def test_a_nul_in_a_vote_raw_response_is_a_store_integrity_error(store: PostgresStore, raw: Engine) -> None:
    # covers: AC-8
    ext = await stored(store)
    vote = ok_vote(ext.claims[0].id, 0).model_copy(update={"raw_response": '{"x": "\x00"}'})
    with pytest.raises(StoreIntegrityError) as caught:
        await store.save_vote(vote)
    assert caught.value.constraint is None
    assert count(raw, "votes") == 0


async def test_votes_on_a_verified_claim_are_refused(store: PostgresStore) -> None:
    ext = await stored(store)
    claim_id = ext.claims[0].id
    votes = [ok_vote(claim_id, i) for i in range(K)]
    for v in votes:
        await store.save_vote(v)
    assert await store.save_claim_tally(tallied(claim_id, votes))
    assert not await store.save_vote(ok_vote(claim_id, 0, "refuted"))


async def test_a_vote_stores_every_request_its_call_sent(store: PostgresStore) -> None:
    """covers: spec 0011 AC-14 (attempts above 2 round trip through save_vote and get_result)."""
    ext = await stored(store)
    claim_id = ext.claims[0].id
    votes = [ok_vote(claim_id, 0).model_copy(update={"attempts": 4})]
    votes += [failed_vote(claim_id, 1).model_copy(update={"attempts": 8}), ok_vote(claim_id, 2)]
    for v in votes:
        assert await store.save_vote(v)
    [owed] = await store.untallied_claims(ext.article_id)
    assert [v.attempts for v in owed.votes] == [4, 8, 1]
    assert await store.save_claim_tally(tallied(claim_id, votes))
    result = await store.get_result(ext.article_id)
    assert result is not None
    assert [v.attempts for v in result.verdicts[0].votes] == [4, 8, 1]


# Tallies (AC-15)


async def test_tally_must_match_k_stored_votes(store: PostgresStore) -> None:
    ext = await stored(store)
    claim_id = ext.claims[0].id
    votes = [ok_vote(claim_id, i) for i in range(K)]
    for v in votes[:2]:
        await store.save_vote(v)
    with pytest.raises(ValueError, match="stored votes"):
        await store.save_claim_tally(tallied(claim_id, votes))
    await store.save_vote(votes[2])
    other = [ok_vote(claim_id, i, "refuted") for i in range(K)]
    with pytest.raises(ValueError, match="differ"):
        await store.save_claim_tally(tallied(claim_id, other))
    missing = str(uuid.uuid4())
    with pytest.raises(ClaimNotFound):
        await store.save_claim_tally(tallied(missing, [ok_vote(missing, i) for i in range(K)]))


async def test_tally_votes_must_match_even_when_counts_agree(store: PostgresStore) -> None:
    ext = await stored(store)
    claim_id = ext.claims[0].id
    stored_votes = [
        ok_vote(claim_id, 0, "supported"),
        ok_vote(claim_id, 1, "refuted"),
        ok_vote(claim_id, 2, "supported"),
    ]
    for v in stored_votes:
        await store.save_vote(v)
    swapped = [ok_vote(claim_id, 0, "refuted"), ok_vote(claim_id, 1, "supported"), ok_vote(claim_id, 2, "supported")]
    with pytest.raises(ValueError, match="votes differ"):
        await store.save_claim_tally(tallied(claim_id, swapped))


async def test_failed_claim_retallies_and_verified_is_final(store: PostgresStore) -> None:
    ext = await stored(store)
    claim_id = ext.claims[0].id
    votes = [failed_vote(claim_id, 0), failed_vote(claim_id, 1), ok_vote(claim_id, 2)]
    for v in votes:
        await store.save_vote(v)
    failed = tallied(claim_id, votes)
    assert failed.status == "failed"
    assert await store.save_claim_tally(failed)
    assert not await store.save_claim_tally(failed), "the same failed tally again changes nothing (spec 0014, AC-5)"
    assert [t.sample_idx for t in await store.vote_tasks(ext.article_id) if t.claim.id == claim_id] == [0, 1]

    fixed = [ok_vote(claim_id, 0), ok_vote(claim_id, 1), votes[2]]
    for v in fixed[:2]:
        assert await store.save_vote(v)
    [owed] = [u for u in await store.untallied_claims(ext.article_id) if u.claim.id == claim_id]
    verified = tallied(claim_id, owed.votes)
    assert verified.status == "verified"
    assert await store.save_claim_tally(verified)
    assert not await store.save_claim_tally(verified), "verified is final"
    with pytest.raises(ValueError, match="differ"):
        await store.save_claim_tally(failed)  # checked against the stored votes before the verified guard


# Report (AC-16)


async def test_report_needs_every_claim_verified_and_matching_totals(store: PostgresStore) -> None:
    ext = await stored(store, n_claims=1)
    aid = ext.article_id
    claim_id = ext.claims[0].id
    with pytest.raises(ValueError, match="verified"):
        await store.save_report(report_for(aid, ["supported"]))
    votes = [ok_vote(claim_id, i, "refuted") for i in range(K)]
    for v in votes:
        await store.save_vote(v)
    await store.save_claim_tally(tallied(claim_id, votes))
    with pytest.raises(ValueError, match="totals"):
        await store.save_report(report_for(aid, ["supported"]))
    assert await store.save_report(report_for(aid, ["refuted"]))
    assert not await store.save_report(report_for(aid, ["refuted"]).model_copy(update={"tokens_in": 1}))
    result = await store.get_result(aid)
    assert result is not None
    assert result.report == report_for(aid, ["refuted"])


async def test_report_needs_article_and_extraction(store: PostgresStore) -> None:
    aid = article_id_for(BODY)
    with pytest.raises(ArticleNotFound):
        await store.save_report(report_for(aid, []))
    await store.create_article(BODY, k=K)
    with pytest.raises(ValueError, match="extraction"):
        await store.save_report(report_for(aid, []))


# get_result (AC-17)


async def test_get_result_missing_and_bare_article(store: PostgresStore) -> None:
    assert await store.get_result("3" * 64) is None
    article, _ = await store.create_article(BODY, k=K)
    result = await store.get_result(article.id)
    assert result is not None
    assert (result.article, result.extraction, result.verdicts, result.report) == (article, None, [], None)


async def test_round_trip_returns_equal_objects(store: PostgresStore) -> None:
    ext = await stored(store, n_claims=3, n=7)
    verdicts: list[ClaimVerdict] = []
    plans: list[list[Verdict]] = [["supported"] * K, ["refuted", "refuted", "supported"], ["unverifiable"] * K]
    for claim, plan in zip(ext.claims, plans, strict=True):
        votes = [ok_vote(claim.id, i, v) for i, v in enumerate(plan)]
        for v in reversed(votes):
            await store.save_vote(v)
        verdict = tallied(claim.id, votes)
        await store.save_claim_tally(verdict)
        verdicts.append(verdict)
    report = report_for(ext.article_id, [v.verdict for v in verdicts if v.verdict is not None])
    await store.save_report(report)

    result = await store.get_result(ext.article_id)
    assert result is not None
    assert result.extraction == ext
    assert result.verdicts == verdicts
    assert result.report == report
    assert result.verdicts[1].votes[0].self_confidence == 0.1 + 0.2
    assert result.extraction is not None
    assert result.extraction.raw_response == ext.raw_response
    assert result.verdicts[0].counts == VerdictCounts(supported=K)


async def test_get_result_shows_tallied_claims_only(store: PostgresStore) -> None:
    ext = await stored(store)
    c0, c1 = ext.claims
    votes = [failed_vote(c1.id, i) for i in range(K)]
    for v in votes:
        await store.save_vote(v)
    await store.save_vote(ok_vote(c0.id, 0))
    await store.save_claim_tally(tallied(c1.id, votes))
    result = await store.get_result(ext.article_id)
    assert result is not None
    assert [v.claim_id for v in result.verdicts] == [c1.id]
    assert result.verdicts[0].status == "failed"
    assert result.verdicts[0].counts == VerdictCounts(failed=K)
