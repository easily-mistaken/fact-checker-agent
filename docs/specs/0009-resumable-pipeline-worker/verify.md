# Verify: resumable pipeline worker · spec 0009 · updated 2026-12-18
_Steps derived from spec 0009 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

You need `docker compose up -d` and `uv run factcheck db upgrade` first. Steps marked (paid) call OpenAI; the rest run offline.

## Commands
- [x] `FACTCHECK_WORKER__RETRY_BASE_S=400 uv run factcheck worker --once` → exits 2 and names `FACTCHECK_WORKER__RETRY_BASE_S` and `FACTCHECK_WORKER__RETRY_MAX_S` → AC-1
- [x] `grep FACTCHECK_WORKER__ .env.example` → both settings, commented out with defaults 15.0 and 300.0 → AC-1
- [x] `uv run factcheck submit article.md` twice → same 64 hex ID; first `created true`, second `created false`; status `queued`, attempts 0, k 3 → AC-13
- [x] `printf '\r\n  text\r\n' | uv run factcheck submit -` then submit `text` → same ID (body canonicalised) → AC-13
- [x] `FACTCHECK_VOTES_K=5 uv run factcheck submit article.md` on an existing article → JSON `k` stays 3, stderr note names the stored k → AC-13
- [x] `uv run factcheck submit empty.md` → exits 2, no database touched; with `FACTCHECK_DATABASE_URL` unset → exits 2; with Postgres stopped → exits 1 → AC-13
- [x] Mark an article failed (raw SQL), then `submit` → hint naming `--retry-failed`; `submit --retry-failed` → status `queued`, attempts 0 → AC-13
- [x] `uv run factcheck status abc` and `status <unknown 64 hex>` → both exit 2 → AC-14
- [x] `uv run factcheck status <id>` → status, attempts, available at, lease owner, last error, claim counts with pending, summary panel when done; `--json` → the whole `ArticleResult`, no lease token anywhere → AC-14
- [x] `FACTCHECK_SYNTH__PROMPT=v99 uv run factcheck worker --once` → exits 2 before any claim (article stays `queued`, attempts 0) → AC-12
- [x] `OPENAI_API_KEY= uv run factcheck worker --once` → exits 2 before connecting → AC-12
- [x] (paid) `uv run factcheck worker --once` after `submit` → exits 0; `status <id>` shows `done`, k votes per claim, a report; logs show `store.transition` to extracting, verifying, synthesising, done in order → AC-6, AC-10, AC-17
- [x] (paid) `uv run factcheck worker` (no `--once`), press Ctrl+C mid verify → logs `worker.stopping`, exits 0; `status` shows `queued`, attempts back to 0, votes kept; a second `worker --once` makes no call for the kept votes → AC-9, AC-11, AC-12
- [x] Press Ctrl+C twice quickly while stopping → the process exits 1 at once; the lease expires and the next `claim_next` sweep recovers the article → AC-12
- [x] `OPENAI_API_KEY=sk-bad uv run factcheck worker --once` with a queued article → exits 1 with `LLMRequestError`; the article is `queued`, attempts 0, claimable now → AC-8, AC-12
- [x] Stop Postgres, run `uv run factcheck worker --once` → exits 1 with `StoreUnavailable` → AC-10, AC-12
- [x] `uv run pytest tests/unit/test_run_vote_tasks.py` → votes handed over as they land; duplicate pair and mixed articles refused before any call; `LLMRequestError` wins over a sibling store failure → AC-2
- [x] `uv run pytest tests/unit/test_worker_plan.py` → `first_step` table, `retry_delay_s` 15, 30, then 300, `failure_action` table → AC-3, AC-4, AC-5
- [x] `FACTCHECK_TEST_DATABASE_URL=... uv run pytest tests/db/test_worker.py` → resume matrix, failure policy, lease loss, duplicate delivery, and shutdown all pass → AC-6 to AC-11, AC-17
- [x] `uv run pytest tests/unit/test_import_boundary.py` → the worker test finds no edge library loaded → AC-15
- [x] `FACTCHECK_TEST_DATABASE_URL=... uv run pytest tests/db/test_worker_logs.py` → no token, body, or claim text in any captured line → AC-16

## Value sourcing
- [x] `worker_id`: `status` of a leased article shows `lease_owner` as `<host>:<pid>:<6 hex>`; two workers get different suffixes
- [x] `lease_s`, `max_attempts`: set `FACTCHECK_QUEUE__MAX_ATTEMPTS=2` and make extract fail → `failed` after the second claim, not the third
- [x] Idle wait: `FACTCHECK_QUEUE__POLL_INTERVAL_S=5 uv run factcheck worker` with an empty queue → `worker.idle` (debug) about every 5 seconds
- [x] Heartbeat cadence and deadline: `FACTCHECK_QUEUE__LEASE_S=10 FACTCHECK_QUEUE__HEARTBEAT_S=2` → `queue.heartbeat` (debug) every 2 seconds while an article runs
- [x] First step from stored rows: an article with an extraction but status `queued` → first transition goes to `verifying`, no extract call
- [x] First transition map: report already stored → `queued` to `synthesising` to `done`, no synth call
- [x] Article text: spans of the stored claims index into the stored (canonical) body, not the submitted file with CRLF
- [x] Extraction after a lost race: the claims used are the stored ones (`worker.extraction_reused`)
- [x] Which calls: a claim with one failed vote → exactly one verify call on the next run
- [x] Where votes go: kill the worker mid verify → the votes already answered are in the `votes` table
- [x] Tally k: an article stored with k=3 but run with `FACTCHECK_VOTES_K=5` → 3 votes per claim
- [x] Which claims owe a tally: all k ok votes stored but untallied → tallied with no verify call
- [x] Unverified count: a split claim → `worker.retry_scheduled` error `1 of 2 claims unverified after attempt 1`
- [x] Synthesis input: the report's count sentence matches the stored verdicts
- [x] Failure action: bad input fails on attempt 1; `LLMTimeout` retries; `LLMRequestError` stops the worker
- [x] Retry delay: attempts 1 and 2 give `delay_s` 15 then 30; `FACTCHECK_WORKER__RETRY_BASE_S=1` gives 1 then 2
- [x] Cap: `article.attempts >= FACTCHECK_QUEUE__MAX_ATTEMPTS` gives `failed`, below it `queued`
- [x] `mark_failed` error: `status` shows the exception type and its full message (up to 1000 characters)
- [x] Stop and config error: `delay_s=0`, attempts refunded (claimable at once, attempts back to the pre claim value)
- [x] `submit` body, k, and length: a file over `FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS` exits 2; k comes from `FACTCHECK_VOTES_K` at create time only
- [x] `status` fields: every field comes from `get_result`; compare with `status --json`
- [x] Exit codes: 0 drained or stopped, 2 config or prompt, 1 provider rejection, store error, or crash

## Acceptance-criteria coverage
- AC-1 config steps 1 to 2 · AC-2 vote task tests · AC-3 to AC-5 plan tests and first step rows · AC-6 paid run and db tests · AC-7 db tests (lease loss, heartbeat race, deadline) · AC-8 bad key, failure rows · AC-9 Ctrl+C resume and resume matrix · AC-10 paid run, Postgres down · AC-11 Ctrl+C and shutdown tests · AC-12 startup checks, signals, exit codes · AC-13 submit steps · AC-14 status steps · AC-15 import boundary test · AC-16 log scan · AC-17 paid run and duplicate delivery test
