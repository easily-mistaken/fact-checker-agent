# 0012. Fault injection suite: seeded in process chaos runs plus real SIGKILL runs

**Date**: 2026-12-21
**Status**: Accepted

## Summary

This spec adds a test suite that runs the real worker under injected failures (rate limits, timeouts, server errors, database errors, duplicate delivery, and a real `kill -9`) and proves every article still ends with the right result. It has two layers: many fast, seeded runs inside one pytest process that join the default suite, and a smaller set of runs that start real worker processes and SIGKILL them, behind a new `chaos` marker. A seed drives every random choice, so a failing run can be replayed. It adds no production code; everything lives under `tests/db/chaos/`.

## Requirements

**User stories**:
- As the engineer, I want repeatable chaos runs over the real worker, so that I can trust the harness survives 429s, timeouts, crashes, and duplicate delivery without wrong verdicts, duplicate votes, or paying twice.
- As the engineer, I want a failing run to tell me its seed and what was injected, so that I can replay it and find the cause.

**Acceptance criteria** (the contract):
- **AC-1**: In process layer: for each seed, 5 articles of 3 claims each (k=3) are run by 2 `run_worker` loops sharing one queue, under seeded LLM transient faults (429 with and without Retry-After, timeout, 5xx, at a per run rate of 10 to 30 percent of requests), at least one store fault, and at least one duplicate delivery (up to 2). Every article ends `done` within 30 seconds.
- **AC-2**: Finished correctly: for every article, the stored claims equal the expected claims (texts, order, and spans equal to `body.index(sentence)` and `body.index(sentence) + len(sentence)`, computed by the test, never by the code under test); every `ok` vote carries the expected verdict for its claim; every claim's stored verdict equals the expected verdict; every stored tally equals `tally(stored votes, k)`; the report's counts equal the counts of the claim verdicts and a summary is stored.
- **AC-3**: No duplicate votes: every claim has exactly k vote rows, one per `sample_idx`.
- **AC-4**: Duplicate delivery, staged as a rendezvous: at a seeded verify request of an article, the holder's `FaultyLLM` pauses that request, the test expires the holder's lease, and the request waits (up to 5 seconds) until the other worker's `claim_next` returns that same article; then it carries on, so both workers really work the article at once. Triggers sit on the last two articles (indexes `articles − 1` and `articles`, or article 1 when there is only one), with `n` from 0 to k−1, because a swept lease sorts behind every older queued article. While it waits, the rendezvous expires the lease again every 20 ms, because the holder's heartbeat renews an expired lease whose token still matches. From the rendezvous until the holder's next `claim_next`, the holder gets no store faults, so an injected fault cannot cut the staging or the fencing short. A rendezvous that finds no lease, or whose paused request is cancelled before the other worker claims, is re-armed: the next verify request on that article, from either worker, opens it again (so the other worker may become the holder). A rendezvous that waits out its 5 seconds is logged as timed out and not re-armed; the run still fails if no rendezvous ever met. Only one rendezvous is open at a time. The test asserts the second claim happened (the article was claimed by both workers), and, from a shared result aware write recorder, that the stale worker made no *successful* status write (`transition`, `requeue`, `mark_failed`) after the second claim and hit at least one `LeaseLost`. AC-2 and AC-3 still hold.
- **AC-5**: Store faults (in process layer only): at least one per seed, up to 3, a seeded `StoreUnavailable` is raised either before a store call (the write never happens) or after it (the write committed, then the error is reported). The worker abandons the article; when that worker next calls `claim_next`, the test expires the abandoned lease with `expire_lease_if_owned` (a no op when that worker no longer holds it, for example after `done` or `requeue`), and the article is resumed and finished.
- **AC-6**: Subprocess layer, four scenarios with LLM transient faults at 10 percent: (a) the victim worker kills itself with SIGKILL on its first extract request; (b) mid verify: the victim answers every verify request for its first `c` claims by claim index (seeded, 1 or 2) and `p` requests of the next claim (seeded, 0 to k−1; in (d) also below `3k − c·k − 1`, so at least two votes stay owed for the second victim), holds every other request, and the parent sends SIGKILL once exactly `c·k + p` ok votes are stored; (c) the victim kills itself on its first synth request; (d) double kill: (b), then a second victim that answers `m` more verify requests (seeded, 1 to min(3, owed − 1), where owed = `3k − c·k − p` is the votes still unstored after the first kill, at least 2 by the `p` clamp, so the article is still unfinished at the second kill; counted in that process) and holds the rest is killed once `m` more ok votes are stored. Faulted requests never count toward `c`, `p`, or `m` (the fault check runs before the hold check). A victim with a hold rule runs with `llm.max_attempts=10` (the most `LLMConfig` allows), so exhausted retries cannot turn a vote it must store into a failed vote and leave its stage unreachable; survivors keep the default, so failed votes stay exercised. Scenarios (a) to (c) create 3 articles at the start; scenario (d) creates only article 1 until after the second kill, then creates articles 2 and 3 (a recovered article sorts behind older queued ones, so this keeps both victims on article 1). Each killed process exits by SIGKILL (return code −9), the snapshot matches its stage (shapes below), the lease is expired by raw SQL, then 2 survivor worker processes finish all 3 articles within 60 seconds, and AC-2 and AC-3 hold. Snapshot shapes: (a) no extraction; (b) extraction stored, exactly `c` claims with k ok votes and one claim with exactly `p`; (c) every claim tallied, no report; (d) after each kill, the (b) shape with the counts so far.
- **AC-7**: Not run again after a crash: right after each kill (subprocess layer) and each janitor expiry of an abandoned lease (in process layer), the test snapshots, for that article, the set of samples (`sample_idx`) holding an ok vote for each claim and whether its extraction is stored. After the snapshot, by the call log (each answered verify request records its `sample_idx`): no answered request names a sample that held an ok vote at the snapshot; the distinct samples answered per claim are at most k minus its snapshot ok count (a request with no known sample counts on its own), so a claim complete at the snapshot gets none; and no extract request names an article whose extraction was in the snapshot. Two answers to one owed sample are allowed by design: an abandon cancels votes in flight, so a later attempt pays again for answers never stored, and duplicate delivery has both workers ask for the same owed sample.
- **AC-8**: Repeatable: one master seed per run drives every random choice. Fault decisions are a hash of (seed, step, request key, the key's request number), so a replay injects the same faults on the same requests even if tasks interleave differently. The default suite runs seeds 1 to 5; `--chaos-seed N` runs only seed N, and `--chaos-runs M` runs M seeds starting at the base seed (N, or 1). Subprocess timing still depends on the OS, so a subprocess replay is close, not exact.
- **AC-9**: A failing run's assertion message gives the seed, the exact replay command, the list of faults actually injected (which request or store call, which error, before or after, each kill and each lease expiry), and per article the expected and stored verdicts and vote counts. For the subprocess layer it also gives the last 40 lines of each worker's log.
- **AC-10**: How it runs: the in process layer runs in the default `uv run pytest` under the `db` marker (skipped when `FACTCHECK_TEST_DATABASE_URL` is unset); the subprocess layer is marked `db` and `chaos`, excluded by default, and CI runs it as its own `uv run pytest -m chaos` step. No test sleeps out a lease; retry waits are milliseconds. No OpenAI key is needed and no file under `src/` changes.
- **AC-11**: No hidden trouble: in every run no worker logs a traceback (the `exc_info` key in captured in process logs, the `exception` key in a child's JSON log lines), no `worker.article_failed` event appears, every in process `run_worker` returns `"stopped"` without raising, every survivor process exits 0 after SIGTERM, and no worker process outlives its test. A traceback found here is a real finding, never tolerated (for example a `ValueError` from `save_claim_tally` in a duplicate race).
- **AC-12**: The checks can fail: an oracle self test runs one in process seed with a deliberately broken component and asserts the suite reports it: (a) a store whose `vote_tasks` ignores stored votes, plus one forced `StoreUnavailable` after the last `save_vote` of the first article (so its abandon takes a snapshot with every claim complete), trips AC-7; (b) a fake that flips its verdict on any answered request with n ≥ 1, plus one forced fault on the first verify request of the first claim (so a retried answer is certain), trips AC-2.

## Decision

**Chosen option**: Option 3: Two layers, seeded in process runs plus real SIGKILL subprocess runs.

Build a seeded, deterministic fault injector that sits under the real `RetryingLLMClient`, a store fault layer on `HookedStore`, and one shared oracle (the checker that decides pass or fail), then use them in a fast in process layer in the default suite and a `chaos` marked subprocess layer that kills real worker processes.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**: no schema change. The suite reads the existing `articles`, `extractions`, `claims`, `votes`, and `reports` tables through `PostgresStore.get_result` and raw SQL. The only writes outside the worker are raw SQL lease expiries through a new owner guarded `expire_lease_if_owned(raw, article_id, worker_id) -> bool` in `tests/db/db_support.py` (plain `expire_lease` asserts on a race, so the suite never uses it).

**State transitions**: none new. The suite drives the existing article lifecycle (spec 0009) and asserts every article reaches `done`.

**Files** (all new, under `tests/db/chaos/`, so they pick up the `db` fixtures in `tests/db/conftest.py`):

| File | Holds |
|---|---|
| `chaos_support.py` | `ChaosArticle` builder and expected results, `FaultPlan` (hash seeded decisions), `FaultyLLM`, `FaultLog`, `CallLog`, `snapshot()`, `check_run()` (the oracle, returns a list of problems), `failure_message()`, chaos `Settings` |
| `chaos_worker.py` | The subprocess entry script (runs `run_worker` with `FaultyLLM`) |
| `test_chaos_inprocess.py` | AC-1 to AC-5, AC-7 (abandon path), AC-12; `db` marker |
| `test_chaos_kill.py` | AC-6, AC-7 (kill path); `db` and `chaos` markers |

Plus edits: `tests/conftest.py` (the two pytest options), `tests/db/db_support.py` (`expire_lease_if_owned`), `pyproject.toml` (the `chaos` marker, `addopts`), `.github/workflows/ci.yml` (the chaos step).

**Test interfaces** (this feature's surface is test code, not HTTP):

| Interface | Kind | Key inputs | Key outputs | Key errors |
|---|---|---|---|---|
| `uv run pytest` | pytest | `--chaos-seed N` (int, opt), `--chaos-runs M` (int ≥ 1, opt) | one parametrized case per seed, id `seed=N` | `pytest.UsageError` on M < 1 |
| `uv run pytest -m chaos` | pytest marker | same options | the 4 kill scenarios per seed | skipped when the test DB URL is unset |
| `chaos_worker.py` | script, run as `sys.executable chaos_worker.py` | `--database-url` (req), `--seed` (req), `--worker-id` (req), `--call-log PATH` (req), `--fault-rate` (float, default 0.10), `--die-on extract\|synth` (opt), `--hold-claims C --hold-partial P` (opt), `--hold-after M` (opt) | runs until SIGTERM (exit 0) or SIGKILL; JSON lines to the call log; structlog JSON to stderr | exit 2 if the database name does not contain `test`, or on bad arguments |
| `FaultyLLM.complete` | `LLMClient` | the usual call arguments | `LLMResult` from the deterministic fake, or an injected `LLMRateLimited` / `LLMTimeout` / `LLMServerError` | never raises `LLMRequestError` (that would stop the worker by design) |
| `check_run(raw, articles, call_log, snapshots, k)` | function | the expected articles, the call log, the snapshots | `list[str]` of problems, empty when the run passed | none (it reports, never raises) |

**How the pieces fit**:

- **Client stack per worker**: `RetryingLLMClient(inner=FaultyLLM(...), limiter=RateLimiter.from_config(llm), config=llm)`, so every injected fault goes through the real retry policy of spec 0011. `FaultyLLM` wraps a `FakeLLMClient` whose responders answer deterministically (below).
- **Deterministic articles and answers**: article `a` of seed `s` has 3 sentences `"Chaos article {a} of seed {s} states fact {c}."` (c = 0, 1, 2), and its body is `canonical_article_text("\n".join(sentences) + "\n")` (`create_article` accepts only canonical text). Every claim text is unique across the run and names its article and index. Keys: verify reads the claim text with `claim_text_of` from `tests/db/worker_support.py`; extract and synth find the article with the regex `Chaos article (\d+) of seed (\d+)` over the request messages. Extract answers each sentence as a claim with `quote` = the sentence. Verify answers `VerifyAnswer(verdict=V, confidence=0.9, reasoning=...)` where V is chosen by a stable `hashlib.sha256` of the claim text (never `hash()`, which differs per process) over `SUPPORTED`, `REFUTED`, `UNVERIFIABLE`. Synth answers `COMMENTARY` from `tests/db/worker_support.py` (it passes the commentary checks: no numbers). The expected claim verdict is V lower cased; a claim may legitimately keep one failed vote (2 matching ok votes still tally `verified`, agreement 2/3), which is why AC-2 compares the tally with `tally(stored votes)` instead of fixed agreement. `FaultyLLM` also implements `aclose` (the inner client of `RetryingLLMClient` must be closable), and builds errors as `LLMRateLimited(msg, retry_after=..., prompt_id=..., model=...)` and so on.
- **Fault decisions**: `FaultPlan.decide(step, key, n)` hashes (seed, step, key, n) to a number in [0, 1): below the run's rate it picks one fault kind, again by hash: `LLMRateLimited(retry_after=None)`, `LLMRateLimited(retry_after=0.001 to 0.02)`, `LLMTimeout`, `LLMServerError`. The key is the claim text for verify, the article's first sentence for extract and synth; `n` counts requests for that key in this process.
- **Store faults**: one `HookedStore` per in process worker. Each worker's `claim_next` after hook records its current lease (article id), so every other hook knows which article the worker is on (`save_claim_tally`, `save_report`, and `get_result` hooks get no article argument). Before and after hooks on `save_extraction`, `save_vote`, `save_claim_tally`, `save_report`, `transition`, `requeue`, and (before only) `get_result` raise `StoreUnavailable` at a 2 percent seeded rate, at most 3 per run; if no store fault has fired by the time the last article's verify pass starts, the next eligible call is forced to fault, so every seed has at least one. A worker holding a duplicate delivery rendezvous gets no store faults until its next `claim_next` (AC-4), the forced fault included (it waits for the next eligible call by a worker not staging); only a self test's `extra_fault` hook gets past this shield. A `claim_next` before hook on the same worker is the janitor: for the article that worker abandoned, it takes the AC-7 snapshot, calls `expire_lease_if_owned(raw, article_id, worker_id)` (returns whether it expired anything; a no op after `done` or `requeue`, which clear the owner), and logs the expiry in the fault log.
- **Write recorder**: both workers' `HookedStore`s append to one shared list, in order, `(seq, worker_id, method, article_id, "ok" | error type)` for `claim_next` (with the returned article), `transition`, `requeue`, and `mark_failed`, recorded after the call returns or raises. AC-4 reads it; it also goes in the failure message.
- **Duplicate delivery**: `FaultPlan` picks 1 or 2 triggers, each (article, n), with the article among the last two (an earlier article, once swept, would wait behind the whole queue) and n that article's verify request number counted in the holder worker (per worker, per article, so it does not depend on the other worker). At the trigger, if no other rendezvous is open, `FaultyLLM` pauses the request and calls a harness callback that reserves the rendezvous before its first await, marks the holder as staging (no store faults until its next `claim_next`), expires the holder's lease with `expire_lease_if_owned`, then waits (5 second cap) for the other worker's `claim_next` after hook to return that article, expiring the lease again every 20 ms while it waits (the holder's heartbeat renews an expired lease whose token still matches). If a rendezvous is already open the trigger is skipped and logged; if the expiry finds no lease, or the paused request is cancelled before the claim, the trigger is re-armed for the next verify request on that article from either worker. A rendezvous that times out is logged and not re-armed. All harness raw SQL runs in `asyncio.to_thread`, because a blocking `UPDATE` on the loop thread can wait on a row lock held by a transaction that needs the same loop to commit. The heartbeat is left normal (no stall flag): the rendezvous already makes both workers overlap, and the stale one learns of the loss from its next heartbeat or fenced write. Repeated claims burn attempts, which is why chaos runs set `queue.max_attempts=10`. If no trigger fired by the end of the run, the test fails (AC-1 requires at least one).
- **Run control (in process)**: start both `run_worker(..., once=False, stop=stop)` tasks, poll the database every 20 ms until every article is `done` or `failed`, then set `stop` and await both, all inside `asyncio.timeout(30)`.
- **Run control (subprocess)**: create the articles (per AC-6), start the victim alone (so it takes article 1 first), wait for the kill condition by polling the database every 10 ms, take the snapshot, then `expire_lease_if_owned(raw, article 1, victim worker_id)`. Start 2 survivors, poll until all 3 articles are terminal (timeout 60 s), SIGTERM them, wait for exit 0. Every `Popen` is registered with a fixture that SIGKILLs and reaps it on teardown, pass or fail. The child gets `tests/db` and `tests/db/chaos` on its import path (the script inserts them into `sys.path` from its own location, since `tests/` has no packages).
- **Holding requests**: each request first gets its fault decision; a faulted request raises at once and counts toward nothing. Only then is the hold rule applied: an answered request counts toward `c`, `p`, or `m`, and a held verify request awaits an `asyncio.Event` that is never set, so it stays in flight until the SIGKILL. `--die-on` sends `os.kill(os.getpid(), signal.SIGKILL)` before answering the first matching request, after writing its call log line.
- **Call log**: in process, a shared in memory list; subprocess, one JSON line per request written and flushed before the request is answered or faulted: `{"worker_id", "pid", "prompt_id", "key", "n", "outcome", "sample_idx"}` (`sample_idx` read from the structlog context the worker binds for each vote, `null` for extract and synth). A flushed line survives SIGKILL (it is in the kernel's page cache).
- **Logs**: in process runs capture structlog with `structlog.testing.capture_logs` and scan for `exc_info`; subprocess workers configure structlog with `format_exc_info` and the JSON renderer to stderr, redirected to `tmp_path/<worker_id>.log`, and the scan looks for the `exception` key. Both scans also look for `worker.article_failed`.

**Value sourcing**:

| Action | Value produced / checked | Source |
|---|---|---|
| Build articles | article texts, claim texts | derived from the seed and article and claim index (template above) |
| Expected extraction | expected claims, order, spans | the 3 sentences in order; spans `body.index(sentence)` to that plus `len(sentence)`, computed by the test (`span_match` must be `exact`) |
| Expected verdict | verdict per claim | stable hash of the claim text (not the seed), so retries, resumes, and other workers agree |
| Tally check | expected agreement and confidence | `factcheck.pipeline.voting.tally(stored votes, k)` |
| Report check | expected counts | counts of the stored claim verdicts |
| Fault rate | per run LLM fault rate | in process: hash of the seed mapped to [0.10, 0.30]; subprocess: `--fault-rate`, default 0.10 |
| Fault kind and Retry-After | which error, how long | `FaultPlan` hash (above) |
| Store fault points | which call, before or after | `FaultPlan` hash over (worker index, method name, call number), rate 0.02, cap 3, at least 1 (forced, see Store faults) |
| Duplicate triggers | which article, which verify request | `FaultPlan` hash; count 1 or 2; article among the last two (`articles − 1`, `articles`); n from 0 to k−1, counted per worker per article |
| Kill stage parameters | `c`, `p`, `m` | `FaultPlan` hash for the scenario; in (d) `p` below `3k − c·k − 1` and `m` from 1 to min(3, owed − 1) with owed = `3k − c·k − p`; counts exclude faulted requests; "first c claims" by claim index from the claim text |
| Kill condition | ok votes stored for the target article | raw SQL count of `votes.status = 'ok'` joined to `claims.article_id` |
| Target article | which article the victim holds | `articles.lease_owner = victim worker_id` (article 1 in practice) |
| Snapshot | ok samples per claim, extraction stored | raw SQL at snapshot time: `array_agg(sample_idx)` of each claim's ok votes; `extractions` row exists |
| Sample of a later request | which vote a verify request is for | `sample_idx` from `structlog.contextvars`, recorded in the call log |
| Later requests | requests after a snapshot | the call log, filtered to entries after the snapshot (in process: list index at snapshot; subprocess: lines from processes started after the kill) |
| Database URL (subprocess) | where the worker connects | the `migrated` fixture's URL (from `FACTCHECK_TEST_DATABASE_URL`), passed as `--database-url` |
| Seeds | which seeds run | `--chaos-seed`, `--chaos-runs`, else 1 to 5 (in process) and 1 (subprocess) |

**Key invariants**:
- The oracle never trusts the worker's own view: it reads stored rows and the call log only.
- `FaultyLLM` never raises `LLMRequestError` or `LLMQuotaExceeded` (they stop a worker by design and are tested in specs 0009 and 0011).
- Same claim text, same verdict, on every request and in every process.
- Store faults are only `StoreUnavailable`; `LeaseLost` only ever arises from a real duplicate delivery.
- Lease time moves only by raw SQL on one row; no sleep is sized to a lease.
- A chaos worker connects only to a database whose name contains `test`.

**Security model**: test only code; no secrets. The child process environment is the test's (with `FACTCHECK_` and `OPENAI_API_KEY` already removed by `isolated_env`), it builds `Settings(_env_file=None, ...)` so it never reads `.env`, and it refuses a database name without `test`. It never calls `build_llm_client`, so no key is needed or read.

**Configuration required**: no new environment variables. Chaos runs build their own `Settings` in code:
- `queue`: `lease_s=60`, `heartbeat_s=1`, `poll_interval_s=0.01`, `max_attempts=10`
- `worker`: `retry_base_s=0.01`, `retry_max_s=0.05`
- `llm`: `backoff_base_s=0.005`, `backoff_max_s=0.02`, `rpm=100000`, `tpm=100000000` (so the limiter never paces a chaos run into a timeout; defaults for the rest)
- `db_pool_size=12`
- a victim with a hold rule: `llm.max_attempts=10` (`VICTIM_LLM_ATTEMPTS`)
- New pytest options `--chaos-seed`, `--chaos-runs`; new marker `chaos`; `addopts` becomes `-m 'not live and not chaos'`.

**Critical test scenarios**:
- Happy path: seed 1, in process, LLM faults only, every article done and correct, verifies **AC-1**, **AC-2**, **AC-3**
- Duplicate by rendezvous: both workers work the article at once, still exactly k votes per claim, the stale worker makes no successful status write and hits `LeaseLost`, verifies **AC-4**, **AC-3**
- Ambiguous commit: `StoreUnavailable` after `save_vote` committed, article abandoned, resumed, not re-voted, verifies **AC-5**, **AC-7**
- Kill during synth: every claim holds k ok samples at the snapshot, so survivors answer no verify sample and make no extract request for that article, verifies **AC-6**, **AC-7**
- Double kill mid verify: two snapshots, both respected, verifies **AC-6**, **AC-7**
- Sabotaged `vote_tasks`: the oracle reports re-verified claims, verifies **AC-12**
- Replay: `--chaos-seed 3` reruns exactly seed 3 and the message prints that command, verifies **AC-8**, **AC-9**
- Auth/permission: not applicable (test code); the database name guard rejects a non test URL with exit 2, verifies **AC-10**

## Build plan

Skateboard: the first slice is already a usable chaos suite (one fault kind, real worker, real oracle); each later slice adds a fault kind or a layer while the suite keeps passing.

1. `chaos_support.py`: `ChaosArticle` builder and expected results, `FaultPlan`, `FaultyLLM` over `FakeLLMClient` with `FaultLog` and an in memory `CallLog`, chaos `Settings`, `check_run` and `failure_message`, satisfies **AC-2**, **AC-3**, **AC-8**, **AC-9**
2. `test_chaos_inprocess.py` first slice: 2 `run_worker` loops under LLM transient faults only, run control with the 30 s timeout, log capture for tracebacks and `worker.article_failed`, parametrized over seeds 1 to 5, satisfies **AC-1**, **AC-2**, **AC-3**, **AC-11**
3. `--chaos-seed` and `--chaos-runs` in `tests/conftest.py` (`pytest_addoption` plus a `pytest_generate_tests` that parametrizes a `chaos_seed` fixture), and the replay command in the failure message, satisfies **AC-8**, **AC-9**
4. Store faults: `HookedStore` before and after hooks, current lease tracking from `claim_next`, the forced first fault, `expire_lease_if_owned` in `db_support.py`, the janitor in the `claim_next` before hook, the shared write recorder, and AC-7 snapshots on each expiry, satisfies **AC-1**, **AC-5**, **AC-7**
5. Duplicate delivery: triggers in `FaultPlan` (last two articles), the rendezvous (pause, expire, expire again every 20 ms while waiting, wait for the other worker's claim, 5 s cap, one at a time, re-arm on no lease or cancel), the staging shield from store faults, and the AC-4 checks from the write recorder, satisfies **AC-1**, **AC-4**
6. Oracle self tests: broken `vote_tasks` and verdict flipping fake, each asserting the expected problem appears, satisfies **AC-12**
7. `chaos_worker.py`: arguments, database name guard, `Settings`, `PostgresStore`, the client stack, file `CallLog`, `--die-on`, hold rules, SIGTERM to `stop`; plus a process fixture that redirects logs and kills and reaps every child on teardown, satisfies **AC-6**, **AC-10**, **AC-11**
8. `test_chaos_kill.py`: the four scenarios, stage shape checks, snapshots, lease expiry, survivors, exit code checks, satisfies **AC-6**, **AC-7**, **AC-11**
9. Register the `chaos` marker, change `addopts`, add the `uv run pytest -m chaos` CI step after the main test step (same Postgres service), satisfies **AC-10**

## Consequences

**Positive**:
- One place proves the brief's M3 bar (every article finishes correctly, no duplicate votes, no re-verification after a crash) against the real worker, real retry policy, and real Postgres.
- A real SIGKILL covers what no in process test can: no `finally`, no shielded final write, no requeue on stop.
- The oracle self test (AC-12) shows the checks bite, so a green run means something.
- Zero production changes: no fake provider switch ships in `Settings`.

**Negative / tradeoffs**:
- The in process layer adds about 10 seconds of Postgres work to every default `uv run pytest`.
- Real, if tiny, sleeps in retries are a scoped exception to the rule that retry tests run on `VirtualClock` (this suite proves correctness; spec 0011's tests keep proving timing). `/sync` should record the exception so it does not spread.
- Subprocess runs depend on OS scheduling, so a replay of a kill seed is close but not exact; a flaky kill scenario needs the failure message's logs, not just the seed.
- `chaos_worker.py` skips the CLI's prompt probe and signal wiring; those stay covered only by `tests/unit/test_cli_worker.py` and `tests/db/test_cli_worker_db.py`.
- SIGKILL and `os.kill` make the subprocess layer POSIX only (macOS and Linux CI); it is skipped on Windows.
- The suite tests the fake's idea of a fault (exception types the adapter would raise), not the OpenAI adapter's mapping of real HTTP responses; that mapping stays covered by `tests/unit/test_openai_client.py`.

**Neutral**:
- The CI job grows by one step and well under a minute.
- The deterministic fake gives every claim unanimous votes, so `unverifiable` from a real split never appears here; vote splitting stays covered by spec 0003's unit tests.

## Follow-up

- [ ] AC-12 (the oracle self test) was added by `/architect`, not asked; drop it if you do not want it.
- [x] `/sync`: record in `AGENTS.md` the chaos suite commands (`uv run pytest -m chaos`, `--chaos-seed`, `--chaos-runs`) and the scoped exception to the `VirtualClock` rule for `tests/db/chaos/`.
- [ ] crystaldba/postgres-mcp, held in `AGENTS.md` until fault injection testing: you chose to keep it as a follow-up. Add it when a chaos seed fails and you want to inspect votes and leases, pointed at the test database only (read only access mode).
- [ ] The brief's evals section lists "completion rate under fault injection" as a system metric. This suite asserts 100 percent rather than measuring a rate; a measured rate belongs with the Observability (M6) feature already listed in the scope.
