# Verify: Claim verification with voting · spec 0003 · updated 2026-12-15

_Steps derived from spec 0003 acceptance criteria (AC-1 to AC-17) and its Value sourcing table. `/check verify` runs these; `/test` locks the durable ones. Commands that call the real API are marked (paid)._

## UI / manual

- [ ] (paid) `uv run factcheck verify tests/fixtures/articles/sample.md` → table titled `verdicts (verify@v1)` with columns `#`, claim, verdict, confidence, votes, justification; one row per extracted claim in `idx` order; exit 0 unless a claim failed → AC-1, AC-14
- [ ] In that table, every confidence cell reads `high k/k`, `medium m/k`, or `low t/k` and matches its votes cell (`S R U F` counts summing to k); a `low` row reads `unverifiable` with a justification starting `Votes split:` → AC-2, AC-3, AC-14
- [ ] Footer: line 1 totals sum to the claim count and show `k 3`; line 2 lists the extract model, the sorted verify snapshots, and both prompt IDs; line 3 shows summed tokens and latency → AC-12, AC-14
- [ ] Rerun with `FACTCHECK_VOTES_K=5` → every votes cell sums to 5 and confidence reads `x/5` (value source: `settings.votes_k`) → AC-1, AC-2
- [ ] (paid) Rerun with `FACTCHECK_VERIFY__MODEL=no-such-model` → stderr `LLMRequestError: …`, no table, exit 1, and the stderr log shows one `verify.aborted` and far fewer than k×n `llm.call` lines → AC-10, AC-14
- [ ] (paid) Rerun with `FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS=16` → votes fail with `LLMIncomplete`; failed rows show `failed`, `n/a`, and `LLMIncomplete` in the justification cell; stderr names the failed count and suggests `FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS`; exit 1 after the full table → AC-4, AC-9, AC-14
- [ ] (paid) `uv run factcheck verify --json tests/fixtures/articles/sample.md | python -c "import json,sys; d=json.load(sys.stdin); print(sorted(d))"` → `['extraction', 'verification']`; every vote carries `prompt_id`, a provider `model` snapshot, tokens, `latency_ms`, `raw_response`, `attempts` → AC-6, AC-14
- [ ] (paid) Pipe an opinion only article (`echo "I think cats are wonderful." | uv run factcheck verify -`) → "No claims found" on stderr, empty table plus footer `0 claims`, exit 0, no `verify@v1` call in the logs → AC-11, AC-14
- [ ] Look at the stderr logs of any run → `verify.started`, `verify.completed` with totals, tokens, latency; vote events carry `claim_id` and `sample_idx`; no claim text, reasoning, or exception message anywhere → AC-17

## Commands

- [ ] `uv run pytest tests/unit/test_voting.py` → all pass (3/3 high, 2/1 medium, three way split, majority with a failure, failed claim, k=5 cases, justification fall through) → AC-2, AC-3, AC-4, AC-5
- [ ] `uv run pytest tests/unit/test_verify.py -k "happy_path or semaphore"` → one verdict per claim in `idx` order, provenance copied, no temperature or seed, `max_in_flight_seen == 2` under `Semaphore(2)` → AC-1, AC-6, AC-7
- [ ] `uv run pytest tests/unit/test_verify.py -k "bad_output"` → retry once, `attempts == 2`, last attempt's error recorded, request error on the retry aborts → AC-8
- [ ] `uv run pytest tests/unit/test_verify.py -k "transient or failed_claim"` → each transient error is one failed vote with `attempts == 1`; other claims unaffected; failed claims counted in totals → AC-9, AC-12
- [ ] `uv run pytest tests/unit/test_verify.py -k "request_error or empty or bad_input or missing_prompt"` → bare `LLMRequestError` with cancellation; empty list makes zero calls; bad input and a missing prompt raise before any call → AC-1, AC-10, AC-11, AC-13
- [ ] `uv run pytest tests/unit/test_verify.py -k "confidence or logs"` → 1.7, −0.2, NaN clamped and logged with `raw_value`; logs carry bound context and no secret text → AC-6, AC-17
- [ ] `uv run pytest tests/unit/test_verify_models.py` → inconsistent votes, verdicts, and results are rejected → AC-1, AC-4, AC-12
- [ ] `uv run pytest tests/unit/test_cli_verify.py` → table, labels, JSON, exit codes 0, 1, 2, prompt check before extract, stdin → AC-14
- [ ] `uv run pytest tests/unit/test_prompts.py -k verify` → `verify@v1` locked and renders the claim in `<claim>` tags → AC-16
- [ ] (paid) `uv run pytest -m live tests/live/test_verify_live.py` → passes: all 9 fixture claims verified, at least 8 of 9 match → AC-15
- [ ] `uv run pytest && uv run pyright && uv run ruff check .` → all green → all

## Acceptance-criteria coverage

- AC-1: steps UI 1, UI 4; commands 2, 5, 7
- AC-2: UI 2, UI 4; command 1
- AC-3: UI 2; command 1
- AC-4: UI 6; commands 1, 7
- AC-5: command 1
- AC-6: UI 7; commands 2, 6
- AC-7: command 2
- AC-8: command 3
- AC-9: UI 6; command 4
- AC-10: UI 5; command 5
- AC-11: UI 8; command 5
- AC-12: UI 3; commands 4, 7
- AC-13: command 5
- AC-14: UI 1 to 3, 5 to 8; command 8
- AC-15: command 10
- AC-16: command 9
- AC-17: UI 9; command 6
