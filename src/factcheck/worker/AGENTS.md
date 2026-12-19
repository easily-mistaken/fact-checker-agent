# worker/

The resumable pipeline worker: claims one queued article at a time and runs extract, verify, and synthesise on it, resuming from what is stored. Spec: [docs/specs/0009-resumable-pipeline-worker/index.md](../../../docs/specs/0009-resumable-pipeline-worker/index.md).

## Files

- [plan.py](plan.py): pure decisions, no I/O: `first_step`, `failure_action`, `retry_delay_s`, `verification_from_stored`, `make_worker_id`, plus `ClaimsUnverified` and `StepRefused`.
- [article.py](article.py): `process_article` (one lease to an `ArticleOutcome`), built on `ArticleRun`; the work task and the heartbeat task.
- [loop.py](loop.py): `run_worker` (claim, `process_article`, repeat until `stop` is set, or with `once` until nothing is claimable).
- Signals, the prompt probe, and exit codes live in `cli.py` (`worker`, `submit`, `status`), never here.

## Conventions

- Resume is driven by stored rows, never by the article's status: `first_step(await store.get_result(id))` picks the step, and `store.vote_tasks` lists only the unpaid (claim, sample) pairs. Votes are saved as they land (`run_vote_tasks(on_vote=store.save_vote)`), and tallies read the stored votes, so a resume never pays twice.
- Every failure goes through `plan.failure_action`, never an ad hoc `except`: `fail_now` (bad input), `retry` (backoff `retry_delay_s`, `mark_failed` at `queue.max_attempts`), `stop_worker` (LLM request or prompt error: requeue with a refund, then raise), `abandon` (store down: no write, the sweep recovers it), `lost` (`LeaseLost`: stop, no write). A bug in the heartbeat goes through it too.
- Final status writes (`done`, `mark_failed`, `requeue`) go through `ArticleRun._final_write`: it stops the heartbeat first, then runs the write shielded, so neither a late heartbeat nor a stop can cut it short. A log line that reports a final write goes in its `on_success`, so a stop cannot skip it.
- A lost lease is a value, not an exception: the heartbeat returns `"lost"` (on `False`, `ArticleNotFound`, or its local monotonic deadline). Store errors and timeouts from a beat are logged as `worker.heartbeat_error` and retried.
- A heartbeat bug goes through `failure_action` when it can still change the outcome; one that arrives too late (the heartbeat already stopped, or the work already ended) is only logged, once, as `worker.heartbeat_failed` with `ignored=True`. Every place that drains the heartbeat task calls `_log_ignored_beat_error` after it, so such an error is never dropped silently.
- A stop cancels the article task; `process_article` lets a running final write finish and reports its outcome, else the loop requeues with `refund_attempt=True`. No task outlives `process_article`.
- Backoff settings are `FACTCHECK_WORKER__RETRY_BASE_S` and `FACTCHECK_WORKER__RETRY_MAX_S` (`config.WorkerConfig`); cadence and caps come from `FACTCHECK_QUEUE__*`.
- Logs: `worker.*` events, `article_id` and `attempt` bound per article, `worker_id` per run. A traceback (`exc_info`) only for errors outside `_EXPECTED_ERRORS`; logged errors are cut to 200 characters. Never log the lease token or the article text.

## Tests

- Pure decisions: `tests/unit/test_worker_plan.py`; vote tasks: `tests/unit/test_run_vote_tasks.py`; CLI: `tests/unit/test_cli_worker.py`.
- Against Postgres (`db` marker): `tests/db/test_worker.py`, `test_worker_logs.py`, `test_cli_worker_db.py`. `tests/db/worker_support.py` has `HookedStore` (hooks before and after store calls, `forced_heartbeat`, `refused_moves`, `hidden_result`) and the scripted `fake_llm`; use hooks and events to hit an exact point, never sleeps sized to lease times.

_Drafted by /sync from the introducing change, worth a quick human pass._
