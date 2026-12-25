# Scope: Fact Checking Agent

A service that takes an English article, extracts its atomic factual claims, verifies each one with several LLM votes, and returns per claim verdicts with text spans plus a short summary. It is a learning and portfolio project: the goal is to get the LLM harness right (structured output, parallel calls, partial failure, retries, idempotency, voting, evals). Source of truth for the design: [docs/BRIEF.md](../BRIEF.md).

**Build approach:** Skateboard (ship the smallest usable whole first, a CLI that fact checks one article, then grow it release by release, each one still working).
**Workflow:** Beta (after `/develop`: `/check verify`, then `/test`). The project default level of rigor. `/architect` is the recommended first stop for a feature with a real decision, but skippable when you already know the build. Any feature can carry its own tag (e.g. `· GA`) to do more or less.

_These are recommendations to keep your build orderly, not requirements. Skip anything that does not fit: if you already know how to build a feature, use `/develop` and skip `/architect`. You decide when a feature is `done`._

## At a glance

| # | Feature | Phase | Status |
|---|---------|-------|--------|
| 1 | Stack & architecture | Foundation | done |
| 2 | Coding standards & tooling | Foundation | done |
| 3 | Claim extraction | Release 1 | done |
| 4 | Claim verification with voting | Release 1 | done |
| 5 | Report synthesis & CLI run | Release 1 | done |
| 6 | Eval datasets | Release 2 | done |
| 7 | Eval harness & scoring | Release 2 | done |
| 8 | Data model | Release 3 | done |
| 9 | Job queue & outbox | Release 3 | done |
| 10 | Resumable pipeline worker | Release 3 | done |
| 11 | Article API | Release 3 | done |
| 12 | Rate limit & retry policy | Release 4 | done |
| 13 | Fault injection suite | Release 4 | done |
| 14 | Design system & UI foundation | Release 5 | done |
| 15 | Live verdict stream | Release 5 | done |
| 16 | Fact check results page | Release 5 | done |

## Foundations

### 1. Stack & architecture
Python, FastAPI, Pydantic, Postgres and asyncio are already chosen. This spec settles the rest: project layout, the LLM provider and models for extraction vs verification (you have an OpenAI key), the structured output client, prompt versioning, and config. Then scaffold a runnable project.
**Done when:** the decisions are recorded in a spec, and the empty scaffold installs, runs, and calls the chosen model once with a typed response.
spec [0001](../specs/0001-stack-architecture/index.md) · code in [src/factcheck/](../../src/factcheck/)
- [x] Decide the stack (spec): `/architect stack & architecture`
- [x] Scaffold from the decision: `/develop stack & architecture`
- [x] Verify it: `/check verify stack & architecture`
- [x] Test it: `/test stack & architecture` · skipped (the scaffold's own 65 tests cover the spec's checks; all green in /check verify)

### 2. Coding standards & tooling
Capture conventions from the real scaffold, then install lint, format, type checking, and pre commit hooks so all later code follows them.
**Done when:** root `AGENTS.md` reflects the real stack, and lint, format, and type checks run clean.
code in [pyproject.toml](../../pyproject.toml) · [.pre-commit-config.yaml](../../.pre-commit-config.yaml) · [.github/workflows/ci.yml](../../.github/workflows/ci.yml)
- [x] Capture conventions + tooling choices: `/audit`
- [x] Install the tooling: `/develop tooling`
  - [x] Ruff and Pyright strict configured; scaffold fixed to pass both
  - [x] pre-commit hooks (ruff check, ruff format, pyright)
  - [x] GitHub Actions CI (ruff, pyright, offline pytest)

## Release 1: Fact check one article from the CLI (M0)

### 3. Claim extraction · done
The most important prompt (`extract@v1`): turn an article into atomic, self contained, opinion free claims, each with an exact `quote`. IDs and spans are computed in code, never by the LLM.
**Done when:** a sample article yields typed claims with pronouns resolved; each quote maps to a span (exact match, then fuzzy, else `null`); zero claims is logged and flagged, not retried blindly.
spec [0002](../specs/0002-claim-extraction.md) · code in [src/factcheck/pipeline/](../../src/factcheck/pipeline/)
- [x] Design it (spec): `/architect claim extraction`
- [x] Build it: `/develop claim extraction`
  - [x] Models, settings, and the draft `extract@v1` prompt (AC-1, AC-3, AC-8, AC-13)
  - [x] Thin `extract_claims()` plus the `factcheck extract` command, end to end with exact spans (AC-1, AC-5, AC-8 to AC-12)
  - [x] Span cascade (normalized, fuzzy, cursor) and the dedup, invalid, and flag rules (AC-3, AC-4, AC-6, AC-7)
  - [x] Offline tests, then a live check and prompt lock (AC-2 to AC-13)
