# Review, feat/resumable-pipeline-worker, 2026-12-18

**Reviewed by**: Sonnet 5.5 (fresh reviewer; author model not stated)
**Scope**: 20 files, branch vs origin/main
**Verdict**: Approve with nits

## Summary
Adds the resumable pipeline worker (spec 0009): `run_vote_tasks`, `worker/{plan,article,loop}.py`, `WorkerConfig`, and the `worker`, `submit` and `status` commands. I traced the work and heartbeat tasks, the shielded final writes, the stop and lost-lease cancel paths, and the failure policy against AC-1 to AC-17 and found no correctness bug. The remaining findings are small: one deviation from the spec text, a few missed log events on the cancel path, and an unclassified heartbeat bug path.

## Minor
### 🟡 `run_worker` bypasses `process_article`, `src/factcheck/worker/loop.py:116`
**Problem**: AC-11 says `run_worker` runs `process_article` as a task. The loop builds `ArticleRun` directly (it needs `run.cause`), so `process_article` (article.py:343) is called only by tests.
**Why it matters**: The public entry point that the spec and tests exercise is not the one production uses, so a change to one can drift from the other.
**Suggested fix**: Either have `process_article` accept or return the cause so the loop can use it, or update the spec and drop or relabel `process_article` as a test helper.

### 🟡 Unexpected heartbeat exception skips the failure policy, `src/factcheck/worker/article.py:130`
**Problem**: The heartbeat catches only `StoreError` and `TimeoutError`. Any other exception (a bug, or a `ValueError` from the store) ends the beat task. `_wait` then cancels the work and re-raises it out of `process_article` with no `failure_action` and no `requeue` or `mark_failed`.
**Why it matters**: The worker crashes (exit 1) and the article stays leased until the sweep. This is safe, but unlike every other error path in AC-8 it is not classified or logged as `worker.crashed` context.
**Suggested fix**: Treat it as a `retry` failure through `_handle`, or log it with `error_type` before raising. Add a test.

### 🟡 Final writes that finish under a cancel skip their success logs, `src/factcheck/worker/article.py:146`
**Problem**: When a stop cancels the work task during a shielded final write, `_on_cancel` returns the outcome from the finished write. The code after the write never runs, so `worker.article_done`, `worker.retry_scheduled` and `worker.article_failed` are not emitted.
**Why it matters**: The run is quiet exactly when an operator is watching a shutdown. Spec AC-16 expects these events.
**Suggested fix**: Log from `_on_cancel` for the outcome it returns, or move the logging after the shielded await in a way that survives the cancel.

## Nits
- ⚪ `src/factcheck/worker/article.py:252`, in the `stop_worker` branch, a stop that lands during the requeue makes `_on_cancel` return `"requeued"` and the config error is never raised. This is harmless because the worker is stopping, but it is worth a comment.
- ⚪ `src/factcheck/cli.py:553`, signal handlers are removed before `store.aclose()` and `client.aclose()`, so a SIGINT during close raises `KeyboardInterrupt` instead of reaching the second-signal path. A signal during `PostgresStore.connect` has the same gap.
- ⚪ `src/factcheck/pipeline/verify.py:244`, the `return group` fallback in `_task_failure` is unreachable by its own comment. Raising an `AssertionError` or re-raising would be more honest.
- ⚪ `src/factcheck/worker/loop.py:102` and `:35`, `worker.claim_failed` and `worker.stop_requeue_failed` are not in the AC-16 event list. Add them to the spec.

## Strengths
- Final-write ordering is carefully built: the heartbeat is drained first, the write runs as a shielded task, and `_final` lets a stop recover the write's outcome. A late "lost" beat cannot turn `done` into `lost`.
- `drain` and `_on_cancel` handle `uncancel` and `cancelling()` correctly, so a second cancel still interrupts and the caller's own cancellation is never swallowed.
- The heartbeat's monotonic local deadline, with `wait_for` capped to the time left, matches AC-7.
- The pure `plan.py` functions are small and match the spec tables exactly (backoff exponent capped to avoid float overflow).
- The CLI keeps exit-code mapping and signals in `cli.py`; the import-boundary tests cover `worker/`.

## Test coverage
Strong. `tests/db/test_worker.py` (39 tests) covers the happy path, the resume matrix, the extraction race, the retry cap and backoff, bad input, config error, store down (loop and `--once`), both lost-lease paths, the heartbeat racing the end, the local deadline, duplicate delivery, stop mid-pass, stop during a claim, stop during the done write, and no leaked tasks. `test_worker_logs.py` scans logs for tokens and text. Unit tests cover plan, `run_vote_tasks` and the CLI. The gaps are the ones named above: an unclassified heartbeat exception, and the success logs on the cancel path. Time is moved by SQL; the `asyncio.sleep` calls in tests are short delays for ordering, not lease waits.
