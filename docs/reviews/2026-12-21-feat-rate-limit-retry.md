# Review, feat/rate-limit-retry, 2026-12-21

**Reviewed by**: Claude Sonnet 5.5 (author on the same family; fresh context)
**Scope**: 37 files, branch vs main (merge base d13f0dc)
**Verdict**: Approve with nits

## Summary
The change replaces the SDK retries and the adapter semaphore with one `RetryingLLMClient` and a per process `RateLimiter` (per model sliding window, FIFO admission lock, cooldown, global in flight cap), removes the retry loops from verify, synth and the judge, and widens `votes.attempts` with migration 0003. The concurrency code is correct on a close read: cancellation releases the lock and the semaphore at every await, the charged versus uncharged 429 rule is sound, and the semaphore is never held across a sleep. `pytest tests/unit` (990 passed), pyright strict and ruff are clean. Findings are edge cases in `Retry-After` handling and spec drift only.

## Minor
### 🟡 `Retry-After` of 0, negative or NaN is not sanitised, `src/factcheck/llm/openai_client.py:157` and `src/factcheck/llm/retry.py:89`
**Problem**: `_retry_after` returns whatever `float()` parses, including `0`, negatives, `nan` and `inf`. In `retry_delay` NaN is neither `> max_retry_after_s` nor sane, so it yields `Retry(nan + jitter)` and `sleep(nan)`; `inf` is correctly refused only by the `>` check. A `retry_after` of 0 gives `start_cooldown(model, 0.0)`.
**Why it matters**: `start_cooldown` with 0 seconds still resets `cooldown_started_at = now` (`limiter.py:218`) although no cooldown runs, so every other 429 already on the wire is then treated as uncharged. That only costs budget accuracy and is bounded by the `2 * max_attempts` ceiling, but it is unintended. NaN would raise or busy loop depending on the sleep implementation. Only a misbehaving provider or proxy sends such headers.
**Suggested fix**: in the adapter treat non finite or negative values as `None`; in `start_cooldown` return early when `seconds <= 0` (or when it would not extend `cooldown_until`) before touching `cooldown_started_at`.

### 🟡 A call that gives up on `retry_after_too_long` starts no cooldown, `src/factcheck/llm/retry.py:89`
**Problem**: when the provider says "come back in 120 s" the call fails, but nothing tells the limiter, so every other call to that model keeps sending and collecting 429s (each charged one request of its own budget).
**Why it matters**: a long Retry-After is the signal most worth sharing, and the burst it triggers is the thing the spec set out to avoid. It is not wrong against the AC-5 table, which gives no cooldown on a GiveUp.
**Suggested fix**: decide whether to start a cooldown (capped, for example at `max_retry_after_s`) on this give up, and record the decision in the spec either way.

### 🟡 Waiting head does not wake when a token correction frees room, `src/factcheck/llm/limiter.py:185`
**Problem**: a request sleeping on the window timer sleeps the full computed wait even if `record_actual` lowers the token sum meanwhile. Already reported as a known deviation.
**Why it matters**: conservative and safe (never over the limit), just some lost throughput when estimates overcharge a lot. Acceptable; judged minor, not major.
**Suggested fix**: none needed now; note it in Consequences or wake the head with an `asyncio.Event`/`Condition` if measured idle time matters.

## Nits
- ⚪ `src/factcheck/llm/retry.py:82`, jitter uses `2 ** max(charged - 1, 0)`, which is right for `charged = 0` (first request uncharged), but AC-5 still says `2 ** (charged - 1)`; amend the spec text.
- ⚪ `src/factcheck/llm/retry.py:108`, `RetryingLLMClient` has no `clock` while AC-10 lists one; harmless because the limiter owns time, but update AC-10.
- ⚪ `src/factcheck/llm/openai_client.py:128`, `_is_quota_exceeded` matches only `code`; the provider also sets `type: insufficient_quota`, so accepting either would be more robust (spec says `code`, so this is optional).
- ⚪ `src/factcheck/cli.py:84`, catching `SettingsError` is the right fix for malformed `MODEL_LIMITS` JSON, but AC-1 says `ValidationError`; amend the spec wording.
- ⚪ `src/factcheck/llm/limiter.py:223`, `llm.cooldown` is logged on each extension, so a wall of 429s with slightly different arrival times logs once per extending call, not once per wall; fine, but the AC-9 wording ("once per call that extends it") matches only literally.

## Strengths
- `RateLimiter.acquire` is built so cancellation is safe at each await: the `holding` flag covers the semaphore, the lock is a plain `async with`, the in flight counter is decremented in an inner `finally`, and a cancelled request keeps its estimate charged. The semaphore recheck after waiting (step 4) and the empty window rule for oversize requests are both implemented as specified.
- `retry_delay` is a small pure function that matches the rule table, and the charged versus uncharged 429 logic (`sent_at < cooldown_started_at`) plus the `2 * max_attempts` send ceiling closes the infinite loop hazard cleanly.
- The pipeline stays free of retry logic and still imports only `llm.client`; the import boundary test was extended for the new modules. Migration 0003 is a clean, reversible widen with a lossy but documented downgrade, and the schema, model and `alembic check` stay aligned.
- Logs carry types, counts and delays only, never content or keys.

## Test coverage
Strong. 44 new unit tests across `test_limiter.py` and `test_retry.py` plus `test_policy_proof.py` (20 article burst on virtual time, failure matrix, log content check), covering FIFO order, oversize requests, cancel while queued and mid request, correction to actual tokens, throttle logging, cooldown across models, quota abort, config JSON parsing, adapter quota mapping, and DB tests for `attempts = 4` and `attempts = 0`. Gaps: no test for a non finite or zero `retry_after` through `start_cooldown` (minor above), and none for a give up on `retry_after_too_long` affecting other calls.