- [x] Verify it: `/check verify claim extraction`
- [x] Test it: `/test claim extraction`

### 4. Claim verification with voting · done
Verify each claim with k=3 independent votes (`verify@v1`), in parallel under a semaphore. The majority sets the verdict, and vote agreement sets the confidence.
**Done when:** every claim gets a verdict, an agreement based confidence, and the vote breakdown; a three way split resolves to `unverifiable`; in flight calls never exceed the configured cap.
spec [0003](../specs/0003-claim-verification-voting/index.md) · code in [src/factcheck/pipeline/](../../src/factcheck/pipeline/)
- [x] Design it (spec): `/architect claim verification with voting`
- [x] Build it: `/develop claim verification with voting`
  - [x] Models with validators, the draft `verify@v1` prompt, and the pure `tally` rule (AC-1 to AC-6, AC-16)
  - [x] Thin `verify_claims()` plus the `factcheck verify` command, end to end with failed votes recorded (AC-1, AC-6, AC-7, AC-9, AC-11 to AC-14, AC-17)
  - [x] Bad output retry and the request error abort (AC-8, AC-10, AC-14)
  - [x] Offline tests, then a live check on the labelled claim fixture and prompt lock (AC-1 to AC-17)
- [x] Verify it: `/check verify claim verification with voting`
- [x] Test it: `/test claim verification with voting`

### 5. Report synthesis & CLI run · done
Write the 2 to 4 sentence summary (`synth@v1`) from verdicts and totals computed in code, and wire extract, verify, and synthesise into one CLI command that prints a results table. BRIEF §5.3 already decides the prompt and rules.
**Done when:** one command runs end to end on a sample article and prints claims, verdicts, votes, and summary; the numbers in the summary are checked in code against the real totals.
spec [0004](../specs/0004-report-synthesis-cli-run/index.md) · code in [src/factcheck/pipeline/synth.py](../../src/factcheck/pipeline/synth.py) · [src/factcheck/cli.py](../../src/factcheck/cli.py)
- [x] Design it (spec): `/architect report synthesis & CLI run`
- [x] Build it: `/develop report synthesis & CLI run`
  - [x] Models, `count_sentence`, and the draft `synth@v1` prompt (AC-3, AC-9, AC-10)
  - [x] Thin `synthesize_report()` plus the `factcheck run` command, end to end with the failed claims skip and `report_error` (AC-1, AC-2, AC-4, AC-11 to AC-14)
  - [x] Commentary check and the shared retry with problems fed back (AC-5 to AC-8, AC-14, AC-15)
  - [x] Offline tests, then a live run on `sample.md` and prompt lock (AC-1 to AC-16)
- [x] Verify it: `/check verify report synthesis & CLI run`
- [x] Test it: `/test report synthesis & CLI run`

## Release 2: Measure it (M1)

### 6. Eval datasets · done
Hand labelled data: 10 to 20 seeded Wikipedia style paragraphs with facts deliberately changed, plus an adversarial set (opinions posing as facts, tautologies, pronoun chains, compound sentences, true facts with a false conclusion). Needs a decision on the label format and expected claim lists.
**Done when:** both sets exist in a versioned format, with expected claims and expected verdicts for every item.
spec [0005](../specs/0005-eval-datasets/index.md) · code in `src/factcheck/evals/`, data in `evals/datasets/`
- [x] Design it (spec): `/architect eval datasets`
- [x] Build it: `/develop eval datasets`
  - [x] Loader, label rules, and `factcheck evals check` with one real seeded item (AC-1 to AC-8, AC-11, AC-12, AC-14, AC-15)
  - [x] Hash lock and `factcheck evals lock` (AC-9, AC-10, AC-13)
  - [x] Labelling guide, then 12 seeded items locked as `seeded@v1` (AC-17, AC-19)
  - [x] 16 adversarial items locked as `adversarial@v1`, plus the real data CI test (AC-16, AC-18)
