# 0011. Rationale: one shared rate limit and retry policy

Decision record for [index.md](index.md). `/develop` builds from `index.md` and skips this file.

## Context

The brief's peak is 20 articles of about 20 claims at k = 3: 1,200 verify calls in one burst. The provider limits each API key by requests per minute (RPM) and tokens per minute (TPM), counted separately for each model, and answers anything over with a 429. The brief's failure table says what must happen: back off with jitter and respect `Retry-After` on a 429, retry timeouts and 5xx a capped number of times, retry malformed output once and then mark the vote failed. Spec 0001 shipped Release 1 on the SDK's built in retries and said this feature would set them to 0 and own retries in code.

Today the behaviour is spread over four places and none of them knows about the others. The OpenAI SDK retries 429s, timeouts, and 5xx twice (it does read `Retry-After`) with no shared pacing, so in a burst every call discovers the limit on its own. One `asyncio.Semaphore(16)` in the adapter caps calls in flight, which bounds concurrency but not RPM or TPM: with fast responses 16 slots can go far past a minute's request budget, and with long prompts far past its token budget. Verify retries bad output once through a module constant marked interim; extract does not retry at all (spec 0002 left that open); synth and the eval judge each retry bad output once with their own feedback loop. Above all of this the worker (spec 0009) requeues a failed article with a 15 s to 300 s backoff and marks it failed after 3 claims.

The forces: correctness over latency (the brief), the dependency rule (the pipeline imports only `llm.client`, so the policy cannot live in the pipeline without spreading), offline testing through `FakeLLMClient`, no new infrastructure (Postgres is the only backing service), and several worker processes sharing one API key. Two load bearing facts about the provider: a 429 with code `insufficient_quota` means billing or quota is exhausted and no retry will help; and a request that is refused or truncated is not the same kind of failure as a dropped connection.

Leaving it undecided keeps stacked, unpaced retries in a burst (wasted attempts and money, failed votes that a pause would have saved), a quota problem that looks like hours of flakiness, and stored vote data that under reports how many requests a vote really took.

## Options considered

### Option 1: Fix in place inside the OpenAI adapter

Keep the SDK at zero retries and put the retry loop, a per model limiter, and the cooldown directly in `OpenAILLMClient.complete`, next to the semaphore it already holds.

**Pros**:
- Fewest new files and no new wrapper type; the semaphore is already there.
- Everything about talking to OpenAI sits in one class.

**Cons**:
- `FakeLLMClient` bypasses the adapter, so every pipeline test, and the burst proof, would run without the policy, or the fake would need a copy of it.
- The adapter mixes SDK translation with pacing and retry policy, so it grows past what one reader can hold, and a second provider would need the policy written again.

### Option 2: A wrapper client and a per process limiter (chosen)

A `RetryingLLMClient` implements the same `LLMClient` protocol and wraps any client: the real adapter in production, the fake in tests. A pure function decides each retry from a rule table; a `RateLimiter` holds the in flight semaphore, a sliding window per model for RPM and TPM, and a per model cooldown. Limits are each process's share of the key's limit.

**Pros**:
- Pipeline code keeps calling `LLMClient.complete` and never learns about the wrapper; the dependency rule holds without change.
- The policy runs over the fake, so the 1,200 call burst and every failure kind are proved offline on virtual time.
- The rule table is a pure function, which is the project's style (majority vote, failure_action) and the easiest thing to test exhaustively.

**Cons**:
- The per process share is a manual setting: with N workers you divide the key's limit by N yourself, and nothing enforces it across processes.
- One more layer to read when following a call, and the semaphore moves out of the adapter, so spec 0001's description goes stale.

### Option 3: A shared limiter in Postgres

Same wrapper, but the windows live in one Postgres table that every process updates in a transaction before each request, so the limit is exact across all workers.

**Pros**:
- Exact global limit whatever the number of workers; no manual division.
- Uses the infrastructure already there; no Redis.

**Cons**:
- Every LLM call adds a database round trip and a hot row that every worker contends on; at the 1,200 call peak that is the busiest table in the system.
- When the database is slow or down, LLM calls stop too, coupling two failure domains that are separate today; and the limiter code needs locking, clock, and cleanup logic that is easy to get subtly wrong.

### Option 4: A retry library (tenacity, or the SDK's own retries) plus a semaphore

Use a general retry decorator for backoff and keep only a semaphore sized from RPM times latency.

**Pros**:
- Battle tested backoff code; very little to write.
- Familiar to most Python engineers.

