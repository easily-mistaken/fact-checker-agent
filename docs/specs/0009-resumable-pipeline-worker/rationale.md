# 0009. Rationale: resumable pipeline worker

## Context

> ⚠️ Premise note: the scope's Done when says statuses move `queued → extracting → verifying → synthesising → done | failed`. That holds for a fresh article only. A resumed article is always `queued` when claimed (spec 0008), and it jumps straight to the first step it still owes (`queued → verifying`, or `queued → synthesising`), which spec 0007's transition table allows on purpose. Also, "never calls the LLM again for a stored vote" means a stored **ok** vote: a failed vote is meant to be paid for again, since that is the retry. This spec designs to those two sharper readings.

Release 1 runs the whole pipeline in memory inside one CLI call: extract, verify every claim k times, tally, synthesise, print. Nothing is saved until the end, and a crash loses everything. Release 3 makes it a service. The API (#11) stores an article and returns at once, and something in the background has to run minutes of LLM calls per article, survive crashes and redelivery, and never pay twice for work already done.

The ground is mostly laid. Spec 0007 gives an idempotent `Store` with `vote_tasks` (the exact unpaid calls), `untallied_claims`, and status guards that refuse a status the stored rows don't back. Spec 0008 gives the queue: `claim_next` hands out a timed lease and a token, every status write is fenced by it, and a sweep recovers dead workers' articles and fails one at `max_attempts`. What is missing is the process that uses them. It has to decide where to start, how to save each vote as it lands while `pipeline/` may not import the store, what to do with each kind of failure, how to keep the lease alive and react when it is lost, and how to stop cleanly.

The forces: correctness under failure is the point of the project (BRIEF M3: kill a worker mid article, deliver twice, and every article still finishes with no duplicate votes). Volume is small (about an article a minute), and the provider's rate limit is the real cap, not the worker. There is one engineer. The clean architecture rules hold: `pipeline/` stays pure of edges, exit codes live in `cli.py`, all settings come through `Settings`. The shared retry policy (#12) and the fault injection suite (#13) come later and must be able to build on this without a rewrite.

## Options considered

### Option 1: One article at a time, steps chosen from stored state, votes saved by callback (chosen)

The worker claims an article, reads everything stored for it, and picks the first step still owed with a pure function. It runs the remaining steps in order with the existing pipeline functions. Verification goes through a new `run_vote_tasks` that takes the store's own task list and calls back with each vote as it finishes, so the worker saves it at once. A heartbeat task runs alongside. Every exception maps to one of five actions (fail now, retry with backoff, stop the worker, abandon, lease lost).

**Pros**:
- Resume needs no separate code path: a fresh run and a resumed run are the same function, starting at a different step.
- `vote_tasks` already names exactly the unpaid calls, so "never pay twice" comes from the store, not from worker bookkeeping.
- Saving each vote as it lands bounds a crash's loss to the calls in flight.
- `pipeline/` stays free of the store: the callback is a plain async function.

**Cons**:
- One article per process leaves rate limit headroom idle during the single extract and synth calls.
- A second verification entry point beside `verify_claims` to keep in step (they share `_vote`).
- The five way failure map is policy that #12 will partly replace.

### Option 2: Reuse `verify_claims` whole, save the results after each pass

Call the Release 1 functions unchanged and write their results when each returns: the extraction, then every vote and tally after `verify_claims`, then the report.

**Pros**:
- Smallest change: no new pipeline function, the CLI and the worker share one code path exactly.
- Fewer database round trips (one batch per pass).

**Cons**:
- A crash or a lost lease mid pass throws away every vote of that pass, already paid for. That breaks BRIEF pipeline rule 4 ("persist each vote as it completes") and the scope's Done when.
- `verify_claims` verifies every claim it is given; resume would need its own filtering of claims and samples anyway, which is half of Option 1 without its benefit.

### Option 3: Fan out (claim, sample) tasks as separate queue jobs

After extraction, enqueue one job per missing vote and let any worker take any vote; a final job tallies and synthesises once all votes exist.

**Pros**:
- Spreads one article's votes across many workers, so a big article finishes faster.
- Each job is tiny, so a crash loses at most one call.

**Cons**:
- Needs a second job table or a job type column, plus a "last vote done" trigger to start the tally, which means coordination code and new races. Spec 0008 chose "the article row is the job" to avoid exactly this.
- Many more claims, leases, and heartbeats per article: a lot of queue traffic for a service whose real cap is the provider's rate limit, which `max_in_flight` already uses well inside one article.
- Much harder to reason about in the fault suite (#13).

## Rationale

Option 1 is the only one that meets the scope's Done when without new infrastructure. The force that decides it is cost under failure: Option 2 is simpler but loses a whole pass of paid votes on any crash or lost lease, which is the exact case Release 3 and the M3 milestone exist to prove. Option 3 gets finer grained recovery, but it rebuilds a job system on top of the one spec 0008 just settled, for throughput the rate limit would not let us use. Option 1 reuses what 0007 and 0008 already guarantee (`vote_tasks`, the guards, the fence, the sweep). The worker's own logic shrinks to choosing a step, saving as it goes, and mapping failures.

The engineer's choices shape the rest. **One article per process** (the BRIEF default) keeps the heartbeat, cancel, and shutdown paths single and testable; more throughput comes from more processes, which the queue already supports (runner up: N slots per process, deferred until measured). **Requeue with exponential backoff** for failed claims and every other transient failure gives one retry path that #12 can swap out, rather than an inline second pass that would be a second retry mechanism before the shared policy exists (runner up: one inline repass). **Config errors requeue with a refund and stop the worker**, because a bad key or a missing prompt would otherwise drain the whole queue into `failed`. **A database outage (`StoreUnavailable`) abandons the article** and lets the lease expire, since a database that just failed is unlikely to take a requeue write, and the sweep already handles that case. The other store errors (`StoreIntegrityError`, the not found errors) are not outages; they repeat on every run, so the cross check showed that abandoning them would loop to the cap one lease at a time and end with the sweep's error instead of the real one. They are retries instead. **Cancel at once on a lost lease or a stop**, because spec 0008 already accepts the cost of a few duplicate calls and a draining state adds code with little saving. **`ArticleInputError` fails at once**, because a too long body never gets shorter. **Unexpected exceptions retry up to the cap**, which covers flaky checks such as `SummaryCheckError` and still stops a deterministic bug after `max_attempts`. **No schema change**: `last_error` plus structlog is enough history until observability (M6). **`submit` and `status`** make the worker usable and scriptable before the API.

Smaller calls made while writing (several tightened after a cross check by a second model):
- **Concurrency as plain tasks under `asyncio.wait(FIRST_COMPLETED)`**, not a `TaskGroup`: the work task, the heartbeat task, and the stop event each end by finishing, and one coordinator decides what that means. The heartbeat returns `"lost"` instead of raising, so no exception groups mix control flow with real errors. Final status writes are shielded and the heartbeat is stopped before them, so neither a stop nor a late beat can cut a `done` or a `requeue` in half. Runner up: a `TaskGroup` with an internal `LeaseGone` exception, which is shorter but tangles cancellation, `except*`, and real failures.
- **The heartbeat deadline is anchored before the call is sent** (before `claim_next`, then before each beat), because the database starts the lease when the `UPDATE` runs; anchoring after the reply would let the local deadline run past the real one.
- **`--once` stops on the first store error**, because a script or test that expects the command to end must not hang against a database that is down; the long running worker keeps backing off.
- **Error messages in logs are cut to 200 characters, with tracebacks only for real bugs**, because LLM and summary check errors can quote model output and claim text, which the logs must never hold.
- **`transition` returns `False`**: read the article again and go on if it is already at the target, otherwise raise `StepRefused` (handled as a retry). Under a held lease the guards can only refuse because of a bug, since stored rows only ever appear. Runner up: decide the step again in a loop, which hides bugs.
- **Lost `save_extraction` race**: continue with the stored extraction, never the worker's own, because claim IDs differ and every vote must hang off the stored claims. Runner up: fail the run, which would waste the attempt.
- **Tallies use `article.k`**, not `settings.votes_k`, because `k` is fixed when the article is created, and a config change must not make stored articles untallyable.
- **Startup checks** (settings, database URL, API key, prompt probe) run before the first claim, matching the project rule that config is validated before any spend, and so a bad prompt never claims and then refunds an article.
- **A second signal exits at once**, the usual operator expectation; the lease and sweep make that safe.
- **`submit --retry-failed`** gives the "retry a failed article without raw SQL" story from spec 0008 a CLI home. #11 decides the API behaviour separately.
- **`heartbeat_interval_s` as an argument** so tests can beat fast; lease times stay on the database clock, so the project's "move time by raw SQL, never by sleeping" rule still holds for leases.
- **Offline tests only**: the worker adds no new LLM behaviour. Every model call goes through pipeline functions already covered by live tests, so a paid worker test would prove little that the offline `db` tests don't.