- [x] Verify it: `/check verify eval datasets`
- [x] Test it: `/test eval datasets`

### 7. Eval harness & scoring · done
One command scores extraction and verification on the datasets, and stores scores with prompt versions and model IDs. Matching extracted claims against expected claims is the real decision here.
**Done when:** a run reports extraction recall, precision, atomicity, and span located rate, plus verification accuracy, confusion matrix, unverifiable rate, and accuracy by agreement level; baseline scores are saved per prompt version.
spec [0006](../specs/0006-eval-harness-scoring/index.md) · code in `src/factcheck/evals/` (`harness.py`, `judge.py`, `scoring.py`, `store.py`) and `factcheck evals run` in `src/factcheck/cli.py`
- [x] Design it (spec): `/architect eval harness & scoring`
- [x] Build it: `/develop eval harness & scoring`
  - [x] Verification eval on gold claims: `factcheck evals run --step verify`, run records, plan line, `--item`, `--json`, failure isolation and abort (AC-1 to AC-3, AC-9 to AC-13, AC-16, AC-17, AC-19 to AC-21)
  - [x] Extraction eval: `judge` step and locked `judge@v1`, validated judge map with one retry, extraction scores with per category breakdown (AC-4 to AC-8, AC-11, AC-18 to AC-21)
  - [x] Baselines and comparison: `--save-baseline`, `--against`, baseline selection and deltas (AC-2, AC-14 to AC-17)
  - [x] Live check, then first baselines committed for `seeded@v1` and `adversarial@v1` (AC-21, AC-22)
- [x] Verify it: `/check verify eval harness & scoring`
- [x] Test it: `/test eval harness & scoring`

## Release 3: Async service (M2)

### 8. Data model · done
Postgres tables for articles, claims, votes, and reports: status lifecycles, a content addressed article ID, unique keys that make every write idempotent, and the prompt version and model ID on every vote and report.
**Done when:** the schema supports resume from any state, one vote per `(claim, sample)` enforced by a constraint, and a retry count and error on failed articles, without a breaking migration later.
spec [0007](../specs/0007-data-model/index.md) · code in [src/factcheck/db/](../../src/factcheck/db/) and [src/factcheck/store.py](../../src/factcheck/store.py)
- [x] Design it (spec): `/architect data model`
- [x] Build it: `/develop data model`
  - [x] Infrastructure and config: dependencies, `compose.yaml`, `Settings.database_url` as a secret, the `db` test marker (AC-1, AC-2, AC-20)
  - [x] Domain types and schema: `canonical_article_text`, the `Article`/`VoteTask`/`UntalliedClaim`/`ArticleResult` models and the transition table, `db/schema.py`, the `0001_initial` migration, `factcheck db upgrade` and `db current` (AC-3 to AC-7)
  - [x] Store skateboard: `store.py` port and errors, `PostgresStore` article create, read, transition, and mark failed against real Postgres (AC-8 to AC-11, AC-20)
  - [x] Idempotent writes and reads: extraction, vote tasks, untallied claims, votes, tallies, report, and the `get_result` round trip (AC-12 to AC-17)
  - [x] Guarantees: constraint rejection tests, resume matrix, CI Postgres service, import boundary, and logging (AC-18 to AC-22)
- [x] Verify it: `/check verify data model`
- [x] Test it: `/test data model`

### 9. Job queue & outbox · done
Store the article and enqueue it atomically, so a crash between the two never strands work. Settles the open queue decision (Postgres `SKIP LOCKED`, Redis, or SQS).
**Done when:** a submitted article is always picked up exactly by one worker at a time, even after a crash right after insert; redelivery is safe.
spec [0008](../specs/0008-job-queue-leases/index.md) · code in [src/factcheck/db/store.py](../../src/factcheck/db/store.py), [src/factcheck/store.py](../../src/factcheck/store.py), and migration `0002_queue_lease`
- [x] Design it (spec): `/architect job queue & outbox`
- [x] Build it: `/develop job queue & outbox`
  - [x] Config, models, and schema: `QueueConfig`, `Article` lease fields and `Lease`, the transition table change, migration `0002_queue_lease` (AC-1 to AC-3)
  - [x] Queue skateboard: `LeaseLost`, the new `Store` signatures, `claim_next` claim, fenced `transition` and `mark_failed`, existing tests moved to the claim helper (AC-4, AC-7, AC-10, AC-11, AC-16)
  - [x] Lease upkeep and recovery: `heartbeat`, `requeue` with delay and refund, `requeue_failed`, the capped sweep (AC-5, AC-6, AC-9, AC-12, AC-13)
  - [x] Guarantees: concurrency, crash and fence, crash loop, lease CHECK rejection tests, and `queue.*` logging (AC-8, AC-14 to AC-16)
