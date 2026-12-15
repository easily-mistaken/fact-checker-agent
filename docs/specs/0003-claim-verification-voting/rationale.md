# 0003. Claim verification by strict majority voting: rationale

Decision record for [index.md](index.md). `/develop` doesn't need this file.

## Context

> ⚠️ Premise note: voting k times with the same model, at reasoning effort `none` and default sampling, may produce nearly identical votes. If it does, agreement is almost always 3/3 and the "confidence" carries little signal. Same model voting also fixes random errors, not systematic ones (BRIEF §7): three votes can agree and all be wrong. This design still ships voting as specified, but it records everything M1 needs to test the premise (agreement per claim, the vote's self reported confidence, accuracy by agreement level). Treat "is agreement informative?" as a question for M1 to answer, not a given.

Extraction (spec 0002) hands over a list of self contained claims with IDs, order, and spans. Each claim now needs a verdict (`supported`, `refuted`, `unverifiable`), a confidence, a short justification, and the full vote breakdown (BRIEF §1). BRIEF §5.2 fixes the prompt and says confidence comes from vote agreement, with the model's own number as a secondary signal only.

Four forces shape the design:

- **Call volume and rate limits.** A 20 claim article means 60 verify calls. The peak is 1,200 calls in a burst (BRIEF §2). Spec 0001 already put a semaphore in the adapter (`llm.max_in_flight`, default 16), so in flight calls are capped. The verify step decides how tasks are laid out under that cap.
- **Partial failure is normal.** Out of 60 calls, some will time out, hit rate limits, or return malformed output even after the SDK's own retries (`llm.sdk_max_retries`). Under the brief's rule "correctness over latency", a failed call must never quietly turn into a judgment. Failed calls also must not sink the whole article.
- **Honest metrics.** M1 tracks the unverifiable rate, accuracy, and accuracy by agreement level (BRIEF §9). If outages or refusals are counted as `unverifiable`, those numbers lie. If failed votes vanish, #8 (one row per claim and sample) and #13 (fault injection) can't see them.
- **Downstream contracts.** #5 needs final verdicts and totals computed in code. #8 needs every vote with its provenance (prompt ID, model snapshot, tokens, raw response). #10 needs each (claim, sample) pair as an independent unit, so a resumed run redoes only missing votes. #12 will replace any retry logic added now.

Input is trusted in v1 (BRIEF §1). Verification uses the model's internal knowledge only; web search is v2.

## Options considered

### Option 1: Flat (claim, sample) tasks, fixed k, strict majority of k

Every vote is its own task, and all k times n tasks start at once under the adapter's semaphore. A pure tally function turns each claim's k votes into a verdict: a strict majority of all k wins, a real split is `unverifiable`, and a split with failures is `failed`.

**Pros**:
- Matches BRIEF §4 rule 2 (a flat task list), so #10 can resume by running only the missing (claim, sample) pairs.
- The shortest wall clock time: one slow claim never holds back another claim's votes.
- Fixed k makes agreement comparable across claims (3/3 versus 2/3), which is exactly what M1's "accuracy by agreement level" needs.

**Cons**:
- Always spends k calls per claim, even when the first two votes already agree.
- Launching 60 tasks at once means many coroutines wait on the semaphore. This is cheap in asyncio, but logs from different claims interleave.

### Option 2: Per claim sequential votes (the BRIEF §4 sketch)

Each claim runs its k votes one after another inside one task (`for i in range(K)`), and claims run in parallel.

**Pros**:
- The simplest code. Votes for a claim are naturally grouped, and the tally runs as soon as a claim finishes.

**Cons**:
- Each claim takes k times as long, so with few claims and a large cap most capacity sits idle.
- A claim is the unit of work, not a vote, which works against #10's per vote resume and #8's one row per (claim, sample).

### Option 3: Adaptive voting (stop early on agreement)

Run 2 votes per claim, and run the third only if they disagree. At k=3 this saves up to a third of the verify spend on easy claims.

**Pros**:
- Fewer calls and tokens where the model is consistent, which is most claims if the premise note's worry is true.

**Cons**:
- Agreement stops meaning the same thing for every claim (2/2 versus 3/3 versus 2/3), so M1 can't compare accuracy by agreement level cleanly.
- It adds a second round per disputed claim (more latency), plus state that #10 must resume.
- It optimises cost before cost has been measured as a problem.

## Rationale

The brief's hard requirements (correctness over latency, survive partial failure, resume without redoing work) all point at the vote, not the claim, as the unit of work, which is Option 1. It is also the fastest layout under a fixed semaphore. Option 2 trades latency and resumability for code that is only a little simpler. Option 3 is a real cost saving, but it spends that saving on the one metric M1 most needs to read cleanly (accuracy by agreement level), before anyone knows whether verify cost matters. If M1 shows that agreement is almost always unanimous (the premise note), adaptive voting becomes the natural `v2` experiment, and the flat task layout supports it unchanged.

Counting a strict majority against all k votes, not against the votes that came back, keeps the meaning of a verdict stable under failure. 2 of 3 is 2 of 3 whether the third vote said something else or never arrived. When failures make a majority impossible, `failed` (not `unverifiable`) keeps infrastructure errors out of the unverifiable rate that BRIEF §7 warns can make the system look accurate by abstaining. For the same reason, refusals are failed votes and not `UNVERIFIABLE` ballots. Aborting on `LLMRequestError` stops a typo in a model name from burning 60 calls to produce 20 failed claims. Retrying `LLMBadOutput` once follows BRIEF §6, and it is the one transient error the SDK doesn't already retry.

Smaller calls made while writing this spec:
- **No second semaphore in `verify_claims`.** The adapter's semaphore is already the single cap shared by every step, and a second one would only hide the real limit. Runner up: a per step semaphore, worth adding only if extract and verify ever run concurrently in one process (#10).
- **`except* LLMRequestError` around the `TaskGroup`, re-raising the first one bare.** Callers and `cli.py` keep catching plain `LLMError` types, as AGENTS.md maps them. Other exception types (bugs) propagate as the `ExceptionGroup` the `TaskGroup` raises. Runner up: a custom `VerifyAborted` wrapper, which adds a type no caller needs.
- **Vote tasks catch transient errors and return a failed `Vote`; they never raise for them.** A raising task would cancel its siblings in the `TaskGroup`. Runner up: `asyncio.gather(return_exceptions=True)`, which loses structured cancellation for the abort path.
- **The bad output retry is a module constant (`BAD_OUTPUT_RETRIES = 1`), not a setting.** #12 replaces it with the shared policy, so a setting would be a config key with a short life. Runner up: `FACTCHECK_VERIFY__BAD_OUTPUT_RETRIES`.
- **`VerifyAnswer.confidence` has no schema bounds; code clamps it to [0, 1] (NaN becomes 0.0) and logs `verify.confidence_clamped`.** Strict Structured Outputs support for numeric bounds varies by model, and the value is secondary anyway. Runner up: treat an out of range value as `LLMBadOutput`, which would fail a vote over an unused number.
- **No worked example in `verify@v1`.** The call is short and runs 60 times per article, so an example multiplies input tokens, and the three verdicts are self explanatory. Runner up: one example per verdict, a `verify@v2` experiment for M1.
- **Every prompt is rendered before any call** (AC-13). Rendering is cheap, and it turns a missing or unlocked prompt into a zero spend error.
- **One `VerdictCounts` model serves both a claim's vote counts and the result's claim totals.** Same four fields, and #5 reads the totals directly. Runner up: two identical models, which AGENTS.md's "no duplicate DTOs" rule argues against.
- **`agreement` is stored unrounded** (`2 / 3`). Displays format it as `2/3`, and evals group by count. Runner up: round to 2 decimals, which loses exactness for no gain.
