# 0009. Resumable pipeline worker driven by stored state

**Date**: 2026-12-18
**Status**: Accepted

## Summary

This spec runs the Release 1 pipeline (extract, verify, synthesise) inside a background worker that takes articles from the Postgres queue of spec 0008. Each run reads what is already stored for the article and starts at the first step still owed, so after a crash it never pays again for claims or votes that are saved. Each vote is saved the moment it lands. A failure is retried later with a growing delay, and the article ends `failed` with the real error once it has used all its attempts. One process works on one article at a time. You run it with `factcheck worker`, and `factcheck submit` and `factcheck status` let you use it before the API (#11) exists.

## Requirements

**User stories**:
- As the operator, I want to start `factcheck worker` and have it process queued articles one by one until I stop it, so that the service runs in the background.
- As the operator, I want a worker that dies or is stopped partway through an article to lose no paid work, so that the next worker continues from the stored claims and votes.
- As the operator, I want a flaky provider to cause a delayed retry, and a poison article to end `failed` with its real error, so that nothing loops forever and nothing fails on one blip.
- As the operator, I want a broken config (bad API key, unknown model, missing prompt) to stop the worker loudly instead of failing every article in the queue.
- As the developer, I want to submit an article and read its status from the CLI, so that I can try the worker and run fault tests (#13) before the API exists.

**Acceptance criteria**:

*Config*

- **AC-1**: `config.py` gains `class WorkerConfig(BaseModel)` with `retry_base_s: PositiveFloat = 15.0` and `retry_max_s: PositiveFloat = Field(default=300.0, le=86400)`, and a validator that raises `ValueError` when `retry_base_s > retry_max_s`, naming `FACTCHECK_WORKER__RETRY_BASE_S` and `FACTCHECK_WORKER__RETRY_MAX_S`. `Settings.worker: WorkerConfig = WorkerConfig()`. `.env.example` gains both lines, commented out with their defaults and a one line comment each. The validator is a `model_validator(mode="after")`, and `Settings.worker` is added next to `Settings.queue`, both the same way `QueueConfig` does it.

*Pipeline*

- **AC-2**: `pipeline/verify.py` gains
  `async def run_vote_tasks(tasks: Sequence[VoteTask], *, on_vote: Callable[[Vote], Awaitable[object]], client: LLMClient, settings: Settings) -> list[Vote]`:
  - it raises `ValueError` before any call when two tasks share a `(claim.id, sample_idx)` or the tasks span more than one `article_id`;
  - with no tasks it returns `[]` and makes no call;
  - it renders `verify` once per distinct claim, starts every task together in one `TaskGroup` (the client's semaphore is the only cap on calls in flight), and in each task runs the existing `_vote` and then `await on_vote(vote)`, so each vote is handed over as soon as it lands, not at the end of the pass;
  - transient failures become failed votes exactly as in `verify_claims`;
  - when any task raises (an `LLMRequestError`, or any `Exception` that `on_vote` raises), the other tasks are cancelled and one exception is raised unwrapped (not as an `ExceptionGroup`, caught with `except* Exception`). When several tasks failed, an `LLMRequestError` wins; otherwise the failure of the earliest task in task order wins. `asyncio.CancelledError` from outside is never caught; it propagates untouched. A vote that a cancelled sibling had already been paid for but not yet saved is lost, an accepted cost;
  - it returns the votes in task order, logs `verify.tasks_started` (`tasks`, `claims`) and `verify.tasks_completed` (`ok`, `failed`, `tokens_in`, `tokens_out`), and binds `article_id`, `prompt_id`, and `model`.

  `verify_claims` and `factcheck verify` and `factcheck run` behave exactly as before. `pipeline/` still never imports `factcheck.store`.

*Planning (pure functions in `worker/plan.py`)*

- **AC-3**: `first_step(result: ArticleResult) -> Step`, where `type Step = Literal["extract", "verify", "synthesise", "finish"]`:
  - no extraction: `extract`;
  - an extraction, and fewer `verified` verdicts than extracted claims: `verify`;
  - every claim verified (zero claims counts) and no report: `synthesise`;
  - a report: `finish`.

  `verification_from_stored(result: ArticleResult, settings: Settings) -> VerificationResult` builds the synthesis input from stored rows: `verdicts` from `result.verdicts`, `totals = VerdictCounts.of_claims(verdicts)`, `k = result.article.k`, `prompt_id = settings.prompt_id("verify")`, `model = settings.verify.model`, token sums over ok votes, `latency_ms = 0`. It raises `ValueError` when any extracted claim has no `verified` verdict.
- **AC-4**: `retry_delay_s(attempts: int, cfg: WorkerConfig) -> float` returns `min(cfg.retry_base_s * 2 ** (attempts - 1), cfg.retry_max_s)` and raises `ValueError` for `attempts < 1`. With the defaults: attempt 1 gives 15, attempt 2 gives 30, attempt 6 and later give 300. The cap rule: a retryable failure on a lease whose `article.attempts >= settings.queue.max_attempts` becomes `mark_failed` (`lease.article.attempts` is the count after the claim's `+1`, so with `max_attempts = 3` the third claim is the last); below the cap it becomes `requeue(delay_s=retry_delay_s(attempts))` with `refund_attempt=False`.
- **AC-5**: `failure_action(exc: Exception) -> FailureAction`, where `type FailureAction = Literal["fail_now", "retry", "stop_worker", "abandon", "lost"]`, maps:

  | Exception | Action |
  |---|---|
  | `ArticleInputError` | `fail_now` |
  | `LLMRequestError`, `PromptError` | `stop_worker` |
  | `LeaseLost` | `lost` |
  | `StoreUnavailable` | `abandon` |
  | anything else: every other `StoreError` (`StoreIntegrityError`, `ArticleNotFound`, `ClaimNotFound`), every other `LLMError`, `SummaryCheckError`, `ClaimsUnverified`, `StepRefused`, `ValueError`, any bug | `retry` |

  `StoreIntegrityError` and the not found errors are `retry`, not `abandon`: they repeat on every run, so they must reach the cap and end `failed` with their real error instead of waiting out a lease each time. A lease lost through the heartbeat is not an exception; it is signalled by the heartbeat task (AC-7). `ClaimsUnverified(Exception)` carries `unverified: int` and `total: int`, message `"<n> of <m> claims unverified after attempt <attempts>"`. `StepRefused(Exception)` carries the article ID and the refused target status. `asyncio.CancelledError` is never classified; it always propagates.

*One article (`worker/article.py`)*

- **AC-6**: `async def process_article(lease: Lease, *, store: Store, client: LLMClient, settings: Settings, heartbeat_interval_s: float, lease_started_at: float, on_abandoned: Callable[[StoreError], None] | None = None) -> ArticleOutcome` (`lease_started_at` is the monotonic time read just before `claim_next` was sent, AC-7; `on_abandoned`, when given, is called with the store error behind an `abandoned` outcome, which is how `run_worker` gets it, AC-10; it is called synchronously, once per `abandoned` outcome, just before `worker.abandoned` is logged, with an error that is not a `StoreError` wrapped as `StoreUnavailable`; it must not raise, since an error from it escapes `process_article`), where `type ArticleOutcome = Literal["done", "requeued", "failed", "lost", "abandoned"]`, drives one claimed article:
  1. reads `store.get_result(id)` and picks `first_step` (a `None` from any `get_result` in the run raises `ArticleNotFound`, a `retry`). A claimed article is always `queued`, so its first `transition` goes from `queued` straight to the step's status (`extract` to `extracting`, `verify` to `verifying`, `synthesise` and `finish` to `synthesising`);
  2. **extract**: `extract_claims(lease.article.body)`, then `save_extraction`. If that returns `False` (another worker stored one first), it reads the stored extraction back and continues with that one, never its own (logs `worker.extraction_reused`). Then `transition` to `verifying`;
  3. **verify**: `run_vote_tasks(await store.vote_tasks(id), on_vote=store.save_vote, ...)`; then, reading `untallied_claims` only **after** the pass has finished, for each entry `save_claim_tally(tally(entry.claim.id, entry.votes, lease.article.k))` with the votes taken from that entry, never from the pass's return value (a `False` return is fine); then `get_result` again. If any extracted claim is not `verified`, it raises `ClaimsUnverified`. Otherwise `transition` to `synthesising`. Zero claims passes through with no call;
  4. **synthesise**: when no report is stored, `synthesize_report(lease.article.body, extraction, verification_from_stored(...))` then `save_report` (a `False` return is fine, the first report wins); then `transition` to `done`.

  The vote count is always `lease.article.k`, never `settings.votes_k`. When a `transition` returns `False`, it reads the article again: if the status already equals the target it goes on; otherwise it raises `StepRefused`. Under a held lease the only expected cause of `False` is a stored state guard (no extraction, an unverified claim, or no report), which the steps above rule out, so `StepRefused` means a bug; it is handled as a `retry` so it ends `failed` with that error at the cap. A fresh article on the happy path makes exactly one `extract` call, `k` `verify` calls per claim, and one `synth` call (two when the first commentary is rejected), and returns `done`.
- **AC-7**: Lease upkeep. `process_article` runs two tasks: the **work** task (the steps of AC-6) and the **heartbeat** task, and waits with `asyncio.wait(..., return_when=FIRST_COMPLETED)` (no `TaskGroup`, so no exception groups here).
  - The heartbeat task calls `store.heartbeat(id, lease_token=..., lease_s=settings.queue.lease_s)` every `heartbeat_interval_s` seconds. It keeps a local deadline: `lease_started_at + lease_s`, where `lease_started_at` is `time.monotonic()` read just **before** `claim_next` was sent (`run_worker` passes it in) and, after each `True`, the monotonic time read just before that heartbeat was sent. Each beat is wrapped in `asyncio.wait_for(..., timeout=<seconds left to the deadline>)`, so a hung pool cannot overshoot it.
  - A `False` heartbeat, or `ArticleNotFound`, means the lease is gone. Any other `StoreError` or a `wait_for` timeout is logged (`worker.heartbeat_error`) and tried again on the next beat, until the deadline passes; then the lease is gone.
  - A lease gone is not an exception: the heartbeat task simply **returns** the value `"lost"`. `process_article` sees it finish first, cancels the work task (LLM calls in flight included), awaits it, and returns `lost`.
  - A status write raising `LeaseLost` inside the work task also means lost.
  - A heartbeat task that raises anything else (an `Exception` outside the `StoreError` and timeout cases above, which means a bug) does not mean lost: the work task is cancelled and awaited, `worker.heartbeat_failed` is logged with `error_type` and `error`, and the exception then goes through `failure_action` exactly like an exception from a step (AC-8), so it is a `retry` with its traceback and ends `failed` at the cap. A `BaseException` that is not an `Exception` is raised as is.
  - **Ordering with final writes**: before any final status write (`transition` to `done`, `mark_failed`, `requeue`), the heartbeat task is cancelled and awaited first, and a heartbeat result that arrives after that point is ignored. So a beat racing the final write can never turn `done` into `lost`, nor cancel a failure handler partway through its `requeue`. The log line that reports a final write (`worker.article_done`, `worker.retry_scheduled`, `worker.article_failed`) runs inside the shielded write, right after it succeeds, so a stop that lands during the write (AC-11) cannot skip it. For `done` this holds when the `transition` returns `True`. When it returns `False`, the read back of AC-6 and `worker.article_done` run after the shielded write; a stop landing there makes `process_article` raise `CancelledError` (the write did not end the lease as far as it can tell), so `run_worker`'s requeue on stop then fails with `LeaseLost` and logs `worker.stop_requeue_failed`, and `worker.article_done` is not logged. This path needs a guard refusing `done` under a held lease, which AC-6 calls a bug, so it is accepted. A heartbeat result that arrives once the heartbeat is stopped, or after the work task has already ended (a final write begun, the work done first, or a stop being handled), changes nothing: the outcome is already decided. If that result is an error, it is logged once as `worker.heartbeat_failed` with `ignored=True`, `error_type`, `error`, and its traceback when it is a bug, and nothing else is done with it.

  After a lost lease there is no status write, and no data write once the cancel lands. Vote, tally, and report saves already in flight may still commit in the moment before the cancel: they take no lease token, and they are safe because ok votes, verified claims, and the first report are final (spec 0007). The outcome is `lost`, and `worker.lease_lost` is logged with `source` (`heartbeat` or `status_write`). The heartbeat task never outlives `process_article`. The lease token is never logged.
- **AC-8**: Failure handling. An exception from any step, or from the heartbeat task (AC-7), is handled by its `failure_action`:
  - `fail_now`: `mark_failed(error_type=type(exc).__name__, error=str(exc))`, outcome `failed`;
  - `retry`: the cap rule of AC-4 (`mark_failed` with the real error at the cap, outcome `failed`; otherwise `requeue` with the backoff delay, outcome `requeued`, logs `worker.retry_scheduled`);
  - `stop_worker`: `requeue(delay_s=0, refund_attempt=True)`, then the original exception is raised out of `process_article` (logs `worker.config_error`);
  - `abandon`: no further write, outcome `abandoned` (logs `worker.abandoned`); the lease expires and the sweep of spec 0008 requeues it;
  - `lost`: as AC-7.

  If the `mark_failed` or `requeue` itself raises `LeaseLost` the outcome is `lost`; any other `StoreError` makes it `abandoned`. A `requeue` below the cap stores no error (spec 0008), so while an article waits for its retry `status` shows the previous `last_error` (or none); the real error is stored only by `mark_failed`, and `worker.retry_scheduled` carries it meanwhile. Failure logs carry `error_type` and `error` (the message cut to 200 characters). A traceback is logged only for the "anything else" row's real bugs, never for an `LLMError`, `SummaryCheckError`, or `ClaimsUnverified`, whose messages can quote model output.
- **AC-9**: Resume never pays twice. Against real Postgres with `FakeLLMClient` counting calls by prompt, `process_article` on a claimed article whose stored state was built beforehand makes:
  - no `extract` call when an extraction exists (with claims or with zero claims);
  - no `verify` call for any `(claim, sample)` that has an ok vote; exactly one call per missing or failed vote of a claim that is not yet verified;
  - no `verify` call for a claim that is `verified`, and none for an untallied claim holding all `k` ok votes (it is only tallied);
  - no `synth` call when a report exists; the article goes `queued` to `synthesising` to `done`.

*Loop and shutdown (`worker/loop.py`)*

- **AC-10**: `async def run_worker(*, store: Store, client: LLMClient, settings: Settings, stop: asyncio.Event, once: bool, worker_id: str) -> WorkerStop`, where `type WorkerStop = Literal["drained", "stopped"]`:
  - loops: `claim_next(worker_id=worker_id, lease_s=settings.queue.lease_s, max_attempts=settings.queue.max_attempts)`; with a lease, runs `process_article` (with `heartbeat_interval_s = settings.queue.heartbeat_s` and `lease_started_at` = `time.monotonic()` read just before that `claim_next` call), one at a time;
  - with no lease: returns `"drained"` when `once`; otherwise waits `settings.queue.poll_interval_s` or until `stop` is set, whichever comes first;
  - without `once`, after an `abandoned` outcome or a `StoreError` from `claim_next` itself, it logs and waits `poll_interval_s` (or `stop`) before claiming again; it does not exit. With `once`, the first such error ends the run: `StoreError` from `claim_next` propagates, and an `abandoned` outcome raises the store error that caused it (passed to `on_abandoned`, AC-6; a `StoreUnavailable` naming the article if none was passed), so `--once` never loops against a database that is down;
  - a `stop_worker` exception from `process_article` propagates out of `run_worker` (that article was already requeued inside `process_article`, so `run_worker` does not requeue it again). A `ValueError` from `claim_next` (bad arguments, a bug) propagates too;
  - returns `"stopped"` when `stop` is set between articles.

  `--once` ends when nothing is claimable **now**: an article requeued with a backoff delay is left for a later run. `make_worker_id() -> str` (in `worker/plan.py`) returns `"<host>:<pid>:<6 hex>"` from `socket.gethostname()` (cut to 150 characters), `os.getpid()`, and `secrets.token_hex(3)`; that stays within spec 0008's 200 character `worker_id` limit for any PID of up to 41 digits.
- **AC-11**: Shutdown. `run_worker` runs `process_article` as a task and waits on it and on `stop.wait()` with `asyncio.wait(..., return_when=FIRST_COMPLETED)`.
  - When `stop` wins, it cancels the `process_article` task and awaits it. `process_article` handles that cancel by cancelling its work and heartbeat tasks and awaiting them. A final write already in progress (a `done` transition, a failure handler's `mark_failed` or `requeue`) is shielded with `asyncio.shield` and allowed to finish before the cancel takes effect, along with its log line (AC-7), and `process_article` then reports whether it already ended the lease.
  - If the lease was not already ended by such a write, `run_worker` calls `requeue(delay_s=0, refund_attempt=True)` with the held lease, then returns `"stopped"`. Every stored vote, tally, extraction, and report is kept, and the article's `attempts` is back to its value before the claim.
  - A lease that `claim_next` returns after `stop` was set (the signal arrived while the claim was in flight) is requeued the same way at once, without starting any step.
  - A `LeaseLost` or other `StoreError` from that requeue is logged and ignored (the sweep recovers the article).
  - A stop wins over the article's outcome: once `stop` is set during an article, `run_worker` returns `"stopped"`, even with `once` and even if `process_article` came back `abandoned` (its store error is not raised; `worker.abandoned` was already logged).
  - A shielded final write that raises under a stop (`LeaseLost` or another `StoreError`) skips the failure handling of AC-8: no `worker.lease_lost` or `worker.abandoned` is logged and `on_abandoned` is not called. `process_article` raises `CancelledError`, `run_worker`'s requeue on stop then fails and logs `worker.stop_requeue_failed`, and the sweep recovers the article.

*CLI (`cli.py`, the only place exit codes are mapped)*

- **AC-12**: `factcheck worker [--once]`:
  - before connecting to the database or claiming anything, it checks the settings, `require_database_url()`, and the OpenAI key (the same `ConfigError` path and messages `factcheck run` uses), and renders `extract`, `verify`, and `synth` through the existing probe loop with `PROBE_VARIABLES`. `PROBE_VARIABLES` gains a `synth` entry (`article_text`, `verdicts_json`, and `problems`, one item each so every template branch renders); the existing test that walks every `PROBE_VARIABLES` key then covers it. Any of these failing exits 2;
  - it builds `PostgresStore` and the OpenAI client, creates `stop`, and installs SIGTERM and SIGINT handlers on the event loop that set `stop` (logging `worker.stopping` with the signal name). A second signal while stopping calls `os._exit(1)` from the handler: it skips closing the store and the client on purpose, and the lease expires and the sweep recovers the article;
  - it calls `run_worker` with `make_worker_id()`, closes the store and the client on every other path, and exits: 0 on `"drained"` or `"stopped"`; 2 on `ConfigError` or `PromptError`; 1 on `LLMRequestError` or any `StoreError` (connect included); and 1 on any other exception that escapes `run_worker`, logged as `worker.crashed` with `error_type` and its traceback (this is the one place a bug in the loop itself surfaces).
- **AC-13**: `factcheck submit SOURCE [--json] [--retry-failed]` (`SOURCE` is a path, or `-` for stdin, like `factcheck run`):
  - it reads the text, applies `canonical_article_text`, and runs `validate_article(max_chars=settings.extract.max_article_chars)`; `ArticleInputError` exits 2;
  - it calls `create_article(body, k=settings.votes_k)` and prints the article ID, whether it was created, its status, its attempts, and its stored `k`; `--json` prints `{"article_id", "created", "status", "attempts", "k"}`. An article stored earlier keeps its own `k`; when it differs from `settings.votes_k`, a note says so (no error);
  - with `--retry-failed`, when the stored article is `failed`, it calls `requeue_failed`, then reads the article again with `get_article` and prints that fresh row (status `queued`, attempts 0); without the flag a `failed` article prints a hint naming `--retry-failed`;
  - a missing database URL exits 2, `StoreUnavailable` exits 1. It makes no LLM call.
- **AC-14**: `factcheck status ARTICLE_ID [--json]`:
  - an ID that is not 64 lowercase hex characters, or no such article, exits 2;
  - otherwise it prints the status, attempts, `available_at`, `lease_owner`, `last_error_type` and `last_error`, the claim count, the tallied verdict counts and how many claims are still pending, and the summary when a report exists;
  - `--json` prints `get_result(id).model_dump(mode="json")`. It never prints a lease token (the `Article` has none);
  - a missing database URL exits 2, and `StoreUnavailable` exits 1.

*Guarantees*

- **AC-15**: Boundaries. `worker/` imports only `pipeline`, `llm.client`, `prompts.registry`, `store` (the port), `models`, and `config`. A test in `tests/unit/test_import_boundary.py` imports every `factcheck.worker` module and finds none of `openai`, `typer`, `rich`, `fastapi`, `sqlalchemy`, `psycopg`, `alembic`, `factcheck.db`, or `factcheck.evals` loaded (typer and rich blocked outright, as the evals test does). The existing `pipeline/` boundary test still passes. `cli.py` is the composition root: it is the only module that builds `PostgresStore` and the OpenAI client for the worker.
- **AC-16**: Logging, structlog only. `run_worker` binds `worker_id` for its lifetime; `process_article` binds `article_id` and `attempt`. Events:
  - `worker.started` (info): `once`; `worker.stopped` (info): `reason` (`drained`, `stopped`);
  - `worker.claimed` (info): `step` (the first step);
  - `worker.step` (info): `step`;
  - `worker.extraction_reused` (info);
  - `worker.article_done` (info): `latency_ms`;
  - `worker.retry_scheduled` (warning): `error_type`, `attempts`, `delay_s`;
  - `worker.article_failed` (error): `error_type`, `attempts`;
  - `worker.lease_lost` (warning): `source`;
  - `worker.heartbeat_error` (warning): `error_type`;
  - `worker.heartbeat_failed` (error): `error_type`, `error` (a heartbeat bug, then handled as AC-8); with `ignored` (true) and a traceback for a bug when it arrived too late to act on (AC-7), logged at most once per article run;
  - `worker.abandoned` (error): `error_type`;
  - `worker.config_error` (error): `error_type`;
  - `worker.stopping` (info): `signal`;
  - `worker.crashed` (error, from `cli.py`): `error_type`, with traceback;
  - `worker.idle` (debug).

  Every failure event carries `error_type` and `error` cut to 200 characters (AC-8). A test captures every log line of a full run, a retry after `LLMTimeout` and after `ClaimsUnverified`, and a lost lease, using article and claim text chosen so it cannot appear in any error message, and finds no lease token, no article body, and no claim text in them.
- **AC-17**: End to end, against real Postgres with `FakeLLMClient`:
  - an article submitted and run by `run_worker(once=True)` passes `queued`, `extracting`, `verifying`, `synthesising`, `done` in that order (seen in the `store.transition` events), and `get_result` holds k votes per claim, a tally per claim, and the report;
  - two articles submitted at once are both `done` after one `run_worker(once=True)`;
  - duplicate delivery: worker A's lease is expired while its votes are in flight and worker B claims and finishes the article. A ends `lost` with no status write after B's claim (any late vote save of A's is absorbed by first ok wins), and the result holds exactly `k` votes per claim, never more.

## Decision

**Chosen option**: Option 1: A one article at a time worker whose steps are chosen from stored state, saving each vote as it lands, with every failure mapped to one of five actions.

Add a `worker/` package that depends only on the `Store` and `LLMClient` ports, a new `run_vote_tasks` in `pipeline/verify.py` that hands each vote to a callback, `WorkerConfig` for the retry backoff, and three CLI commands (`worker`, `submit`, `status`). No schema change.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for `WorkerConfig` and its cross field validator

## Feature design

**Data model sketch**: no new table, column, or migration. The worker reads and writes only through the `Store` port of specs 0007 and 0008:

| Stored fact | Where | How the worker uses it |
|---|---|---|
| status, `k`, `attempts`, `body` | `articles` (via `Lease.article`) | `k` sizes every tally; `attempts` drives the backoff and the cap; `body` is the extraction input |
| the extraction and its claims | `extractions`, `claims` | exists means extraction is never run again |
| votes per `(claim, sample)` | `votes` | `vote_tasks` lists exactly the missing or failed ones |
| claim tallies | `claims.status` and verdict columns | `untallied_claims` lists those owed a tally |
| the report | `reports` | exists means synthesis is never run again |
| `last_error_type`, `last_error` | `articles` | set by `mark_failed` with the real error at the cap or on bad input |

**State transitions** (what the worker does; the legal moves are spec 0008's):

```mermaid
stateDiagram-v2
  [*] --> queued: submit (create_article)
  queued --> extracting: first_step = extract
  queued --> verifying: first_step = verify
  queued --> synthesising: first_step = synthesise or finish
  extracting --> verifying: extraction stored
  verifying --> synthesising: every claim verified
  synthesising --> done: report stored
  extracting --> queued: retry below the cap (backoff), stop signal, config error
  verifying --> queued: retry below the cap (backoff), stop signal, config error
  synthesising --> queued: retry below the cap (backoff), stop signal, config error
  extracting --> failed: bad input, or retry at the cap
  verifying --> failed: retry at the cap
  synthesising --> failed: retry at the cap
  failed --> queued: submit --retry-failed (requeue_failed)
  done --> [*]
```

Abandoned and lost runs make no write; the lease runs out and the sweep (spec 0008) moves the article to `queued`, or to `failed` at the cap.

**Failure handling at a glance**:

| Where | Failure | Action | Article after | Attempt counted |
|---|---|---|---|---|
| extract | `ArticleInputError` | `fail_now` | `failed` | yes |
| any | `LLMRequestError`, `PromptError` | `stop_worker` | `queued`, claimable now; worker exits | no (refunded) |
| extract, synth | `LLMRateLimited`, `LLMTimeout`, `LLMServerError`, `LLMBadOutput`, `LLMRefused`, `LLMIncomplete` | `retry` | `queued` after backoff, or `failed` at the cap | yes |
| verify | some claims `failed` after the pass | `retry` (`ClaimsUnverified`) | same | yes |
| synth | `SummaryCheckError` | `retry` | same | yes |
| any | an unexpected bug | `retry` | same | yes |
| any | `StoreIntegrityError`, `ArticleNotFound`, `ClaimNotFound` | `retry` | `queued` after backoff, or `failed` at the cap | yes |
| any | `StoreUnavailable` | `abandon` | still leased until the sweep | yes (by the sweep) |
| any | `LeaseLost`, heartbeat `False`, heartbeat deadline passed | `lost` | whatever the new owner does | n/a |
| any | SIGTERM or SIGINT | requeue on stop | `queued`, claimable now | no (refunded) |

**API surface** (Python functions and CLI commands; no HTTP in this feature):

| Surface | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `run_vote_tasks` | `pipeline/verify.py`, async | `tasks: Sequence[VoteTask]`, `on_vote`, `client`, `settings` | `list[Vote]` in task order | none (in process) | `ValueError` (duplicate task, mixed articles), `LLMRequestError`, whatever `on_vote` raises |
| `first_step`, `verification_from_stored`, `retry_delay_s`, `failure_action`, `make_worker_id` | `worker/plan.py`, pure | as in AC-3 to AC-5, AC-10 | `Step`, `VerificationResult`, `float`, `FailureAction`, `str` | none | `ValueError` |
| `process_article` | `worker/article.py`, async | `lease`, `store`, `client`, `settings`, `heartbeat_interval_s`, `lease_started_at`, optional `on_abandoned` | `ArticleOutcome` | holds the lease token | raises `LLMRequestError`, `PromptError` again after the requeue |
| `run_worker` | `worker/loop.py`, async | `store`, `client`, `settings`, `stop`, `once`, `worker_id` | `WorkerStop` | none | `LLMRequestError`, `PromptError` |
| `factcheck worker` | CLI | `--once` | exit 0 / 1 / 2 | local shell | 2 bad config or prompt, 1 provider rejects requests or DB down |
| `factcheck submit` | CLI | `SOURCE` (path or `-`), `--json`, `--retry-failed` | article ID, created, status, attempts | local shell | 2 bad input or config, 1 DB down |
| `factcheck status` | CLI | `ARTICLE_ID`, `--json` | status, attempts, errors, counts, summary; or the whole `ArticleResult` | local shell | 2 bad or unknown ID or config, 1 DB down |

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| `run_worker` | `worker_id` | `make_worker_id()`: host, PID, `secrets.token_hex(3)` (spec 0008 Follow-up) |
| `run_worker` | `lease_s`, `max_attempts` for `claim_next` | `settings.queue.lease_s`, `settings.queue.max_attempts` |
| `run_worker` | idle and back off wait | `settings.queue.poll_interval_s` |
| `process_article` | heartbeat cadence | `heartbeat_interval_s` argument; `run_worker` passes `settings.queue.heartbeat_s`, tests pass a small value |
| `process_article` | heartbeat `lease_s` and local deadline | `settings.queue.lease_s`, plus `lease_started_at` (monotonic time before `claim_next`, from `run_worker`), then the monotonic time before each successful beat |
| `process_article` | the first step | `first_step(await store.get_result(id))` |
| `process_article` | the first `transition` target | fixed map from `Step` (AC-6) |
| extract step | article text | `lease.article.body` (canonical, so spans index into it) |
| extract step | the claims used after a lost `save_extraction` race | `store.get_result(id).extraction` |
| verify step | which calls to make | `store.vote_tasks(id)` |
| verify step | where each vote goes | `on_vote = store.save_vote` |
| verify step | `k` for every tally | `lease.article.k` (fixed at create, never `settings.votes_k`) |
| verify step | which claims owe a tally | `store.untallied_claims(id)` |
| verify step | unverified count for `ClaimsUnverified` | extracted claims minus `verified` verdicts in `get_result` |
| synthesise step | `VerificationResult` | `verification_from_stored(get_result, settings)` (AC-3) |
| any failure | the action | `failure_action(exc)` (AC-5) |
| retry | `delay_s` | `retry_delay_s(lease.article.attempts, settings.worker)` |
| retry | at the cap or not | `lease.article.attempts >= settings.queue.max_attempts` |
| `mark_failed` | `error_type`, `error` | `type(exc).__name__`, `str(exc)` (the store keeps 1000 characters) |
| stop or config error | `delay_s = 0`, `refund_attempt = True` | constants (spec 0008 Follow-up) |
| `submit` | `body` | `canonical_article_text(<file or stdin>)` |
| `submit` | `k` | `settings.votes_k` |
| `submit` | the length limit | `settings.extract.max_article_chars` |
| `status` | every field shown | `store.get_result(id)` |
| CLI | exit codes | `cli.py` mapping (AC-12 to AC-14) |

**Key invariants**:
- Status follows stored rows: the worker only asks for a status the stored rows already back (spec 0007 guards), and it starts every run from `first_step` of what is stored, never from the status it finds.
- An extraction is never replaced: the worker always continues with whichever extraction was stored first.
- A paid ok vote is never asked for again: only `vote_tasks` decides calls, and it never lists a `(claim, sample)` with an ok vote.
- Each vote is saved before the pass ends, so a crash loses at most the calls in flight.
- Every tally uses `article.k`.
- One article per process at a time; one owner per article (spec 0008 lease).
- No status write after a lost lease, and no data write once the cancel lands; no status write without the held token. Late data writes are harmless because ok votes, verified claims, and the first report are final.
- The heartbeat is stopped before every final status write, so a heartbeat can never contradict the run's own ending.
- Exit codes and process signals live only in `cli.py`; `worker/` returns outcomes and raises typed errors.

**Security model**: No users, tenants, or auth (unchanged). The worker runs as a trusted process with the one database role and the OpenAI key from `Settings`. The lease token stays in memory, passed only to `Store` calls, and is never logged or printed. Article bodies, claim text, and model outputs are stored but never logged. `factcheck status` prints `lease_owner` (host and PID), which is fine for a local operator tool. The API (#11) still leaves it out, as spec 0008 says. Article text is untrusted input sent to the model; the prompt injection defence stays deferred in the scope.

**Configuration required**:
- `FACTCHECK_WORKER__RETRY_BASE_S`: the first retry delay in seconds, doubled per attempt, default 15.
- `FACTCHECK_WORKER__RETRY_MAX_S`: the longest retry delay in seconds, default 300, at most 86400; must be at least `RETRY_BASE_S`.
- Reused from earlier specs: `FACTCHECK_QUEUE__LEASE_S`, `FACTCHECK_QUEUE__HEARTBEAT_S`, `FACTCHECK_QUEUE__POLL_INTERVAL_S`, `FACTCHECK_QUEUE__MAX_ATTEMPTS`, `FACTCHECK_DATABASE_URL`, `OPENAI_API_KEY`, `FACTCHECK_VOTES_K` (for `submit`), `FACTCHECK_LLM__MAX_IN_FLIGHT`.

**Critical test scenarios** (offline: unit tests plus `db` tests with `FakeLLMClient`; no `live` test; `kill -9` stays in #13):
- Happy path: submit, `run_worker(once=True)`, statuses in order, result complete, call counts exact. Verifies **AC-6**, **AC-10**, **AC-17**.
- Votes saved as they land: with one vote delayed, the others are in the `votes` table before the pass ends. Verifies **AC-2**.
- Resume matrix: extraction stored; some votes ok, some failed, some missing; all votes stored but untallied; report stored. Each makes exactly the missing calls. Verifies **AC-3**, **AC-9**.
- Extraction race: `save_extraction` returns `False`, and the worker continues with the stored claims. Verifies **AC-6**.
- Failed claims: a split with a failed vote requeues with a 15 second delay; after `make_available`, the next run makes only the failed vote's call and finishes. Verifies **AC-4**, **AC-8**.
- Crash loop to the cap: extract always times out; three runs end `failed` with `last_error_type == "LLMTimeout"`, the delays are 15 then 30. Verifies **AC-4**, **AC-8**.
- Bad input: a body longer than the limit fails at once on attempt 1. Verifies **AC-5**, **AC-8**.
- Config error: `LLMRequestError` on extract leaves the article `queued` with `attempts` refunded, and `run_worker` raises; the CLI exits 1. Verifies **AC-8**, **AC-12**.
- Database down mid run: `save_vote` raises `StoreUnavailable`; the outcome is `abandoned`, no status write, and the long running loop keeps going while `--once` stops with the error. Verifies **AC-8**, **AC-10**.
- Data rejected: `save_extraction` raises `StoreIntegrityError` (a NUL in claim text); it is retried with backoff and ends `failed` with that error at the cap, never waiting out a lease. Verifies **AC-5**, **AC-8**.
- Heartbeat races the end: a heartbeat answering `False` right after `done` leaves the outcome `done`. Verifies **AC-7**.
- Several votes fail at once: an `LLMRequestError` and a `StoreUnavailable` from sibling tasks give `LLMRequestError`. Verifies **AC-2**.
- Stop during a claim: `stop` set while `claim_next` is in flight requeues the returned lease with a refund and starts no step. Verifies **AC-11**.
- Lost lease, both paths: heartbeat `False` cancels votes in flight; `transition` raising `LeaseLost` stops the run. Neither writes again. Verifies **AC-7**.
- Duplicate delivery: A's lease expires mid pass, B finishes, and votes stay exactly `k` per claim. Verifies **AC-7**, **AC-17**.
- Stop signal: `stop` set mid pass, the article is `queued` with `attempts` refunded, votes kept, and the run returns `"stopped"`. Verifies **AC-11**.
- Heartbeat bug: a heartbeat raising `ValueError` cancels the work, logs `worker.heartbeat_failed`, and requeues the article as a `retry` with a traceback. Verifies **AC-7**, **AC-8**.
- Late heartbeat bug: a heartbeat call in flight when the `done` write begins raises `ValueError` as it is stopped; `worker.heartbeat_failed` is logged once with `ignored` true and a traceback, the outcome stays `done`, and there is no `requeue` or `mark_failed`. Verifies **AC-7**, **AC-16**.
- Stop during a final write: `stop` set while the `done` transition or a retry `requeue` runs; the write finishes, its log line (`worker.article_done`, `worker.retry_scheduled`) is still emitted, and no second requeue follows. Verifies **AC-7**, **AC-11**, **AC-16**.
- The loop uses `process_article`: `run_worker` calls it once per lease with `heartbeat_interval_s = settings.queue.heartbeat_s`, and `--once` raises the store error passed to `on_abandoned`. Verifies **AC-6**, **AC-10**.
- CLI: `submit` twice returns the same ID with `created` false; `submit --retry-failed` on a failed article queues it; `status` on an unknown ID exits 2; `worker` with an unlocked prompt exits 2 before any claim. Verifies **AC-12**, **AC-13**, **AC-14**.
- Boundaries and logs: the import test and the captured log scan. Verifies **AC-15**, **AC-16**.
- Auth/permission: not applicable (no users). The nearest check is that a worker that lost its lease makes no further status write, and that the token never appears in logs. Verifies **AC-7**, **AC-16**.

## Build plan

Skateboard: step 1 is the smallest whole worker, one article submitted from the CLI and driven to `done` by `factcheck worker --once` against real Postgres, with errors still propagating. Each later step grows it and keeps it working. No migration.

1. **Worker skateboard.** `run_vote_tasks` with its unit tests; `worker/plan.py` with `first_step` and `make_worker_id`; `worker/article.py` happy path (no heartbeat, exceptions propagate); `worker/loop.py` `run_worker` with `once`; the `factcheck submit`, `factcheck status`, and `factcheck worker --once` commands; a `db` test that submits, runs, and checks the status order and the result. Satisfies **AC-2**, **AC-3**, **AC-6**, **AC-10**, **AC-13**, **AC-14**, **AC-17**.
2. **Resume from any stored state.** `verification_from_stored`, the `get_result` returns `None` rule, the extraction reuse path, the `transition` returns `False` rule with `StepRefused`, and the resume matrix `db` tests with call counts. Satisfies **AC-3**, **AC-6**, **AC-9**.
3. **Failure policy.** `WorkerConfig` and `.env.example`; `retry_delay_s`, `failure_action`, `ClaimsUnverified`; the cap rule; `fail_now`, `retry`, `stop_worker`, and `abandon` in `process_article`; the loop's back off after `abandoned` and after a `claim_next` error; the `synth` entry in `PROBE_VARIABLES`; the CLI's full exit code mapping and `worker.crashed`; the capped error messages; tests for failed claims, the crash loop to the cap, bad input, data rejected, config error, several votes failing at once, and database down (long running and `--once`). Satisfies **AC-1**, **AC-4**, **AC-5**, **AC-8**, **AC-10**, **AC-12**.
4. **Lease upkeep and shutdown.** The work and heartbeat tasks under `asyncio.wait`, the heartbeat's local deadline and `wait_for` timeout, the heartbeat stopped before every final write; cancel on a lost lease from either path; the stop race with the shielded final write and refunded requeue, including a lease returned after `stop`; the long running poll; the CLI's startup checks and signal handlers (second signal `os._exit(1)`); tests for both lost lease paths, the heartbeat racing the end, duplicate delivery, stop mid pass, and stop during a claim. Satisfies **AC-7**, **AC-10**, **AC-11**, **AC-12**, **AC-17**.
5. **Guarantees.** The `worker/` import boundary test, the `worker.*` structlog events, and the captured log scan for tokens, bodies, and claim text. Satisfies **AC-15**, **AC-16**.

## Consequences

**Positive**:
- The scope's Done when holds by construction: resume reads stored rows, `vote_tasks` names exactly the unpaid calls, and votes are saved as they land.
- One worker per article and one article per worker keep the heartbeat, cancel, and shutdown logic small enough to test fully, which is what #13's fault injection needs.
- A broken key or prompt stops one worker loudly instead of draining the whole queue into `failed`.
- The CLI path (`run`) and the eval harness are untouched; the worker reuses the same pipeline functions, so evals still measure what the service runs.
- `submit` and `status` give #13 a scriptable way to drive the worker without the API.

**Negative / tradeoffs**:
- One article per process means throughput grows only by running more processes; a single process leaves rate limit headroom unused while it extracts or synthesises (one call at a time).
- Every retry costs an attempt, including a rate limit storm, so a long outage can fail articles after three tries (about 45 seconds of backoff with the defaults). #12 owns the real policy (likely a refunded requeue for 429s).
- Cancelling on a lost lease or a stop wastes the calls in flight, and the new owner pays for them again (spec 0008 accepts this cost).
- An abandoned article waits up to `lease_s` before the sweep returns it, and that costs an attempt even though the database, not the article, was at fault.
- While an article waits for a retry, `status` does not show the error that caused it (a `requeue` stores none); only the logs carry it until the cap stores it with `mark_failed`.
- The concurrency is hand built (two tasks under `asyncio.wait`, a shielded final write, the heartbeat stopped before the end), so it needs the race tests above to stay correct.
- A prompt version change between attempts can leave one claim with votes from two prompt versions. Each vote records its `prompt_id`, so it is traceable, but it is not prevented.
- `--once` exits while delayed retries are still waiting, so a script that expects every article to be terminal after one `--once` must loop (tests use `make_available`).

**Neutral**:
- New package `src/factcheck/worker/` (`plan.py`, `article.py`, `loop.py`) as a sibling subpackage, as `AGENTS.md` foresaw for Release 3.
- `run_vote_tasks` sits beside `verify_claims`; both share `_vote`, so the bad output retry and the failed vote rules stay in one place.
- `heartbeat_interval_s` is an explicit argument so tests can beat fast without sleeping out real lease times; lease times still come from the database clock.

## Follow-up

- [ ] #11 (API): `POST /articles` reuses `submit`'s canonicalise, validate, and `create_article` path; decide there whether a resubmit of a `failed` article calls `requeue_failed` (the CLI does it only with `--retry-failed`).
- [ ] #12 (rate limit policy): replace `retry_delay_s` with the shared policy; consider `refund_attempt=True` for `LLMRateLimited` so a 429 storm does not spend attempts; revisit the per article semaphore once several processes share one provider limit.
- [ ] #13 (fault injection): drive `submit` and `worker --once`, and add the real `kill -9` runs this spec leaves out. Offer `crystaldba/postgres-mcp` again then, per `AGENTS.md`.
- [x] Log a heartbeat bug that arrives after the heartbeat is stopped: done, logged as `worker.heartbeat_failed` with `ignored` true (AC-7, AC-16), with one `db` test.
- [ ] Observability (M6, deferred): per attempt cost and latency would need an attempt history table; this spec keeps only logs.
- [ ] Record in `AGENTS.md` via `/sync`: the `worker/` package and its import boundary, `FACTCHECK_WORKER__*`, the `worker`, `submit`, and `status` commands, and the rule that tallies use `article.k`.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).