- [x] Verify it: `/check verify job queue & outbox`
- [x] Test it: `/test job queue & outbox`

### 10. Resumable pipeline worker · done
Run the Release 1 pipeline inside a worker: take a lease on the article, persist after every step, run only missing (claim, sample) tasks on resume, and move a poison article to `failed` after capped retries.
**Done when:** a worker resumed mid article skips extraction if claims exist and never calls the LLM again for a stored vote; statuses move `queued → extracting → verifying → synthesising → done | failed`.
spec [0009](../specs/0009-resumable-pipeline-worker/index.md) · code in [src/factcheck/worker/](../../src/factcheck/worker/), `run_vote_tasks` in [src/factcheck/pipeline/verify.py](../../src/factcheck/pipeline/verify.py), and the `worker`, `submit`, `status` commands in [src/factcheck/cli.py](../../src/factcheck/cli.py)
- [x] Design it (spec): `/architect resumable pipeline worker`
- [x] Build it: `/develop resumable pipeline worker`
  - [x] Worker skateboard: `run_vote_tasks`, `first_step`, happy path `process_article`, `run_worker --once`, and the `submit`, `status`, `worker --once` commands (AC-2, AC-3, AC-6, AC-10, AC-13, AC-14, AC-17)
  - [x] Resume from any stored state: `verification_from_stored`, extraction reuse, `StepRefused`, resume matrix with call counts (AC-3, AC-6, AC-9)
  - [x] Failure policy: `WorkerConfig`, backoff and cap, `failure_action`, config error stop, abandon, `synth` probe, exit codes (AC-1, AC-4, AC-5, AC-8, AC-10, AC-12)
  - [x] Lease upkeep and shutdown: heartbeat with deadline, lost lease cancel, stop with refunded requeue, signal handlers (AC-7, AC-10, AC-11, AC-12, AC-17)
  - [x] Guarantees: `worker/` import boundary, `worker.*` logging and the log scan (AC-15, AC-16)
- [x] Verify it: `/check verify resumable pipeline worker`
- [x] Test it: `/test resumable pipeline worker`

### 11. Article API · done
`POST /articles` returns an ID at once; `GET /articles/{id}` returns status, claims with spans, and the report when done. Resubmitting the same text returns the stored result with no LLM calls. BRIEF §3 already defines the shapes; still open (from specs 0008 and 0009): whether resubmitting a `failed` article requeues it, which stored fields the response leaves out (`lease_owner`), how store errors map to HTTP codes, and how the API and the worker run side by side.
**Done when:** 5 articles submitted concurrently all finish and are queryable; a duplicate submit makes zero LLM calls.
spec [0010](../specs/0010-article-api/index.md) · code in [src/factcheck/api/](../../src/factcheck/api/) and the `serve` command in [src/factcheck/cli.py](../../src/factcheck/cli.py)
- [x] Design it (spec): `/architect article API`
- [x] Build it: `/develop article API`
  - [x] API skateboard: deps, `ApiConfig`, `Store.ping`, response models and mapping, `POST /articles`, `GET /articles/{id}`, error handlers, `factcheck serve`, import boundary (AC-1 to AC-9, AC-11, AC-14 to AC-16, AC-18)
  - [x] Retry and health: `POST /articles/{id}/retry`, `GET /health` (AC-12, AC-13)
  - [x] Hardening: `max_body_size` 413 cap, request logging middleware (AC-10, AC-17)
  - [x] Done when proof: 5 concurrent submits, two workers, duplicate makes zero LLM calls (AC-19)
  - [x] Body limit fix (spec amended 2026-12-19): swap `max_body_size` for the `api/limits.py` middleware inside the request log, so a 413 logs status 413; 405 logs its route (AC-10, AC-17)
