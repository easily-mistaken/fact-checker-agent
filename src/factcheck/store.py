"""The Store port (spec 0007, amended by spec 0008): persistence and the job queue for articles.

Imports only `models`, so callers never see SQL. `factcheck.db.store.PostgresStore` is the one adapter.
Data writes are safe to repeat: keyed inserts and compare and set updates return `False` instead of
duplicating or overwriting. Status writes are fenced by the lease token from `claim_next`: only the
current lease holder can move an article, and a stale or repeated status write raises `LeaseLost`.
Only `create_article` (and `requeue_failed`) change status without a token. A precondition violation
(a caller bug) raises `ValueError` and writes nothing.
"""

from typing import Protocol

from factcheck.models import (
    Article,
    ArticleEvent,
    ArticleResult,
    ArticleStatus,
    ClaimVerdict,
    ExtractionResult,
    Lease,
    Report,
    UntalliedClaim,
    Vote,
    VoteTask,
)


class StoreError(Exception):
    """Any failure of the store that is not a caller bug."""


class StoreUnavailable(StoreError):
    """The database could not be reached: connection refused, pool timeout, or server shutdown."""


class ArticleNotFound(StoreError):
    def __init__(self, article_id: str) -> None:
        super().__init__(f"no article with id {article_id}")
        self.article_id = article_id


class ClaimNotFound(StoreError):
    def __init__(self, claim_id: str) -> None:
        super().__init__(f"no claim with id {claim_id}")
        self.claim_id = claim_id


class LeaseLost(StoreError):
    """The caller no longer holds the article's lease: it expired and was swept, or a later write cleared it.

    The caller must stop working on the article at once.
    """

    def __init__(self, article_id: str) -> None:
        super().__init__(f"the caller no longer holds the lease on article {article_id}")
        self.article_id = article_id


class StoreIntegrityError(StoreError):
    """A database constraint or data error rejected a write that passed the code checks.

    `constraint` names the violated constraint, or is None for a data error (such as a NUL character).
    """

    def __init__(self, message: str, *, constraint: str | None) -> None:
        super().__init__(message)
        self.constraint = constraint


class Store(Protocol):
    async def create_article(self, body: str, *, k: int) -> tuple[Article, bool]:
        """Store a canonical body as a `queued` article. Returns (article, created); a repeat returns the stored one."""
        ...

    async def get_article(self, article_id: str) -> Article | None: ...

    async def claim_next(self, *, worker_id: str, lease_s: int, max_attempts: int) -> Lease | None:
        """Sweep expired leases, then lease the next claimable `queued` article (attempts + 1). `None` if none."""
        ...

    async def transition(self, article_id: str, to: ArticleStatus, *, lease_token: str) -> bool:
        """Fenced compare and set of the status when the move is legal and the stored rows back it.

        `False` means read again; `LeaseLost` means stop. Moving to `done` clears the lease.
        """
        ...

    async def mark_failed(self, article_id: str, *, lease_token: str, error_type: str, error: str) -> None:
        """Fenced move of a leased article to `failed`, keeping the first 1000 characters of `error`."""
        ...

    async def heartbeat(self, article_id: str, *, lease_token: str, lease_s: int) -> bool:
        """Extend the lease to `lease_s` from now. `False` when the lease is lost; it never raises `LeaseLost`."""
        ...

    async def requeue(
        self, article_id: str, *, lease_token: str, delay_s: float = 0.0, refund_attempt: bool = False
    ) -> None:
        """Fenced move of a leased article back to `queued`, claimable after `delay_s` seconds.

        `refund_attempt` gives back the claim's attempt (a voluntary requeue). Keeps every stored row.
        """
        ...

    async def requeue_failed(self, article_id: str) -> bool:
        """The one unfenced way back from `failed`: `queued`, attempts 0, claimable now. Keeps every stored row.

        `False` (and no change) when the article is not `failed`.
        """
        ...

    async def save_extraction(self, result: ExtractionResult) -> bool:
        """Store the extraction and its pending claims once. `False` if one was already stored."""
        ...

    async def vote_tasks(self, article_id: str) -> list[VoteTask]:
        """Every (claim, sample) of an untallied or failed claim that has no ok vote yet."""
        ...

    async def untallied_claims(self, article_id: str) -> list[UntalliedClaim]:
        """Pending or failed claims holding all k votes, so a tally is owed."""
        ...

    async def save_vote(self, vote: Vote) -> bool:
        """Insert a vote, or replace a failed one. An ok vote and a verified claim's votes are final."""
        ...

    async def save_claim_tally(self, verdict: ClaimVerdict) -> bool:
        """Store a claim's tally after checking it against the stored votes. A verified claim is final."""
        ...

    async def save_report(self, report: Report) -> bool:
        """Store the report once every claim is verified. The first report wins."""
        ...

    async def get_result(self, article_id: str) -> ArticleResult | None:
        """Everything stored, read in one snapshot; `article.event_seq` matches the rest of it (spec 0014)."""
        ...

    async def events_after(self, article_id: str, after_seq: int, *, limit: int) -> list[ArticleEvent]:
        """The article's events with `seq > after_seq`, in `seq` order, at most `limit` (spec 0014, AC-10).

        `[]` for an unknown article. `ValueError` when `after_seq < 0` or `limit` is not in 1..1000.
        """
        ...

    async def ping(self) -> None:
        """Return when the database answers; raise `StoreUnavailable` when it does not (spec 0010, AC-3)."""
        ...

    async def aclose(self) -> None: ...
