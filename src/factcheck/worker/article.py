"""One claimed article, driven from what is stored (spec 0009, AC-6 to AC-8, AC-11).

Two tasks run per lease: the work task (extract, verify, synthesise, then `done`) and the heartbeat task.
Whichever ends first decides: work ending gives its outcome; the heartbeat ending means the lease is gone,
so the work is cancelled (a heartbeat that fails with a bug cancels the work too, then goes through the
failure policy like any work error). Before every final status write (`done`, `mark_failed`, `requeue`) the
heartbeat is stopped, and the write itself is shielded, so neither a late heartbeat nor a stop signal can cut
it short. The write's success log runs inside the shielded task, so it is logged even under a stop.
The lease token goes only to `Store` calls; it is never logged.
"""

import asyncio
import time
from collections.abc import Callable, Coroutine
from typing import Any, Literal

import structlog

from factcheck.config import Settings
from factcheck.llm.client import LLMClient, LLMError
from factcheck.models import ArticleResult, ArticleStatus, Lease
from factcheck.pipeline.extract import ArticleInputError, extract_claims
from factcheck.pipeline.synth import SummaryCheckError, synthesize_report
from factcheck.pipeline.verify import run_vote_tasks
from factcheck.pipeline.voting import tally
from factcheck.prompts.registry import PromptError
from factcheck.store import ArticleNotFound, LeaseLost, Store, StoreError, StoreUnavailable
from factcheck.worker.plan import (
    FIRST_STATUS,
    ClaimsUnverified,
    StepRefused,
    failure_action,
    first_step,
    retry_delay_s,
    verification_from_stored,
)

log = structlog.get_logger(__name__)

type ArticleOutcome = Literal["done", "requeued", "failed", "lost", "abandoned"]

MAX_LOG_ERROR_CHARS = 200
_EXPECTED_ERRORS = (LLMError, SummaryCheckError, ClaimsUnverified, StoreError, ArticleInputError, PromptError)
"""Failures that are not bugs, so they never get a traceback (some messages can quote model output)."""


def short_error(exc: BaseException) -> str:
    """The error message as logged: cut to 200 characters. The store keeps more (1000)."""
    return str(exc)[:MAX_LOG_ERROR_CHARS]


def _failure_fields(exc: BaseException) -> dict[str, Any]:
    fields: dict[str, Any] = {"error_type": type(exc).__name__, "error": short_error(exc)}
    if not isinstance(exc, _EXPECTED_ERRORS):
        fields["exc_info"] = exc  # a real bug: keep its traceback
    return fields


async def drain(task: asyncio.Task[Any]) -> None:
    """Cancel `task` if it is still running and wait for it to end.

    Only the caller's own cancellation is raised; the task's result or exception stays on the task to read.
    """
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
    except Exception:  # noqa: BLE001 - not lost: the caller reads the task's own exception afterwards
        pass


