"""The database rejects invalid rows on its own (spec 0007, AC-18; the lease CHECKs from spec 0008, AC-14;
the event log from spec 0014, AC-3).

Each case writes one violating row with raw SQL, bypassing the Store, and expects the IntegrityError
to name the constraint. Postgres checks CHECK constraints in name order and reports the first that
fails, so a case whose row must also break an earlier named CHECK drops that one first, inside a
transaction that is always rolled back.
"""

import hashlib
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from db_support import BODY
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from factcheck.pipeline.extract import article_id_for

pytestmark = pytest.mark.db

AID = article_id_for(BODY)
CLAIM = uuid.UUID("00000000-0000-4000-8000-000000000001")

ARTICLE: dict[str, Any] = {"id": AID, "body": BODY, "status": "queued", "k": 3, "attempts": 0}
EXTRACTION: dict[str, Any] = {
    "article_id": AID,
    "prompt_id": "extract@v1",
    "model": "snap",
    "flags": [],
    "duplicates_dropped": 0,
    "invalid_dropped": 0,
    "tokens_in": 0,
    "tokens_out": 0,
    "latency_ms": 0,
    "raw_response": "{}",
}
CLAIM_ROW: dict[str, Any] = {
    "id": CLAIM,
    "article_id": AID,
    "idx": 0,
    "text": "A claim.",
    "quote": "A quote.",
    "span_start": None,
    "span_end": None,
    "span_match": "none",
    "span_score": None,
    "status": "pending",
}
VERIFIED: dict[str, Any] = {
    "status": "verified",
    "verdict": "supported",
    "agreement": 1.0,
    "confidence": "high",
    "justification": "Because.",
}
OK_VOTE: dict[str, Any] = {
    "claim_id": CLAIM,
    "sample_idx": 0,
    "status": "ok",
    "verdict": "supported",
    "self_confidence": 0.9,
    "reasoning": "Because.",
    "attempts": 1,
    "error_type": None,
    "error": None,
    "prompt_id": "verify@v1",
    "model": "snap",
    "tokens_in": 1,
    "tokens_out": 1,
    "latency_ms": 1,
    "raw_response": "{}",
}
FAILED_VOTE: dict[str, Any] = OK_VOTE | {
    "status": "failed",
    "verdict": None,
    "self_confidence": None,
    "reasoning": None,
    "error_type": "LLMTimeout",
    "error": "timed out",
    "tokens_in": 0,
    "tokens_out": 0,
    "raw_response": None,
}
TEMPLATE_REPORT: dict[str, Any] = {
    "article_id": AID,
    "summary": "No checkable factual claims were found in this article.",
    "commentary": None,
    "source": "template",
    "supported": 0,
    "refuted": 0,
    "unverifiable": 0,
    "prompt_id": None,
    "model": None,
    "raw_response": None,
    "attempts": 0,
    "tokens_in": 0,
    "tokens_out": 0,
    "latency_ms": 0,
}
LLM_REPORT: dict[str, Any] = TEMPLATE_REPORT | {
    "summary": "Checked 1 claim: 1 supported, 0 refuted, 0 unverifiable. Fine.",
    "commentary": "Fine.",
    "source": "llm",
    "supported": 1,
    "prompt_id": "synth@v1",
    "model": "snap",
    "raw_response": "{}",
    "attempts": 1,
}

EVENT: dict[str, Any] = {
    "article_id": AID,
    "seq": 1,
    "kind": "status",
    "data": '{"kind": "status", "status": "queued"}',
}
PARENTS: Mapping[str, tuple[str, ...]] = {
    "articles": (),
    "article_events": ("articles",),
    "extractions": ("articles",),
    "reports": ("articles",),
    "claims": ("articles", "extractions"),
    "votes": ("articles", "extractions", "claims"),
}
BASE: Mapping[str, dict[str, Any]] = {
    "articles": ARTICLE,
    "extractions": EXTRACTION,
    "claims": CLAIM_ROW,
    "votes": OK_VOTE,
    "reports": TEMPLATE_REPORT,
    "article_events": EVENT,
}


@dataclass(frozen=True)
class Case:
    constraint: str
    table: str
    row: Mapping[str, Any]
    seed_parents: bool = True
    seed_same: bool = False
    """Insert the base row first, so the violating row is a second one with the same key."""
    drop: tuple[str, ...] = field(default=())
    """Earlier named CHECKs this row also breaks, dropped inside the rolled back transaction."""

    @property
    def id(self) -> str:
        return f"{self.constraint}:{self.table}"


def article(**changes: Any) -> dict[str, Any]:
    return ARTICLE | changes


def claim(**changes: Any) -> dict[str, Any]:
    return CLAIM_ROW | changes


