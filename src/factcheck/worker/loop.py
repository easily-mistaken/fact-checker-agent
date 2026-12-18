"""The worker loop (spec 0009, AC-10, AC-11): claim one article at a time, work it, repeat until stopped.

Signals and exit codes live in `cli.py`; here a stop is an `asyncio.Event` and the result is a `WorkerStop`.
"""

import asyncio
import contextlib
import time
from typing import Literal

import structlog

from factcheck.config import Settings
from factcheck.llm.client import LLMClient
from factcheck.models import Lease
from factcheck.store import Store, StoreError, StoreUnavailable
from factcheck.worker.article import ArticleRun, drain, short_error

log = structlog.get_logger(__name__)

type WorkerStop = Literal["drained", "stopped"]


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    """Wait `seconds`, or less if `stop` is set first."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def _requeue_on_stop(store: Store, lease: Lease) -> None:
    """Give the article back, claimable now, with its attempt refunded. A failure is left to the sweep."""
    try:
        await store.requeue(lease.article.id, lease_token=lease.token, delay_s=0, refund_attempt=True)
    except StoreError as exc:
        log.warning(
            "worker.stop_requeue_failed",
            article_id=lease.article.id,
            error_type=type(exc).__name__,
            error=short_error(exc),
        )


async def _work_until_stop(
    run: ArticleRun, lease: Lease, *, store: Store, stop: asyncio.Event
) -> Literal["done", "requeued", "failed", "lost", "abandoned", "stopped"]:
    """Run one article, or stop it when `stop` is set first (AC-11)."""
    article = asyncio.create_task(run.run())
    stopper = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({article, stopper}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        await drain(article)
        raise
    finally:
        stopper.cancel()
    if article.done():
        return article.result()

    article.cancel()
    try:
        await article  # a final write already running finishes first, and its outcome comes back
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        await _requeue_on_stop(store, lease)  # the lease is still ours: give the article back
    return "stopped"


async def run_worker(
    *,
    store: Store,
    client: LLMClient,
    settings: Settings,
    stop: asyncio.Event,
    once: bool,
    worker_id: str,
) -> WorkerStop:
    """Claim and work articles one at a time until `stop` is set, or with `once` until none is claimable now.

    Raises `LLMRequestError` or `PromptError` (that article is already requeued), and with `once` the first
    store error: from `claim_next`, or the one behind an abandoned article.
    """
    with structlog.contextvars.bound_contextvars(worker_id=worker_id):
        log.info("worker.started", once=once)
        reason = await _loop(store=store, client=client, settings=settings, stop=stop, once=once, worker_id=worker_id)
        log.info("worker.stopped", reason=reason)
        return reason


async def _loop(
    *, store: Store, client: LLMClient, settings: Settings, stop: asyncio.Event, once: bool, worker_id: str
) -> WorkerStop:
    queue = settings.queue
    while not stop.is_set():
        lease_started_at = time.monotonic()  # read before the claim is sent: the lease can only end later
        try:
            lease = await store.claim_next(worker_id=worker_id, lease_s=queue.lease_s, max_attempts=queue.max_attempts)
        except StoreError as exc:
            if once:
                raise
            log.error("worker.claim_failed", error_type=type(exc).__name__, error=short_error(exc))
            await _pause(stop, queue.poll_interval_s)
            continue

        if lease is None:
            if once:
                return "drained"
            log.debug("worker.idle")
            await _pause(stop, queue.poll_interval_s)
            continue
        if stop.is_set():  # the signal arrived while the claim was in flight
            await _requeue_on_stop(store, lease)
            return "stopped"

        run = ArticleRun(
            lease,
            store=store,
            client=client,
            settings=settings,
            heartbeat_interval_s=queue.heartbeat_s,
            lease_started_at=lease_started_at,
        )
        outcome = await _work_until_stop(run, lease, store=store, stop=stop)
        if outcome == "stopped":
            return "stopped"
        if outcome == "abandoned":
            if once:
                raise run.cause or StoreUnavailable(f"article {lease.article.id} was abandoned")
            await _pause(stop, queue.poll_interval_s)
    return "stopped"