- [x] Verify it: `/check verify article API`
- [x] Test it: `/test article API`

## Release 4: Hardened (M3)

### 12. Rate limit & retry policy · done
One shared policy for every LLM call: semaphore sized from the provider's RPM and TPM limits, exponential backoff with jitter, `Retry-After` respected, capped attempts, one retry on malformed output. Sized for the 1,200 call peak burst.
**Done when:** a burst of 20 articles completes without exceeding the configured limit, and 429s, timeouts, and bad JSON each recover or fail cleanly as the brief's failure table says.
spec [0011](../specs/0011-rate-limit-retry-policy/index.md) · code in [src/factcheck/llm/](../../src/factcheck/llm/)
- [x] Design it (spec): `/architect rate limit & retry policy`
- [x] Build it: `/develop rate limit & retry policy`
  - [x] Retry slice: contract and config, `retry_delay`, `RetryingLLMClient`, SDK retries off, quota abort, import boundary (AC-1 to AC-6, AC-18)
  - [x] Step cleanup and data: one call per vote, synth and judge drop bad output branches, `0003_vote_attempts` migration (AC-11 to AC-14)
  - [x] Limits slice: per model FIFO sliding window limiter, cooldown, uncharged 429s, virtual time on the fake (AC-6 to AC-10)
  - [x] Logs and proof: `llm.*` events, 20 article burst and failure tests on virtual time (AC-15 to AC-17)
- [x] Verify it: `/check verify rate limit & retry policy`
- [x] Test it: `/test rate limit & retry policy`

### 13. Fault injection suite · done
Repeatable chaos runs: random 429s, timeouts, `kill -9` of a worker mid article, and duplicate delivery. This is the proof that the harness is correct.
**Done when:** under every injected fault, every article still finishes correctly, there are no duplicate votes, and already verified claims are not run again after a crash.
spec [0012](../specs/0012-fault-injection-suite/index.md) · code in [tests/db/chaos/](../../tests/db/chaos/)
- [x] Design it (spec): `/architect fault injection suite`
- [x] Build it: `/develop fault injection suite`
  - [x] Oracle and first in process slice: deterministic articles, `FaultPlan`, `FaultyLLM`, `check_run`, 2 workers under LLM faults, seeds and replay options (AC-1 to AC-3, AC-8, AC-9, AC-11)
  - [x] Store faults and duplicate delivery: janitor, write recorder, AC-7 snapshots on abandon, the rendezvous (AC-4, AC-5, AC-7)
  - [x] Oracle self tests: broken `vote_tasks`, verdict flipping fake (AC-12)
  - [x] SIGKILL layer: `chaos_worker.py`, the four kill scenarios, snapshot shapes, `chaos` marker and CI step (AC-6, AC-7, AC-10, AC-11)
- [x] Verify it: `/check verify fault injection suite`
- [x] Test it: `/test fault injection suite`

## Release 5: Demo UI (M7)

### 14. Design system & UI foundation · done
A small visual language for the demo: verdict colours (supported, refuted, unverifiable) that pass contrast checks, type, spacing, and the few base components the results page needs.
**Done when:** `design.md` covers colour, type, spacing, and components, and base components handle focus and keyboard.
spec [0013](../specs/0013-design-system-ui-foundation/index.md) · code in [web/](../../web/) · [design.md](../../design.md) · [src/factcheck/api/web.py](../../src/factcheck/api/web.py)
- [x] Design it (spec): `/architect design system & UI foundation`
- [x] Build it: `/develop design system & UI foundation`
  - [x] Served skateboard: `web/` scaffold (pnpm, Node 24, Vite, React, TS strict, Biome, Vitest, Fontsource), tokens and marks CSS, a first `/design`, the dev proxy, and `factcheck serve` serving the build with its fallback rules (AC-4, AC-13 to AC-15, AC-17)
  - [x] The written system: `design.md`, token parity, contrast, and colour literal tests (AC-1 to AC-3)
  - [x] Components: `RoughShape`, `VoteTally`, labels, notes, `segmentArticle`, motion, then `Button`, `PasteBox`, `StatusLine`, `ClaimCard`, `UnplacedClaimNote`, `SummaryBox`, `Stamp`, `ProofLayout` (AC-5 to AC-8, AC-10, AC-11, AC-19)
  - [x] Proof and shipping: the full `/design` sample, axe and keyboard tests, the Playwright smoke test, pre-commit, the CI web job, and the Docker Node stage (AC-9, AC-12, AC-13, AC-15, AC-16, AC-18)
