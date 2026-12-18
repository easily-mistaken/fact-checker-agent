"""Resume from any stored state (spec 0007, AC-19, as amended by spec 0008).

Each builder leaves a claimed article in one state, driven by fenced transitions. The test then
asserts what a resuming worker reads: the vote tasks, the untallied claims, the stored result, and
which guarded transitions succeed with the lease token. Moving back to `queued` is `requeue` now,
so it is no longer one of the transition targets.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest
from db_support import BODY, K, extraction, failed_vote, ok_vote, report_for, tallied
from db_support import claim as claim_article
from sqlalchemy import Engine, text

from factcheck.db.store import PostgresStore
from factcheck.models import ArticleStatus, ExtractionResult
from factcheck.pipeline.extract import article_id_for

pytestmark = pytest.mark.db

AID = article_id_for(BODY)


@dataclass(frozen=True)
class Expect:
    status: ArticleStatus
    extraction: bool
    tasks: list[tuple[int, int]]
    """(claim idx, sample_idx) pairs, in order."""
    untallied: list[int]
    """Claim idx values owing a tally."""
    verdicts: list[int]
    """Claim idx values that are tallied (verified or failed)."""
    report: bool
    allowed: set[ArticleStatus]
    """The guarded transitions that succeed from here (each tried on its own)."""


type Builder = Callable[[PostgresStore], Awaitable[None]]

EXT: dict[str, ExtractionResult] = {}
TOKEN: dict[str, str] = {}
"""The current lease token, set by `build` and replaced when a builder claims again."""


async def move(store: PostgresStore, to: ArticleStatus) -> bool:
    return await store.transition(AID, to, lease_token=TOKEN["current"])


async def _extract(store: PostgresStore) -> ExtractionResult:
    ext = extraction(BODY, n_claims=2)
    await store.save_extraction(ext)
    EXT["current"] = ext
    return ext


async def _verify_all(store: PostgresStore, ext: ExtractionResult) -> None:
    for claim in ext.claims:
        votes = [ok_vote(claim.id, i) for i in range(K)]
        for v in votes:
            await store.save_vote(v)
        await store.save_claim_tally(tallied(claim.id, votes))


async def queued_nothing_stored(store: PostgresStore) -> None:
    pass


async def extracting_no_extraction(store: PostgresStore) -> None:
    await move(store, "extracting")


async def extracting_with_extraction(store: PostgresStore) -> None:
    await move(store, "extracting")
    await _extract(store)


async def verifying_mixed_votes(store: PostgresStore) -> None:
    await extracting_with_extraction(store)
    await move(store, "verifying")
    c0, c1 = EXT["current"].claims
    await store.save_vote(ok_vote(c0.id, 0))
    await store.save_vote(failed_vote(c0.id, 1))
    await store.save_vote(ok_vote(c1.id, 2))


async def verifying_all_verified(store: PostgresStore) -> None:
    await extracting_with_extraction(store)
    await move(store, "verifying")
    await _verify_all(store, EXT["current"])


async def verifying_votes_stored_no_tally(store: PostgresStore) -> None:
    await extracting_with_extraction(store)
    await move(store, "verifying")
    c0, _ = EXT["current"].claims
    for i in range(K):
        await store.save_vote(ok_vote(c0.id, i))


async def verifying_failed_claim_since_fixed(store: PostgresStore) -> None:
    await extracting_with_extraction(store)
    await move(store, "verifying")
    c0, _ = EXT["current"].claims
    votes = [failed_vote(c0.id, 0), failed_vote(c0.id, 1), ok_vote(c0.id, 2)]
    for v in votes:
        await store.save_vote(v)
    await store.save_claim_tally(tallied(c0.id, votes))
    for i in (0, 1):
        await store.save_vote(ok_vote(c0.id, i))


async def synthesising_no_report(store: PostgresStore) -> None:
    await verifying_all_verified(store)
    await move(store, "synthesising")


async def synthesising_with_report(store: PostgresStore) -> None:
    await synthesising_no_report(store)
    await store.save_report(report_for(AID, ["supported", "supported"]))


async def failed_then_requeued(store: PostgresStore) -> None:
    await verifying_mixed_votes(store)
    await store.mark_failed(AID, lease_token=TOKEN["current"], error_type="LLMTimeout", error="timed out")
    assert await store.requeue_failed(AID)
    lease = await store.claim_next(worker_id="test-worker", lease_s=60, max_attempts=3)
    assert lease is not None
    TOKEN["current"] = lease.token


ALL_TASKS = [(c, i) for c in (0, 1) for i in range(K)]

MATRIX: dict[str, tuple[Builder, Expect]] = {
    "queued, nothing stored": (
        queued_nothing_stored,
        Expect("queued", False, [], [], [], False, {"extracting"}),
    ),
    "extracting, no extraction": (
        extracting_no_extraction,
        Expect("extracting", False, [], [], [], False, set()),
    ),
    "extracting, extraction stored but status not moved": (
        extracting_with_extraction,
        Expect("extracting", True, ALL_TASKS, [], [], False, {"verifying"}),
    ),
    "verifying, some votes ok, some failed, some missing": (
        verifying_mixed_votes,
        Expect("verifying", True, [(0, 1), (0, 2), (1, 0), (1, 1)], [], [], False, set()),
    ),
    "verifying, every claim verified": (
        verifying_all_verified,
        Expect("verifying", True, [], [], [0, 1], False, {"synthesising"}),
    ),
    "verifying, every vote of a claim stored but no tally": (
        verifying_votes_stored_no_tally,
        Expect("verifying", True, [(1, 0), (1, 1), (1, 2)], [0], [], False, set()),
    ),
    "verifying, failed claim whose failed votes were replaced": (
        verifying_failed_claim_since_fixed,
        Expect("verifying", True, [(1, 0), (1, 1), (1, 2)], [0], [0], False, set()),
    ),
    "synthesising, no report": (
        synthesising_no_report,
        Expect("synthesising", True, [], [], [0, 1], False, set()),
    ),
    "synthesising, with a report": (
        synthesising_with_report,
        Expect("synthesising", True, [], [], [0, 1], True, {"done"}),
    ),
    "failed, then requeued": (
        failed_then_requeued,
        Expect("queued", True, [(0, 1), (0, 2), (1, 0), (1, 1)], [], [], False, {"extracting", "verifying"}),
    ),
}

TARGETS: tuple[ArticleStatus, ...] = ("extracting", "verifying", "synthesising", "done")


async def build(store: PostgresStore, builder: Builder) -> None:
    EXT.clear()
    TOKEN["current"] = (await claim_article(store, BODY, k=K)).token
    await builder(store)


def ok_pairs(raw: Engine) -> set[tuple[int, int]]:
    with raw.connect() as conn:
        rows = conn.execute(
            text("SELECT c.idx, v.sample_idx FROM votes v JOIN claims c ON c.id = v.claim_id WHERE v.status = 'ok'")
        ).all()
    return {(int(r[0]), int(r[1])) for r in rows}


@pytest.mark.parametrize("state", list(MATRIX))
async def test_reads_after_resume(store: PostgresStore, raw: Engine, state: str) -> None:
    builder, expect = MATRIX[state]
    await build(store, builder)

    tasks = [(t.claim.idx, t.sample_idx) for t in await store.vote_tasks(AID)]
    assert tasks == expect.tasks
    assert not set(tasks) & ok_pairs(raw), "never a task for a sample that already has an ok vote"
    assert [u.claim.idx for u in await store.untallied_claims(AID)] == expect.untallied

    result = await store.get_result(AID)
    assert result is not None
    assert result.article.status == expect.status
    assert (result.extraction is not None) == expect.extraction
    if result.extraction is not None:
        assert result.extraction == EXT["current"]
    idx_of = {c.id: c.idx for c in result.extraction.claims} if result.extraction else {}
    assert [idx_of[v.claim_id] for v in result.verdicts] == expect.verdicts
    assert (result.report is not None) == expect.report


@pytest.mark.parametrize("state", list(MATRIX))
@pytest.mark.parametrize("to", TARGETS)
async def test_guarded_transitions_after_resume(store: PostgresStore, state: str, to: ArticleStatus) -> None:
    builder, expect = MATRIX[state]
    await build(store, builder)
    assert await move(store, to) == (to in expect.allowed)


@pytest.mark.parametrize("extracted", [False, True])
@pytest.mark.parametrize("all_verified", [False, True])
async def test_verifying_from_queued_exactly_when_an_extraction_exists(
    store: PostgresStore, extracted: bool, all_verified: bool
) -> None:
    EXT.clear()
    TOKEN["current"] = (await claim_article(store, BODY, k=K)).token
    if extracted:
        ext = await _extract(store)
        if all_verified:
            await _verify_all(store, ext)
    assert await move(store, "verifying") == extracted
