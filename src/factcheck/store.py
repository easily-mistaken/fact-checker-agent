"""The Store port (spec 0007): idempotent persistence for articles, extractions, votes, tallies, and reports.

Imports only `models`, so callers never see SQL. `factcheck.db.store.PostgresStore` is the one adapter.
Every write is safe to repeat: keyed inserts and compare and set updates return `False` instead of
duplicating or overwriting. A precondition violation (a caller bug) raises `ValueError` and writes nothing.
"""

from typing import Protocol

from factcheck.models import (
    Article,
    ArticleResult,
    ArticleStatus,
    ClaimVerdict,
    ExtractionResult,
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

    async def transition(self, article_id: str, to: ArticleStatus) -> bool:
        """Compare and set the status when the move is legal and the stored rows back it. `False` means read again."""
        ...

    async def mark_failed(self, article_id: str, *, error_type: str, error: str) -> bool:
        """Move a running article to `failed`, keeping the first 1000 characters of `error`."""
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

    async def get_result(self, article_id: str) -> ArticleResult | None: ...

    async def aclose(self) -> None: ...