LEASE: dict[str, Any] = {
    "lease_token": uuid.UUID("00000000-0000-4000-8000-0000000000aa"),
    "lease_owner": "host-1-abc",
    "lease_expires_at": datetime(2026, 12, 18, tzinfo=UTC),
}


def located(**changes: Any) -> dict[str, Any]:
    return claim(span_start=0, span_end=5, span_match="exact", span_score=100.0) | changes


EMPTY_ID = hashlib.sha256(b"").hexdigest()

CASES: list[Case] = [
    # articles
    Case("ck_articles_id_hex", "articles", article(id=AID.upper()), drop=("ck_articles_id_hash",)),
    Case("ck_articles_id_hash", "articles", article(id="0" * 64)),
    Case("ck_articles_event_seq", "articles", article(event_seq=-1)),
    Case("ck_articles_body_nonempty", "articles", article(id=EMPTY_ID, body="")),
    Case("ck_articles_status", "articles", article(status="running")),
    Case("ck_articles_k_odd", "articles", article(k=2)),
    Case("ck_articles_k_odd", "articles", article(k=101)),
    Case("ck_articles_attempts", "articles", article(attempts=-1)),
    Case("ck_articles_failed_has_error", "articles", article(status="failed")),
    # Lease cases: every other column is valid, so the named lease CHECK is the only one that fails.
    Case("ck_articles_lease_running", "articles", article(status="verifying")),  # running with no lease
    Case("ck_articles_lease_terminal", "articles", article(status="done", **LEASE)),
    Case("ck_articles_lease_terminal", "articles", article(status="failed", last_error_type="X", **LEASE)),
    Case("ck_articles_lease_all_or_none", "articles", article(lease_token=LEASE["lease_token"])),  # token, no owner
    Case(
        "ck_articles_lease_all_or_none",
        "articles",
        article(lease_token=LEASE["lease_token"], lease_owner="host-1-abc"),  # no expiry
    ),
    Case("ck_articles_lease_owner", "articles", article(**(LEASE | {"lease_owner": ""}))),
    Case("pk_articles", "articles", ARTICLE, seed_same=True),
    # extractions
    Case("ck_extractions_flags", "extractions", EXTRACTION | {"flags": ["no_claims", "bogus"]}),
    Case("ck_extractions_counts", "extractions", EXTRACTION | {"invalid_dropped": -1}),
    Case("ck_extractions_usage", "extractions", EXTRACTION | {"latency_ms": -1}),
    Case("pk_extractions", "extractions", EXTRACTION, seed_same=True),
    Case("fk_extractions_article_id_articles", "extractions", EXTRACTION, seed_parents=False),
    # claims
    Case("ck_claims_idx", "claims", claim(idx=-1)),
    Case("ck_claims_text_nonempty", "claims", claim(text="")),
    Case("ck_claims_text_nonempty", "claims", claim(quote="")),
    Case("ck_claims_span", "claims", claim(span_start=0, span_match="exact", span_score=100.0)),  # start only
    Case("ck_claims_span", "claims", claim(span_end=5)),  # end only
    Case("ck_claims_span", "claims", located(span_start=5, span_end=5)),
    Case("ck_claims_span", "claims", located(span_start=-1)),
    Case("ck_claims_span_match", "claims", located(span_match="none")),
    Case("ck_claims_span_match", "claims", claim(span_match="exact")),
    Case("ck_claims_span_match", "claims", located(span_match="regex")),
    Case("ck_claims_span_score", "claims", located(span_score=None)),
    Case("ck_claims_span_score", "claims", claim(span_score=50.0)),
    Case("ck_claims_status", "claims", claim(status="done")),
    Case("ck_claims_verdict", "claims", claim(**(VERIFIED | {"verdict": "maybe"}))),
    Case("ck_claims_agreement", "claims", claim(**(VERIFIED | {"agreement": 1.5}))),
    Case("ck_claims_confidence", "claims", claim(**(VERIFIED | {"confidence": "certain"}))),
    Case("ck_claims_tally", "claims", claim(verdict="supported")),  # pending with a verdict
    Case("ck_claims_tally", "claims", claim(**(VERIFIED | {"justification": None}))),  # verified without justification
    Case("ck_claims_tally", "claims", claim(status="failed", agreement=0.5)),
    Case("pk_claims", "claims", claim(idx=1), seed_same=True),
    Case("uq_claims_article_id", "claims", claim(id=uuid.uuid4()), seed_same=True),
    Case("fk_claims_article_id_extractions", "claims", CLAIM_ROW, seed_parents=False),
    # votes
    Case("ck_votes_sample_idx", "votes", OK_VOTE | {"sample_idx": -1}),
    Case("ck_votes_status", "votes", OK_VOTE | {"status": "maybe"}, drop=("ck_votes_outcome",)),
    Case("ck_votes_verdict", "votes", OK_VOTE | {"verdict": "maybe"}),
    Case("ck_votes_self_confidence", "votes", OK_VOTE | {"self_confidence": 1.01}),
    Case("ck_votes_attempts", "votes", OK_VOTE | {"attempts": 0}),
    Case("ck_votes_usage", "votes", OK_VOTE | {"tokens_out": -1}),
    Case("ck_votes_outcome", "votes", OK_VOTE | {"verdict": None}),  # ok without a verdict
    Case("ck_votes_outcome", "votes", OK_VOTE | {"raw_response": None}),
    Case("ck_votes_outcome", "votes", OK_VOTE | {"error": "x"}),
    Case("ck_votes_outcome", "votes", FAILED_VOTE | {"tokens_in": 5}),
    Case("ck_votes_outcome", "votes", FAILED_VOTE | {"error": None}),
    Case("ck_votes_outcome", "votes", FAILED_VOTE | {"reasoning": "r"}),
    Case("pk_votes", "votes", FAILED_VOTE, seed_same=True),  # a second vote for the same (claim, sample)
    Case("fk_votes_claim_id_claims", "votes", OK_VOTE | {"claim_id": uuid.uuid4()}),
    # reports
    Case("ck_reports_summary_nonempty", "reports", TEMPLATE_REPORT | {"summary": ""}),
    Case("ck_reports_counts", "reports", LLM_REPORT | {"refuted": -1}),
    Case("ck_reports_attempts", "reports", LLM_REPORT | {"attempts": 3}),
    Case("ck_reports_usage", "reports", LLM_REPORT | {"tokens_in": -1}),
    Case("ck_reports_source", "reports", TEMPLATE_REPORT | {"tokens_in": 5}),  # a template report with tokens
    Case("ck_reports_source", "reports", TEMPLATE_REPORT | {"supported": 1}),
    Case("ck_reports_source", "reports", LLM_REPORT | {"commentary": None}),
    Case("ck_reports_source", "reports", LLM_REPORT | {"supported": 0}),
    Case("ck_reports_source", "reports", LLM_REPORT | {"source": "human"}),
    Case("pk_reports", "reports", TEMPLATE_REPORT, seed_same=True),
    Case("fk_reports_article_id_articles", "reports", TEMPLATE_REPORT, seed_parents=False),
    # article_events (spec 0014, AC-3)
    Case("ck_article_events_seq", "article_events", EVENT | {"seq": 0}),
    Case("ck_article_events_kind", "article_events", EVENT | {"kind": "vote", "data": '{"kind": "vote"}'}),
    Case("ck_article_events_data_kind", "article_events", EVENT | {"kind": "report"}),
    Case("pk_article_events", "article_events", EVENT, seed_same=True),
    Case("fk_article_events_article_id_articles", "article_events", EVENT, seed_parents=False),
]