- [x] Verify it: `/check verify design system & UI foundation`
- [x] Test it: `/test design system & UI foundation`

### 15. Live verdict stream · done
`GET /articles/{id}/events` streams status changes and each claim verdict as it lands, so the UI updates live instead of polling.
**Done when:** a client sees every status change and verdict in order, and a reconnecting client catches up without missing or duplicating events.
spec [0014](../specs/0014-live-verdict-stream/index.md) · code in [src/factcheck/api/app.py](../../src/factcheck/api/app.py), [src/factcheck/db/store.py](../../src/factcheck/db/store.py)
- [x] Design it (spec): `/architect live verdict stream`
- [x] Build it: `/develop live verdict stream`
  - [x] The event log: event models, `article_events` and `articles.event_seq` (revision 0004), every `PostgresStore` write appends in its own transaction, `events_after` (AC-3 to AC-10)
  - [x] The stream: `GET /articles/{id}/events` with snapshot, deltas, `Last-Event-ID` resume, and `end`, plus the "Done when" test (AC-2, AC-11 to AC-14, AC-20)
  - [x] Bounds: stream slot cap, lifetime and outage closes, the SIGTERM stop event, `api.stream_*` logs (AC-1, AC-15 to AC-19)
  - [x] Proof under faults: event log checks in the chaos oracle, plus two self tests (AC-21)
- [x] Verify it: `/check verify live verdict stream`
- [x] Test it: `/test live verdict stream`

### 16. Fact check results page · done
Paste an article, watch it get checked, and read the result: claim spans highlighted in the article by verdict colour, a claim list with votes and justifications, and the summary.
**Done when:** you can submit an article, see verdicts arrive live, click a highlight to see its claim, and the page handles processing, failed, and `span=null` claims.
spec [0015](../specs/0015-fact-check-results-page/index.md) · code in [web/src/](../../web/src/), [src/factcheck/api/app.py](../../src/factcheck/api/app.py)
- [x] Design it (spec): `/architect fact check results page`
- [x] Build it: `/develop fact check results page`
  - [x] Paste and watch it live: the `/health` limit, the OpenAPI event schemas and `factcheck openapi`, generated types, `foldEvent`, the stream hook, the home page, and `/check/:id` (AC-1 to AC-6, AC-8, AC-10 to AC-12, AC-20)
  - [x] Every state: submit errors, the duplicate note, not found and store down, retry waits, extraction flags, failed and retry, unplaced claims, vote details, click to claim, live draw in (AC-7 to AC-9, AC-15 to AC-21)
  - [x] A bad connection: reopen delays and the polling fallback (AC-13, AC-14)
  - [x] Accessible and proven: announcements, titles, `/design` and `design.md` updates, the Vitest suite, and the Playwright "Done when" test (AC-22 to AC-26)
- [x] Verify it: `/check verify fact check results page`
- [x] Test it: `/test fact check results page`

