"""`PostgresStore`, the one `Store` adapter (spec 0007, AC-8 to AC-17, AC-22; the job queue from spec 0008).

Each method runs in its own transaction. Writes use READ COMMITTED; the reads (`get_article`,
`vote_tasks`, `untallied_claims`, `get_result`) run every statement in one REPEATABLE READ
transaction, so they see one snapshot. Every SQLAlchemy and psycopg error is mapped to a
`StoreError`, so no SQLAlchemy type crosses a public method.

Status writes are fenced: `transition` and `mark_failed` compare `lease_token` in the same `UPDATE`.

Every write that changes state also appends one event to `article_events` in the same transaction
(spec 0014, AC-5): the status writes fold `event_seq = event_seq + 1` into their own `UPDATE`, and the
data writes bump it in a separate statement after the data. The bump takes the article's row lock, so
`seq` is gapless and in commit order per article; a claim row is always locked before its article row.
Every lease time comes from the database clock. The lease token is never logged and never put on an
`Article`.
"""

import math
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Self

import psycopg
import structlog
from sqlalchemy import (
    ColumnElement,
    Double,
    RowMapping,
    Text,
    and_,
    case,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.sql.dml import ReturningUpdate

from factcheck.config import Settings
from factcheck.db.schema import article_events, articles, claims, extractions, reports, votes
from factcheck.models import (
    ALLOWED_FROM,
    Article,
    ArticleEvent,
    ArticleResult,
    ArticleStatus,
    Claim,
    ClaimsExtracted,
    ClaimTallied,
    ClaimVerdict,
    EventData,
    ExtractionResult,
    Lease,
    Report,
    ReportSaved,
    StatusChanged,
    UntalliedClaim,
    VerdictCounts,
    Vote,
    VoteTask,
    is_canonical_uuid,
)
from factcheck.pipeline.extract import article_id_for, canonical_article_text
from factcheck.store import (
    ArticleNotFound,
    ClaimNotFound,
    LeaseLost,
    StoreError,
    StoreIntegrityError,
    StoreUnavailable,
)

log = structlog.get_logger(__name__)

MAX_ERROR_CHARS = 1000
UNTALLIED: tuple[str, ...] = ("pending", "failed")
RUNNING: tuple[ArticleStatus, ...] = ("extracting", "verifying", "synthesising")
LEASABLE: tuple[ArticleStatus, ...] = ("queued", *RUNNING)
MAX_LEASE_S = 86400
MAX_DELAY_S = 86400
MAX_ATTEMPTS = 100
MAX_WORKER_ID_CHARS = 200
NO_LEASE = {"lease_token": None, "lease_owner": None, "lease_expires_at": None}
RECOVERY_OUTCOMES = {
    ("queued", None): "requeued",
    ("failed", "LeaseExpired"): "failed_lease_expired",
    ("failed", "AttemptsExhausted"): "failed_attempts_exhausted",
}

MAX_EVENT_BATCH = 1000
STATUS_RETURNING = (
    articles.c.id,
    articles.c.status,
    articles.c.attempts,
    articles.c.available_at,
    articles.c.last_error_type,
    articles.c.last_error,
    articles.c.event_seq,
)
"""What a status write returns: the row after the write, for its event (AC-5)."""
NEXT_SEQ = {"event_seq": articles.c.event_seq + 1}

CLAIM_COLUMNS = ("id", "article_id", "idx", "text", "quote", "span_start", "span_end", "span_match", "span_score")
VOTE_COLUMNS = tuple(c.name for c in votes.c if c.name not in ("created_at", "updated_at"))


@asynccontextmanager
async def _mapped_errors() -> AsyncGenerator[None]:
    """Turn driver and SQLAlchemy errors into `StoreError` types. Our own errors pass through."""
    try:
        yield
    except IntegrityError as exc:
        diag = getattr(exc.orig, "diag", None)
        constraint: str | None = getattr(diag, "constraint_name", None)
        raise StoreIntegrityError(f"constraint {constraint} rejected the write", constraint=constraint) from exc
    except DataError as exc:
        raise StoreIntegrityError("the database rejected a value", constraint=None) from exc
    except psycopg.DataError as exc:
        raise StoreIntegrityError("the database rejected a value", constraint=None) from exc
    except PoolTimeout as exc:
        raise StoreUnavailable("timed out waiting for a database connection") from exc
    except DBAPIError as exc:
        if exc.connection_invalidated or isinstance(exc.orig, psycopg.OperationalError | psycopg.InterfaceError):
            raise StoreUnavailable(f"database unavailable: {type(exc.orig).__name__}") from exc
        raise StoreError(f"database error: {type(exc.orig).__name__}") from exc
    except (psycopg.OperationalError, psycopg.InterfaceError, OSError) as exc:
        raise StoreUnavailable(f"database unavailable: {type(exc).__name__}") from exc
    except (SQLAlchemyError, psycopg.Error) as exc:
        raise StoreError(f"database error: {type(exc).__name__}") from exc


def _article_of(row: RowMapping) -> Article:
    """The `Article` for a row, without `lease_token`: the token is a capability only the claimer holds."""
    return Article.model_validate({name: value for name, value in row.items() if name != "lease_token"})


def _token(lease_token: str) -> uuid.UUID:
    if not is_canonical_uuid(lease_token):
        raise ValueError("lease_token must be a canonical lowercase UUID")
    return uuid.UUID(lease_token)


def _check_lease_s(lease_s: int) -> None:
    if not 1 <= lease_s <= MAX_LEASE_S:
        raise ValueError(f"lease_s must be in 1..{MAX_LEASE_S}, got {lease_s}")


def _seconds_from(start: ColumnElement[datetime], seconds: float) -> ColumnElement[datetime]:
    """`start + make_interval(secs => seconds)`, on the database clock."""
    return start + func.make_interval(0, 0, 0, 0, 0, 0, cast(literal(float(seconds)), Double))


def _claim(row: RowMapping) -> Claim:
    return Claim.model_validate({name: row[name] for name in CLAIM_COLUMNS} | {"id": str(row["id"])})


def _vote(row: RowMapping) -> Vote:
    return Vote.model_validate({name: row[name] for name in VOTE_COLUMNS} | {"claim_id": str(row["claim_id"])})


def _status_changed(row: RowMapping) -> StatusChanged:
    """The status event for a row as it stands after a write. Errors only when it is `failed`."""
    failed = row["status"] == "failed"
    return StatusChanged(
        status=row["status"],
        attempts=row["attempts"],
        available_at=row["available_at"],
        error_type=row["last_error_type"] if failed else None,
        error=row["last_error"] if failed else None,
    )


def _event_row(article_id: str, seq: int, data: EventData) -> dict[str, object]:
    return {"article_id": article_id, "seq": seq, "kind": data.kind, "data": data.model_dump(mode="json")}


async def _insert_status_event(conn: AsyncConnection, row: RowMapping) -> None:
    """Insert the event for a status write whose `UPDATE` already bumped `event_seq` (STATUS_RETURNING)."""
    await conn.execute(insert(article_events).values(_event_row(row["id"], row["event_seq"], _status_changed(row))))


async def _append_event(conn: AsyncConnection, article_id: str, data: EventData) -> None:
    """Bump the article's `event_seq` and insert `data` under it. Call it last in the transaction."""
    bump = update(articles).where(articles.c.id == article_id).values(NEXT_SEQ).returning(articles.c.event_seq)
    seq = (await conn.execute(bump)).scalar_one()
    await conn.execute(insert(article_events).values(_event_row(article_id, seq, data)))


def _claim_uuid(claim_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(claim_id)
    except ValueError:
        return None


def _status_guard(article_id: str, to: ArticleStatus) -> ColumnElement[bool] | None:
    """The stored state guard for `to` (spec 0007, State transitions)."""
    has_extraction = exists().where(extractions.c.article_id == article_id)
    match to:
        case "verifying":
            return has_extraction
        case "synthesising":
            unverified = exists().where(claims.c.article_id == article_id, claims.c.status != "verified")
            return and_(has_extraction, ~unverified)
        case "done":
            return exists().where(reports.c.article_id == article_id)
        case _:
            return None


class PostgresStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @classmethod
    async def connect(cls, settings: Settings) -> Self:
        """Build the async pool from settings and check one connection. Raises `ConfigError` or `StoreUnavailable`."""
        url = settings.require_database_url()
        engine = create_async_engine(url, pool_size=settings.db_pool_size, pool_pre_ping=True)
        try:
            async with _mapped_errors(), engine.connect() as conn:
                await conn.execute(select(1))
        except StoreError:
            await engine.dispose()
            raise
        return cls(engine)

    async def aclose(self) -> None:
        await self._engine.dispose()

    async def ping(self) -> None:
        async with self._read() as conn:
            await conn.execute(select(1))

    @asynccontextmanager
    async def _write(self) -> AsyncGenerator[AsyncConnection]:
        async with _mapped_errors(), self._engine.begin() as conn:
            yield conn

    @asynccontextmanager
    async def _read(self) -> AsyncGenerator[AsyncConnection]:
        async with _mapped_errors(), self._engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="REPEATABLE READ")
            async with conn.begin():
                yield conn

    # Articles

    async def create_article(self, body: str, *, k: int) -> tuple[Article, bool]:
        if not body or "\x00" in body or body != canonical_article_text(body):
            raise ValueError("body must be non empty canonical text (canonical_article_text) with no NUL character")
        if not 1 <= k <= 99 or k % 2 == 0:
            raise ValueError(f"k must be odd and in 1..99, got {k}")
        article_id = article_id_for(body)
        async with self._write() as conn:
            stmt = (
                insert(articles)
                .values(id=article_id, body=body, k=k, status="queued", attempts=0, event_seq=1)
                .on_conflict_do_nothing(index_elements=[articles.c.id])
                .returning(*articles.c)
            )
            row = (await conn.execute(stmt)).mappings().one_or_none()
            created = row is not None
            if row is not None:
                await _insert_status_event(conn, row)
            else:
                row = (await conn.execute(select(articles).where(articles.c.id == article_id))).mappings().one()
            article = _article_of(row)
        with structlog.contextvars.bound_contextvars(article_id=article_id):
            log.info("store.article_created", created=created)
        return article, created

    async def get_article(self, article_id: str) -> Article | None:
        async with self._read() as conn:
            return await self._article(conn, article_id)

    @staticmethod
    async def _article(conn: AsyncConnection, article_id: str) -> Article | None:
        row = (await conn.execute(select(articles).where(articles.c.id == article_id))).mappings().one_or_none()
        return None if row is None else _article_of(row)

    @staticmethod
    async def _require_article(conn: AsyncConnection, article_id: str) -> None:
        if (await conn.execute(select(articles.c.id).where(articles.c.id == article_id))).first() is None:
            raise ArticleNotFound(article_id)

    @staticmethod
    async def _held(conn: AsyncConnection, article_id: str, token: uuid.UUID, op: str) -> None:
        """After a fenced `UPDATE` changed no row: raise `ArticleNotFound` or `LeaseLost`, or return if still held."""
        row = (await conn.execute(select(articles.c.lease_token).where(articles.c.id == article_id))).first()
        if row is None:
            raise ArticleNotFound(article_id)
        if row.lease_token != token:
            with structlog.contextvars.bound_contextvars(article_id=article_id):
                log.warning("queue.lease_lost", op=op)
            raise LeaseLost(article_id)

    # Queue

    async def claim_next(self, *, worker_id: str, lease_s: int, max_attempts: int) -> Lease | None:
        if not worker_id.strip() or len(worker_id) > MAX_WORKER_ID_CHARS or "\x00" in worker_id:
            raise ValueError(f"worker_id must be non blank, at most {MAX_WORKER_ID_CHARS} characters, with no NUL")
        _check_lease_s(lease_s)
        if not 1 <= max_attempts <= MAX_ATTEMPTS:
            raise ValueError(f"max_attempts must be in 1..{MAX_ATTEMPTS}, got {max_attempts}")
        token = str(uuid.uuid4())
        sweep = self._sweep(max_attempts)
        candidate = (
            select(articles.c.id)
            .where(
                articles.c.status == "queued",
                articles.c.lease_token.is_(None),
                articles.c.available_at <= func.now(),
                articles.c.attempts < max_attempts,
            )
            .order_by(articles.c.available_at, articles.c.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        claim = (
            update(articles)
            .where(articles.c.id == candidate)
            .values(
                lease_token=uuid.UUID(token),
                lease_owner=worker_id,
                # `clock_timestamp()`, not `now()`: a claim that waited on a lock still gets a full lease.
                lease_expires_at=_seconds_from(func.clock_timestamp(), lease_s),
                attempts=articles.c.attempts + 1,
                updated_at=func.now(),
            )
            .returning(*articles.c)
        )
        async with self._write() as conn:
            recovered = (await conn.execute(sweep)).mappings().all()
            if recovered:
                events = [_event_row(r["id"], r["event_seq"], _status_changed(r)) for r in recovered]
                await conn.execute(insert(article_events), events)
            row = (await conn.execute(claim)).mappings().one_or_none()
        # Logged after commit, so a rolled back claim never reports a recovery.
        for r in recovered:
            with structlog.contextvars.bound_contextvars(article_id=r["id"]):
                log.warning(
                    "queue.lease_recovered",
                    outcome=RECOVERY_OUTCOMES[(r["status"], r["last_error_type"] if r["status"] == "failed" else None)],
                    attempts=r["old_attempts"],
                    lease_owner=r["old_lease_owner"],
                )
        if row is None:
            return None
        lease = Lease(article=_article_of(row), token=token)
        with structlog.contextvars.bound_contextvars(article_id=lease.article.id):
            log.info("queue.claimed", attempts=lease.article.attempts, lease_owner=worker_id)
        return lease

    @staticmethod
    def _sweep(
        max_attempts: int,
    ) -> ReturningUpdate[str, str, int, datetime, str | None, str | None, int, int, str | None]:
        """Recover expired leases and fail unleased `queued` rows at the cap (spec 0008, AC-6).

        One statement: a locked CTE of stale rows (`SKIP LOCKED`, so two sweepers never take the same row)
        feeding an `UPDATE ... FROM`, returning the row after the write (for its status event) and the
        CTE's old `attempts` and `lease_owner`. It never changes `attempts`; it bumps `event_seq`.
        """
        stale = (
            select(articles.c.id, articles.c.status, articles.c.attempts, articles.c.lease_owner)
            .where(
                or_(
                    articles.c.lease_expires_at < func.now(),
                    and_(
                        articles.c.status == "queued",
                        articles.c.lease_token.is_(None),
                        articles.c.attempts >= max_attempts,
                    ),
                )
            )
            .with_for_update(skip_locked=True)
            .cte("stale")
        )
        at_cap = stale.c.attempts >= max_attempts
        was_leased = stale.c.lease_owner.is_not(None)
        attempt = cast(stale.c.attempts, Text)
        return (
            update(articles)
            .where(articles.c.id == stale.c.id)
            .values(
                status=case((at_cap, "failed"), else_="queued"),
                last_error_type=case(
                    (and_(at_cap, was_leased), "LeaseExpired"),
                    (at_cap, "AttemptsExhausted"),
                    else_=articles.c.last_error_type,
                ),
                last_error=case(
                    (and_(at_cap, was_leased), literal("lease expired after attempt ") + attempt),
                    (at_cap, literal("requeued after attempt ") + attempt + literal(", the cap")),
                    else_=articles.c.last_error,
                ),
                available_at=case((at_cap, articles.c.available_at), else_=func.now()),
                updated_at=func.now(),
                **NO_LEASE,
                **NEXT_SEQ,
            )
            .returning(
                *STATUS_RETURNING,
                stale.c.attempts.label("old_attempts"),
                stale.c.lease_owner.label("old_lease_owner"),
            )
        )

    async def heartbeat(self, article_id: str, *, lease_token: str, lease_s: int) -> bool:
        token = _token(lease_token)
        _check_lease_s(lease_s)
        stmt = (
            update(articles)
            .where(articles.c.id == article_id, articles.c.lease_token == token)
            .values(lease_expires_at=_seconds_from(func.clock_timestamp(), lease_s), updated_at=func.now())
            .returning(articles.c.id)
        )
        async with self._write() as conn:
            extended = (await conn.execute(stmt)).first() is not None
            if not extended:
                await self._require_article(conn, article_id)
        with structlog.contextvars.bound_contextvars(article_id=article_id):
            log.debug("queue.heartbeat", extended=extended)
        return extended

    async def requeue(
        self, article_id: str, *, lease_token: str, delay_s: float = 0.0, refund_attempt: bool = False
    ) -> None:
        if not math.isfinite(delay_s) or not 0 <= delay_s <= MAX_DELAY_S:
            raise ValueError(f"delay_s must be finite and in 0..{MAX_DELAY_S}, got {delay_s}")
        token = _token(lease_token)
        attempts = func.greatest(articles.c.attempts - 1, 0) if refund_attempt else articles.c.attempts
        stmt = (
            update(articles)
            .where(articles.c.id == article_id, articles.c.status.in_(LEASABLE), articles.c.lease_token == token)
            .values(
                status="queued",
                available_at=_seconds_from(func.now(), delay_s),
                attempts=attempts,
                updated_at=func.now(),
                **NO_LEASE,
                **NEXT_SEQ,
            )
            .returning(*STATUS_RETURNING)
        )
        async with self._write() as conn:
            row = (await conn.execute(stmt)).mappings().one_or_none()
            if row is None:
                await self._held(conn, article_id, token, "requeue")
                raise StoreError(f"article {article_id} holds this lease but could not be requeued")
            await _insert_status_event(conn, row)
        with structlog.contextvars.bound_contextvars(article_id=article_id):
            log.info("queue.requeued", delay_s=delay_s, refund_attempt=refund_attempt)

    async def transition(self, article_id: str, to: ArticleStatus, *, lease_token: str) -> bool:
        if to == "failed":
            raise ValueError("use mark_failed to move an article to failed")
        if to == "queued":
            raise ValueError("use requeue or requeue_failed to move an article to queued")
        token = _token(lease_token)
        conditions: list[ColumnElement[bool]] = [
            articles.c.id == article_id,
            articles.c.status.in_(sorted(ALLOWED_FROM[to])),
            articles.c.lease_token == token,
        ]
        guard = _status_guard(article_id, to)
        if guard is not None:
            conditions.append(guard)
        values: dict[str, object] = {"status": to, "updated_at": func.now(), **NEXT_SEQ}
        if to == "done":
            values |= NO_LEASE
        stmt = update(articles).where(*conditions).values(values).returning(*STATUS_RETURNING)
        async with self._write() as conn:
            row = (await conn.execute(stmt)).mappings().one_or_none()
            changed = row is not None
            if row is None:
                await self._held(conn, article_id, token, "transition")
            else:
                await _insert_status_event(conn, row)
        with structlog.contextvars.bound_contextvars(article_id=article_id):
            log.info("store.transition", to=to, changed=changed)
        return changed

    async def mark_failed(self, article_id: str, *, lease_token: str, error_type: str, error: str) -> None:
        token = _token(lease_token)
        stmt = (
            update(articles)
            .where(articles.c.id == article_id, articles.c.status.in_(LEASABLE), articles.c.lease_token == token)
            .values(
                status="failed",
                last_error_type=error_type,
                last_error=error[:MAX_ERROR_CHARS],
                updated_at=func.now(),
                **NO_LEASE,
                **NEXT_SEQ,
            )
            .returning(*STATUS_RETURNING)
        )
        async with self._write() as conn:
            row = (await conn.execute(stmt)).mappings().one_or_none()
            if row is None:
                await self._held(conn, article_id, token, "mark_failed")
                # A held lease is always on a queued or running article (ck_articles_lease_terminal).
                raise StoreError(f"article {article_id} holds this lease but could not be failed")
            await _insert_status_event(conn, row)
        with structlog.contextvars.bound_contextvars(article_id=article_id):
            log.warning("store.article_failed", error_type=error_type)

    async def requeue_failed(self, article_id: str) -> bool:
        stmt = (
            update(articles)
            .where(articles.c.id == article_id, articles.c.status == "failed")
            .values(status="queued", attempts=0, available_at=func.now(), updated_at=func.now(), **NEXT_SEQ)
            .returning(*STATUS_RETURNING)
        )
        async with self._write() as conn:
            row = (await conn.execute(stmt)).mappings().one_or_none()
            changed = row is not None
            if row is None:
                await self._require_article(conn, article_id)
            else:
                await _insert_status_event(conn, row)
        with structlog.contextvars.bound_contextvars(article_id=article_id):
            log.info("queue.requeued_failed", changed=changed)
        return changed

    # Extraction

    async def save_extraction(self, result: ExtractionResult) -> bool:
        for position, claim in enumerate(result.claims):
            if claim.article_id != result.article_id:
                raise ValueError(f"claim {claim.id} belongs to another article")
            if claim.idx != position:
                raise ValueError(f"claim idx must run 0..n-1 in list order, got {claim.idx} at {position}")
            parsed = _claim_uuid(claim.id)
            if parsed is None or str(parsed) != claim.id:
                raise ValueError(f"claim id must be a canonical lowercase UUID, got {claim.id!r}")
        async with self._write() as conn:
            await self._require_article(conn, result.article_id)
            stmt = (
                insert(extractions)
                .values(
                    article_id=result.article_id,
                    prompt_id=result.prompt_id,
                    model=result.model,
                    flags=list(result.flags),
                    duplicates_dropped=result.duplicates_dropped,
                    invalid_dropped=result.invalid_dropped,
                    tokens_in=result.tokens_in,
                    tokens_out=result.tokens_out,
                    latency_ms=result.latency_ms,
                    raw_response=result.raw_response,
                )
                .on_conflict_do_nothing(index_elements=[extractions.c.article_id])
                .returning(extractions.c.article_id)
            )
            inserted = (await conn.execute(stmt)).first() is not None
            if inserted and result.claims:
                rows = [c.model_dump(include=set(CLAIM_COLUMNS)) | {"id": uuid.UUID(c.id)} for c in result.claims]
                await conn.execute(insert(claims), rows)
            if inserted:
                extracted = ClaimsExtracted(
                    flags=list(result.flags),
                    duplicates_dropped=result.duplicates_dropped,
                    invalid_dropped=result.invalid_dropped,
                    claims=result.claims,
                )
                await _append_event(conn, result.article_id, extracted)
        with structlog.contextvars.bound_contextvars(article_id=result.article_id):
            log.info("store.extraction_saved", inserted=inserted, claims=len(result.claims))
        return inserted

    @staticmethod
    async def _untallied(conn: AsyncConnection, article_id: str) -> tuple[int, list[Claim], dict[str, list[Vote]]]:
        """k, the pending or failed claims in idx order, and their stored votes by claim id in sample order."""
        k_row = (await conn.execute(select(articles.c.k).where(articles.c.id == article_id))).first()
        if k_row is None:
            raise ArticleNotFound(article_id)
        claim_rows = await conn.execute(
            select(claims)
            .where(claims.c.article_id == article_id, claims.c.status.in_(UNTALLIED))
            .order_by(claims.c.idx)
        )
        open_claims = [_claim(row) for row in claim_rows.mappings()]
        by_claim: dict[str, list[Vote]] = defaultdict(list)
        if open_claims:
            vote_rows = await conn.execute(
                select(votes)
                .where(votes.c.claim_id.in_([uuid.UUID(c.id) for c in open_claims]))
                .order_by(votes.c.claim_id, votes.c.sample_idx)
            )
            for row in vote_rows.mappings():
                vote = _vote(row)
                by_claim[vote.claim_id].append(vote)
        return int(k_row[0]), open_claims, by_claim

    async def vote_tasks(self, article_id: str) -> list[VoteTask]:
        async with self._read() as conn:
            k, open_claims, by_claim = await self._untallied(conn, article_id)
        tasks: list[VoteTask] = []
        for claim in open_claims:
            done = {v.sample_idx for v in by_claim[claim.id] if v.status == "ok"}
            tasks.extend(VoteTask(claim=claim, sample_idx=i) for i in range(k) if i not in done)
        return tasks

    async def untallied_claims(self, article_id: str) -> list[UntalliedClaim]:
        async with self._read() as conn:
            k, open_claims, by_claim = await self._untallied(conn, article_id)
        return [UntalliedClaim(claim=c, votes=by_claim[c.id]) for c in open_claims if len(by_claim[c.id]) == k]

    # Votes and tallies

    @staticmethod
    async def _lock_claim(conn: AsyncConnection, claim_id: str, *, exclusive: bool) -> tuple[uuid.UUID, str, str, int]:
        """Lock the claim row (FOR SHARE or FOR UPDATE) and return its uuid, article_id, status, and the article's k."""
        key = _claim_uuid(claim_id)
        if key is None:
            raise ClaimNotFound(claim_id)
        stmt = (
            select(claims.c.article_id, claims.c.status, articles.c.k)
            .join(articles, articles.c.id == claims.c.article_id)
            .where(claims.c.id == key)
            .with_for_update(read=not exclusive, of=claims)
        )
        row = (await conn.execute(stmt)).first()
        if row is None:
            raise ClaimNotFound(claim_id)
        return key, str(row[0]), str(row[1]), int(row[2])

    async def save_vote(self, vote: Vote) -> bool:
        async with self._write() as conn:
            key, article_id, status, k = await self._lock_claim(conn, vote.claim_id, exclusive=False)
            if vote.sample_idx >= k:
                raise ValueError(f"sample_idx {vote.sample_idx} is out of range for k={k}")
            written = False
            if status != "verified":
                values = vote.model_dump(include=set(VOTE_COLUMNS)) | {"claim_id": key}
                stmt = insert(votes).values(**values)
                replaced = {
                    name: stmt.excluded[name] for name in VOTE_COLUMNS if name not in ("claim_id", "sample_idx")
                }
                stmt = stmt.on_conflict_do_update(
                    index_elements=[votes.c.claim_id, votes.c.sample_idx],
                    set_=replaced | {"updated_at": func.now()},
                    where=votes.c.status == "failed",
                ).returning(votes.c.claim_id)
                written = (await conn.execute(stmt)).first() is not None
        with structlog.contextvars.bound_contextvars(article_id=article_id, claim_id=vote.claim_id):
            log.debug("store.vote_saved", sample_idx=vote.sample_idx, status=vote.status, written=written)
        return written

    async def save_claim_tally(self, verdict: ClaimVerdict) -> bool:
        async with self._write() as conn:
            key, article_id, _, k = await self._lock_claim(conn, verdict.claim_id, exclusive=True)
            rows = await conn.execute(select(votes).where(votes.c.claim_id == key).order_by(votes.c.sample_idx))
            stored = [_vote(row) for row in rows.mappings()]
            if len(stored) != k:
                raise ValueError(f"claim {verdict.claim_id} has {len(stored)} stored votes, needs k={k}")
            if verdict.counts != VerdictCounts.of_votes(stored):
                raise ValueError("verdict counts differ from the stored votes")
            if _vote_keys(verdict.votes) != _vote_keys(stored):
                raise ValueError("verdict votes differ from the stored votes")
            # Only a real change writes, so a repeated tally appends no event (spec 0014, AC-5).
            differs = or_(
                claims.c.status.is_distinct_from(verdict.status),
                claims.c.verdict.is_distinct_from(verdict.verdict),
                claims.c.agreement.is_distinct_from(verdict.agreement),
                claims.c.confidence.is_distinct_from(verdict.confidence),
                claims.c.justification.is_distinct_from(verdict.justification),
            )
            stmt = (
                update(claims)
                .where(claims.c.id == key, claims.c.status != "verified", differs)
                .values(
                    status=verdict.status,
                    verdict=verdict.verdict,
                    agreement=verdict.agreement,
                    confidence=verdict.confidence,
                    justification=verdict.justification,
                    updated_at=func.now(),
                )
                .returning(*(claims.c[name] for name in CLAIM_COLUMNS))
            )
            row = (await conn.execute(stmt)).mappings().one_or_none()
            changed = row is not None
            if row is not None:
                await _append_event(conn, article_id, ClaimTallied.of(_claim(row), verdict))
        with structlog.contextvars.bound_contextvars(article_id=article_id, claim_id=verdict.claim_id):
            log.debug("store.claim_tallied", status=verdict.status, changed=changed)
        return changed

    # Report

    async def save_report(self, report: Report) -> bool:
        async with self._write() as conn:
            await self._require_article(conn, report.article_id)
            has_extraction = (
                await conn.execute(
                    select(extractions.c.article_id).where(extractions.c.article_id == report.article_id)
                )
            ).first() is not None
            if not has_extraction:
                raise ValueError("a report needs a stored extraction")
            rows = (
                await conn.execute(
                    select(claims.c.status, claims.c.verdict).where(claims.c.article_id == report.article_id)
                )
            ).all()
            if any(status != "verified" for status, _ in rows):
                raise ValueError("a report needs every claim verified")
            verdicts = [verdict for _, verdict in rows]
            stored = VerdictCounts(
                supported=verdicts.count("supported"),
                refuted=verdicts.count("refuted"),
                unverifiable=verdicts.count("unverifiable"),
            )
            if report.totals != stored:
                raise ValueError("report totals differ from the stored claim verdicts")
            stmt = (
                insert(reports)
                .values(
                    article_id=report.article_id,
                    summary=report.summary,
                    commentary=report.commentary,
                    source=report.source,
                    supported=report.totals.supported,
                    refuted=report.totals.refuted,
                    unverifiable=report.totals.unverifiable,
                    prompt_id=report.prompt_id,
                    model=report.model,
                    raw_response=report.raw_response,
                    attempts=report.attempts,
                    tokens_in=report.tokens_in,
                    tokens_out=report.tokens_out,
                    latency_ms=report.latency_ms,
                )
                .on_conflict_do_nothing(index_elements=[reports.c.article_id])
                .returning(reports.c.article_id)
            )
            inserted = (await conn.execute(stmt)).first() is not None
            if inserted:
                saved = ReportSaved(
                    summary=report.summary, commentary=report.commentary, source=report.source, totals=report.totals
                )
                await _append_event(conn, report.article_id, saved)
        with structlog.contextvars.bound_contextvars(article_id=report.article_id):
            log.info("store.report_saved", inserted=inserted, source=report.source)
        return inserted

    # Events

    async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
        if after_seq < 0:
            raise ValueError(f"after_seq must be >= 0, got {after_seq}")
        if not 1 <= limit <= MAX_EVENT_BATCH:
            raise ValueError(f"limit must be in 1..{MAX_EVENT_BATCH}, got {limit}")
        stmt = (
            select(
                article_events.c.article_id, article_events.c.seq, article_events.c.data, article_events.c.created_at
            )
            .where(article_events.c.article_id == article_id, article_events.c.seq > after_seq)
            .order_by(article_events.c.seq)
            .limit(limit)
        )
        async with self._read() as conn:
            rows = (await conn.execute(stmt)).mappings().all()
        return [ArticleEvent.model_validate(dict(row)) for row in rows]

    # Full result

    async def get_result(self, article_id: str) -> ArticleResult | None:
        async with self._read() as conn:
            article = await self._article(conn, article_id)
            if article is None:
                return None
            ext = (
                (await conn.execute(select(extractions).where(extractions.c.article_id == article_id)))
                .mappings()
                .one_or_none()
            )
            claim_rows = list(
                (await conn.execute(select(claims).where(claims.c.article_id == article_id).order_by(claims.c.idx)))
                .mappings()
                .all()
            )
            vote_rows = (
                await conn.execute(
                    select(votes)
                    .join(claims, claims.c.id == votes.c.claim_id)
                    .where(claims.c.article_id == article_id, claims.c.status != "pending")
                    .order_by(votes.c.claim_id, votes.c.sample_idx)
                )
            ).mappings()
            by_claim: dict[str, list[Vote]] = defaultdict(list)
            for row in vote_rows:
                vote = _vote(row)
                by_claim[vote.claim_id].append(vote)
            report_row = (
                (await conn.execute(select(reports).where(reports.c.article_id == article_id))).mappings().one_or_none()
            )
        extraction = None if ext is None else _extraction(ext, claim_rows)
        verdicts = [_claim_verdict(row, by_claim[str(row["id"])]) for row in claim_rows if row["status"] != "pending"]
        report = None if report_row is None else _report(report_row)
        return ArticleResult(article=article, extraction=extraction, verdicts=verdicts, report=report)


def _vote_keys(items: Iterable[Vote]) -> list[tuple[int, str, str | None]]:
    return [(v.sample_idx, v.status, v.verdict) for v in items]


def _extraction(row: RowMapping, claim_rows: Iterable[RowMapping]) -> ExtractionResult:
    fields = {name: row[name] for name in ExtractionResult.model_fields if name != "claims"}
    return ExtractionResult.model_validate(fields | {"claims": [_claim(c) for c in claim_rows]})


def _claim_verdict(row: RowMapping, claim_votes: list[Vote]) -> ClaimVerdict:
    return ClaimVerdict(
        claim_id=str(row["id"]),
        status=row["status"],
        verdict=row["verdict"],
        agreement=row["agreement"],
        confidence=row["confidence"],
        justification=row["justification"],
        counts=VerdictCounts.of_votes(claim_votes),
        votes=claim_votes,
    )


def _report(row: RowMapping) -> Report:
    totals = VerdictCounts(supported=row["supported"], refuted=row["refuted"], unverifiable=row["unverifiable"])
    fields = {name: row[name] for name in Report.model_fields if name != "totals"}
    return Report.model_validate(fields | {"totals": totals})
