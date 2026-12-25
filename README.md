<div align="center">

# factcheck

**An LLM fact-checking pipeline that treats correctness as an engineering problem, not a prompt.**

Give it an article. It pulls out every atomic factual claim, has several independent LLM votes check each one,
and returns a verdict per claim with a confidence from vote agreement and the exact character span in the source
text, marked live on the page as the votes land.

[![CI](https://github.com/easily-mistaken/fact-checker-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/easily-mistaken/fact-checker-agent/actions/workflows/ci.yml)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![Pyright strict](https://img.shields.io/badge/types-pyright%20strict-2C6FB7)
![Ruff](https://img.shields.io/badge/lint-ruff-D7FF64?logo=ruff&logoColor=black)
![uv](https://img.shields.io/badge/packaging-uv-DE5FE9)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/results-dark.png">
    <img src="docs/images/results-light.png" width="860" alt="The results page for an article about Marie Curie: a scorecard of 22 supported, 3 refuted and 2 unverifiable claims, a red 3 errors found stamp, and the article with each claim marked by its verdict beside folded margin notes.">
  </picture>
</p>

---

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works.svg" alt="How it works: the article is normalized and given an ID, the LLM extracts claims, code locates each claim's span, the LLM casts k votes per claim, code tallies them, the LLM writes a summary whose numbers code checks, and the verdicts come out. A real claim is followed through: born in Warsaw in 1869, claim 7, characters 122 to 152, votes supported, refuted, refuted, refuted at medium confidence, a red strike on 1869.">
</picture>

<sub>One real claim from the Marie Curie check, followed through every step. Each step is explained in
[the pipeline, step by step](#the-pipeline-step-by-step). Editable source:
[docs/how-it-works.excalidraw](docs/how-it-works.excalidraw).</sub>

## Why this project exists

Calling an LLM once is easy. Getting dependable answers from dozens of calls is harder. They run in parallel,
some fail, the model doesn't answer the same way twice, and its output can come back malformed.
`factcheck` is built around that second problem. The "agent" is the easy part; the **harness** is the point:

- **Structured output everywhere.** Every LLM call goes through one typed contract with a Pydantic schema and a versioned prompt ID.
- **Self-consistency voting.** Each claim gets *k* independent votes. The majority sets the verdict, and **agreement, not the model's self-reported number**, sets the confidence.
- **Graceful partial failure.** A timeout on one vote becomes a recorded failed vote, not a crashed run. Only errors that will never succeed on retry (bad key, unknown model) abort the run.
- **The LLM never does what code can do.** IDs, ordering, character spans, vote tallies and totals are all computed in code. LLMs count characters badly and make up identifiers.

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
  <img src="docs/images/architecture.svg" alt="Architecture: the browser talks to the FastAPI API over HTTP and gets live updates over SSE; the API and the CLI reach Postgres, which is the job queue, through the Store port; several resumable workers take leases and write results, running the pure pipeline, which renders versioned prompts and calls OpenAI through an LLM client with retries and pacing; the evals harness scores the pipeline.">
</picture>

<sub>The API never calls the LLM: it queues articles in Postgres and streams what the workers write. Editable
source: [docs/architecture.excalidraw](docs/architecture.excalidraw).</sub>

## Results

Scored with `factcheck evals run` on two hand-labelled datasets, against the committed
[baselines](evals/baselines/) (verify on `gpt-6-luna` with *k* = 3; extract and the judge on `gpt-6.2-sol`):

| | Seeded set | Adversarial set |
| --- | --- | --- |
| **Verdict accuracy** | **92.5%** (124 of 134 claims) | **92.3%** (72 of 78) |
| Votes that failed | 0% | 0% |
| Extracted claims located in the text | 100% | 100% |
| Opinions or predictions extracted as facts | 0% | 0% |
| Extraction recall (labelled claims found) | 72% | 79% |
| Extraction precision | 47% | 55% |

Verification is scored on the labelled claims themselves, so extraction mistakes never leak into its accuracy.
Extraction precision is the weak number, and it's mostly granularity: the extractor splits sentences into more
claims than the labels list, and a claim the labels don't name counts against precision even when it's true and
checkable. Datasets and labelling rules: [evals/datasets/](evals/datasets/README.md).

## Try it

You need [uv](https://docs.astral.sh/uv/), Docker, Node 24 with pnpm, and an OpenAI API key.

```bash
git clone https://github.com/easily-mistaken/fact-checker-agent.git
cd fact-checker-agent
cp .env.example .env              # then set OPENAI_API_KEY
uv sync && pnpm --dir web install && pnpm --dir web build

docker compose up -d              # Postgres 17
uv run factcheck db upgrade
uv run factcheck serve            # the UI and API on http://127.0.0.1:8000
uv run factcheck worker           # in a second terminal: does the paid LLM work
```

Open <http://127.0.0.1:8000> and pick one of the examples: each has planted errors for the checker to catch.
Resubmitting the same text returns the stored result without new LLM calls.

**Just the CLI, no database:**

```bash
uv sync
cp .env.example .env              # then set OPENAI_API_KEY
uv run factcheck run tests/fixtures/articles/sample.md
```

The sample is a short Marie Curie biography with a hand-labelled expected claim list. It mixes checkable facts
with opinion ("the most inspiring scientist who ever lived") and prediction, which the extractor has to leave out.

## The pipeline, step by step

**1. Extract.** One call with a strong model turns the article into *atomic, self-contained* claims. Opinions are
dropped, compound sentences are split, and pronouns are resolved ("He has 100 centuries" becomes "Sachin Tendulkar
has 100 international centuries"). For each claim the model also returns the verbatim `quote` it came from.

**2. Locate.** The quote is matched back to the article in code by a five-stage cascade: exact match from a
moving cursor, then a Unicode-normalized match (curly quotes, dashes, ellipses, zero-width characters, case, all
folded through an offset map back to the original text), then whole-article fallbacks, then a
[rapidfuzz](https://github.com/rapidfuzz/RapidFuzz) match above a score threshold. If nothing clears the bar,
the span is `null` rather than a guess.

**3. Verify.** Every *(claim, vote)* pair is its own async task, so all `k·n` calls start together. One shared
client paces them with a per-model rate limiter (requests and tokens per minute) and owns every retry: rate
limits, timeouts and server errors back off with jitter, and malformed output is retried at once. A vote that
still fails is recorded as a failed vote.

**4. Tally.** The tally is a pure function with a strict rule:

| Votes (k = 3) | Verdict | Confidence |
| --- | --- | --- |
| 3 agree | that verdict | `high` |
| 2 agree | that verdict | `medium` |
| 3-way split, all votes back | `unverifiable` | `low` |
| no majority, and a vote failed | **`failed`** | n/a |

The last row matters. A missing vote could have decided the outcome, so an outage is never passed off as
`unverifiable`. That verdict stays the model's judgment and is never caused by an infrastructure failure.

**5. Summarize.** Code writes the count sentence ("Checked 27 claims: 22 supported, 3 refuted, 2 unverifiable."),
so its numbers are right by construction. One LLM call adds 1 to 3 sentences on the claims that matter most, and
code checks that commentary: it may only contain numbers taken from the claims, and never a claim count. A
rejected commentary gets one retry that names the problems.

## Commands

| Command | What it does |
| --- | --- |
| `factcheck run PATH\|-` | Fact check an article end to end in process: extract, verify, summarize |
| `factcheck extract PATH\|-` / `verify PATH\|-` | Run only the first step, or the first two |
| `factcheck submit PATH\|-` | Queue an article for the workers and print its ID |
| `factcheck status ID` | A stored article's status, attempts, last error, claim counts and summary |
| `factcheck worker` | Work queued articles until stopped; makes the paid LLM calls |
| `factcheck serve` | The HTTP API and the built UI; makes no LLM calls |
| `factcheck evals run` | Score extraction and verification on the labelled datasets |
| `factcheck ping [--all-models]` | One typed round trip per configured model, as a smoke test |

`uv run factcheck --help` lists the rest (prompt and dataset locks, migrations, the OpenAPI export). `--json`
prints the full typed result, including token counts, latency, the provider's model snapshot and the raw response
for every vote. Exit codes are a contract: `0` ok, `1` run or LLM failure, `2` bad input or config.

**The UI.** The frontend lives in `web/` (React, Vite, TypeScript), built to the static files `factcheck serve`
hands out. Its design system, "the editor's proof", is written down in [design.md](design.md).

```bash
pnpm --dir web dev            # Vite on :5173, proxying /articles and /health to factcheck serve on :8000
pnpm --dir web test           # Vitest; `pnpm --dir web test:e2e` runs the Playwright tests on a build
```

The Docker image builds the frontend and runs `factcheck serve`. The API has no auth, so publish the port on your
machine only:

```bash
docker build -t factcheck .
docker run --env-file .env -p 127.0.0.1:8000:8000 factcheck
```

## Engineering decisions

**Clean architecture, kept light.** The pipeline core depends on an `LLMClient` `Protocol`, never on the OpenAI
SDK, Typer or a web framework, and the API and workers reach Postgres only through a `Store` `Protocol`. A test
enforces every boundary ([`test_import_boundary.py`](tests/unit/test_import_boundary.py)). The OpenAI adapter and
an in-memory `FakeLLMClient` both live at the edges, which is why the pipeline tests run offline.

**Postgres is the job queue.** A queued article *is* the job, so storing it and enqueueing it are one insert, and
no separate outbox is needed. A worker claims the next article with `SELECT … FOR UPDATE SKIP LOCKED` and gets a
timed lease with a fresh random token, renewed by a heartbeat. Every status write must present that token, so a
worker that stalled and lost its article can no longer touch it. Lease times come from the database clock, never
the worker's.

**Workers resume instead of starting over.** A worker that dies mid-article leaves its votes in the database. The
next worker to take the article reads what's stored and makes only the calls that are missing, so a crash never
pays for the same vote twice. Every write is idempotent (`ON CONFLICT`, compare-and-set), so a repeated write
is harmless.

**Crashes are tested, not hoped about.** A fault injection suite runs the real worker under seeded faults (429s,
timeouts, duplicate delivery) and `kill -9`s real worker processes mid-article. An oracle then reads only the
stored rows and the call log, and checks that every article ends with the right claims and spans, every claim
holds exactly *k* votes, and no stored vote was paid for again after a crash.

**Live results from an event log.** Every state change appends a numbered row to `article_events` in the same
transaction. The results page streams them over SSE, and a reconnecting browser asks for what it missed by
number, so it never misses or doubles an update.

**Invariants live in the types.** Domain models validate their own consistency. An `ok` vote must carry a verdict
and must not carry an error. A failed claim must not carry a confidence. Every claim holds exactly *k* votes.
Totals must equal the sum of the claim outcomes. An invalid state can't be constructed, so it can't be stored or
sent either.

**Prompts are versioned like code.** Prompts are Jinja files at `prompts/<name>/v<N>.j2`, addressed as
`name@vN`, and pinned by SHA-256 in [`lock.json`](src/factcheck/prompts/lock.json). If someone edits a locked
prompt, it refuses to render. Every result records the prompt ID and the exact model snapshot that produced
it, so any verdict can be explained and reproduced.

**Content-addressed articles.** The article ID is the SHA-256 of the normalized text, so submitting the same
article again returns the stored result with zero LLM calls.

**Typed errors at every boundary.** Errors form a hierarchy (`LLMError` → `LLMRateLimited`, `LLMTimeout`,
`LLMServerError`, `LLMBadOutput`, …; `StoreError` → `LeaseLost`, `ArticleNotFound`, …), mapped to exit codes in
the CLI and to HTTP codes in the API, each in one place only. No bare `except`, no blind `except Exception`, both
enforced by the linter.

**Config is validated before money is spent.** All settings flow through one `pydantic-settings` model, with a
`FACTCHECK_` prefix and per-step model, reasoning effort, prompt version and output cap. Validation happens at
startup, so an even `votes_k` (which allows a tie) is rejected before the first API call.

## Quality bar

| | |
| --- | --- |
| **Types** | Pyright **strict** on `src/` and `tests/`; Python 3.13 syntax (PEP 695 generics, `type` aliases). TypeScript strict in `web/` |
| **Lint / format** | Ruff with bugbear, async pitfalls, no-blind-except and pytest-style rules; Biome for the frontend |
| **Python tests** | About 1,200 offline unit and integration tests; Postgres tests against a real database; the fault injection suite; `live`-marked tests against the real API |
| **Frontend tests** | Vitest (components, pages, token and contrast checks, axe) and Playwright in Chromium (axe in both themes, keyboard focus, reduced motion, 360px widths) |
| **Gates** | pre-commit runs ruff, pyright, Biome and tsc; GitHub Actions runs all of it on every push, with a Postgres 17 service, the chaos suite, and a check that the built UI loads nothing from another host |
| **Logging** | structlog, with `article_id`, `claim_id`, `prompt_id` and `model` bound as context on every line |
| **Container** | Slim Docker image with a cached dependency layer, non-root user, JSON logs |

```bash
uv run pytest              # offline suite (Postgres tests run when FACTCHECK_TEST_DATABASE_URL is set)
uv run pytest -m chaos     # kill -9 real workers mid-article
uv run pytest -m live      # real OpenAI calls (paid)
uv run ruff check . && uv run ruff format --check . && uv run pyright
pnpm --dir web test && pnpm --dir web test:e2e
```

## Limitations

- **Verdicts come from the model's own knowledge.** There's no web search yet, so a claim about events after the
  model's training, or a niche fact it never saw, tends to come back `unverifiable`, and a confidently wrong model
  can still sway the vote. Search-backed evidence is on the roadmap.
- **No auth.** The API has no authentication, CORS policy or rate limiting, so it's meant for your own machine
  only (it binds to `127.0.0.1` by default).
- **Results are shared by text.** Because articles are content-addressed, anyone who submits the same text gets
  the same stored result.
- **English, up to 50,000 characters.** Longer articles are refused rather than chunked.

## Built spec-first

Before any code was written, each feature went through **spec → build → verify → test**. The decisions and the
reasoning behind them are in the repo:

- [`docs/BRIEF.md`](docs/BRIEF.md): the system design, covering load math (62 LLM calls per article, a burst of 1,200 at peak), storage and token budgets, the failure table, and trade-offs
- [`docs/specs/`](docs/specs/): one spec per feature, with acceptance criteria, rationale and verification steps
- [`docs/scope/scope.md`](docs/scope/scope.md): the living roadmap

## Roadmap

The build approach is **skateboard first**: ship the smallest usable whole, then grow it release by release, with
each release still working.

- [x] **Foundations**: stack, typed LLM contract, prompt registry, tooling and CI ([spec 0001](docs/specs/0001-stack-architecture/index.md))
- [x] **Claim extraction**: atomic claims, span cascade, dedup and flags ([spec 0002](docs/specs/0002-claim-extraction.md))
- [x] **Claim verification**: parallel *k*-vote verification, tally rule, partial-failure handling ([spec 0003](docs/specs/0003-claim-verification-voting/index.md))
- [x] **Report synthesis**: a 2–4 sentence summary, with every number in it checked in code against the real totals ([spec 0004](docs/specs/0004-report-synthesis-cli-run/index.md))
- [x] **Evals**: seeded and adversarial datasets; recall, precision, accuracy by agreement level, unverifiable rate ([0005](docs/specs/0005-eval-datasets/index.md), [0006](docs/specs/0006-eval-harness-scoring/index.md))
- [x] **Async service**: Postgres as the job queue (the article row is the job, so no separate outbox), leases, a resumable worker that never repeats a stored vote, and the HTTP API ([0007](docs/specs/0007-data-model/index.md), [0008](docs/specs/0008-job-queue-leases/index.md), [0009](docs/specs/0009-resumable-pipeline-worker/index.md), [0010](docs/specs/0010-article-api/index.md))
- [x] **Hardening**: a shared rate-limit and backoff policy, plus a fault-injection suite (429s, timeouts, `kill -9`, duplicate delivery) ([0011](docs/specs/0011-rate-limit-retry-policy/index.md), [0012](docs/specs/0012-fault-injection-suite/index.md))
- [x] **Live UI**: claim spans marked by verdict in the article, with verdicts streamed in over SSE as they land ([0013](docs/specs/0013-design-system-ui-foundation/index.md), [0014](docs/specs/0014-live-verdict-stream/index.md), [0015](docs/specs/0015-fact-check-results-page/index.md))

Next, each waiting on a design decision:

- [ ] **Observability**: traces, tokens, cost per article, p50/p95 latency; one query explains what an article cost and why it was slow
- [ ] **Cross-model voting**: votes from two or three providers, weighted against unweighted, compared on accuracy, cost and latency
- [ ] **Web-search evidence**: verification backed by search results per claim, compared with today's verifier on the same eval set

## Project layout

```text
src/factcheck/
├── llm/           # LLMClient protocol, OpenAI adapter (Responses API + Structured Outputs), fake client, retry + rate limiter
├── pipeline/      # pure core: extract, spans, verify, voting, report synthesis
├── prompts/       # versioned Jinja prompts + hash lock
├── evals/         # eval datasets, judge, scoring, run records and baselines
├── store.py       # the Store port and its errors
├── db/            # Postgres schema, Alembic migrations, PostgresStore (also the job queue and event log)
├── worker/        # the resumable pipeline worker
├── api/           # FastAPI routes over the Store port, plus the live SSE stream
├── models.py      # domain types with invariant validators
├── config.py      # typed, validated settings
└── cli.py         # Typer + Rich; the composition root and the only place errors become exit codes
tests/
├── unit/          # offline, via FakeLLMClient
├── db/            # Postgres tests, plus the fault-injection suite in db/chaos/
├── live/          # real API, opt-in
└── fixtures/      # labelled articles and claims
web/               # React + Vite results UI, served by `factcheck serve` from web/dist
```

## License

[MIT](LICENSE). Use it, change it, ship it; keep the copyright notice.

---

<div align="center">

Built by [**@easily-mistaken**](https://github.com/easily-mistaken).

Questions, ideas or opportunities: [LinkedIn](https://www.linkedin.com/in/prajjwal-choubey/) · [Email](mailto:choubeyprajjwal@gmail.com) · [X](https://x.com/xprajjwal_), or open an issue for anything about the code.

</div>