**Cons**:
- Does not pace by RPM or TPM or by model, and has no shared cooldown, so the burst still hits the wall; sizing a semaphore from latency drifts whenever latency changes.
- The project's rules (one bad output retry inside a shared attempt budget, quota aborts, `attempts` reported back) would be expressed as callbacks around the library, which is less clear than a 10 row table.

## Rationale

Option 2 is the one that satisfies the dependency rule and the offline testing rule at once. The policy has to cover every LLM call (the brief and the scope row both say "every"), and the only object every caller already shares is the `LLMClient` protocol. Wrapping it means extract, verify, synth, the judge, `ping`, and the worker all get the same behaviour with no change in the pipeline, and the fake goes through the same code as production, so the burst and failure proof is real evidence rather than a test of a mock. Option 1 fails that second test; Option 4 cannot express pacing by model or the shared cooldown that the burst needs.

The per process share over Option 3 is a deliberate trade of exactness for independence. The brief caps worker count by the rate limit anyway, so the number of workers is a number you already choose; dividing a limit by it is one line in `.env`. The 429 cooldown is the safety net when the division is off: it costs some wasted requests, never correctness. Option 3 would make every LLM call depend on the database and put a contended row on the hottest path, which is the kind of coupling that pages someone at 2am. It stays as a documented next step if measured 429 rates ever show the share is too wasteful.

The limiter uses a **sliding window log** rather than the token bucket named during the design conversation. A token bucket whose capacity equals the per minute limit can admit a full bucket at once and then refill a full minute's worth over the next 60 seconds, so any 60 second window can see up to twice the limit; that would fail the Done when ("never exceeds the configured limit"). A log of the last minute's sends per model is exact over any 60 second window, is small (at most `rpm` entries per model), and makes the proof a direct check. It allows a full minute's burst at once, which the provider accepts within its own limit, and the cooldown covers the case where it doesn't.

Admission is **first come, first served per model**, through one `asyncio.Lock` per model held while the head of the queue waits for the window or cooldown. The first draft polled (take the semaphore, check, release, sleep, try again), which the cross check showed would wake all ~1,200 waiters at every window rollover, let new calls overtake old ones, and starve any request bigger than the free token headroom, since smaller requests would always take the room first. With a queue only the head sleeps on a timer, order is strict, and a large request waits its turn instead of forever. Runner up: an explicit waiter deque with one timer per model, which is the same behaviour with more code.

A 429 on a request that was **already on the wire** when another call's 429 started the cooldown is not charged against the call's budget. Up to `max_in_flight` requests can be in flight when the provider says stop, and each will get its own 429; charging all of them would let one rate limit episode exhaust calls that only failed once for real. A hard ceiling of `2 × max_attempts` requests keeps that rule from looping. Runner up: charge every 429 and accept the waste, which is simpler but turns one wall into many failed votes.

A few smaller calls, each with its runner up:
- **Full jitter** (a random wait between 0 and the capped exponential) over equal or decorrelated jitter, because it spreads a herd of retries best and is simplest to test with an injected random. Runner up: equal jitter, which waits at least half the cap but bunches more.
- **`Retry-After` plus jitter** for the call that got the 429, and `Retry-After` alone for the cooldown, so the waiting calls do not all wake on the same millisecond. Runner up: `max(retry_after, jitter)`, which wakes every retried call together.
- **Bad output and refusal retries are immediate** (no backoff): neither is a load problem, and the brief says "retry once". They count inside the same 4 request budget so no call can exceed it.
- **`LLMIncomplete` is not retried**: the same `max_output_tokens` truncates the same way, so it is a config problem to surface, not a blip.
- **Token estimate = characters / 4 + `max_output_tokens`**, corrected to actual usage after a success, because providers charge the requested output cap against TPM at request time and four characters per token is the usual English average. Runner up: a real tokenizer, which is more exact but adds a dependency and a model specific encoding for little gain over the correction.
- **The semaphore moves into the limiter and is released while waiting**, so the send time in the window is the real send time and a call waiting on one model's window never blocks another model's call. Runner up: leave it in the adapter, which would hold slots during waits and starve extract behind a verify burst.
- **Remove `sdk_max_retries` rather than default it to 0**, so two retry layers can never stack again by a stray env var.
- **The judge loses its bad output branch too**, beyond the synth change chosen in the conversation, because it has the identical pattern and "one rule everywhere" was the reason for that choice.
