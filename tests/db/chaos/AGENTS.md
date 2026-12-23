# tests/db/chaos/

The fault injection suite: the real worker under seeded LLM faults, store faults, duplicate delivery, and real SIGKILLs, judged by an oracle that never trusts the worker's own view. Spec: [docs/specs/0012-fault-injection-suite/index.md](../../../docs/specs/0012-fault-injection-suite/index.md). It changes no file under `src/`.

## Files

- [chaos_support.py](chaos_support.py): shared by both layers. `ChaosArticle` (deterministic articles, spans from `body.index`), `FaultPlan` (every random choice is a sha256 of the seed and the request), `FaultyLLM` (fault check first, then a `Gate`: answer, hold, or die), `HoldGate` (victim rules), call and fault logs, `snapshot`, `check_run` (the oracle), `failure_message`, `chaos_settings`.
- [test_chaos_inprocess.py](test_chaos_inprocess.py): 2 `run_worker` loops in one event loop (`db` marker, default suite). `Harness` holds the store faults, janitor, write recorder, and rendezvous; `ChaosStore` is a `HookedStore` that injects `StoreUnavailable` and records status writes. Also the AC-12 oracle self tests.
- [chaos_worker.py](chaos_worker.py) and [test_chaos_kill.py](test_chaos_kill.py): the SIGKILL layer (`db` and `chaos` markers, `uv run pytest -m chaos`). A victim process is killed at a seeded stage, the article is snapshotted, its lease expired by raw SQL, then 2 survivors finish.
- [test_chaos_support.py](test_chaos_support.py): offline unit tests of the helpers (no marker, no database).

## Conventions

- Seeds: `--chaos-seed N` and `--chaos-runs M` (in `tests/conftest.py`) parametrize any test that takes `chaos_seed`. Every failure message prints its seed, a replay command, the faults injected, and the per article state; the kill layer adds each worker's last 40 log lines.
- Fault decisions hash (seed, step, request key, the key's request number): the key is the claim text for verify, the article's first sentence for extract and synth. Never use `hash()`; it differs per process.
- `FaultyLLM` only raises transient errors (`LLMRateLimited`, `LLMTimeout`, `LLMServerError`), never `LLMRequestError`. A faulted request never counts toward a hold rule.
- Raw SQL from async harness code runs through `asyncio.to_thread`: a blocking `UPDATE` on the loop's thread can wait on a row lock held by a transaction that needs the same loop to commit, and the run hangs.
- Lease time moves only by `expire_lease_if_owned` (`tests/db/db_support.py`), a no op once the worker no longer holds the lease. Never use plain `expire_lease` here; it asserts on a race.
- `check_run` also checks each article's event log (`_check_events`, spec 0014 AC-21) from stored rows only. It never orders `claim` events against `status` events: a tally is not lease fenced, so a stale worker's tally can land after a requeue.
- AC-7 ("not run again") checks sample identity: after a snapshot, no answered request may name a sample that held an ok vote then, and the distinct samples answered stay within k minus its ok votes. Two answers to one owed sample are tolerated by design (an abandon cancels votes in flight; duplicate delivery asks twice).
- Duplicate delivery staging: triggers sit on the last two articles (a swept lease sorts behind older queued ones), the rendezvous expires the lease again while it waits (the holder's heartbeat renews an expired lease whose token still matches), the holder gets no store faults until its next claim, and a cancelled rendezvous is re-armed.
- A victim whose kill stage counts ok votes runs with `VICTIM_LLM_ATTEMPTS` (10); survivors keep the default, so failed votes stay exercised.
- Every child process is SIGKILLed and reaped by the `workers` fixture on teardown, pass or fail. `chaos_worker.py` refuses a database whose name lacks `test` (exit 2) and reads no `.env`.

_Drafted by /sync from the introducing change, worth a quick human pass._