def insert(conn: Connection, table: str, row: Mapping[str, Any]) -> None:
    columns = ", ".join(row)
    values = ", ".join(f":{name}" for name in row)
    conn.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({values})"), dict(row))


@pytest.fixture
def conn(raw: Engine, clean: None) -> Iterator[Connection]:
    with raw.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def test_the_valid_base_rows_are_accepted(conn: Connection) -> None:
    for table in ("articles", "extractions", "claims", "votes"):
        insert(conn, table, BASE[table])
    leased = BODY + " Leased."
    insert(conn, "articles", article(id=article_id_for(leased), body=leased, status="verifying", **LEASE))
    insert(conn, "votes", FAILED_VOTE | {"sample_idx": 1})
    insert(conn, "claims", claim(**(VERIFIED | {"id": uuid.uuid4(), "idx": 1})))
    insert(conn, "claims", located(id=uuid.uuid4(), idx=2, status="failed"))
    insert(conn, "reports", LLM_REPORT)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_violating_row_is_rejected_by_name(conn: Connection, case: Case) -> None:
    for name in case.drop:
        conn.execute(text(f"ALTER TABLE {case.table} DROP CONSTRAINT {name}"))
    if case.seed_parents:
        for parent in PARENTS[case.table]:
            insert(conn, parent, BASE[parent])
    if case.seed_same:
        insert(conn, case.table, BASE[case.table])
    with pytest.raises(IntegrityError) as caught:
        insert(conn, case.table, case.row)
    orig = caught.value.orig
    assert isinstance(orig, psycopg.Error)
    assert orig.diag.constraint_name == case.constraint


def test_every_named_constraint_has_a_case(raw: Engine) -> None:
    with raw.connect() as conn:
        names = conn.execute(
            text(
                "SELECT c.conname FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid"
                " WHERE t.relname IN ('articles', 'extractions', 'claims', 'votes', 'reports', 'article_events')"
                " AND c.contype IN ('c', 'u', 'p', 'f')"
            )
        ).scalars()
        assert set(names) == {case.constraint for case in CASES}
