# 0003. Claim verification by strict majority voting

**Date**: 2026-12-15
**Status**: In Progress

## Summary

This spec designs the second pipeline step. Every extracted claim is checked by k independent model calls ("votes", k=3 by default) with the `verify@v1` prompt, all fired in parallel under the existing concurrency cap. A verdict needs a strict majority of all k votes. A real split means `unverifiable`, and a split caused by failed calls marks the claim `failed`, so "unverifiable" always means a judgment and never an outage. It ships as a pure `verify_claims()` function plus a `factcheck verify` command that runs extract and verify on an article and prints each verdict with its vote breakdown.

## Context

> ⚠️ Premise note: voting k times with the same model, at reasoning effort `none` and default sampling, may produce nearly identical votes. If it does, agreement is almost always 3/3 and the "confidence" carries little signal. Same model voting also fixes random errors, not systematic ones (BRIEF §7): three votes can agree and all be wrong. This design still ships voting as specified, but it records everything M1 needs to test the premise (agreement per claim, the vote's self reported confidence, accuracy by agreement level). Treat "is agreement informative?" as a question for M1 to answer, not a given.

Extraction (spec 0002) hands over a list of self contained claims with IDs, order, and spans. Each claim now needs a verdict (`supported`, `refuted`, `unverifiable`), a confidence, a short justification, and the full vote breakdown (BRIEF §1). BRIEF §5.2 fixes the prompt and says confidence comes from vote agreement, with the model's own number as a secondary signal only.

Four forces shape the design:

- **Call volume and rate limits.** A 20 claim article means 60 verify calls. The peak is 1,200 calls in a burst (BRIEF §2). Spec 0001 already put a semaphore in the adapter (`llm.max_in_flight`, default 16), so in flight calls are capped. The verify step decides how tasks are laid out under that cap.
- **Partial failure is normal.** Out of 60 calls, some will time out, hit rate limits, or return malformed output even after the SDK's own retries (`llm.sdk_max_retries`). Under the brief's rule "correctness over latency", a failed call must never quietly turn into a judgment. Failed calls also must not sink the whole article.
- **Honest metrics.** M1 tracks the unverifiable rate, accuracy, and accuracy by agreement level (BRIEF §9). If outages or refusals are counted as `unverifiable`, those numbers lie. If failed votes vanish, #8 (one row per claim and sample) and #13 (fault injection) can't see them.
- **Downstream contracts.** #5 needs final verdicts and totals computed in code. #8 needs every vote with its provenance (prompt ID, model snapshot, tokens, raw response). #10 needs each (claim, sample) pair as an independent unit, so a resumed run redoes only missing votes. #12 will replace any retry logic added now.

Input is trusted in v1 (BRIEF §1). Verification uses the model's internal knowledge only; web search is v2.

## Requirements

**User stories**:
- As the pipeline, I want every claim turned into a verdict with an agreement based confidence and its full vote breakdown, so the report (#5) and storage (#8) get final, explainable results.
- As the developer, I want `factcheck verify article.md` to show me each claim's verdict and votes, so I can judge `verify@v1` by eye before the eval harness exists.

**Acceptance criteria**:
- **AC-1**: `verify_claims(article_id, claims, *, client=..., settings=...)` returns a `VerificationResult` with exactly one `ClaimVerdict` per input claim, in ascending `idx` order. Each holds exactly `k = settings.votes_k` votes with `sample_idx` running `0..k-1`, and `counts` summing to k. Input order does not matter; claims are sorted by `idx`. `ValueError` is raised before any LLM call when any of these holds:
  - the `article_id` argument does not match `^[0-9a-f]{64}$`;
  - a claim's `article_id` differs from the argument;
  - two claims share an `id`;
  - two claims share an `idx`.
- **AC-2**: A verdict wins when its count among `ok` votes is more than `k / 2` (2 of 3, 3 of 5). The claim is then `verified` with that verdict, `agreement = count / k`, and `confidence = "high"` when count equals k, otherwise `"medium"`.
- **AC-3**: When no verdict wins and no vote failed, the claim is `verified` with verdict `unverifiable`, `confidence = "low"`, `agreement = top count / k`, and a code written `justification` of the form `Votes split: 1 supported, 1 refuted, 1 unverifiable` (zero counts omitted).
- **AC-4**: When no verdict wins and at least one vote failed, the claim's `status` is `failed`, and `verdict`, `agreement`, `confidence`, and `justification` are all null. A winning majority still wins when other votes failed (2 supported plus 1 failed at k=3 is `supported`, `medium`, agreement 0.67).
- **AC-5**: For a winning verdict, `justification` is the stripped `reasoning` of the lowest `sample_idx` vote that is `ok`, voted for the winner, and has non empty reasoning. If every winning vote's reasoning is empty, `justification` is `No reasoning given.`
- **AC-6**: Each vote is one `LLMClient.complete` call with `schema=VerifyAnswer`, `prompt_id=settings.prompt_id("verify")`, the verify step's `model`, `effort`, and `max_output_tokens`, no `temperature`, and no `seed`. The prompt is rendered with `claim_text=claim.text` only. An `ok` vote copies `prompt_id`, the provider `model` snapshot, `tokens_in`, `tokens_out`, and `raw_response` from the `LLMResult` of its successful attempt. It maps the uppercase LLM verdict to the lowercase domain verdict through a typed dict (not `.lower()`), and strips `reasoning`. It clamps `confidence` into [0, 1]: a NaN becomes 0.0, below 0 becomes 0.0, above 1 becomes 1.0. Any clamp logs `verify.confidence_clamped` with `raw_value`. A vote's `latency_ms` is the wall time across all its attempts, for `ok` and `failed` votes alike.
- **AC-7**: All k times n (claim, sample) tasks start together in one `asyncio.TaskGroup`. Concurrency is bounded only by the client's semaphore (`llm.max_in_flight`). With a `FakeLLMClient` built on `Semaphore(2)` and a delay, 3 claims at k=3 give `max_in_flight_seen == 2`, and every task completes.
- **AC-8**: `LLMBadOutput` on a vote triggers exactly one immediate retry of the same request. On the retry:
  - success gives an `ok` vote with `attempts = 2`;
  - `LLMRequestError` aborts the run, exactly as on a first attempt (AC-10);
  - any other `LLMError`, including a second `LLMBadOutput`, gives a `failed` vote with `attempts = 2`.

  A failed vote's `error_type`, `error`, and `raw_response` always come from its last attempt.
- **AC-9**: `LLMRateLimited`, `LLMTimeout`, `LLMServerError`, `LLMRefused`, `LLMIncomplete`, and any other `LLMError` except `LLMRequestError` and a first `LLMBadOutput` make the vote `failed` with `attempts = 1`, `error_type` set to the exception class name, and `error` set to its message. No retry happens in code. The claim's other votes and all other claims are unaffected.
- **AC-10**: `LLMRequestError` on any vote cancels every remaining task and propagates out of `verify_claims` as a bare `LLMRequestError` after a `verify.aborted` log line. If several were raised, any one of them is raised (failure order isn't deterministic). No partial result is returned. The bare re-raise holds when every exception in the group is an `LLMRequestError`. If a non `LLMError` exception (a bug) occurs in the same group, the `ExceptionGroup` propagates unchanged.
- **AC-11**: An empty claim list returns a `VerificationResult` with no verdicts, all totals 0, and zero LLM calls. It renders no prompt, so AC-13 doesn't apply, and it still logs `verify.started` and `verify.completed`.
- **AC-12**: `VerificationResult.totals` counts claims by outcome (`supported`, `refuted`, `unverifiable`, `failed`) and sums to the claim count. `tokens_in` and `tokens_out` are summed over `ok` votes. `latency_ms` is the wall clock time of the whole `verify_claims` call.
- **AC-13**: For a non empty claim list, every prompt is rendered before the first LLM call. A `PromptError` (missing or unlocked `verify@v1`) propagates with zero calls made.
- **AC-14**: `factcheck verify <path | ->` works in this order:
  1. Read the article with `read_article()`, as `factcheck extract` does.
  2. Render `verify@v1` once with a placeholder `claim_text`, so a missing or unlocked prompt exits 2 before the extract call is paid for.
  3. Inside one `asyncio.run`, build one client with `build_llm_client` and run `extract_claims`, then `verify_claims(extraction.article_id, extraction.claims, ...)`. Close the client with one `aclose()` in `finally`.

  `verify_claims` is called even with zero claims (it makes no calls).

  Table mode prints a Rich table titled `verdicts (<verification prompt_id>)` with these columns:
  - `#` (`idx`);
  - claim;
  - verdict (`supported`, `refuted`, `unverifiable`, or `failed`);
  - confidence: `f"{confidence} {round(agreement * k)}/{k}"` (for example `high 3/3`, `medium 2/3`, `low 1/3`), or `n/a` for a failed claim;
  - votes: `S{supported} R{refuted} U{unverifiable} F{failed}` from `counts`;
  - justification: whitespace collapsed to single spaces, then `truncate(text, 80)`. For a failed claim, show the sorted distinct `error_type`s of its failed votes joined by `"; "` (display only, never stored).

  Every cell is a `rich.text.Text`.

  A footer follows as one `Text` of three lines:
  1. `{n} claims · supported {s} · refuted {r} · unverifiable {u} · failed {f} · k {k}`
  2. `models {sorted distinct ok vote snapshots joined by ", " or "none"} · prompts {extract prompt_id}, {verify prompt_id}`
  3. `tokens in/out {extract + verify in}/{extract + verify out} · latency {extract + verify latency_ms} ms`

  With `--json`, stdout holds only `json.dumps({"extraction": extraction.model_dump(mode="json"), "verification": verification.model_dump(mode="json")}, indent=2)`, with no wrapper model.

  Zero extracted claims prints the existing extract notice on stderr (a shared helper, reused by both commands). Table mode then prints an empty table plus the footer, and `--json` includes the empty `VerificationResult`.

  Exit codes:
  - 2 for unreadable input, `ArticleInputError`, `ConfigError`, or `PromptError` (as in `extract`);
  - 1 for any `LLMError` raised, from extraction or as an `LLMRequestError` abort. For `LLMIncomplete` from extraction, show the existing `FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS` hint.
  - 1 after printing the full output when any claim is `failed`. A stderr notice names the count. If any failed vote is `LLMIncomplete`, it adds `Try raising FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS.`
  - 0 otherwise, including zero claims.

  A `ValueError` from `verify_claims` is a bug and is deliberately not mapped.
- **AC-15**: Live test (`-m live`): the 9 claims in `tests/fixtures/claims/verify_sample.json` (3 well known true, 3 well known false, 3 unknowable) are verified with the real model. Every claim is `verified`, and at least 8 of 9 verdicts match the expected label. The builder writes and commits the fixture. True and false claims are stable, long established facts (no events near the model's knowledge cutoff, no figures that change over time). Unknowable claims are private or unrecorded facts (for example a named private person's breakfast on a given day). The fixture is not a prediction.
- **AC-16**: `prompts/verify/v1.j2` encodes the [BRIEF §5.2](../BRIEF.md) prompt text, verdict definitions, and both rules verbatim, plus the three added lines given under **Prompt `verify@v1`** below, with the claim inside `<claim>` tags. It is locked in `prompts/lock.json` before the feature is marked done.
- **AC-17**: Logging goes through structlog only. Claim text, reasoning, and exception messages (`str(exc)`, which can echo model text) are never logged; error types are.
  - `verify_claims` binds `article_id`, `prompt_id`, and `model` (requested).
  - Each vote task also binds `claim_id` and `sample_idx` via `structlog.contextvars.bound_contextvars`.
  - Events and fields:
    - `verify.started` (info): `claims`, `k`, `planned_calls`.
    - `verify.bad_output_retry` (info): bound fields only.
    - `verify.confidence_clamped` (warning): `raw_value`.
    - `verify.vote_failed` (warning): `error_type`, `attempts`.
    - `verify.claim_failed` (warning, logged after the tally, outside vote tasks): `claim_id` passed explicitly, `failed_votes`.
    - `verify.aborted` (error): `error_type`.
    - `verify.completed` (info): `supported`, `refuted`, `unverifiable`, `failed`, `tokens_in`, `tokens_out`, `latency_ms`.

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

## Decision

**Chosen option**: Option 1: Flat (claim, sample) tasks, fixed k, strict majority of k.

Build `verify_claims()` in `pipeline/verify.py` as one `TaskGroup` over every (claim, sample) pair, with the tally as a pure function in `pipeline/voting.py`, and expose it through `factcheck verify`.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for the model validators · `openai-docs` (`openai/skills`, `.agents/skills/openai-docs/`) for Structured Outputs schema limits on `VerifyAnswer`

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

## Feature design

**Data model sketch** (pure Pydantic in `models.py`; nothing is persisted until #8):

| Entity | Field | Type | Rules |
|---|---|---|---|
| `VerifyAnswer` (LLM schema) | `verdict` | `Literal["SUPPORTED","REFUTED","UNVERIFIABLE"]` | first field, so the verdict comes before the reasoning (BRIEF §5.2) |
| | `confidence` | `float` | no schema bounds; clamped to [0, 1] in code |
| | `reasoning` | `str` | 1 to 3 sentences (prompt instruction, not enforced) |
| `type Verdict` | | `Literal["supported","refuted","unverifiable"]` | domain verdict, lowercase |
| `type ConfidenceLabel` | | `Literal["high","medium","low"]` | |
| `Vote` | `claim_id` | `str` | **FK** to `Claim.id`; `(claim_id, sample_idx)` unique (the #8 key) |
| | `sample_idx` | `NonNegativeInt` | `0..k-1` |
| | `status` | `Literal["ok","failed"]` | |
| | `verdict` | `Verdict \| None` | set if and only if `ok` |
| | `self_confidence` | `float \| None` | set if and only if `ok`; `0 <= x <= 1` |
| | `reasoning` | `str \| None` | set if and only if `ok`; stripped, may be empty |
| | `attempts` | `Literal[1, 2]` | |
| | `error_type`, `error` | `str \| None` | both set if and only if `failed` |
| | `prompt_id` | `str` | always set |
| | `model` | `str` | provider snapshot if `ok`, requested model if `failed` |
| | `tokens_in`, `tokens_out` | `NonNegativeInt` | from the successful attempt's `LLMResult` if `ok`, `0` if `failed` |
| | `latency_ms` | `NonNegativeInt` | wall time across all attempts, `ok` or `failed` |
| | `raw_response` | `str \| None` | `LLMResult.raw_response` if `ok` (never null); the last attempt's `LLMError.raw_response` (may be null) if `failed` |
| `VerdictCounts` | `supported`, `refuted`, `unverifiable`, `failed` | `NonNegativeInt` | vote counts on a claim, claim counts on a result |
| `ClaimVerdict` | `claim_id` | `str` | **PK** and **FK** to `Claim.id` (1:1) |
| | `status` | `Literal["verified","failed"]` | |
| | `verdict` | `Verdict \| None` | set if and only if `verified` |
| | `agreement` | `float \| None` | `count / k`, set if and only if `verified` |
| | `confidence` | `ConfidenceLabel \| None` | set if and only if `verified` |
| | `justification` | `str \| None` | set if and only if `verified` |
| | `counts` | `VerdictCounts` | sums to `len(votes)` |
| | `votes` | `list[Vote]` | 1:N, sorted by `sample_idx`, all with this `claim_id` |
| `VerificationResult` | `article_id` | `str`, 64 hex chars | **PK**, equals `ExtractionResult.article_id` (1:1) |
| | `verdicts` | `list[ClaimVerdict]` | 1:N, in claim `idx` order |
| | `totals` | `VerdictCounts` | sums to `len(verdicts)` |
| | `k` | `PositiveInt` | `settings.votes_k` at run time |
| | `prompt_id` | `str` | `settings.prompt_id("verify")` |
| | `model` | `str` | requested model; snapshots live on each vote |
| | `tokens_in`, `tokens_out` | `NonNegativeInt` | sums over `ok` votes |
| | `latency_ms` | `NonNegativeInt` | wall clock of the call |

Validators (`model_validator(mode="after")`, as `Claim` does; `Claim` and `ExtractionResult` are unchanged):
- **`Vote`**: if `ok`, then `verdict`, `self_confidence` (with `0 <= x <= 1`), `reasoning`, and `raw_response` are set, and `error_type` and `error` are null. If `failed`, then `verdict`, `self_confidence`, and `reasoning` are null, `error_type` and `error` are set, and the tokens are 0.
- **`ClaimVerdict`**:
  - every vote has this `claim_id`;
  - `sample_idx` values are unique and ascending;
  - `counts` equals the actual tally of the votes (ok votes per verdict, failed votes);
  - if `verified`, then `verdict`, `agreement`, `confidence`, and `justification` are all set; if `failed`, all four are null.

  It holds no `k`, so the "exactly k votes" rule is enforced by `tally` and `VerificationResult`.
- **`VerificationResult`**: every verdict holds exactly `k` votes. `totals` equals the count of verdicts by outcome (a `verified` claim counts under its verdict, a `failed` claim under `failed`). `tokens_in` and `tokens_out` equal the sums over `ok` votes.

**State transitions**:
- Vote: `attempt 1` → `ok` | `failed` | (on `LLMBadOutput`) `attempt 2` → `ok` | `failed`. On `LLMRequestError` the whole run aborts.
- Claim: tallied once all its k votes exist → `verified` (with a verdict) | `failed`. A `pending` state arrives with #8, when a claim can exist without votes.

**Tally rule** (`pipeline/voting.py`, pure: `tally(claim_id: str, votes: Sequence[Vote], k: int) -> ClaimVerdict`):
1. Count `ok` votes per verdict and failed votes into `VerdictCounts`.
2. If some verdict has `count > k / 2`, the claim is `verified` with that verdict. `agreement = count / k`, `confidence = "high" if count == k else "medium"`, and the justification follows AC-5.
3. Else, if `counts.failed > 0`, the claim is `failed`, with all four outcome fields null.
4. Else the claim is `verified` with verdict `unverifiable`, `confidence = "low"`, `agreement = max count / k`, and the split justification from AC-3. The order in the text is supported, refuted, unverifiable, and zero counts are omitted.

`tally` raises `ValueError` if `len(votes) != k` or the vote `claim_id`s differ. That is a caller bug.

**API surface**:

| Surface | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `verify_claims(article_id: str, claims: Sequence[Claim], *, client: LLMClient, settings: Settings) -> VerificationResult` | async function, `pipeline/verify.py` | article ID (req), claims (req, may be empty), client, settings | `VerificationResult` | none (in process) | `ValueError` (malformed or mismatched article ID, duplicate claim `id` or `idx`, before spend) · `PromptError` (before spend) · `LLMRequestError` (abort) |
| `tally(claim_id: str, votes: Sequence[Vote], k: int) -> ClaimVerdict` | pure function, `pipeline/voting.py` | claim ID, its k votes, k | `ClaimVerdict` | none | `ValueError` (wrong vote count or mixed claim IDs) |
| `factcheck verify <path \| ->` `[--json]` | Typer command, `cli.py`; argument typed `str`, flag parameter named `json_out` | file path or `-` for stdin | table plus footer, or JSON, on stdout; notices and errors on stderr | local, uses `OPENAI_API_KEY` | exit 2: input, `ConfigError`, `PromptError` · exit 1: any `LLMError` raised, or one or more `failed` claims |

**Processing order inside `verify_claims`**:
1. Start the wall clock. Validate the input (AC-1). Bind `article_id`, `prompt_id`, and `model` (requested) via `bound_contextvars`. Sort claims by `idx`. Render one message list per claim with `render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, claim_text=claim.text)` (AC-13; nothing to render when empty). Log `verify.started`.
2. In one `async with asyncio.TaskGroup()`, create one task per (claim, sample) in that order, kept as `tasks: list[tuple[Claim, int, asyncio.Task[Vote]]]`. Each task binds `claim_id` and `sample_idx`, starts a vote timer, then runs `_vote()`:
   - call `client.complete(...)` (AC-6);
   - on `LLMBadOutput` on attempt 1, log `verify.bad_output_retry` and call again (AC-8);
   - on `LLMRequestError` on any attempt, raise (AC-10);
   - on any other `LLMError`, log `verify.vote_failed` and return a failed `Vote` built from that exception (AC-8, AC-9);
   - on success, map the verdict through `_VERDICT: dict[Literal["SUPPORTED","REFUTED","UNVERIFIABLE"], Verdict]`, clamp the confidence (NaN to 0.0), strip the reasoning, and return an `ok` `Vote`.
3. Wrap the `TaskGroup` in `try` / `except* LLMRequestError as group:` (typed `ExceptionGroup[LLMRequestError]`). Log `verify.aborted` with `error_type`, then `raise group.exceptions[0] from group`.
4. Read each `task.result()`, group the votes by claim, and call `tally` for each, in `idx` order. Log `verify.claim_failed` (with `claim_id` passed explicitly) for each failed claim. Build `VerdictCounts` with explicit keyword fields, never `setattr`.
5. Compute `totals`, token sums, and `latency_ms` (AC-12). Log `verify.completed`.

**Prompt `verify@v1`** (`prompts/verify/v1.j2`, one user message, variable `claim_text`): the prompt in [BRIEF §5.2](../BRIEF.md) copied verbatim (intro, `<claim>{{claim_text}}</claim>`, the three verdict definitions, and both rules), followed by these three lines verbatim under its rules:
- "`reasoning`: 1 to 3 sentences explaining the verdict."
- "`confidence`: your probability, from 0 to 1, that your verdict is correct."
- "Judge the claim exactly as written. Do not correct it into a nearby true claim."

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| `verify_claims` | `k` | `settings.votes_k` (spec 0001, odd, default 3) |
| | prompt ID | `settings.prompt_id("verify")` (`FACTCHECK_VERIFY__PROMPT`) |
| | model, effort, output cap | `settings.verify.model` / `.effort` / `.max_output_tokens` (spec 0001) |
| | concurrency cap | `settings.llm.max_in_flight`, enforced by the client's semaphore (spec 0001) |
| | prompt variable `claim_text` | `Claim.text` (spec 0002) |
| | `article_id` | input param; must equal every `Claim.article_id` |
| | vote `verdict`, `self_confidence`, `reasoning` | `LLMResult.parsed` (`VerifyAnswer`): verdict lowercased, confidence clamped, reasoning stripped |
| | vote `model`, tokens, `raw_response` | the successful attempt's `LLMResult` if `ok`; requested model, 0, and the last attempt's `LLMError.raw_response` if `failed` |
| | vote `latency_ms` | `time.perf_counter()` around all of the vote's attempts |
| | vote `error_type`, `error` | the last attempt's `type(exc).__name__`, `str(exc)` (stored, never logged) |
| | clamp log `raw_value` | `VerifyAnswer.confidence` before clamping |
| | vote `attempts` | counted in `_vote` |
| | claim `verdict`, `agreement`, `confidence`, `justification`, `counts` | derived by `tally` (AC-2 to AC-5) |
| | `totals` | derived: claim outcomes counted |
| | `tokens_in`, `tokens_out` | derived: sums over `ok` votes |
| | `latency_ms` | `time.perf_counter()` around the call |
| | retry count for bad output | `BAD_OUTPUT_RETRIES = 1` constant in `pipeline/verify.py` |
| `factcheck verify` | article text | `read_article()` in `cli.py` (spec 0002) |
| | claims | `extract_claims(...)` (spec 0002) |
| | prompt check before extract | `render(settings.prompt_id("verify"), allow_unlocked=settings.allow_unlocked_prompts, claim_text="x")` |
| | confidence cell `high 3/3` | `f"{ClaimVerdict.confidence} {round(ClaimVerdict.agreement * k)}/{k}"` with `k = VerificationResult.k`; `n/a` when failed |
| | votes cell `S2 R1 U0 F0` | `ClaimVerdict.counts` |
| | justification cell for a failed claim | sorted distinct `Vote.error_type` over its failed votes, joined by `"; "` |
| | table title | `VerificationResult.prompt_id` |
| | footer totals and k | `VerificationResult.totals`, `.k`, `len(verdicts)` |
| | footer model snapshot(s) | sorted distinct `Vote.model` over `ok` votes joined by `", "` (`none` if empty), plus `ExtractionResult.model` |
| | footer prompt IDs | `ExtractionResult.prompt_id`, `VerificationResult.prompt_id` |
| | footer tokens and latency | `ExtractionResult` plus `VerificationResult` sums |
| | zero claims notice | the shared helper holding the existing extract notice text |
| | failed claims notice and exit 1 | `VerificationResult.totals.failed > 0`; hint if any failed vote has `error_type == "LLMIncomplete"` |
| live test (AC-15) | claims and expected verdicts | `tests/fixtures/claims/verify_sample.json`: list of `{"text": str, "expected": Verdict}`; claims built in the test with `article_id = article_id_for(fixture file text)` |

**Key invariants**:
- No LLM output ever sets a claim ID, sample index, agreement, confidence label, final verdict, or count. The model only votes (the AGENTS.md rule).
- Every claim has exactly k votes with unique `sample_idx` `0..k-1`, failed votes included.
- `unverifiable` as a claim verdict always comes from model judgment: a winning `UNVERIFIABLE` majority, or a full split with zero failures. Never from a failure.
- `totals` sums to the claim count, and each claim's `counts` sums to k.
- At most `llm.max_in_flight` calls are in flight at any time (the adapter's semaphore). `verify_claims` adds no second cap.
- Each vote makes at most 2 calls, and only after a first `LLMBadOutput`.
- Input or prompt errors make zero calls. An abort returns nothing partial.

**Security model**: local, single user CLI and library; no auth surface. Claims come from trusted articles (BRIEF §1), and `<claim>` delimiters are the only injection measure (v2 adds input classification). The only secret is `OPENAI_API_KEY` (spec 0001). Claim text and reasoning are never logged, only IDs, counts, and error types.

**Configuration required**: none new. Verify uses the existing `FACTCHECK_VOTES_K`, `FACTCHECK_VERIFY__MODEL`, `__EFFORT`, `__PROMPT`, `__MAX_OUTPUT_TOKENS`, and `FACTCHECK_LLM__MAX_IN_FLIGHT` from spec 0001.

**Test scripting**: `FakeLLMClient` keeps one shared FIFO queue per `prompt_id`. All vote tasks share `verify@v1`, so the order things are popped depends on scheduling. Use the queue form only for uniform scenarios (every vote gives the same outcome). For anything aimed at one claim or one vote, add a test helper in `tests/` (for example `per_claim_responder(outcomes: Mapping[str, Sequence[Outcome]]) -> Responder`). It finds the claim text in `call.messages[0].content`, keeps a call counter per claim text, and returns that claim's next scripted outcome. Use distinct claim texts that are not substrings of each other.

**Critical test scenarios** (offline with `FakeLLMClient` unless marked live):
- Happy path: 3 claims, k=3, scripted unanimous votes. One verdict per claim in `idx` order, 9 calls each with `schema=VerifyAnswer`, `prompt_id="verify@v1"`, no temperature or seed, the claim text in the rendered message, and provenance copied. Verifies **AC-1**, **AC-6**, **AC-12**.
- Tally (pure unit tests on `tally`):
  - 3/3 gives `high`, agreement 1.0;
  - 2/1 gives `medium`, agreement 2/3, and the justification from the lower winning sample;
  - S/R/U gives `unverifiable`, `low`, and `Votes split: 1 supported, 1 refuted, 1 unverifiable`;
  - 2 supported plus 1 failed gives `supported`, `medium`;
  - 1 supported, 1 refuted, 1 failed gives `failed` with null fields;
  - 1 ok plus 2 failed gives `failed`;
  - k=5 with 2/2/1 gives `unverifiable`;
  - k=5 with 3 supported plus 2 failed gives `supported`;
  - an empty reasoning on the lowest winning vote falls through to the next winning vote's reasoning; all winning reasonings empty gives `No reasoning given.`;
  - a wrong vote count raises `ValueError`.

  Verifies **AC-2**, **AC-3**, **AC-4**, **AC-5**.
- Concurrency: `FakeLLMClient(semaphore=Semaphore(2), delay_s=0.01)` with 3 claims at k=3 gives `max_in_flight_seen == 2` and all 9 votes. Verifies **AC-7**.
- Bad output (per claim responder). Verifies **AC-8**:
  - a first `LLMBadOutput` then success gives `ok` with `attempts == 2`, and `latency_ms` covers both attempts;
  - two `LLMBadOutput`s give `failed` with `attempts == 2`;
  - `LLMBadOutput` then `LLMTimeout` gives `failed`, `attempts == 2`, `error_type == "LLMTimeout"`;
  - `LLMBadOutput` then `LLMRequestError` aborts.
- Transient failures (per claim responder): each of `LLMRateLimited`, `LLMTimeout`, `LLMServerError`, `LLMRefused`, and `LLMIncomplete` on one vote gives a `failed` vote with `attempts == 1` and the right `error_type`, while other claims stay unaffected. Verifies **AC-9**.
- Failure case, abort: `FakeLLMClient(responder, semaphore=Semaphore(2), delay_s=0.01)`, where the responder raises `LLMRequestError` on its 2nd invocation. Then:
  - `verify_claims` raises `LLMRequestError` (not an `ExceptionGroup`);
  - no result is returned;
  - `len(fake.calls) < 9`;
  - `fake.in_flight == 0`.

  Verifies **AC-10**.
- Empty input: `[]` gives an empty result, zero calls, and both start and completed logs, even with the prompt missing. A malformed or mismatched `article_id`, or a duplicate claim `id` or `idx`, raises `ValueError` with zero calls. Verifies **AC-11**, **AC-1**.
- Prompt missing or unlocked (without `allow_unlocked_prompts`) gives `PromptError` with zero calls. Verifies **AC-13**.
- Confidence out of range: `1.7` is clamped to `1.0`, `-0.2` to `0.0`, and NaN to `0.0`, each with a `verify.confidence_clamped` log carrying `raw_value`. Verifies **AC-6**.
- Validators: a `Vote` marked `ok` with an `error_type` set is rejected; so is a `ClaimVerdict` whose `counts` disagree with its votes; so is a `VerificationResult` whose `totals` disagree with its verdicts. Verifies **AC-1**, **AC-12**.
- CLI:
  - the table prints with its title and three line footer, and a claim with `[x]` prints literally;
  - a failed claim shows its error types in the justification cell, prints the full output, then exits 1 with the stderr notice (plus the hint for `LLMIncomplete`);
  - `--json` parses back into both models, including the empty `VerificationResult` for zero claims;
  - `LLMRequestError` gives exit 1;
  - a missing `verify@v1` gives exit 2 with zero extract calls;
  - zero extracted claims gives exit 0, the notice, and no verify calls;
  - stdin `-` works.

  Verifies **AC-14**.
- Logging: captured logs show `claim_id` and `sample_idx` on vote events, `claim_id` on `verify.claim_failed`, and no claim text, reasoning, or exception message anywhere. Verifies **AC-17**.
- Live (`tests/live/test_verify_live.py`, marked `live`): the 9 claim fixture gives all claims verified and at least 8 of 9 correct. Verifies **AC-15**.
- Prompt: `verify@v1` renders with `claim_text`, and the lock test passes. Verifies **AC-16**.
- Auth/permission: not applicable (local CLI, no users).

## Build plan

Skateboard: slice 1 (steps 1 to 5) is a thin but complete `factcheck verify` you can run on a real article. Later slices make failure handling exact without changing its surface.

1. Add `VerifyAnswer`, `Verdict`, `ConfidenceLabel`, `Vote`, `VerdictCounts`, `ClaimVerdict`, and `VerificationResult` with their validators to `models.py`. Satisfies **AC-1**, **AC-2**, **AC-4**, **AC-6**.
2. Write the draft `prompts/verify/v1.j2`, unlocked for now (`FACTCHECK_ALLOW_UNLOCKED_PROMPTS=true` while drafting). Satisfies **AC-16**.
3. Build `pipeline/voting.py` with `tally` (the four step rule, the justification rules, the split text). Satisfies **AC-2**, **AC-3**, **AC-4**, **AC-5**.
4. Build `pipeline/verify.py`:
   - input validation and rendering every prompt first;
   - one `TaskGroup` over the flat (claim, sample) tasks, with every `LLMError` turned into a failed vote for now;
   - tally per claim, totals, token sums, wall clock;
   - the log events with bound context.

   Satisfies **AC-1**, **AC-6**, **AC-7**, **AC-9**, **AC-11**, **AC-12**, **AC-13**, **AC-17**.
5. Add `factcheck verify <path | ->`: the prompt check before extract, one client for both steps, the table, footer, `--json`, the shared zero claims notice and the failed claims notice, and exit codes. This is the usable skateboard. Satisfies **AC-14**.
6. Add the single `LLMBadOutput` retry with `attempts`, and the `LLMRequestError` abort through `except*` with cancellation. Satisfies **AC-8**, **AC-10**, **AC-14**.
7. Add the `per_claim_responder` test helper, then write the offline unit, validator, concurrency, failure, and CLI tests listed in Critical test scenarios (fake client, `Settings(allow_unlocked_prompts=True)` until step 8 locks the prompt). Satisfies **AC-1** to **AC-14**, **AC-17**.
8. Write `tests/fixtures/claims/verify_sample.json` and `tests/live/test_verify_live.py`. Run `uv run pytest -m live` and iterate the draft prompt until AC-15 passes, then run `uv run factcheck prompts lock` and commit `lock.json` with the prompt. Satisfies **AC-15**, **AC-16**.

## Consequences

**Positive**:
- Every claim's outcome is explainable from its k stored votes, and every number a reader sees (verdict, agreement, totals) is computed in code.
- `unverifiable` stays a pure model judgment, so M1's unverifiable rate and accuracy by agreement level are honest.
- The vote is the unit of work and is uniquely keyed by `(claim_id, sample_idx)`, so #8 and #10 can persist and resume per vote with no reshaping.
- One `factcheck verify` command gives a cheap loop for prompt work on real articles before #5 and #7 exist.

**Negative / tradeoffs**:
- k calls per claim always (60 for a typical article), even when the votes are trivially unanimous. Adaptive voting was declined until M1 measures it.
- Same model voting at default sampling may be near deterministic, so agreement may carry little signal (see the premise note). Three votes can also agree and be wrong.
- A single failed vote on a 1 to 1 claim turns it `failed`, where a third vote might have decided it. That's the price of never inventing a verdict. #10's resume (or a rerun today) fixes it.
- Tokens spent on a malformed first attempt are not counted (the error carries no usage), so `tokens_in` and `tokens_out` slightly undercount when retries happen.
- Without #8 there is no resume yet: a failed claim in Release 1 means rerunning the whole command, including extraction (which gives a different claim list).
- The retry and abort logic here is interim. #12 must replace the module constant and the error classification without changing the vote and claim outcomes defined here.

**Neutral**:
- `factcheck check` (#5) will call `extract_claims` and `verify_claims` directly; `factcheck verify` stays as a debugging command, as `extract` did.
- Logs from many claims interleave, because all tasks start together. Bound `claim_id` and `sample_idx` keep them separable.
- #8's `votes` table should gain `sample_idx`, `status`, `attempts`, `error_type`, and `error` beyond BRIEF's starting point, and #8's claims table should gain `agreement`, `justification`, and the confidence label.

## Follow-up

- [ ] M1 (#7): measure vote agreement and accuracy by agreement level. If agreement is almost always unanimous, test a `verify@v2`, temperature, or adaptive voting, and compare self reported confidence against agreement.
- [ ] #8 (data model): add `sample_idx`, `status`, `attempts`, `error_type`, `error` to `votes`, and `agreement`, `confidence`, `justification` to claims, with a unique `(claim_id, sample_idx)`.
- [ ] #10 (resumable worker): resume a `failed` claim by running only its failed votes, then tallying again.
- [ ] #12 (retry policy): replace `BAD_OUTPUT_RETRIES` and the error classification in `_vote` with the shared policy, keeping the outcome rules in AC-4 and AC-9.
- [ ] #5 (report): consume `VerificationResult.totals` directly as the synth totals, and show `failed` claims in the report instead of hiding them.
- [ ] M4: cross model voting extends `VerifyStep` to a model list; `Vote.model` already records which model cast each vote.
