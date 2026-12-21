# Verify: Rate limit & retry policy · spec 0011 · updated 2026-12-21
_Steps derived from spec 0011 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

## Commands
- [x] `uv run pytest tests/unit/test_config.py -q` → defaults match AC-1; the `.env.example` `MODEL_LIMITS` JSON gives `limits_for("gpt-6-luna") == (5000, 2_000_000)` and `(500, 200_000)` for any other model; base > max and malformed JSON are refused → AC-1
- [x] `FACTCHECK_LLM__MODEL_LIMITS='{"x":' uv run factcheck evals check; echo $?` → `Invalid configuration`, exit 2 (not a traceback) → AC-1
- [x] `FACTCHECK_LLM__BACKOFF_BASE_S=30 uv run factcheck evals check; echo $?` → names both `BACKOFF_BASE_S` and `BACKOFF_MAX_S`, exit 2 → AC-1
- [x] `FACTCHECK_LLM__SDK_MAX_RETRIES=2 uv run factcheck evals check; echo $?` → ignored, exit 0 → AC-1
- [x] `uv run pytest tests/unit/test_config.py -k wraps_the_adapter -q` → `build_llm_client` returns `RetryingLLMClient`, inner SDK has `max_retries == 0`, limiter has `max_in_flight` slots, `llm.limits` logged once → AC-1, AC-2
- [x] `uv run pytest tests/unit/test_openai_client.py -k "quota or plain_429" -q` → an `insufficient_quota` 429 body maps to `LLMQuotaExceeded` (an `LLMRequestError`); any other 429 stays `LLMRateLimited` → AC-3
- [x] `uv run pytest tests/unit/test_retry.py -q` → one case per rule table row, jitter caps 1, 2, 4, 8, 16, 20, 20; wrapper loop sets `attempts` on result and error; a cancel during the retry sleep holds no slot → AC-4, AC-5, AC-6
- [x] `uv run pytest tests/unit/test_limiter.py -q` → RPM, TPM by estimate and correction, FIFO order, oversize request alone and not passed, models independent, in flight cap free while waiting, cancels release the queue and semaphore, cooldown holds one model only, uncharged 429 on a request sent before the cooldown → AC-6 to AC-9
- [x] `uv run pytest tests/unit/test_policy_proof.py -k virtual_time -q` → the fake records `started_at` on virtual time with no real sleep → AC-10
- [x] `uv run pytest tests/unit/test_verify.py tests/unit/test_synth.py tests/unit/test_eval_judge.py -q` → one call per vote, vote `attempts` from the result or the error, synth and judge let a lasting `LLMBadOutput` propagate, `SummaryCheckError` counts check failures only → AC-11, AC-13
- [x] `uv run pytest tests/unit/test_policy_proof.py -k "extract or synth or verify_takes" -q` → through the wrapper: extract survives one bad output and two timeouts; synth's bad output is retried by the client with `Report.attempts == 1`; verify stores `attempts = 2` → AC-11, AC-12, AC-13
- [x] `FACTCHECK_TEST_DATABASE_URL=postgresql+psycopg://factcheck:factcheck@localhost:5432/factcheck_test uv run pytest -m db tests/db -q` → head is `0003`, `alembic check` clean, a vote with `attempts = 4` and `8` round trips through `save_vote` and `get_result`, `attempts = 0` refused, the downgrade caps at 2 and restores `IN (1, 2)` → AC-14
- [x] `docker compose exec -T postgres psql -U factcheck -d factcheck -tAc "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='ck_votes_attempts'"` → `CHECK ((attempts >= 1))` on the dev database → AC-14
- [x] `uv run pytest tests/unit/test_policy_proof.py -k logs -q` → `llm.retry`, `llm.gave_up`, `llm.cooldown`, `llm.throttled` carry their fields with `prompt_id` and `model` bound, and no claim text or model output → AC-15
- [x] `uv run pytest tests/unit/test_policy_proof.py -k burst -q` → 20 articles × 20 claims × k = 3 (1,200 verify plus 20 extract sends) all `ok`, no 60 second window over `rpm = 300` or `tpm = 150_000`, `in_flight_peak <= max_in_flight`, finishes in well under a second of real time → AC-16
- [x] `uv run pytest tests/unit/test_policy_proof.py -k "recover or wall or quota" -q` → random 429s, timeouts, 5xx recover with the right total attempts; 4 timeouts fail at `attempts = 4`; a second bad output at 2; `retry_after = 120` at 1 with `retry_after_too_long`; a wall of 429s starts one cooldown and charges only the first; `LLMQuotaExceeded` aborts verify and starts no more calls → AC-17
- [x] `uv run pytest tests/unit/test_import_boundary.py -q` → `llm.retry` and `llm.limiter` load no `openai`, `typer`, `rich`, `sqlalchemy`, `fastapi`; `pipeline/` loads only `llm.client` from `llm` → AC-18

## Value sourcing (vary the source, check the output)
- [x] Per model limits: set `FACTCHECK_LLM__MODEL_LIMITS='{"gpt-6-luna": {"rpm": 2}}'` and check `limits_for("gpt-6-luna") == (2, 200000)` while `limits_for("gpt-6.2-sol")` keeps the defaults; a typo like `gpt-6-lunar` shows in the `llm.limits` line and leaves luna on the defaults → limits keyed by the requested model
- [x] Estimate: `estimate_tokens` of a 41 character message with `max_output_tokens = 100` is 111, and a success replaces it with `tokens_in + tokens_out` in `send_log` → estimate and actual tokens
- [x] Send time: in the limiter tests, `sent_at` follows the injected virtual clock (0, 60, 120 for `rpm = 1`), never the wall clock → send time from the injected clock
- [x] `retry_after`: `retry-after-ms: 1500` gives 1.5 s and `retry-after: 2` gives 2 s (adapter tests); a 429 with `retry_after = 5` holds the model until t + 5 → `retry_after` from the headers
- [x] Jitter: with `rand = 0.0` a 429 without `retry_after` still cools the model `backoff_base_s`; with `rand = 1.0` the waits are the caps → jitter from the injected `rand`
- [x] Charged or not: a 429 on a request sent before another call's cooldown began costs no budget (seed 2 takes 3 requests on `max_attempts = 2`) → `slot.sent_at` against `cooldown_started_at`
- [x] Model key: limits and cooldowns use the `model` argument; a provider snapshot name in `LLMResult.model` never creates a separate window (the burst's `send_log` holds only `gpt-6-luna` and the extract model) → requested model, not snapshot
- [x] Quota vs rate limit: the 429 body `code` decides (`insufficient_quota` → abort, `rate_limit_exceeded` → retry) → error body `code`
- [x] Vote `attempts`: from `LLMResult.attempts` on ok and `LLMError.attempts` on failed; vote `tokens_in`/`tokens_out` are the successful request's only; vote `latency_ms` spans retries and waits → vote fields
- [x] Report `attempts`: still the commentary round (1 or 2), even when the client retried a bad output inside a round → report `attempts`

## Acceptance-criteria coverage
- AC-1: config tests, the three CLI exit 2 checks, the wiring test · AC-2: wiring test · AC-3: adapter quota tests, quota abort proof · AC-4: retry loop tests · AC-5: rule table and jitter caps · AC-6: retry loop and limiter tests · AC-7, AC-8: limiter tests · AC-9: cooldown tests, wall test · AC-10: fake on virtual time · AC-11: verify tests · AC-12: extract through the wrapper · AC-13: synth and judge tests · AC-14: db tests and the live CHECK · AC-15: log test · AC-16: burst test · AC-17: failure, wall, and quota tests · AC-18: import boundary tests
