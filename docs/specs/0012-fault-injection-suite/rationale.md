# 0012. Fault injection suite: rationale

Decision record for [index.md](index.md). `/develop` builds from `index.md`; this file explains why.

## Context

Releases 3 and 4 built the parts that are meant to survive failure: a Postgres job queue with timed leases and fenced status writes (spec 0008), a worker that resumes from stored rows and pays only for missing votes (spec 0009), and one retry and rate limit policy for every LLM call (spec 0011). Each has careful tests, but almost all of them hit one scripted failure at one exact point. Nothing yet runs the whole worker under a mix of failures at random points and checks the end state.

The brief's M3 milestone sets the bar: under random 429s, timeouts, a worker killed with `kill -9` mid article, and duplicate delivery, every article still finishes correctly, there are no duplicate votes, and already verified claims are not run again after a crash. The scope calls this "the proof that the harness is correct". That proof has three parts that are easy to get wrong: the faults must reach the real code paths (the real retry policy, the real lease fencing), a crash must be a real crash (asyncio cancellation runs `finally` blocks and the worker's shielded final write, which a SIGKILL does not), and the pass check must be strong enough to catch a wrong verdict or a re-paid claim instead of only "it finished".

Forces: the default suite must stay fast enough to run on every commit; random tests that cannot be replayed are worse than none; the project rules say db tests move time by raw SQL and never sleep out leases, retry tests run on `VirtualClock`, and no fake or test switch should leak into production configuration. Not deciding means the M3 claim rests on a handful of single point tests and on hope.

## Options considered

### Option 1: Extend the single scenario tests

Add more scripted, single fault tests next to `tests/db/test_worker.py` (one per interesting point), no randomness.

**Pros**:
- Fully deterministic, easy to read, reuses the existing helpers as they are.
- No new tooling, no subprocesses.

**Cons**:
- Only finds the failures someone thought of; the bugs this milestone is about live in combinations (a 429 storm during a lease expiry during an ambiguous commit).
- Never proves a real SIGKILL.

### Option 2: In process randomized runs only

Seeded random fault schedules over the real worker in one pytest process; a "crash" is simulated by cancelling the article task and dropping connections.

**Pros**:
- Fast, fully replayable, easy to debug in one process.
- Covers combinations of faults cheaply.

**Cons**:
- A cancel is not a crash: `finally` blocks, the shielded final write, and the requeue on stop all still run, which is exactly the code a real crash skips. The "not run again after `kill -9`" claim stays unproven.

### Option 3: Two layers, seeded in process runs plus real SIGKILL subprocess runs (chosen)

The in process layer gives breadth (many seeds, all four fault kinds, store faults included); a smaller subprocess layer starts real worker processes through a test only entry script and SIGKILLs them at seeded stages. One injector and one oracle serve both.

**Pros**:
- Breadth and a true crash, each where it is cheapest.
- The same oracle and fault plan in both layers, so a result means the same thing in each.
- No production change: the subprocess entry script lives in `tests/`.

**Cons**:
- More test code to keep: an entry script, process management, a call log file.
- Subprocess replays are close, not exact, because OS scheduling varies.

### Option 4: External chaos tooling

Run workers in containers and use a network or container fault tool (a fault injecting TCP proxy in front of Postgres and the LLM endpoint, container kill tooling) to inject faults from outside.

**Pros**:
- Faults at the real network boundary, including real HTTP 429 bodies and dropped TCP connections.
- Closest to production.

**Cons**:
- New infrastructure to run locally and in CI, and real or mocked HTTP endpoints for the LLM.
- Much slower and far harder to replay by seed; the oracle still has to be written.
- Out of proportion for a single developer learning project whose LLM adapter's error mapping is already unit tested.

## Rationale

Option 3 is the only one that meets all three parts of the proof. The in process layer makes the faults reach the real code: the injector sits under the real `RetryingLLMClient`, store faults go through the real failure policy, and duplicate delivery uses real lease expiry and real fencing, with enough seeds to hit combinations no one would script. The subprocess layer makes the crash real, which is the specific claim the scope and brief make and the one Option 2 cannot back. Option 4 would also make the crash real but pays for it in infrastructure and replayability that this project does not need, since the adapter's mapping from HTTP errors to `LLMError` types is already covered by `tests/unit/test_openai_client.py`.

The oracle is where most chaos suites go soft, so it was designed first: deterministic answers by claim text (so the expected result is known and every process agrees), a comparison against `tally(stored votes)` (because a claim may legitimately keep one failed vote and still verify), exact vote row counts, and snapshot based "not run again" checks keyed on the samples that held ok votes at the crash (see *Ratified after the build* below), which stay exact even with retries and faults in the mix. The self test (AC-12) proves those checks can fail.