## Deferred
Out of scope for the current build pass, kept so the plan stays honest.
- **Cross model voting (M4)**: votes from 2 to 3 providers, weighted vs unweighted, compared on accuracy, cost, and latency · needs a decision (needs a second provider key)
- **Web search evidence (M5)**: v2 verification with search results per claim, and a policy for when search fails; compared with v1 on the same eval set · needs a decision
- **Observability (M6)**: traces, tokens, cost per article, p50/p95 latency; one query explains what an article cost and why it was slow · needs a decision
- **FEVER eval set**: verification accuracy at scale on an established dataset
- **Weighted voting**: weights learned from the eval set
- **Untrusted input guardrails**: prompt injection defence for article text · needs a decision
- **Private articles**: stop sharing results across users for identical text · needs a decision
- **BRIEF §5.3 note**: point the BRIEF's synthesis prompt at spec 0004, which replaces it · from spec 0004
- **Long articles**: chunked extraction with coreference across chunks, for input over `extract.max_article_chars` · needs a decision · from spec 0002
- **Judge check set**: about 6 hand checked match maps (both `compound` items included) and a mode that scores `judge@vN` against them, so the judge's own error rate is known · from spec 0006
- **Eval refinements**: `evals run --repeat N` (mean, min/max) once baselines show run to run noise; a span agreement metric (extracted span vs gold span); `evals prune --keep N` for old run records · from spec 0006
- **API auth, CORS, and rate limiting**: needed before any exposure beyond localhost; the API ships with none, bound to 127.0.0.1. The results page (spec 0015) stays localhost only and makes submitting one click away, so this matters more now · needs a decision · from spec 0010
- **Recent checks list**: a list of past fact checks on the home page; there is no list endpoint today · needs a decision · from spec 0015
- **Pushed stream wake up**: `LISTEN/NOTIFY` (one listener per API process) in place of the 0.5 s poll, if measured poll load or latency ever matters · needs a decision · from spec 0014
- **Results page polish**: link a mark and its margin note on hover (hovering either one lights up the other), and an animated hero on the home page that draws the sample's marks in. Nice to have, not needed · from the desk sheet and scorecard work
- **Per vote stream events**: a vote tally filling one vote at a time; left out on purpose, and spec 0015 keeps them out · needs a decision · from spec 0014
- **Shared LLM rate limiter across workers**: limits are each process's share today (set by hand as the key's limit divided by workers); a Postgres backed shared window only if measured 429 rates show the share wastes too much · needs a decision · from spec 0011

## Legend

**The decision box.** Every feature carries exactly one, the sub-task whose label ends with `(spec)`. Its wording varies (`Design it (spec)` normally, `Decide the stack (spec)` on Stack & architecture), so skills locate it by that `(spec)` suffix, never by an exact label. Every other box is an execution box and `/architect` never ticks one.

**Feature lifecycle**: the scope updates as a feature moves; each row is what it shows and who sets it:

| State | Set by | The feature shows |
|---|---|---|
| `planned` · needs a decision | `/scope` | one box: `Design it (spec): /architect <feature>` |
| `in-progress` (designed) | **`/architect` at spec capture** | `Design it` ticked; spec linked; `Build it: /develop <feature>` + **2 to 5 milestones**; the tier's closing boxes (`Verify it` Alpha+, `Test it` Beta+, `Review it` + `Document it` GA); any surfaced follow up enrolled |
| `in-progress` (building) | `/develop` | milestone sub boxes tick one by one; code pointer filled |
| `in-progress` (verified) | `/check verify` | `Build it` + milestones ticked; `Verify it` ticked |
| `done` | **you, when you decide it is** (any skill sets it when you say so); `/sync` reconciles | boxes you ran ticked, skipped ones marked skipped; the tier's last stage (`Prototype` → after `/develop`; `Alpha` → after `/check verify`; `Beta`/`GA` → after `/test`) is the suggested point to call it done; `/sync` captures conventions |

- **Next step** = the first unticked box (always a command or a tracked milestone).
- **needs a decision** = run `/architect` first; otherwise straight to `/develop` (or `/audit` for standards & tooling). The tag drops once the spec is captured.
- **Atomic build tasks live in the spec's `## Build plan`, not here**: the scope carries only the milestone rollup.
- **Status** `planned` → `in-progress` → `done`, plus `existing` (pre workflow) and `dropped` (de scoped, kept for history).
- **Approach tag** beside a heading (e.g. `· Facade`) overrides the project default for that feature; no tag = inherits it.
- **Workflow tier tag** beside a heading (e.g. `· GA`, `· Prototype`) sets that one feature's rigor above or below the project default; no tag inherits the default. It decides the feature's check boxes and each skill's next suggestion.
- **Workflow** (header line) is the project default, what runs after `/develop`: **Prototype** = nothing (trust develop's own build time self check); **Alpha** = `/check verify`; **Beta** = `/check verify` then `/test`; **GA** = adds a fresh model `/check review` then `/document`. A feature built on an unratified decision (an `Assumed` spec) stays flagged, but that never blocks `done`.
- **Pointer line** (`spec <n> · code in <path>`): the spec link added by `/architect`, the code path by `/develop`.
