"""Store logging: the events and their bound IDs, and nothing sensitive (spec 0007, AC-22)."""

import json
from collections.abc import MutableMapping
from typing import Any

import pytest
import structlog
from db_support import BODY, extraction, failed_vote, ok_vote, report_for, tallied
from db_support import claim as claim_article
from structlog.testing import capture_logs

from factcheck.db.store import PostgresStore

pytestmark = pytest.mark.db


async def test_events_bind_ids_and_never_log_content(store: PostgresStore, migrated: str) -> None:
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
        lease = await claim_article(store, BODY, k=1)
        article, token = lease.article, lease.token
        await store.transition(article.id, "extracting", lease_token=token)
        ext = extraction(BODY, n_claims=1)
        await store.save_extraction(ext)
        await store.transition(article.id, "verifying", lease_token=token)
        claim = ext.claims[0]
        await store.save_vote(failed_vote(claim.id, 0, error="secret upstream error text"))
        vote = ok_vote(claim.id, 0)
        await store.save_vote(vote)
        await store.save_claim_tally(tallied(claim.id, [vote], k=1))
        await store.save_report(report := report_for(article.id, ["supported"]))
        await store.mark_failed(article.id, lease_token=token, error_type="LLMTimeout", error="another secret message")

    by_event: dict[str, list[MutableMapping[str, Any]]] = {}
    for entry in logs:
        by_event.setdefault(entry["event"], []).append(entry)
    assert set(by_event) == {
        "store.article_created",
        "store.transition",
        "store.extraction_saved",
        "store.vote_saved",
        "store.claim_tallied",
        "store.report_saved",
        "store.article_failed",
        "queue.claimed",
    }
    assert all(e["article_id"] == article.id for e in logs)
    for name in ("store.vote_saved", "store.claim_tallied"):
        assert all(e["claim_id"] == claim.id for e in by_event[name])
    assert by_event["store.article_created"][0]["created"] is True
    assert {"to": "extracting", "changed": True}.items() <= by_event["store.transition"][0].items()
    assert {"inserted": True, "claims": 1}.items() <= by_event["store.extraction_saved"][0].items()
    assert [e["written"] for e in by_event["store.vote_saved"]] == [True, True]
    assert {"sample_idx": 0, "status": "failed", "log_level": "debug"}.items() <= by_event["store.vote_saved"][
        0
    ].items()
    assert {"status": "verified", "changed": True}.items() <= by_event["store.claim_tallied"][0].items()
    assert {"inserted": True, "source": "llm"}.items() <= by_event["store.report_saved"][0].items()
    assert {"error_type": "LLMTimeout", "log_level": "warning"}.items() <= by_event["store.article_failed"][0].items()

    assert {"attempts": 1, "lease_owner": "test-worker"}.items() <= by_event["queue.claimed"][0].items()

    dumped = json.dumps(logs, default=str)
    forbidden = [
        token,
        BODY,
        "Marie Curie",
        claim.text,
        claim.quote,
        vote.reasoning or "",
        vote.raw_response or "",
        ext.raw_response,
        report.summary,
        report.commentary or "",
        "secret upstream error text",
        "another secret message",
        migrated,
        "factcheck_test",
    ]
    for text_ in forbidden:
        assert text_ not in dumped, text_