class ArticleRun:
    """The state of one lease while it is worked. `on_abandoned` gets the store error behind `abandoned`."""

    def __init__(
        self,
        lease: Lease,
        *,
        store: Store,
        client: LLMClient,
        settings: Settings,
        heartbeat_interval_s: float,
        lease_started_at: float,
        on_abandoned: Callable[[StoreError], None] | None = None,
    ) -> None:
        self._lease = lease
        self._id = lease.article.id
        self._attempts = lease.article.attempts
        self._store = store
        self._client = client
        self._settings = settings
        self._interval = heartbeat_interval_s
        self._lease_started_at = lease_started_at
        self._started = time.perf_counter()
        self._beat: asyncio.Task[Literal["lost"]] | None = None
        self._heartbeat_stopped = False
        self._beat_error_logged = False
        self._final: tuple[asyncio.Task[Any], ArticleOutcome] | None = None
        self._on_abandoned = on_abandoned

    async def run(self) -> ArticleOutcome:
        """Work the article to an outcome. Raises the original error after a `stop_worker` requeue.

        When cancelled (a stop), a final write already running is let finish: its outcome is returned if it
        ended the lease; otherwise `CancelledError` is raised and the caller still holds the lease.
        """
        self._started = time.perf_counter()
        with structlog.contextvars.bound_contextvars(article_id=self._id, attempt=self._attempts):
            work = asyncio.create_task(self._work())
            beat = asyncio.create_task(self._heartbeat())
            self._beat = beat
            try:
                return await self._wait(work, beat)
            except asyncio.CancelledError:
                return await self._on_cancel(work, beat)
            finally:
                for task in (work, beat):
                    if not task.done():
                        task.cancel()

    async def _wait(self, work: asyncio.Task[ArticleOutcome], beat: asyncio.Task[Literal["lost"]]) -> ArticleOutcome:
        pending: set[asyncio.Task[Any]] = {work, beat}
        while True:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            if work in done:
                await drain(beat)
                self._log_ignored_beat_error(beat)
                return work.result()
            if self._heartbeat_stopped or beat.cancelled():
                continue  # a final write has begun: a heartbeat result now is ignored
            error = beat.exception()
            if error is not None:
                await drain(work)
                if not isinstance(error, Exception):
                    raise error
                self._beat_error_logged = True
                log.error("worker.heartbeat_failed", error_type=type(error).__name__, error=short_error(error))
                return await self._handle(error)  # a bug in the heartbeat: classified like a work error
            log.warning("worker.lease_lost", source="heartbeat")
            await drain(work)
            return "lost"

    async def _on_cancel(
        self, work: asyncio.Task[ArticleOutcome], beat: asyncio.Task[Literal["lost"]]
    ) -> ArticleOutcome:
        current = asyncio.current_task()
        if current is not None:
            current.uncancel()  # this cancel is handled here; a second one still interrupts the waits below
        await drain(work)
        await drain(beat)
        self._log_ignored_beat_error(beat)
        if work.done() and not work.cancelled():
            return work.result()  # it finished before the cancel landed
        if self._final is not None:
            task, ends = self._final
            await asyncio.wait({task})
            if not task.cancelled() and task.exception() is None and task.result() is not False:
                return ends
        raise asyncio.CancelledError

    # The work task

    async def _work(self) -> ArticleOutcome:
        try:
            await self._steps()
        except Exception as exc:  # noqa: BLE001 - every failure is classified by failure_action, none is dropped
            return await self._handle(exc)
        return "done"

    async def _steps(self) -> None:
        result = await self._result()
        step = first_step(result)
        log.info("worker.claimed", step=step)
        await self._move(FIRST_STATUS[step])
        if step == "extract":
            log.info("worker.step", step=step)
            await self._extract()
            await self._move("verifying")
            step = "verify"
        if step == "verify":
            log.info("worker.step", step=step)
            result = await self._verify()
            await self._move("synthesising")
            step = "synthesise"
        log.info("worker.step", step=step)
        if result.report is None:
            await self._synthesise(result)
        changed = await self._final_write(
            lambda: self._store.transition(self._id, "done", lease_token=self._lease.token),
            ends="done",
            on_success=lambda changed: self._log_done() if changed else None,
        )
        if not changed:
            await self._check_refused("done")
            self._log_done()

    def _log_done(self) -> None:
        elapsed_ms = round((time.perf_counter() - self._started) * 1000)
        log.info("worker.article_done", latency_ms=elapsed_ms)

    async def _extract(self) -> None:
        extraction = await extract_claims(self._lease.article.body, client=self._client, settings=self._settings)
        if not await self._store.save_extraction(extraction):
            # Another worker stored one first. Every later step reads the stored claims, never these.
            if (await self._result()).extraction is None:
                raise ValueError("save_extraction refused the extraction, but none is stored")
            log.info("worker.extraction_reused")

    async def _verify(self) -> ArticleResult:
        tasks = await self._store.vote_tasks(self._id)
        await run_vote_tasks(tasks, on_vote=self._store.save_vote, client=self._client, settings=self._settings)
        # Read after the pass, so the tally uses exactly the stored votes, never the pass's return value.
        for entry in await self._store.untallied_claims(self._id):
            await self._store.save_claim_tally(tally(entry.claim.id, entry.votes, self._lease.article.k))
        result = await self._result()
        total = len(result.extraction.claims) if result.extraction is not None else 0
        verified = sum(1 for v in result.verdicts if v.status == "verified")
        if verified < total:
            raise ClaimsUnverified(total - verified, total, self._attempts)
        return result

    async def _synthesise(self, result: ArticleResult) -> None:
        if result.extraction is None:
            raise ValueError("cannot synthesise without a stored extraction")
        verification = verification_from_stored(result, self._settings)
        report = await synthesize_report(
            self._lease.article.body, result.extraction, verification, client=self._client, settings=self._settings
        )
        await self._store.save_report(report)  # `False` is fine: the first stored report wins

    async def _result(self) -> ArticleResult:
        result = await self._store.get_result(self._id)
        if result is None:
            raise ArticleNotFound(self._id)
        return result

    async def _move(self, to: ArticleStatus) -> None:
        if not await self._store.transition(self._id, to, lease_token=self._lease.token):
            await self._check_refused(to)

    async def _check_refused(self, to: ArticleStatus) -> None:
        """After a `False` transition: go on if the article is already at `to`, else raise `StepRefused`."""
        article = await self._store.get_article(self._id)
        if article is None:
            raise ArticleNotFound(self._id)
        if article.status != to:
            raise StepRefused(self._id, to)

    # Failure handling (AC-8)

    async def _handle(self, exc: Exception) -> ArticleOutcome:
        fields = _failure_fields(exc)
        match failure_action(exc):
            case "lost":
                log.warning("worker.lease_lost", source="status_write")
                return "lost"
            case "abandon":
                return self._abandon(exc if isinstance(exc, StoreError) else StoreUnavailable(str(exc)))
            case "fail_now":
                return await self._fail(exc)
            case "stop_worker":
                log.error("worker.config_error", **fields)
                await self._end(
                    lambda: self._store.requeue(
                        self._id, lease_token=self._lease.token, delay_s=0, refund_attempt=True
                    ),
                    ends="requeued",
                )
                raise exc
            case "retry":
                if self._attempts >= self._settings.queue.max_attempts:
                    return await self._fail(exc)
                delay_s = retry_delay_s(self._attempts, self._settings.worker)
                return await self._end(
                    lambda: self._store.requeue(self._id, lease_token=self._lease.token, delay_s=delay_s),
                    ends="requeued",
                    on_success=lambda: log.warning(
                        "worker.retry_scheduled", attempts=self._attempts, delay_s=delay_s, **fields
                    ),
                )

    async def _fail(self, exc: Exception) -> ArticleOutcome:
        return await self._end(
            lambda: self._store.mark_failed(
                self._id, lease_token=self._lease.token, error_type=type(exc).__name__, error=str(exc)
            ),
            ends="failed",
            on_success=lambda: log.error("worker.article_failed", attempts=self._attempts, **_failure_fields(exc)),
        )

    async def _end(
        self,
        write: Callable[[], Coroutine[Any, Any, None]],
        *,
        ends: ArticleOutcome,
        on_success: Callable[[], None] | None = None,
    ) -> ArticleOutcome:
        """A failure handler's final write: `ends` on success, `lost` on `LeaseLost`, `abandoned` on a store error."""
        try:
            await self._final_write(write, ends=ends, on_success=None if on_success is None else lambda _: on_success())
        except LeaseLost:
            log.warning("worker.lease_lost", source="status_write")
            return "lost"
        except StoreError as exc:
            return self._abandon(exc)
        return ends

    def _abandon(self, exc: StoreError) -> ArticleOutcome:
        if self._on_abandoned is not None:
            self._on_abandoned(exc)
        log.error("worker.abandoned", error_type=type(exc).__name__, error=short_error(exc))
        return "abandoned"

    async def _final_write[T](
        self,
        write: Callable[[], Coroutine[Any, Any, T]],
        *,
        ends: ArticleOutcome,
        on_success: Callable[[T], None] | None = None,
    ) -> T:
        """Stop the heartbeat, then run the write shielded: a cancel cannot cut it short (AC-7, AC-11).

        `ends` is the outcome the write gives when it succeeds (a `done` transition returning `False` does not).
        `on_success` (the write's log line) runs inside the shielded task, so a stop cannot skip it either.
        """
        await self._stop_heartbeat()

        async def shielded() -> T:
            value = await write()
            if on_success is not None:
                on_success(value)
            return value

        task = asyncio.create_task(shielded())
        self._final = (task, ends)
        return await asyncio.shield(task)

    # The heartbeat task (AC-7)

    async def _stop_heartbeat(self) -> None:
        self._heartbeat_stopped = True
        if self._beat is not None:
            await drain(self._beat)
            self._log_ignored_beat_error(self._beat)

    def _log_ignored_beat_error(self, beat: asyncio.Task[Literal["lost"]]) -> None:
        """Log a heartbeat error that ended up ignored (a final write had begun, or the work ended first).

        Nothing else is done with it: the outcome is already decided. Logged once, with a traceback for a bug.
        """
        if self._beat_error_logged or not beat.done() or beat.cancelled():
            return
        error = beat.exception()
        if error is None:
            return
        self._beat_error_logged = True
        log.error("worker.heartbeat_failed", ignored=True, **_failure_fields(error))

    async def _heartbeat(self) -> Literal["lost"]:
        """Extend the lease every interval. Returns `"lost"` once it is gone; it never raises for a store error.

        The local deadline is the lease end as this worker can prove it: `lease_s` after the monotonic time read
        just before the claim, then before each successful beat. Each beat is cut off at that deadline.
        """
        lease_s = self._settings.queue.lease_s
        deadline = self._lease_started_at + lease_s
        while True:
            await asyncio.sleep(max(0.0, min(self._interval, deadline - time.monotonic())))
            sent = time.monotonic()
            left = deadline - sent
            if left <= 0:
                return "lost"
            try:
                extended = await asyncio.wait_for(
                    self._store.heartbeat(self._id, lease_token=self._lease.token, lease_s=lease_s), timeout=left
                )
            except ArticleNotFound:
                return "lost"
            except (StoreError, TimeoutError) as exc:
                log.warning("worker.heartbeat_error", error_type=type(exc).__name__, error=short_error(exc))
                continue
            if not extended:
                return "lost"
            deadline = sent + lease_s


async def process_article(
    lease: Lease,
    *,
    store: Store,
    client: LLMClient,
    settings: Settings,
    heartbeat_interval_s: float,
    lease_started_at: float,
    on_abandoned: Callable[[StoreError], None] | None = None,
) -> ArticleOutcome:
    """Drive one claimed article from its stored state to an outcome (AC-6). `run_worker` calls this per lease.

    `lease_started_at` is `time.monotonic()` read just before `claim_next` was sent. `on_abandoned`, if given,
    receives the store error behind an `abandoned` outcome (the loop raises it with `--once`). Raises
    `LLMRequestError` or `PromptError` again after requeueing the article with a refund, so the caller stops
    the worker.
    """
    run = ArticleRun(
        lease,
        store=store,
        client=client,
        settings=settings,
        heartbeat_interval_s=heartbeat_interval_s,
        lease_started_at=lease_started_at,
        on_abandoned=on_abandoned,
    )
    return await run.run()