Keeping the project rules shaped the details: lease time moves by raw SQL (an owner guarded `expire_lease_if_owned`), never by sleeping; the subprocess gets its fake through a test only script instead of a provider switch in `Settings`; fault decisions hash the request instead of drawing from a shared random stream, so a replay injects the same faults even when tasks interleave differently. The one deliberate exception is millisecond real backoff instead of `VirtualClock` in the in process layer, because a virtual clock cannot safely be stepped while real Postgres calls are in flight; spec 0011's tests keep proving the policy's timing, and this suite only needs the retries to happen.

**Decisions made while writing** (picks with the runner up):
- Code lives in `tests/db/chaos/` so it inherits the `db` fixtures; runner up: a top level `tests/chaos/` with its own fixtures (duplicated setup).
- Store faults fire both before a call (write never happens) and after it (write committed, error reported); the after case, an ambiguous commit, is the one that tests idempotent writes. Runner up: before only (simpler, misses the nastier case).
- The janitor that recovers an abandoned article runs in the faulting worker's next `claim_next` before hook, because a worker that calls `claim_next` again has certainly left its last article; runner up: a timed sweep task (needs a guess at when the worker gave up).
- The mid verify kill uses a hold rule (answer the first `c` claims and `p` more requests, hold the rest) so the kill lands at a known vote count with both complete and incomplete claims; runner up: poll and kill after a random delay (all votes start together, so it often overshoots).
- Duplicate delivery is a rendezvous (the holder's request waits until the other worker has claimed the article), not a random lease expiry: articles finish in milliseconds and an expired lease keeps its token until another worker's claim sweeps it, so a plain expiry would often produce no duplicate at all and still pass. Runner up: expiry plus a stalled heartbeat (the cross check showed it rarely overlaps).
- Status write checks read a shared, result aware write recorder, because a stale worker *calling* `transition` and getting `LeaseLost` is the expected, correct behavior; only a successful stale write is a bug. Runner up: `HookedStore.log` (no article id, no result, no order across workers).
- `heartbeat_s=1`, the smallest the config allows, so a stale worker notices a lost lease within about a second; runner up: the default 20 (stale workers would run on far longer).
- `queue.max_attempts=10` in chaos runs, because duplicate deliveries and kills each burn a claim attempt; runner up: the default 3 (articles could fail on bad luck, not on a bug).
- Per run timeouts of 30 seconds (in process) and 60 seconds (subprocess), so a hang fails with the fault log instead of hanging CI; runner up: rely on the CI job timeout (no message).
- The oracle self test (AC-12) added; runner up: trust the oracle by inspection.

**Ratified after the build** (2026-12-21; the build and review found these, and /architect recorded them in the spec):
- AC-7 checks sample identity, not a count of answered requests. A count misses a real re-verification: a claim with ok votes on sample 0 and a later answer for sample 0 passes the count while the missing samples are never asked. And a count of requests fails falsely on two answers to one owed sample, which an abandon (votes in flight are cancelled, so they are paid again) and duplicate delivery (both workers ask) produce by design. Runner up: the request count (simpler, but both wrong in those cases). Cost: paying twice for one owed sample is not caught.
- Duplicate triggers sit on the last two articles, because a swept lease gets `available_at=now()` and sorts behind every older queued article, so a trigger on an early article usually timed out. Runner up: any article (most rendezvous never meet).
- The rendezvous expires the lease again while it waits, because `heartbeat` extends an expired lease whose token still matches; a single expiry was often undone before the other worker's claim swept it. Runner up: stall the heartbeat (a hook in worker code the suite should not need).
- The holder gets no store faults from the rendezvous until its next claim. An injected fault there abandons the article, so the stale worker never reaches a fenced write and AC-4 cannot see `LeaseLost`. Runner up: let faults through (AC-4 fails on luck, not on a bug).
- A rendezvous that finds no lease or is cancelled before the claim is re-armed, so AC-1's "at least one duplicate" does not hinge on a store fault landing at the wrong time. Runner up: skip it (some seeds end with no duplicate).
- In (d), `p` and `m` are clamped so the second victim's stage can arrive and the article stays unfinished at the second kill. Runner up: the full ranges (some seeds asked for more votes than remained).
- A vote counting victim runs with 10 LLM attempts, so a vote it must store is never lost to exhausted retries (at a 60 percent fault rate one victim stopped at 5 ok and 2 failed votes, short of its stage). Runner up: the default 4 (the stage can be unreachable).
