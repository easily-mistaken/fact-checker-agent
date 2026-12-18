# 0008. Postgres job queue with timed leases and fenced status writes

**Date**: 2026-12-18
**Status**: In Progress

## Summary

This spec turns the `articles` table into the job queue. A queued article is a job, so storing it and enqueueing it are the same single insert, and no separate outbox (a staging table that hands jobs to another system) is needed. A worker claims an article with `SELECT ... FOR UPDATE SKIP LOCKED` (take the next free row, never wait on a row someone else holds) and gets a timed lease (a claim that expires unless renewed) with a fresh random token. The worker renews the lease with a heartbeat. Every status change must present that token, so a worker that stalled and lost its article can no longer move it. If a worker dies, its lease runs out and the next worker that asks for work puts the article back in the queue, or marks it failed once it has used all its attempts (default 3).

## Requirements

**User stories**:
- As the worker (#10), I want to claim the next article so that exactly one live owner works on it at a time, and two workers never both drive its status.
- As the worker (#10), I want my article to come back to the queue on its own when I crash, so that no article is ever stranded, and one that keeps killing workers ends up `failed` instead of looping forever.
- As the worker (#10), I want a clear "you lost this article" signal so that I stop at once instead of fighting the new owner.
- As the worker (#10) and the rate limit policy (#12), I want to put an article back with a delay so that a retry during an outage does not hammer the provider.
- As the developer, I want a failed article to be retryable without raw SQL, so that fault injection runs (#13) and later resubmits (#11) are one call.

**Acceptance criteria**:

*Config and models*

- **AC-1**: `config.py` gains `class QueueConfig(BaseModel)` with:
  - `lease_s: PositiveInt = 60`, `heartbeat_s: PositiveInt = 20`, `poll_interval_s: PositiveFloat = 2.0`, `max_attempts: PositiveInt = 3`;
  - `lease_s` at most 86400 and `max_attempts` at most 100 (`Field(le=...)`);
  - a validator that raises `ValueError` when `heartbeat_s * 2 > lease_s`, with a message naming `FACTCHECK_QUEUE__HEARTBEAT_S` and `FACTCHECK_QUEUE__LEASE_S` (at least two heartbeats must fit in one lease). It surfaces as a pydantic `ValidationError` when `Settings` loads, which `cli.py` already maps to exit 2.

  `Settings.queue: QueueConfig = QueueConfig()`, so the env vars are `FACTCHECK_QUEUE__LEASE_S` and so on. `.env.example` gains the four lines, commented out with their defaults and a one line comment each.
- **AC-2**: `models.py` changes:
  - `Article` gains `lease_owner: str | None = Field(default=None, min_length=1, max_length=200)`, `lease_expires_at: datetime | None = None`, and `available_at: datetime` (required: the database always returns it). The lease token is **not** a field of `Article` (it is a capability, so only the claimer holds it); `PostgresStore` drops the `lease_token` column when it builds an `Article` from a row. The `ARTICLE` fixture in `tests/unit/test_storage_models.py` gains `available_at`.
  - A new `Article` validator requires `lease_owner` and `lease_expires_at` to be both set or both `None`; set when `status` is `extracting`, `verifying`, or `synthesising`; and `None` when `status` is `done` or `failed`.
  - A new constant `RUNNING_STATUSES: frozenset[ArticleStatus] = frozenset({"extracting", "verifying", "synthesising"})`.
  - `ALLOWED_FROM["failed"]` gains `"queued"` (a claimed article that never started can fail through `mark_failed`; the sweep is raw SQL and does not consult `can_transition`). `ALLOWED_FROM["queued"]` drops `"failed"`, because that path is now `requeue_failed` only, and `transition` refuses `to == "queued"` anyway. The transition table test in `test_storage_models.py` changes to match.
  - A new `class Lease(BaseModel)` with `article: Article` and `token: str`. Validators: `token` is a canonical lowercase UUID (`str(uuid.UUID(token)) == token`), and `article.lease_owner` is not `None`.

*Schema*

- **AC-3**: `db/schema.py` adds to `articles`:
  - columns `lease_token uuid NULL`, `lease_owner text NULL`, `lease_expires_at timestamptz NULL`, and `available_at timestamptz NOT NULL DEFAULT now()`;
  - named CHECKs (short names in code, so the convention makes the full names): `ck_articles_lease_all_or_none`, `ck_articles_lease_running`, `ck_articles_lease_terminal`, and `ck_articles_lease_owner`, exactly as in **Data model sketch**;
  - partial indexes `ix_articles_claimable` on `(available_at, created_at) WHERE status = 'queued' AND lease_token IS NULL`, and `ix_articles_lease_expires_at` on `(lease_expires_at) WHERE lease_expires_at IS NOT NULL`.

  The Alembic revision `0002_queue_lease` (`revision = "0002"`, `down_revision = "0001"`, created with `--rev-id 0002`):
  - first runs `UPDATE articles SET status = 'queued', updated_at = now() WHERE status IN ('extracting','verifying','synthesising')`, so rows left by older code pass the new CHECKs;
  - then adds the columns, the CHECKs, and the indexes.

  Its `downgrade` drops all of them and loses lease and availability state (rows moved to `queued` by the upgrade stay `queued`). After `upgrade head`, `alembic check` finds no differences, and `upgrade` run twice is a no op.

*Store port*

- **AC-4**: `store.py` gains `LeaseLost(StoreError)`, carrying `article_id`. Its message says the caller no longer holds the lease. The `Store` protocol changes to exactly the signatures in **API surface**:
  - `transition` and `mark_failed` gain a **required** keyword `lease_token: str`;
  - `mark_failed` now returns `None` (it either succeeds or raises);
  - new methods: `claim_next`, `heartbeat`, `requeue` (returns `None`), `requeue_failed`.

  No status write except `create_article` and `requeue_failed` can happen without a lease token. `store.py` still imports only `models`.

*Claiming and recovery*

- **AC-5**: `claim_next(*, worker_id, lease_s, max_attempts) -> Lease | None`:
  - raises `ValueError` and writes nothing when `worker_id` is blank after `strip()`, longer than 200 characters, or contains `\x00`; when `lease_s` is not in `1..86400`; or when `max_attempts` is not in `1..100`;
  - otherwise runs, in one READ COMMITTED transaction, the **sweep** (AC-6) and then the **claim** (AC-7).
- **AC-6**: The **sweep** is one statement: a CTE (a named subquery) `SELECT id, status, attempts, lease_owner FROM articles WHERE (lease_expires_at < now()) OR (status = 'queued' AND lease_token IS NULL AND attempts >= :max_attempts) FOR UPDATE SKIP LOCKED`, feeding `UPDATE articles ... FROM` that CTE `RETURNING` the CTE's old `attempts` and `lease_owner`. For each row:
  - an expired lease with `attempts >= max_attempts`: `status = 'failed'`, `last_error_type = 'LeaseExpired'`, `last_error = 'lease expired after attempt <attempts>'`;
  - an unleased `queued` row with `attempts >= max_attempts` (requeued at the cap): `status = 'failed'`, `last_error_type = 'AttemptsExhausted'`, `last_error = 'requeued after attempt <attempts>, the cap'`;
  - any other expired lease: `status = 'queued'` and `available_at = now()`;
  - always: all three lease columns cleared and `updated_at = now()`.

  It does not change `attempts`. Expired leases are swept on `queued` rows (claimed, never started) and running rows alike. Each recovered row logs `queue.lease_recovered`, **after** the transaction commits, so a rolled back claim never reports a recovery.
- **AC-7**: The **claim** selects one row `WHERE status = 'queued' AND lease_token IS NULL AND available_at <= now() AND attempts < :max_attempts ORDER BY available_at, created_at LIMIT 1 FOR UPDATE SKIP LOCKED`, then updates it:
  - `lease_token` = a `uuid4()` made in code, `lease_owner = worker_id`, `lease_expires_at = clock_timestamp() + make_interval(secs => lease_s)` (the actual write time, so a claim that waited on a lock still gets a full lease; comparisons keep using `now()`);
  - `attempts = attempts + 1`, `updated_at = now()`.

  It returns `Lease(article, token)`, with the article as stored after the update. The status stays `queued`; the worker's first `transition` picks the step. With no claimable row it returns `None`. Every lease time comes from the database clock (`now()`), never from the worker's clock.
- **AC-8**: Concurrency, against real Postgres:
  - ten concurrent `claim_next` calls with one claimable article return exactly one `Lease` and nine `None`;
  - with five claimable articles, ten concurrent callers claim each article exactly once;
  - two concurrent `claim_next` calls with one expired lease and no other claimable article recover it exactly once: one `queue.lease_recovered` event, one call gets the `Lease`, and `attempts` rises by exactly 1.

  The test store's pool holds at least 12 connections (`db_pool_size` set in the fixture). An article returned by `create_article` can be claimed straight away (`available_at` defaults to `now()`), so a crash right after the insert can never strand it.

*Lease upkeep and fenced status writes*

- **AC-9**: `heartbeat(article_id, *, lease_token, lease_s) -> bool` sets `lease_expires_at = clock_timestamp() + lease_s` and `updated_at = now()` `WHERE id = :id AND lease_token = :token`:
  - It returns `True` when a row changed, **even if the lease had already expired** but nobody had swept or claimed it yet (the token still matching proves no one else owns it).
  - It returns `False` when the token does not match or there is no lease. It never raises `LeaseLost`, because the worker polls it.
  - It raises `ArticleNotFound` when there is no row, and `ValueError` when `lease_s` is not in `1..86400` or `lease_token` is not a canonical UUID.
- **AC-10**: `transition(article_id, to, *, lease_token)` keeps every rule of spec 0007 AC-10, with these changes:
  - it raises `ValueError` for `to == "queued"` (use `requeue` or `requeue_failed`) as well as `to == "failed"`, and for a `lease_token` that is not a canonical UUID;
  - the compare and set `UPDATE` adds `AND lease_token = :token`;
  - it **no longer** changes `attempts` (claims count attempts now, AC-7);
  - when `to == "done"`, the same statement clears all three lease columns.

  When it changes no row, a `SELECT` of `lease_token` tells the cases apart: no row raises `ArticleNotFound`; a token that differs (or no lease) raises `LeaseLost`; a matching token returns `False` (an illegal or guarded move, or `to == current`, as before).

  **Redelivery changes for status writes.** A repeated `transition(id, "done")` (or `mark_failed`, or `requeue`) after the first one committed raises `LeaseLost`, because the first call cleared the lease. Status writes are therefore not "harmless to repeat" in the spec 0007 sense: a caller treats `LeaseLost` as "stop, this article is no longer yours", which is also the right reaction when a crash hid whether its own last write committed. Data writes keep spec 0007's idempotency unchanged.
- **AC-11**: `mark_failed(article_id, *, lease_token, error_type, error)` moves `queued`, `extracting`, `verifying`, or `synthesising` to `failed` `WHERE lease_token = :token`. It sets `last_error_type`, `last_error` (first 1000 characters), and `updated_at`, clears the lease columns, and returns `None`. With no row it raises `ArticleNotFound`; with a token that differs, or no lease, it raises `LeaseLost` (so a repeat call after success raises `LeaseLost`, because the lease was cleared).
- **AC-12**: `requeue(article_id, *, lease_token, delay_s = 0.0, refund_attempt = False) -> None` moves a leased `queued` article or a running one back to `queued` `WHERE lease_token = :token`:
  - it sets `available_at = now() + make_interval(secs => delay_s)` and `updated_at = now()`, and clears the lease columns;
  - with `refund_attempt=True` it sets `attempts = GREATEST(attempts - 1, 0)`, giving back the claim's attempt (for a voluntary requeue: SIGTERM, or a rate limit backoff); otherwise it keeps `attempts`;
  - it keeps `last_error_type`, `last_error`, and every stored row.

  It raises `ValueError` when `delay_s` is not finite or not in `0..86400`, or the token is not a canonical UUID; `LeaseLost` on a token mismatch or no lease; and `ArticleNotFound` with no row. An article requeued with `delay_s = 30` is not returned by `claim_next` until 30 seconds have passed on the database clock. An article claimed, then requeued with `refund_attempt=True`, has the same `attempts` as before the claim.
- **AC-13**: `requeue_failed(article_id) -> bool` is the one unfenced way back from `failed`. It sets `status = 'queued'`, `attempts = 0`, `available_at = now()`, and `updated_at = now()` `WHERE status = 'failed'`, and returns `True`. It keeps `last_error_type`, `last_error`, the extraction, the claims, every vote, and any report. From any other status it returns `False` and changes nothing; with no row it raises `ArticleNotFound`. This replaces spec 0007's "`transition(id, "queued")` keeps `attempts`" for the failed path only.

*Guarantees and observability*

- **AC-14**: The database rejects bad lease rows on its own. A `db` test writes each violating row with raw SQL and expects the `IntegrityError` naming the constraint. Every other column in each row is valid (a `failed` row sets `last_error_type`; a lease is either complete or absent unless the case is about that), so the named constraint is the only one that fails:
  - a `verifying` article with no lease;
  - a `done` article with a lease;
  - a `failed` article with a lease;
  - a token with no owner (`ck_articles_lease_all_or_none`);
  - an owner and token with no expiry (`ck_articles_lease_all_or_none`);
  - an empty `lease_owner` with a complete lease (`ck_articles_lease_owner`).
- **AC-15**: The crash and fence scenario holds against real Postgres. Leases are expired in tests by raw SQL scoped to one leased row (`UPDATE articles SET lease_expires_at = now() - interval '1 second' WHERE id = :id`), never by sleeping and never without a `WHERE id`.
  1. Worker A claims and moves to `extracting`; A's lease expires.
  2. Worker B's `claim_next` sweeps and claims the article (`attempts == 2`).
  3. A's `transition`, `mark_failed`, and `requeue` each raise `LeaseLost`, and A's `heartbeat` returns `False`. A's `save_vote` for a new (claim, sample) still succeeds, and a repeat of an ok vote still returns `False` (data writes stay idempotent and unfenced).
  4. B drives the article to `done`, and the lease columns end up null.

  In a second run, the article's lease expires on its third claim: the next `claim_next` marks it `failed` with `last_error_type == 'LeaseExpired'` and returns `None` when nothing else is claimable. `requeue_failed` then makes it claimable again with `attempts == 0`.
- **AC-16**: Existing tests and logging:
  - a shared helper in `tests/db/conftest.py`, `async def claim(store: Store, body: str, *, worker_id: str = "test-worker", lease_s: int = 60, max_attempts: int = 3) -> Lease`, creates the article and claims it;
  - every existing test that calls `transition` or `mark_failed` (`tests/db/test_articles.py`, `test_resume.py`, `test_writes.py`, `test_logging.py`, `tests/unit/test_store_port.py`, `tests/unit/test_storage_models.py`) claims first through that helper and passes the token;
  - every existing test that writes a running status by raw SQL (the spec 0007 constraint tests and resume state builders) builds that state through the helper plus fenced transitions, or sets a complete, valid lease in the same raw `UPDATE`; "failed, then requeued" uses `requeue_failed`;
  - the spec 0007 resume matrix (AC-19 there) still passes;
  - `PostgresStore` logs through structlog, binding `article_id`. Spec 0007's `store.transition` and `store.article_failed` keep firing from `transition` and `mark_failed`. New events:
    - `queue.claimed` (info): `attempts`, `lease_owner`;
    - `queue.heartbeat` (debug): `extended`;
    - `queue.requeued` (info): `delay_s`, `refund_attempt`;
    - `queue.requeued_failed` (info): `changed`;
    - `queue.lease_recovered` (warning): `outcome` (`requeued`, `failed_lease_expired`, or `failed_attempts_exhausted`), `attempts`, `lease_owner` (the old owner, from the sweep CTE; `None` for an unleased row);
    - `queue.lease_lost` (warning): `op` (`transition`, `mark_failed`, or `requeue`).

    The lease token is never logged.

## Decision

**Chosen option**: Option 1: The `articles` row is the job, claimed with `FOR UPDATE SKIP LOCKED` under a timed, heartbeat renewed lease whose random token fences every status write.

Add the lease and availability columns to `articles`, four queue methods to the existing `Store` port, and a required `lease_token` on `transition` and `mark_failed`. Expired leases are swept by `claim_next` itself, capped by `max_attempts`.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for `QueueConfig` and its cross field validator, the `Lease` model, and the new `Article` validator

## Feature design

**Data model sketch** (additive migration `0002_queue_lease` on `articles`; no new table):

| Column | Type | Null | Rules |
|---|---|---|---|
| `lease_token` | `uuid` | yes | A fresh `uuid4()` from code on every claim. The fence. Never logged, never on `Article` |
| `lease_owner` | `text` | yes | `worker_id` from `claim_next`. For logs and debugging only, never used to fence |
| `lease_expires_at` | `timestamptz` | yes | `clock_timestamp() + lease_s` at claim and on every heartbeat (database clock) |
| `available_at` | `timestamptz` | no | default `now()`. Claimable only when `<= now()`. Set by `requeue(delay_s)`, the sweep, and `requeue_failed` |
| `attempts` (existing) | `integer` | no | Now `+1` per **claim** (AC-7); `transition` no longer touches it. `-1` (floor 0) on `requeue(refund_attempt=True)`. Reset to 0 only by `requeue_failed` |

| CHECK | Definition |
|---|---|
| `ck_articles_lease_all_or_none` | `(lease_token IS NULL AND lease_owner IS NULL AND lease_expires_at IS NULL) OR (lease_token IS NOT NULL AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)` |
| `ck_articles_lease_running` | `status NOT IN ('extracting','verifying','synthesising') OR lease_token IS NOT NULL` |
| `ck_articles_lease_terminal` | `status NOT IN ('done','failed') OR lease_token IS NULL` |
| `ck_articles_lease_owner` | `lease_owner IS NULL OR length(lease_owner) BETWEEN 1 AND 200` |

| Index | Columns | Predicate | Serves |
|---|---|---|---|
| `ix_articles_claimable` | `(available_at, created_at)` | `status = 'queued' AND lease_token IS NULL` | the claim's ordered `LIMIT 1` |
| `ix_articles_lease_expires_at` | `(lease_expires_at)` | `lease_expires_at IS NOT NULL` | the sweep |

`queued` with a lease means claimed but not started. The other three tables from spec 0007 are unchanged.

**State transitions** (`articles.status`; only the changes from spec 0007 are new):

```mermaid
stateDiagram-v2
  [*] --> queued: create_article (claimable at once)
  queued --> queued: claim_next (lease set, attempts +1)
  queued --> extracting: transition (fenced)
  queued --> verifying: transition (fenced), guard extraction exists
  queued --> synthesising: transition (fenced), guard all claims verified
  extracting --> verifying: transition (fenced)
  verifying --> synthesising: transition (fenced)
  synthesising --> done: transition (fenced), lease cleared
  queued --> failed: mark_failed (fenced) or sweep at cap
  extracting --> failed: mark_failed (fenced) or sweep at cap
  verifying --> failed: mark_failed (fenced) or sweep at cap
  synthesising --> failed: mark_failed (fenced) or sweep at cap
  extracting --> queued: requeue (fenced) or sweep
  verifying --> queued: requeue (fenced) or sweep
  synthesising --> queued: requeue (fenced) or sweep
  failed --> queued: requeue_failed (attempts reset)
  done --> [*]
```

| Move | Method | Fenced | Lease after | `attempts` |
|---|---|---|---|---|
| `queued` (no lease) to `queued` (leased) | `claim_next` | no (it creates the lease) | set | +1 |
| leased to a running step or `done` | `transition` | yes | kept; cleared on `done` | unchanged |
| leased to `failed` | `mark_failed` | yes | cleared | unchanged |
| leased to `queued` | `requeue` | yes | cleared | unchanged, or `-1` with `refund_attempt` |
| expired lease to `queued` or `failed` | sweep in `claim_next` | no (expiry is the proof) | cleared | unchanged |
| unleased `queued` at the cap to `failed` | sweep in `claim_next` | no (the cap is the proof) | none | unchanged |
| `failed` to `queued` | `requeue_failed` | no | none | reset to 0 |

The stored state guards of spec 0007 still apply to `transition`.

**API surface** (the `Store` protocol, `src/factcheck/store.py`; all `async`; no HTTP or CLI surface in this feature):

| Method | Key inputs | Returns | Key errors |
|---|---|---|---|
| `claim_next` | `worker_id: str`, `lease_s: int`, `max_attempts: int` (all kw) | `Lease \| None` | `ValueError` (bad args), `StoreUnavailable` |
| `heartbeat` | `article_id: str`, `lease_token: str`, `lease_s: int` (kw) | `bool` extended | `ArticleNotFound`, `ValueError`; `False` when the lease is lost |
| `transition` | `article_id: str`, `to: ArticleStatus`, `lease_token: str` (kw, **required**) | `bool` changed | `LeaseLost`, `ArticleNotFound`, `ValueError` (`to` is `queued` or `failed`) |
| `mark_failed` | `article_id`, `lease_token`, `error_type`, `error` (kw) | `None` | `LeaseLost`, `ArticleNotFound` |
| `requeue` | `article_id`, `lease_token` (kw), `delay_s: float = 0.0`, `refund_attempt: bool = False` (kw) | `None` | `LeaseLost`, `ArticleNotFound`, `ValueError` (delay not finite or out of `0..86400`) |
| `requeue_failed` | `article_id: str` | `bool` changed | `ArticleNotFound`; `False` when not `failed` |

Every other `Store` method is unchanged from spec 0007. `LeaseLost(StoreError)` carries `article_id`.

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| `claim_next` | `lease_token` | `str(uuid.uuid4())` in `PostgresStore` (IDs come from code, never the DB or the LLM) |
| `claim_next` | `lease_owner` | `worker_id` argument; #10 builds it (Follow-up) |
| `claim_next` | `lease_expires_at` | DB `clock_timestamp()` plus the `lease_s` argument, which the caller takes from `Settings.queue.lease_s` |
| `claim_next` | sweep cap | `max_attempts` argument, from `Settings.queue.max_attempts` |
| `claim_next` | `attempts + 1` | same `UPDATE` as the claim |
| `claim_next` | which article | `ix_articles_claimable` order: `available_at`, then `created_at` |
| sweep | `last_error_type`, `last_error` | constants `'LeaseExpired'` / `'AttemptsExhausted'` and their messages, built from the row's `attempts` |
| sweep | which rows | `lease_expires_at < now()` (DB clock), or unleased `queued` with `attempts >= max_attempts` |
| sweep | `lease_owner`, `attempts` in `queue.lease_recovered` | the locked row CTE (values before the update) |
| `heartbeat` | new `lease_expires_at` | DB `clock_timestamp()` plus the `lease_s` argument (`Settings.queue.lease_s`) |
| `requeue` | `attempts - 1` | `refund_attempt` argument; #10 sets it on SIGTERM, #12 on a rate limit backoff |
| `transition`, `mark_failed`, `requeue` | the fence | `lease_token` argument, held from `Lease.token` |
| `transition`, `mark_failed`, `requeue` | `LeaseLost` versus `False` | a `SELECT lease_token` after an `UPDATE` that changed no row |
| `requeue` | `available_at` | DB `now()` plus the `delay_s` argument; #10 and #12 choose it |
| `requeue_failed` | `attempts = 0`, `available_at` | constant 0 and DB `now()` |
| `create_article` | `available_at` | column default `now()` |
| worker loop (#10) | heartbeat and poll cadence | `Settings.queue.heartbeat_s` and `Settings.queue.poll_interval_s` (defined here, used by #10) |
| migration `0002` | status of rows stranded in a running state | constant `'queued'` |

**Key invariants**:
- One store, one enqueue: an article exists as `queued` and claimable in the same insert that creates it, so no crash can separate storing from enqueueing.
- At most one lease holder per article: a claim only takes a row with no lease (or one the sweep just cleared in the same transaction), and `SKIP LOCKED` row locks stop two claimers from taking the same row.
- Only the current lease holder can change status: `transition`, `mark_failed`, and `requeue` compare `lease_token` in the same `UPDATE`.
- A running article always has an owner, and a finished one never does (`ck_articles_lease_running`, `ck_articles_lease_terminal`), so the sweep can always recover a running article whose worker died.
- `attempts` counts claims (minus refunded voluntary requeues). The claim never takes a row at `attempts >= max_attempts`, and the sweep fails both an expired lease and an unleased queued row at the cap, so neither a crash loop nor a requeue loop outlives `max_attempts` runs.
- Every lease time uses the database clock.
- Data writes (`save_extraction`, `save_vote`, `save_claim_tally`, `save_report`) stay unfenced. They are idempotent with first ok wins (spec 0007), so a stale worker's late write is harmless.

**What "exactly one worker" means here**: the lease guarantees one **owner** at a time. A worker that stalled past its lease (a long GC pause, a frozen VM) can still be running when the new owner starts. It cannot change status, and its data writes are idempotent. It finds out on its next heartbeat, or its next status write, and stops. Paying for a few duplicate LLM calls in that window is the accepted cost; it is never a correctness problem.

**Security model**: No users, tenants, or auth (unchanged from spec 0007). The queue is reached only through the `Store` port inside trusted processes (the worker, the API, and tests) over the one database role. The lease token acts as a capability for status writes, so it is never logged and never exposed on `Article` (which the API will serve). `worker_id` should hold no secrets (#10 builds it from host, PID, and a random suffix). No PII is added. `Article.lease_owner` names a host and PID, so the API (#11) leaves it out of its response.

**Configuration required**:
- `FACTCHECK_QUEUE__LEASE_S`: how long a claim lasts without a heartbeat, default 60 seconds.
- `FACTCHECK_QUEUE__HEARTBEAT_S`: how often the worker renews its lease, default 20 seconds; must satisfy `heartbeat_s * 2 <= lease_s`.
- `FACTCHECK_QUEUE__POLL_INTERVAL_S`: how long an idle worker sleeps after `claim_next` returns `None`, default 2.0 seconds.
- `FACTCHECK_QUEUE__MAX_ATTEMPTS`: claims per article before the sweep (and #10) mark it `failed`, default 3.

**Critical test scenarios**:
- Happy path: `create_article`, `claim_next` (attempts 1), fenced `extracting` to `verifying` to `synthesising` to `done`; lease columns end null and `get_result` matches the saved objects. Verifies **AC-4**, **AC-7**, **AC-10**, **AC-16**.
- Racing claimers: ten concurrent claims, one article claimed once; five articles, each claimed once; one expired lease recovered once. Verifies **AC-8**.
- Crash and fence: A's lease expires, B takes over, A's status writes raise `LeaseLost`, A's heartbeat returns `False`, A's votes stay idempotent, B finishes. Verifies **AC-6**, **AC-9**, **AC-10**, **AC-11**, **AC-12**, **AC-15**.
- Crash loop: the third expired lease marks the article `failed` with `LeaseExpired`; `requeue_failed` resets it to claimable with `attempts == 0`. Verifies **AC-6**, **AC-13**, **AC-15**.
- Requeue at the cap: an article requeued with `attempts == max_attempts` is never claimed; the next `claim_next` fails it with `AttemptsExhausted`. A `refund_attempt=True` requeue restores the attempts from before the claim. Verifies **AC-6**, **AC-7**, **AC-12**.
- Delayed requeue: `requeue(delay_s=30)` hides the article from `claim_next` until the database clock passes `available_at` (tests move `available_at` with raw SQL rather than sleeping). Verifies **AC-12**.
- Late heartbeat: a lease expired but not yet swept is extended by a heartbeat with the matching token. Verifies **AC-9**.
- Bad rows: raw SQL breaking each lease CHECK is rejected. Verifies **AC-3**, **AC-14**.
- Config: `heartbeat_s = 40` with `lease_s = 60` is rejected, naming both env vars. Verifies **AC-1**.
- Models: an `Article` that is `verifying` without `lease_owner`, or `done` with one, fails validation; `Lease` rejects a non canonical token. Verifies **AC-2**.
- Auth/permission: not applicable (no users). The nearest check is that a stale lease holder is refused every status write (`LeaseLost`), and the token never appears in captured logs. Verifies **AC-10**, **AC-16**.

## Build plan

Skateboard: the first three steps give a thin but whole queue (create, claim, fenced status moves to `done`) against real Postgres, with every existing test still green. Then the recovery paths grow on it. The schema target is small and every later step reads it, so it lands as one migration in step 2.

1. `QueueConfig` and `Settings.queue` with the validator, the `.env.example` lines, and the `models.py` changes (`Article` lease fields and validator, `RUNNING_STATUSES`, `ALLOWED_FROM["failed"]` gains `queued`, `Lease`), with unit tests. Satisfies **AC-1**, **AC-2**.
2. `db/schema.py` columns, the four CHECKs, the two partial indexes, and the `0002_queue_lease` revision (stranded running rows moved to `queued` first). Satisfies **AC-3**.
3. `LeaseLost` and the new `Store` signatures. `PostgresStore.claim_next` (claim only, no sweep yet) and fenced `transition` and `mark_failed` (attempts moved to the claim, lease cleared on `done` and `failed`). Add a shared `tests/db` claim helper and update every existing test that calls `transition` or `mark_failed`. The skateboard is done: an article is created, claimed, and driven to `done` by its lease holder. Satisfies **AC-4**, **AC-7**, **AC-10**, **AC-11**, **AC-16**.
4. `heartbeat`, `requeue` (with `delay_s` and `refund_attempt`), and `requeue_failed`. Satisfies **AC-9**, **AC-12**, **AC-13**.
5. The sweep CTE inside `claim_next` (`LeaseExpired`, `AttemptsExhausted`, events after commit) and the `attempts < max_attempts` claim predicate. Satisfies **AC-5**, **AC-6**, **AC-7**.
6. The concurrency tests, the crash and fence scenario, the crash loop scenario, and the lease CHECK rejection tests. Satisfies **AC-8**, **AC-14**, **AC-15**.
7. The `queue.*` structlog events, with a test that the lease token never appears in captured logs. Satisfies **AC-16**.

## Consequences

**Positive**:
- No new infrastructure: the queue is a few columns and indexes on the Postgres you already run, and `docker compose up` still brings up everything.
- Storing and enqueueing can never come apart, so the BRIEF's "crash between insert and enqueue" failure cannot happen by construction.
- A worker that dies (even `kill -9`) loses its article for at most `lease_s` seconds, and a poison article stops after `max_attempts` runs without any worker code running.
- Status is always driven by the one current owner, and the database refuses a running article without an owner.
- #10 gets a small, explicit contract: claim, heartbeat on a timer, stop on `LeaseLost` or a `False` heartbeat, then `transition` or `requeue` or `mark_failed`.

**Negative / tradeoffs**:
- Polling every 2 seconds per idle worker is a steady trickle of queries. That's trivial at this scale, but it's latency and load that `LISTEN/NOTIFY` would remove.
- Status writes are no longer harmless to repeat: a redelivered one raises `LeaseLost`, which callers must treat as "stop".
- `transition` and `mark_failed` change signature in an Accepted spec (0007). Every caller and six test files must pass a token, and admin style status edits now need a claim first.
- A stale worker may spend LLM money until its next heartbeat (up to `heartbeat_s`, or longer if it is truly frozen). Fencing protects correctness, not cost.
- Throughput tops out at what one Postgres row lock queue can do. That is far above the LLM rate limit that really caps this service, but it is not a broker you can partition.
- The lease rules now live in three places (Pydantic validator, CHECKs, and the `UPDATE` predicates), and the AC-14 tests are what keep them in step.
- `attempts` now means claims, not runs that left `queued`, so its meaning changes for any data already stored (only dev and test data exists).

**Neutral**:
- The scope row's word "outbox" no longer names a component: the transactional outbox guarantee is met because the article row is the job.
- `poll_interval_s` and `heartbeat_s` are defined here but used only by #10.
- Tests control time by moving `lease_expires_at` and `available_at` with raw SQL, a pattern #13's fault injection can reuse.

## Follow-up

- [ ] #10 (worker): run the heartbeat on its own asyncio task every `heartbeat_s`, and cancel the article's work when it returns `False` or a status write raises `LeaseLost`. Keep a local deadline (monotonic clock plus `lease_s`, reset on each successful heartbeat) and treat heartbeat errors such as `StoreUnavailable` that last until that deadline as a lost lease. Build `worker_id` as host, PID, and a short random suffix. At the attempt cap, prefer `mark_failed` with the real error over `requeue` (a requeue at the cap ends as `AttemptsExhausted`, losing the error). On SIGTERM, `requeue(delay_s=0, refund_attempt=True)` the held article. Sleep `poll_interval_s` when `claim_next` returns `None`. Start each run by reading the article and choosing the first `transition` from stored state.
- [ ] #11 (API): decide whether resubmitting text whose article is `failed` calls `requeue_failed`, and leave `lease_owner` out of the response.
- [ ] #12 (rate limit policy): choose the `requeue` backoff (`delay_s`) for retryable errors such as a 429 storm, with `refund_attempt=True`.
- [ ] #13 (fault injection): reuse the raw SQL clock moves from AC-15. This is also the point to offer `crystaldba/postgres-mcp` again, per `AGENTS.md`.
- [x] Spec 0007 is marked "amended by 0008". Its Follow-up line for #9 (lease, status index, run fencing) is settled here. What 0008 changes in 0007:
  - AC-10: `transition` gains a required `lease_token`, now fences runs, refuses `to == "queued"`, and no longer adds to `attempts` (claims do); its racing workers test becomes a racing claimers test (AC-8 here);
  - AC-11: `mark_failed` gains a required `lease_token`, returns `None`, and also works from a claimed `queued` article;
  - AC-19: the "failed, then requeued" state uses `requeue_failed`, which resets `attempts` to 0;
  - the `Article.attempts` docstring ("incremented each time the article leaves `queued`") becomes "incremented on each claim";
  - the `ALLOWED_FROM` table: `failed` gains `queued`, and `queued` loses `failed`.
- [ ] Record in `AGENTS.md` via `/sync`: the `FACTCHECK_QUEUE__*` settings; the rule that status writes need the lease token, and that only `create_article` and `requeue_failed` are unfenced; `LeaseLost` in the `StoreError` hierarchy.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).
