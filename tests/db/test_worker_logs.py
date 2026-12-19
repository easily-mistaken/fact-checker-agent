"""Worker logging (spec 0009, AC-16): the `worker.*` events, and no token, article text, or claim text in any line.

The article and claim text use words that appear in no error message, so a match can only be a leak.
"""

import asyncio
from collections.abc import AsyncIterator

import pytest
from db_support import expire_lease, make_available
from sqlalchemy import Engine
from structlog.testing import capture_logs
from worker_support import HookedStore, extracted, fake_llm, per_claim, verdict, work, worker_settings

from factcheck.config import QueueConfig, Settings
from factcheck.llm.client import LLMTimeout
from factcheck.llm.fake import FakeCall, Outcome, Responder
from factcheck.models import Lease
from factcheck.pipeline.extract import article_id_for, canonical_article_text
from factcheck.worker.loop import run_worker

pytestmark = pytest.mark.db

SENTENCES = ("Quokkazed Ventrilia painted the Xyloquin bridge.", "Quokkazed Ventrilia sailed to Brumbleport.")
BODY = canonical_article_text("\n".join(SENTENCES))
AID = article_id_for(BODY)
SECRETS = ("Quokkazed", "Ventrilia", "Xyloquin", "Brumbleport")


@pytest.fixture
def settings(migrated: str) -> Settings:
    return worker_settings(migrated, queue=QueueConfig(poll_interval_s=0.01, max_attempts=5))


@pytest.fixture
async def hooked(settings: Settings, clean: None) -> AsyncIterator[HookedStore]:
    s = await HookedStore.connect(settings)
    yield s
    await s.aclose()


async def test_worker_logs_hold_no_token_body_or_claim_text(
    hooked: HookedStore, settings: Settings, raw: Engine
) -> None:
    tokens: list[str] = []

    async def keep_token(lease: Lease | None) -> None:
        if lease is not None:
            tokens.append(lease.token)

    hooked.hook_after("claim_next", keep_token)
    await hooked.create_article(BODY, k=3)
    claims = extracted(SENTENCES)

    async def once(*, extract: Outcome = claims, verify: Outcome | Responder | None = None) -> str:
        return await run_worker(
            store=hooked, client=fake_llm(extract=extract, verify=verify), settings=settings, stop=asyncio.Event(),
            once=True, worker_id="scan-worker",
        )  # fmt: skip

    def slow_synth(call: FakeCall) -> float:
        return 5.0 if call.prompt_id == "synth@v1" else 0.0

    with capture_logs() as logs:
        # A retry after LLMTimeout.
        assert await once(extract=LLMTimeout("request timed out")) == "drained"
        make_available(raw, AID)
        # A retry after ClaimsUnverified.
        split = per_claim(
            {SENTENCES[1]: [verdict("SUPPORTED"), verdict("REFUTED"), LLMTimeout("slow")]}, default=verdict()
        )
        assert await once(verify=split) == "drained"
        make_available(raw, AID)
        # A lost lease.
        hooked.forced_heartbeat = False
        lease = await hooked.claim_next(worker_id="scan-worker", lease_s=60, max_attempts=5)
        assert lease is not None
        assert await work(hooked, fake_llm(extract=claims, delay_s=slow_synth), settings, lease) == "lost"
        hooked.forced_heartbeat = None
        expire_lease(raw, AID)
        # A full run to done.
        assert await once() == "drained"

    names = [e["event"] for e in logs]
    for name in (
        "worker.started",
        "worker.claimed",
        "worker.step",
        "worker.retry_scheduled",
        "worker.lease_lost",
        "worker.article_done",
        "worker.stopped",
    ):
        assert name in names, name
    retries = [e for e in logs if e["event"] == "worker.retry_scheduled"]
    assert [(e["error_type"], e["delay_s"]) for e in retries] == [("LLMTimeout", 15.0), ("ClaimsUnverified", 30.0)]
    assert all(len(e["error"]) <= 200 for e in logs if "error" in e)

    text = repr(logs)
    assert len(tokens) == 4
    for token in tokens:
        assert token not in text
    for word in SECRETS:
        assert word not in text
    article = await hooked.get_article(AID)
    assert article is not None
    assert article.status == "done"
