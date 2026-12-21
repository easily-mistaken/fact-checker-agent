# 0011. One shared rate limit and retry policy for every LLM call

**Date**: 2026-12-20
**Status**: Accepted

## Summary

Every LLM call now goes through one wrapper client that does two jobs. It keeps each process under the provider's limits (requests per minute and tokens per minute, counted per model, plus the existing cap on calls in flight). It also retries the failures worth retrying: rate limits (429), timeouts, and server errors with a growing, randomised delay, and malformed or refused output once. When one call hits a 429, every call to that model in the process pauses until the provider says to go on, so a burst of 1,200 calls does not crash into the wall together. The pipeline code barely changes: verify, extract, synth, and the eval judge simply get the retries, and a vote now stores how many requests it really took.

## Requirements

**User stories**:
- As the operator, I want a burst of 20 articles to finish without the service going over the request and token limits I configured, so that I don't burn money and attempts on 429s.
- As the operator, I want a 429, a timeout, a 5xx, or a malformed answer to recover on its own when it is a blip, and to fail cleanly (a failed vote, then the worker's article retry) when it isn't, so that one bad minute never fails an article outright.
- As the operator, I want an exhausted quota or billing problem to stop the run at once, so that I see the real problem instead of hours of pointless retries.
- As the developer, I want one retry policy in one place, tested offline with the fake client, so that no step quietly retries differently from the others.

**Acceptance criteria** (the contract):

- **AC-1**: `config.LLMConfig` becomes:
  - `max_in_flight: PositiveInt = 16` (unchanged; docstring: size it at least `rpm × typical latency in seconds / 60` so the window, not the cap, is what binds);
  - `timeout_s: PositiveFloat = 60.0` (unchanged);
  - `rpm: PositiveInt = 500` and `tpm: PositiveInt = 200_000`: the default limits for any model, as **this process's share** of the API key's limit;
  - `model_limits: dict[str, ModelLimits] = {}`, where `class ModelLimits(BaseModel)` has `rpm: PositiveInt | None = None` and `tpm: PositiveInt | None = None` (a `None` falls back to the default); set from env as JSON, e.g. `FACTCHECK_LLM__MODEL_LIMITS='{"gpt-6-luna": {"rpm": 5000, "tpm": 2000000}}'`;
  - `max_attempts: PositiveInt = Field(default=4, le=10)`: requests per call, all retry kinds together;
  - `backoff_base_s: PositiveFloat = 1.0` and `backoff_max_s: PositiveFloat = 20.0`, with a `model_validator(mode="after")` that raises `ValueError` naming `FACTCHECK_LLM__BACKOFF_BASE_S` and `FACTCHECK_LLM__BACKOFF_MAX_S` when base > max;
  - `max_retry_after_s: PositiveFloat = 60.0`;
  - `LLMConfig.limits_for(model: str) -> tuple[int, int]` returns `(rpm, tpm)` after the fallback.

  `sdk_max_retries` is **removed** (a stale `FACTCHECK_LLM__SDK_MAX_RETRIES` is ignored, since `LLMConfig` keeps pydantic's default `extra="ignore"`). `.env.example` drops its line and gains every new setting, commented out with its default and a one line comment; the `MODEL_LIMITS` line shows the JSON form. An invalid value (including a non positive limit) raises `ValidationError` from `Settings()`, and malformed `MODEL_LIMITS` JSON raises `pydantic_settings.SettingsError` from it; both happen before any LLM spend, and the CLI maps both to exit 2. A unit test builds `Settings()` with the exact `.env.example` JSON string in the environment and asserts `limits_for("gpt-6-luna") == (5000, 2_000_000)` and `limits_for("other") == (500, 200_000)`; another asserts malformed JSON raises. Limits are keyed by the **requested** model string (the `model` argument, e.g. `gpt-6-luna`), never the snapshot the provider reports. `build_llm_client` logs `llm.limits` (info) once with `max_in_flight`, the default `rpm`/`tpm`, and each `model_limits` entry, so a typo in a model name is visible.
- **AC-2**: `build_llm_client` builds `AsyncOpenAI(..., max_retries=0)` (the SDK never retries), wraps it in `OpenAILLMClient(client)` (the adapter no longer takes or holds a semaphore), and returns `RetryingLLMClient(inner=adapter, limiter=RateLimiter.from_config(settings.llm), config=settings.llm)`. Its return type is `RetryingLLMClient`, and `RetryingLLMClient.aclose()` closes the inner client. Every caller (`ping`, `extract`, `verify`, `run`, `worker`, `evals run`) therefore gets the policy with no change of its own.
- **AC-3**: `llm/client.py` gains `class LLMQuotaExceeded(LLMRequestError)`. The adapter maps an `openai.RateLimitError` whose error body has `code == "insufficient_quota"` to `LLMQuotaExceeded` (matched with a narrow `match` on the body, like `_is_blocked_output`); every other 429 stays `LLMRateLimited`. Because it is an `LLMRequestError`, verify aborts the run, the worker's `failure_action` returns `stop_worker` (requeue with refund, then stop), and the CLI maps it as it maps any `LLMRequestError`, all with no new code there.
- **AC-4**: `LLMResult` gains `attempts: PositiveInt = 1` and `LLMError` gains an `attempts: int` attribute (default 1). `LLMError.__init__` takes `attempts: int = 1` as a keyword; `LLMRateLimited.__init__` becomes `(self, message: str, *, retry_after: float | None = None, prompt_id: str | None = None, model: str | None = None, raw_response: str | None = None, attempts: int = 1)` (explicit keywords instead of `**kwargs: str | None`, so Pyright strict accepts the int). The wrapper sets both to the number of requests the call sent, counting the last one: on success it returns `result.model_copy(update={"attempts": n})`; on give up it assigns `error.attempts = n` before raising. `LLMResult.latency_ms` stays the last request's latency (the adapter's measure); waits and earlier requests are not in it. The adapter never sets `attempts` (one request per call).
- **AC-5**: `llm/retry.py` holds a pure decision function `retry_delay(error: LLMError, *, charged: int, sent: int, retried: frozenset[RetryKind], config: LLMConfig, rand: Callable[[], float]) -> RetryStep`, where `charged` is the requests that count against the budget so far (1 based, see AC-6), `sent` is every request sent so far, and `type RetryKind = Literal["bad_output", "refused"]`. `RetryStep` is either `Retry(delay_s: float, kind: RetryKind | None, cooldown_s: float | None)` or `GiveUp(reason: Literal["max_attempts", "not_retryable", "retry_after_too_long"], cooldown_s: float | None = None)`. Rules, first match wins:

  | Error | Decision |
  |---|---|
  | `LLMRequestError` (including `LLMQuotaExceeded`), `LLMIncomplete`, any `LLMError` not named below | `GiveUp("not_retryable")` |
  | `LLMBadOutput` or `LLMRefused` already in `retried` | `GiveUp("not_retryable")` |
  | any, when `charged >= max_attempts` or `sent >= 2 * max_attempts` | `GiveUp("max_attempts")` |
  | `LLMBadOutput` | `Retry(0.0, kind="bad_output")` (immediate) |
  | `LLMRefused` | `Retry(0.0, kind="refused")` (immediate) |
  | `LLMRateLimited` with `retry_after > max_retry_after_s` | `GiveUp("retry_after_too_long", cooldown_s=max_retry_after_s)` (this call stops, but other calls to the model still pause) |
  | `LLMRateLimited` with `retry_after` | `Retry(delay_s=retry_after + jitter, cooldown_s=retry_after)` |
  | `LLMRateLimited` without `retry_after` | `Retry(delay_s=max(jitter, backoff_base_s), cooldown_s=max(jitter, backoff_base_s))` |
  | `LLMTimeout`, `LLMServerError` | `Retry(delay_s=jitter)` |

  `jitter = rand() * min(backoff_max_s, backoff_base_s * 2 ** max(charged - 1, 0))` (full jitter: a random wait between 0 and the capped exponential). With the defaults the caps are 1, 2, 4 seconds for charged attempts 1 to 3. A 429 without `Retry-After` always cools the model for at least `backoff_base_s`, so a near zero random draw cannot cancel the pause. `sent >= 2 * max_attempts` is the hard ceiling that keeps uncharged 429s (AC-6) from looping forever. The function does no I/O and reads no clock.
- **AC-6**: `RetryingLLMClient.complete` (same signature as the `LLMClient` protocol) loops: enter `limiter.acquire(model, estimate)` (AC-7, AC-8), which yields a slot carrying its `sent_at`; call `inner.complete` inside it; leave it (the slot and semaphore are released in the context manager's `finally`). On success it calls `slot.record_actual(tokens_in + tokens_out)` inside the context, then returns the result with `attempts` set (AC-4). On an `LLMError` it first decides whether the request is **charged**: an `LLMRateLimited` whose `slot.sent_at < limiter.cooldown_started_at(model)` (the request was already on the wire when another call's 429 started the current cooldown) is not charged; every other request is. It then asks `retry_delay` with `charged` and `sent`. On `Retry` it records `kind` in `retried`, calls `limiter.start_cooldown(model, cooldown_s)` when `cooldown_s` is set (AC-9), logs `llm.retry`, sleeps `delay_s` **without holding a slot**, and loops. On `GiveUp` it calls `limiter.start_cooldown(model, cooldown_s)` when `cooldown_s` is set, logs `llm.gave_up`, sets `error.attempts = sent`, and raises the same error object. `asyncio.CancelledError` is never caught: it propagates out of any wait, sleep, or request; the slot, the semaphore, and the model's queue position (AC-7) are released by `finally`; a cancelled request's window entry stays charged at its estimate; a cooldown it already started stays. Non `LLMError` exceptions propagate unchanged with no retry.
- **AC-7**: `llm/limiter.py` holds `RateLimiter`, one per process, with per model state: a **sliding window log** (the `(sent_at, charged_tokens)` entries of the last `WINDOW_S = 60.0` seconds), a cooldown (`cooldown_until`, `cooldown_started_at`), and a **FIFO admission lock** (`asyncio.Lock`, which wakes waiters in arrival order). `acquire(model, estimate)` does, in order: (1) take the model's lock (calls to the same model queue first come, first served; a retried call joins at the back); (2) while holding the lock, loop: if `now < cooldown_until`, sleep until it; else if the window would refuse, sleep until enough old entries leave it; else break (only the head of each model's queue ever sleeps on a timer, so there is no stampede); (3) acquire the global semaphore (AC-8); (4) check the cooldown and window once more (either can change while waiting on the semaphore); if one now refuses, release the semaphore and go back to step 2 still holding the lock; (5) stamp the entry `(sent_at=now, charged_tokens=estimate)` and release the lock; (6) yield the slot; the caller sends at once. The window admits when `count + 1 <= rpm` and `token_sum + estimate <= tpm`, or when the window is empty (so a request bigger than `tpm` runs, by itself; because it holds the head of the queue, smaller requests behind it cannot take the room first, so it never starves). `estimate_tokens(messages, max_output_tokens) = ceil(total characters of all message contents / 4) + max_output_tokens`. `slot.record_actual(n)` replaces that entry's `charged_tokens` with `n`; a failed or cancelled request keeps the estimate. Different models never block each other: separate locks, windows, and cooldowns.
- **AC-8**: The `max_in_flight` semaphore moves into `RateLimiter`. It is held only from step 3 of AC-7 to the end of the request, never during a cooldown, window wait, or retry sleep. So at most `max_in_flight` requests are in flight per process, and a call waiting on one model's window or cooldown never holds a slot another model could use. The limiter also keeps a `send_log: list[SendRecord]` (`model`, `sent_at`, `charged_tokens` with any correction applied) and an `in_flight_peak: int`, both for tests and both bounded (the log only when built with `keep_send_log=True`, which production never passes).
- **AC-9**: Cooldown is per model. `start_cooldown(model, s)` does nothing when `s` is not greater than 0 (zero, negative, or NaN), so it never moves `cooldown_started_at` without a real pause; otherwise it sets `cooldown_until = max(current, now + s)`; when the model was not already cooling down it also sets `cooldown_started_at = now`. It logs `llm.cooldown` once per call that extends it, never per waiting call. Until `cooldown_until`, no request to that model passes step 2 or 4 of AC-7, including first attempts of other calls. Other models are unaffected. Requests already on the wire when the cooldown starts are not recalled; their own 429s are uncharged (AC-6), so a wall of up to `max_in_flight` simultaneous 429s costs each call no budget.
- **AC-10**: `RateLimiter` takes injectable `clock: Callable[[], float] = time.monotonic` and `sleep: Callable[[float], Awaitable[None]] = asyncio.sleep`; `RetryingLLMClient` takes `sleep` and `rand: Callable[[], float] = random.random` (it never reads the clock, so it takes none), so tests run on virtual time and a fixed random sequence. Production passes none of them. `FakeLLMClient` gains the same optional `clock` and `sleep` keywords (defaults unchanged), used for `FakeCall.started_at` and its `delay_s`, so a fake with a delay runs on the same virtual time. Existing fake tests keep working with the defaults.
- **AC-11**: `pipeline/verify.py`: `_vote` makes exactly **one** `client.complete` call. `BAD_OUTPUT_RETRIES`, `_ATTEMPTS`, `verify.bad_output_retry`, and the `LLMBadOutput` branch are removed. An ok vote takes `attempts=result.attempts`; a failed vote (any `LLMError` except `LLMRequestError`) takes `attempts=exc.attempts`, `error_type`, `error`, `raw_response` as today. `LLMRequestError` (including `LLMQuotaExceeded`) still aborts the run through the existing `except*` path. **This amends spec 0003 AC-8 and AC-9**: `LLMRateLimited`, `LLMTimeout`, `LLMServerError`, and `LLMRefused` (including the "Request blocked." 400 the adapter maps to it, intended) are now retried by the wrapper before the vote fails, and a failed vote's `attempts` is the requests sent (1 to `2 * max_attempts`), no longer always 1. `LLMIncomplete` still fails the vote with `attempts = 1`. Every other outcome rule of spec 0003 (AC-4, AC-10, AC-14, and the claim level tally) holds unchanged.
- **AC-12**: `pipeline/extract.py` is unchanged in code. Through the wrapper, an extract call that gets `LLMBadOutput` once and then a good answer succeeds (this closes spec 0002's open item), and one that gets `LLMTimeout` twice then succeeds also succeeds.
- **AC-13**: `pipeline/synth.py` drops its `except LLMBadOutput` branch: an `LLMBadOutput` that outlives the wrapper's retry propagates like any other `LLMError`. Its loop retries only a rejected commentary (with the problems fed back), so `Report.attempts` still means commentary rounds (1 or 2). `SynthAttemptFailure` loses `error_type`, `SummaryCheckError`'s message drops the bad output count, and `cli.py` (the `why = attempt.error_type or ...` line in the synth failure printer) prints only the problems for each failed round; the synth and CLI tests that script a bad output synth attempt are rewritten to expect the error to propagate. `evals/judge.py` gets the same change: it drops its `except LLMBadOutput` branch and keeps only the invalid map retry with problems fed back.
- **AC-14**: Data: `Vote.attempts` becomes `PositiveInt = 1` (models.py, was `Literal[1, 2]`; every `Vote(...)` construction and test that relied on the literal is updated), and in `db/schema.py` the `votes` CHECK named `attempts` becomes `attempts >= 1`. A new Alembic revision `0003_vote_attempts` drops the constraint by its convention expanded name `ck_votes_attempts` and creates it again with the new expression; its downgrade first runs `UPDATE votes SET attempts = 2 WHERE attempts > 2`, then restores `attempts IN (1, 2)`. `alembic check` stays clean. The `reports` table is untouched: its `attempts BETWEEN 0 AND 2` CHECK and the `attempts IN (1, 2)` inside its `source` CHECK stay, since `Report.attempts` still counts commentary rounds. A stored vote with `attempts = 4` round trips through `save_vote` and `get_result`, and `attempts = 0` is refused.
- **AC-15**: Logs (structlog, `prompt_id` and `model` bound, `claim_id` bound by verify as today): `llm.retry` (warning: `error_type`, `attempt`, `delay_s`, `retry_after` when present, `kind` when set); `llm.gave_up` (warning: `error_type`, `attempts`, `reason`); `llm.cooldown` (warning: `model`, `cooldown_s`); `llm.throttled` (debug: `waited_ms`, the time from entering `acquire` to the stamp, so queue, window, cooldown, and semaphore waits together; logged only when `waited_ms >= 1000`); `llm.limits` (info, once, AC-1). No event carries message content, model output, or the API key. The adapter's per request `llm.call` and `llm.call_failed` stay, and their `latency_ms` is one request's latency.
- **AC-16** (the Done when, rate): offline, on virtual time, 20 articles of 20 claims at k = 3 (1,200 verify calls, plus 20 extract calls) run concurrently through `RetryingLLMClient(FakeLLMClient(...))` with `rpm=300, tpm=150_000` for the verify model. The limiter is built with `keep_send_log=True` and the fake with the same virtual `clock` and `sleep` and a per call delay. Every vote ends `ok`; over the limiter's `send_log`, in every 60 second window (`[t, t + 60)` for every recorded `sent_at` t), sends per model never exceed `rpm` and the sum of `charged_tokens` never exceeds `tpm`; and `limiter.in_flight_peak <= max_in_flight` (measured on the limiter, not on the fake, whose own semaphore is left at its default). The test makes no real sleeps.
- **AC-17** (the Done when, failures): with the same harness and a seeded fake that returns `LLMRateLimited` (with and without `retry_after`), `LLMTimeout`, `LLMServerError`, and one `LLMBadOutput` on a fraction of calls, every vote still ends `ok` with the right `attempts`. A call scripted to fail 4 times ends a `failed` vote with `attempts = 4`. A second `LLMBadOutput` on one call ends a `failed` vote with `attempts = 2`. A `retry_after` of 120 seconds gives up after 1 request with `reason = "retry_after_too_long"`. A wall where all `max_in_flight` requests in flight to one model get a 429 together starts one cooldown, charges only the first of them, and every one of those calls still ends `ok`. `LLMQuotaExceeded` on any vote aborts `verify_claims` with that error and no further calls start.
- **AC-18**: `tests/unit/test_import_boundary.py` asserts that `factcheck.llm.retry` and `factcheck.llm.limiter` import neither `openai`, `typer`, `rich`, `sqlalchemy`, nor `fastapi`, and that `pipeline/` still imports only `llm.client` from `llm`.

## Decision

**Chosen option**: Option 2: a wrapper `RetryingLLMClient` with a per process `RateLimiter` (Option numbering in [rationale.md](rationale.md)).

Wrap the adapter in one client that limits by model (sliding window RPM and TPM, the in flight cap, a 429 cooldown) and retries by one pure rule table, and remove every retry that lived in the SDK or in a pipeline step.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for `LLMConfig`, `ModelLimits`, and the JSON env map · `openai-docs` (`openai/skills`, `.agents/skills/openai-docs/`) for the 429 body shape (`insufficient_quota`) and the rate limit headers · `uv` (`astral-sh/agent-plugins`, `.agents/skills/uv/`) for running Alembic and tests

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**: one change.

| Table | Column | Before | After |
|---|---|---|---|
| `votes` | `attempts SMALLINT NOT NULL` | CHECK `attempts IN (1, 2)` | CHECK `attempts >= 1` (name `attempts` kept) |

No new table. Limiter state (windows, cooldowns) lives in memory per process and is lost on restart, which is safe: a restarted process starts with an empty window, and the provider's own 429 is the backstop.

**Components** (all in `src/factcheck/llm/`):

| Module | Holds | Imports |
|---|---|---|
| `client.py` | protocol, `LLMResult.attempts`, `LLMError.attempts`, `LLMQuotaExceeded` | `pydantic`, `config` |
| `retry.py` | `RetryKind`, `Retry`, `GiveUp`, `retry_delay`, `RetryingLLMClient` | `client`, `limiter`, `config`, `structlog` |
| `limiter.py` | `RateLimiter`, `Slot`, `SendRecord`, `WINDOW_S`, `estimate_tokens` | `client` (`Message`), `config`, `structlog` |
| `openai_client.py` | adapter, no semaphore, quota mapping | `openai` |
| `fake.py` | `FakeLLMClient` gains optional `clock` and `sleep` | unchanged |
| `__init__.py` | `build_llm_client` wires the three | lazy `openai` |

**Call flow** (one `complete`):

```mermaid
flowchart TD
  A[complete called] --> Q[join the model's FIFO queue]
  Q --> B{head of queue: cooldown or window refuses?}
  B -->|yes| W[sleep until free, no slot held] --> B
  B -->|no| S[acquire semaphore, check again]
  S -->|now refuses| R[release semaphore] --> B
  S -->|ok| T[stamp sent_at, leave queue] --> C[inner.complete]
  C -->|ok| D[correct tokens, release slot, return with attempts]
  C -->|LLMError| E[release slot, charged or not, retry_delay]
  E -->|Retry| F[start cooldown if 429, log llm.retry, sleep delay] --> Q
  E -->|GiveUp| H[start cooldown if cooldown_s set, log llm.gave_up, set error.attempts, raise]
```

**How the layers stack** (call level inside article level, never multiplied):

| Layer | Owner | Handles | Then |
|---|---|---|---|
| Request | adapter | maps the SDK error to an `LLMError` type | raises |
| Call | `RetryingLLMClient` (this spec) | up to 4 requests: 429, timeout, 5xx with backoff; bad output and refusal once | returns, or raises the last error |
| Step | pipeline | verify: a raised error becomes a failed vote; extract and synth: it propagates | `ClaimsUnverified` or the error reaches the worker |
| Article | worker (spec 0009) | requeue with 15s to 300s backoff, `failed` after 3 claims | unchanged |

**API surface**: no HTTP change. The Python surface:

| Symbol | Kind | Inputs | Output | Errors |
|---|---|---|---|---|
| `RetryingLLMClient.complete` | async method | the `LLMClient.complete` keywords | `LLMResult[T]` with `attempts` | the last `LLMError`, with `attempts` set |
| `RetryingLLMClient.aclose` | async method | none | `None` | none |
| `RateLimiter.from_config` | classmethod | `LLMConfig`, optional `clock`, `sleep`, `keep_send_log: bool = False` | `RateLimiter` | none |
| `RateLimiter.acquire` | async context manager | `model: str`, `estimate: int` | `Slot` with `.sent_at: float` and `.record_actual(tokens: int)` | `CancelledError` only |
| `RateLimiter.start_cooldown` | method | `model: str`, `seconds: float` | `None` | none |
| `RateLimiter.cooldown_started_at` | method | `model: str` | `float` (`-inf` if never) | none |
| `RateLimiter.send_log`, `.in_flight_peak` | attributes (tests) | none | `list[SendRecord]`, `int` | none |
| `retry_delay` | pure function | error, charged, sent, retried, config, rand | `Retry` or `GiveUp` | none |
| `estimate_tokens` | pure function | `messages`, `max_output_tokens` | `int` | none |

**Value sourcing**:

| Action | Value | Source |
|---|---|---|
| admit a request | the model's `rpm`, `tpm` | `LLMConfig.limits_for(model)`: `model_limits[model]` field, else `rpm` / `tpm` |
| admit a request | `estimate` | `estimate_tokens(messages, max_output_tokens)`: the call's own arguments |
| admit a request | send time | the injected `clock` at admit |
| correct the window | actual tokens | `LLMResult.tokens_in + tokens_out` from the adapter (`response.usage`) |
| decide a retry | `retry_after` | `LLMRateLimited.retry_after`, parsed by the adapter from `retry-after-ms` / `retry-after` headers; a value that is not finite or is negative is ignored (falling back to the other header, else `None`) |
| decide a retry | jitter | the injected `rand()` times the capped exponential of `charged` |
| decide a retry | charged or not | `slot.sent_at` compared with `limiter.cooldown_started_at(model)` (AC-6) |
| key limits and cooldown | model | the `model` argument of `complete` (the requested alias), never `LLMResult.model` |
| decide a retry | quota vs rate limit | the 429 error body `code` (`insufficient_quota`), read by the adapter |
| store a vote | `attempts` | `LLMResult.attempts` (ok) or `LLMError.attempts` (failed), set by the wrapper |
| store a vote | `tokens_in`, `tokens_out` | the successful request's usage only (earlier failed requests are not added) |
| store a vote | `latency_ms` | verify's own wall clock around the one `complete` call, so it includes retries and waits |
| store a report | `attempts` | synth's commentary round (1 or 2), unchanged |

**Key invariants**:
- At most `max_in_flight` requests in flight per process; a slot is never held during a sleep.
- In any 60 second window, sends per model ≤ that model's `rpm`, and charged tokens ≤ its `tpm`, except a single oversize request admitted into an empty window.
- Calls to one model are admitted in arrival order (a retry joins at the back); only the head of each model's queue sleeps on a timer.
- One call has at most `max_attempts` charged requests and at most `2 * max_attempts` sent; bad output and refusal each get at most one retry inside that budget; a 429 on a request sent before the current cooldown began is not charged.
- The SDK never retries (`max_retries=0`), and no pipeline step retries an `LLMError` itself; synth and judge retry only their own content checks.
- `LLMRequestError` is never retried.
- `pipeline/` still imports only `llm.client` and never sees `RetryingLLMClient`.

**Security model**: no new surface. The API key stays a `SecretStr` and is never logged; log events carry types, counts, and delays only, never message content or model output.

**Configuration required**:
- `FACTCHECK_LLM__RPM`, `FACTCHECK_LLM__TPM`: default per model limit for this process (500, 200000).
- `FACTCHECK_LLM__MODEL_LIMITS`: JSON map of model to `{rpm, tpm}` overrides (`{}`).
- `FACTCHECK_LLM__MAX_ATTEMPTS`: requests per call (4, at most 10).
- `FACTCHECK_LLM__BACKOFF_BASE_S`, `FACTCHECK_LLM__BACKOFF_MAX_S`: full jitter backoff (1, 20).
- `FACTCHECK_LLM__MAX_RETRY_AFTER_S`: longest `Retry-After` a call will wait (60).
- Removed: `FACTCHECK_LLM__SDK_MAX_RETRIES`.

**Critical test scenarios**:
- Rule table: one parametrised case per row of AC-5 (including `LLMRequestError` at `charged = 4` giving `not_retryable`, a 429 without `retry_after` at `rand() = 0.0` giving `cooldown_s = backoff_base_s`, and `sent = 8` giving `max_attempts`), plus the jitter caps 1, 2, 4, 8, 16, 20, 20 for charged 1 to 7 at `rand() = 1.0`. Verifies **AC-5**.
- Wrapper loop on virtual time with a scripted fake: 429 then ok (`attempts = 2`, slept ≥ `retry_after`), timeout ×3 then ok (`attempts = 4`), timeout ×4 (raises, `attempts = 4`), bad output, bad output (raises, `attempts = 2`), refused then ok, `LLMIncomplete` (raises, `attempts = 1`), a cancel during the sleep propagates and leaves no slot held. Verifies **AC-4**, **AC-6**.
- Limiter: with `rpm = 3` four requests at t = 0 admit three and the fourth at t = 60; requests to one model are stamped in arrival order; TPM refuses by estimate and admits after expiry; a correction to lower actual tokens lets the next request in sooner; an oversize request queued behind steady small traffic is admitted once the window drains and no later small request passes it; a full window on model A does not delay model B; a cancel while queued or waiting releases the lock and the semaphore (the next waiter proceeds) and a cancel mid request leaves its estimate charged. Verifies **AC-6**, **AC-7**, **AC-8**.
- Cooldown: a 429 with `retry_after = 5` on model A holds every other A call until t + 5 while B calls go on; `llm.cooldown` logged once; a second 429 from a request sent before t is not charged. Verifies **AC-6**, **AC-9**.
- Fake on virtual time: `FakeLLMClient(clock=vc.clock, sleep=vc.sleep, delay_s=2.0)` records `started_at` on virtual time and makes no real sleep; default construction behaves as before. Verifies **AC-10**.
- Quota: adapter maps an `insufficient_quota` 429 body to `LLMQuotaExceeded`, a plain 429 to `LLMRateLimited`; through verify it aborts the run. Verifies **AC-3**, **AC-17**.
- Wiring: `build_llm_client` returns a `RetryingLLMClient` whose inner `AsyncOpenAI` has `max_retries == 0` and whose limiter has `max_in_flight` slots (replaces the `_semaphore._value` assertion in `tests/unit/test_config.py`); `llm.limits` is logged once; config validators reject base > max and malformed `MODEL_LIMITS` JSON; the `.env.example` JSON string parses. Verifies **AC-1**, **AC-2**.
- Verify, extract, synth, judge with the wrapper over a fake: AC-11 to AC-13 outcomes, `Vote.attempts` from the result or error. Verifies **AC-11**, **AC-12**, **AC-13**.
- DB (`db` marker): migration applies, `alembic check` clean, a vote with `attempts = 4` saves and reads back, `attempts = 0` is refused. Verifies **AC-14**.
- Logs: a run with every retry kind; every event in AC-15 appears with its fields, and claim and article text chosen to be unique appear in none. Verifies **AC-15**.
- Burst and failure proof: the 20 article harness of AC-16 and AC-17. Verifies **AC-16**, **AC-17**.
- Import boundary. Verifies **AC-18**.

## Build plan

Skateboard: each slice leaves the whole service working. The first slice already gives every caller the new retries; the second adds the limits; the last proves both.

1. Contract and config: `LLMQuotaExceeded`, `LLMResult.attempts`, `LLMError.attempts`; `LLMConfig` new fields, `ModelLimits`, `limits_for`, the validator, `sdk_max_retries` removed; `.env.example`. Satisfies **AC-1**, **AC-4**.
2. Retry slice: `llm/retry.py` with `retry_delay` and `RetryingLLMClient` over a minimal limiter that holds only the moved semaphore (`acquire` yields a `Slot` with `sent_at`; `cooldown_started_at` returns `-inf`, so every request is charged until slice 4); adapter loses its semaphore and maps `insufficient_quota`; `build_llm_client` uses `max_retries=0`, returns the wrapper, logs `llm.limits`; rewrite the adapter tests that pass a semaphore (`tests/unit/test_openai_client.py`, its concurrency test moves to the limiter) and the `_semaphore` assertion in `tests/unit/test_config.py`; import boundary test. Satisfies **AC-1**, **AC-2**, **AC-3**, **AC-5**, **AC-6**, **AC-18**.
3. Step cleanup and data: `_vote` makes one call and takes `attempts` from the result or error; synth and judge drop their `LLMBadOutput` branches; `cli.py` prints problems only; Alembic `0003_vote_attempts` (drops `ck_votes_attempts`) and `Vote.attempts: PositiveInt` with its constructors and tests. Satisfies **AC-11**, **AC-12**, **AC-13**, **AC-14**.
4. Limits slice: full `RateLimiter` (per model FIFO lock, sliding windows, estimate and correction, slot released while waiting, per model cooldown with `cooldown_started_at`, `send_log` and `in_flight_peak`), the uncharged 429 rule in the wrapper, and `clock`/`sleep` on `FakeLLMClient`. Satisfies **AC-6**, **AC-7**, **AC-8**, **AC-9**, **AC-10**.
5. Observability: the `llm.*` events and the log content test. Satisfies **AC-15**.
6. Done when proof: a `VirtualClock` helper in `tests/unit/llm_support.py` (its `sleep` registers a wake time and yields; a driver advances virtual time to the earliest wake once every task is blocked; no real sleeps) and the 20 article burst and failure tests. Satisfies **AC-16**, **AC-17**.

## Migration plan

**Strategy**: one forward migration, widening only.
**Phases**:
1. Deploy revision `0003_vote_attempts` (drop CHECK `attempts`, add CHECK `attempts >= 1`) together with the new code. Old rows (1 or 2) satisfy the new CHECK, so no backfill.
**Rollback**: revert the code; the wider CHECK can stay, since old code only writes 1 or 2. Downgrading the revision fails once any vote has `attempts > 2`; to downgrade, first `UPDATE votes SET attempts = 2 WHERE attempts > 2` (losing the true count).
**Risks**: a worker on the old code and one on the new code side by side during deploy is harmless: old writes fit both CHECKs, new writes need the new one, which lands before the new code runs.

## Consequences

**Positive**:
- One place decides every retry, tested offline with the fake; the extract gap of spec 0002 and the interim verify constant of spec 0003 are gone.
- A 1,200 call burst is paced by the window instead of answered by a wall of 429s, and a 429 pauses the whole model instead of every call learning on its own.
- Stored `attempts` now counts real requests, which feeds the brief's "retries per article" metric directly.
- A billing problem stops the worker on the first call instead of failing every vote 4 times.

**Negative / tradeoffs**:
- The limit is per process: with N workers you must set `rpm` and `tpm` to about the key's limit divided by N, and nothing checks that you did. Too high, and 429s and cooldowns do the pacing (still correct, just wasteful).
- The token estimate (`characters / 4 + max_output_tokens`) is rough; it overcharges, which wastes some headroom, and can undercharge on unusual text, which the 429 path covers.
- Retried bad output and refusals cost tokens that the stored vote does not show (only the successful request's usage is stored).
- Synth's worst case grows from 2 to 4 calls (two rounds, each with one bad output retry), and the judge's likewise.
- A failing call now takes longer before its vote fails: at most about 7 s of backoff sleep with the defaults (1 + 2 + 4), up to about 3 minutes when the provider sends long `Retry-After` values (three waits of up to 60 s), and up to 4 minutes when every request times out (4 × 60 s). The heartbeat keeps the lease meanwhile, but a bad minute makes an article slower before the worker's own retry starts.
- Spec 0004's rule "bad output counts as a failed synth attempt" no longer holds; a lasting bad output now fails the article step and goes to the worker retry.

**Neutral**:
- One Alembic revision (`0003_vote_attempts`); `FACTCHECK_LLM__SDK_MAX_RETRIES` is gone (pydantic settings ignores it if still set).
- `OpenAILLMClient` no longer takes a semaphore; tests that build it directly change.
- Limiter state is in memory and resets on restart.

## Follow-up

- [x] Older specs are marked "amended by 0011" (same convention as 0007 and 0008); each note says 0011 governs wherever the older text differs. What 0011 changes in each (with the stale passages a reader will meet):
  - 0001: SDK retries are 0, so "relies on the SDK's built in retries" no longer holds; `build_llm_client` builds `AsyncOpenAI(max_retries=0)` and returns `RetryingLLMClient`; the semaphore moves from the adapter into `RateLimiter`; `FACTCHECK_LLM__SDK_MAX_RETRIES` is removed and the `FACTCHECK_LLM__*` limit and backoff settings of AC-1 are added (the env table row and the adapter semaphore test are stale);
  - 0003: AC-7's concurrency cap is the limiter's semaphore, not the adapter's; `BAD_OUTPUT_RETRIES` and the `verify.bad_output_retry` log are gone, and `Vote.attempts` is no longer `Literal[1, 2]`; AC-8 and AC-9 are amended by AC-11 here (transient errors and refusals are retried by the client before a vote fails, and a failed vote's `attempts` is the requests sent, so the tests expecting attempts 1 or 2 and no transient retries are stale); its #12 Follow-up item is ticked;
  - 0004: AC-8's "no retry happens in code" now holds only for check failures (the client retries transient errors); AC-7's shared retry now covers only a failed commentary check (bad output is retried by the client and otherwise propagates); `SynthAttemptFailure` loses `error_type` and `commentary` is always a `str`; `SummaryCheckError`'s message counts check failures only; the CLI prints only the problems per round; the `synth.retry` reason `bad_output` and the mixed retry test are gone;
  - 0006: AC-5's judge retries only an invalid answer; `LLMBadOutput` is retried by the client and otherwise propagates;
  - 0007: `votes.attempts` is no longer limited to 1 or 2: CHECK `ck_votes_attempts` is `attempts >= 1` (migration `0003_vote_attempts`), and `Vote.attempts` is `PositiveInt`.
- [ ] Set your real per model limits in `.env` from the provider dashboard, divided by the number of workers you run.
- [ ] Feature #13 (fault injection) builds its random 429 and timeout runs on this wrapper and the `VirtualClock` helper.
- [ ] If running many workers makes the per process share too wasteful, revisit a shared limiter (Option 3 in rationale.md) with measured 429 rates as the input.
