<div align="center">

# factcheck

**An LLM fact-checking pipeline that treats correctness as an engineering problem, not a prompt.**

Give it an article. It pulls out every atomic factual claim, has several independent LLM votes check each one,
and returns a verdict per claim with a confidence from vote agreement and the exact character span in the source
text, ready for a UI to highlight.

[![CI](https://github.com/easily-mistaken/fact-checker-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/easily-mistaken/fact-checker-agent/actions/workflows/ci.yml)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![Pyright strict](https://img.shields.io/badge/types-pyright%20strict-2C6FB7)
![Ruff](https://img.shields.io/badge/lint-ruff-D7FF64?logo=ruff&logoColor=black)
![uv](https://img.shields.io/badge/packaging-uv-DE5FE9)

</div>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/results-dark.png">
    <img src="docs/images/results-light.png" width="860" alt="The results page for an article about Marie Curie: a scorecard of 22 supported, 3 refuted and 2 unverifiable claims, a red 3 errors found stamp, and the article with each claim marked by its verdict beside folded margin notes.">
  </picture>
</p>

---

## Why this project exists

Calling an LLM once is easy. Getting dependable answers from dozens of calls is harder. They run in parallel,
some fail, the model doesn't answer the same way twice, and its output can come back malformed.
`factcheck` is built around that second problem. The "agent" is the easy part; the **harness** is the point:

- **Structured output everywhere.** Every LLM call goes through one typed contract with a Pydantic schema and a versioned prompt ID.
- **Self-consistency voting.** Each claim gets *k* independent votes. The majority sets the verdict, and **agreement, not the model's self-reported number**, sets the confidence.
- **Graceful partial failure.** A timeout on one vote becomes a recorded failed vote, not a crashed run. Only errors that will never succeed on retry (bad key, unknown model) abort the run.
- **The LLM never does what code can do.** IDs, ordering, character spans, vote tallies and totals are all computed in code. LLMs count characters badly and make up identifiers.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works.svg" alt="How it works: the article is normalized and given an ID, the LLM extracts claims, code locates each claim's span, the LLM casts k votes per claim, code tallies them, the LLM writes a summary whose numbers code checks, and the verdicts come out. A real claim is followed through: born in Warsaw in 1869, claim 7, characters 122 to 152, votes supported, refuted, refuted, refuted at medium confidence, a red strike on 1869.">
</picture>

<sub>Editable source: [docs/how-it-works.excalidraw](docs/how-it-works.excalidraw), open it at [excalidraw.com](https://excalidraw.com) or in the VS Code extension.</sub>

**1. Extract.** One call with a strong model turns the article into *atomic, self-contained* claims. Opinions are
dropped, compound sentences are split, and pronouns are resolved ("He has 100 centuries" becomes "Sachin Tendulkar
has 100 international centuries"). For each claim the model also returns the verbatim `quote` it came from.

**2. Locate.** The quote is matched back to the article in code by a five-stage cascade: exact match from a
moving cursor, then a Unicode-normalized match (curly quotes, dashes, ellipses, zero-width characters, case, all
folded through an offset map back to the original text), then whole-article fallbacks, then a
[rapidfuzz](https://github.com/rapidfuzz/RapidFuzz) match above a score threshold. If nothing clears the bar,
the span is `null` rather than a guess.

**3. Verify.** Every *(claim, sample)* pair is its own async task, so `k·n` calls start together and a
semaphore on the client is the only cap on calls in flight. A malformed response gets one immediate retry.
Transient failures become failed votes.

**4. Tally.** The tally is a pure function with a strict rule:

| Votes (k = 3) | Verdict | Confidence |
| --- | --- | --- |
| 3 agree | that verdict | `high` |
| 2 agree | that verdict | `medium` |
| 3-way split, all votes back | `unverifiable` | `low` |
| no majority, and a vote failed | **`failed`** | n/a |

The last row matters. A missing vote could have decided the outcome, so an outage is never passed off as
`unverifiable`. That verdict stays the model's judgment and is never caused by an infrastructure failure.

## Quickstart

```bash
git clone https://github.com/easily-mistaken/fact-checker-agent.git
cd fact-checker-agent
uv sync
cp .env.example .env          # then set OPENAI_API_KEY

uv run factcheck verify tests/fixtures/articles/sample.md
```

The sample is a short Marie Curie biography with a hand-labelled expected claim list. It mixes checkable facts
with opinion ("the most inspiring scientist who ever lived") and prediction, which the extractor has to leave out.

### Commands

| Command | What it does |
| --- | --- |
| `factcheck extract PATH\|-` | Extract claims and show each one's span and match method |
| `factcheck verify PATH\|-` | Extract, then verify every claim with *k* votes |
| `factcheck ping [--all-models]` | One typed round trip per configured model, as a smoke test |
| `factcheck prompts lock` | Freeze new prompt versions by content hash |

`--json` prints the full typed result, including token counts, latency, the provider's model snapshot and the raw
response for every vote. Exit codes are a contract: `0` ok, `1` run or LLM failure, `2` bad input or config.

### Demo UI

The frontend lives in `web/` (React, Vite, TypeScript; Node 24 and pnpm). Its design system, "the editor's
proof", is written down in [design.md](design.md), and `/design` shows every component in every state.

```bash
pnpm --dir web install
pnpm --dir web dev            # Vite on :5173, proxying /articles and /health to factcheck serve on :8000
pnpm --dir web build          # web/dist, which `uv run factcheck serve` hands out from the API's own address
pnpm --dir web test           # Vitest; `pnpm --dir web test:e2e` runs the Playwright smoke test on a build
```

The Docker image builds the frontend and runs `factcheck serve`. The API has no auth, so publish the port on your
machine only:

```bash
docker build -t factcheck .
docker run --env-file .env -p 127.0.0.1:8000:8000 factcheck
```

## Engineering decisions

**Clean architecture, kept light.** The pipeline core depends on an `LLMClient` `Protocol`, never on the OpenAI
SDK, Typer or a web framework. A test enforces this ([`test_import_boundary.py`](tests/unit/test_import_boundary.py)).
The OpenAI adapter and an in-memory `FakeLLMClient` both live at the edges, which is why the whole suite runs
offline in about a second.

**Invariants live in the types.** Domain models validate their own consistency. An `ok` vote must carry a verdict
and must not carry an error. A failed claim must not carry a confidence. Every claim holds exactly *k* votes.
Totals must equal the sum of the claim outcomes. Token totals must equal the sum over successful votes. An invalid
state can't be constructed, so it can't be serialized and shipped either.

**Prompts are versioned like code.** Prompts are Jinja files at `prompts/<name>/v<N>.j2`, addressed as
`name@vN`, and pinned by SHA-256 in [`lock.json`](src/factcheck/prompts/lock.json). If someone edits a locked
prompt, it refuses to render. Every result records the prompt ID and the exact model snapshot that produced
it, so any verdict can be explained and reproduced.

**Content-addressed articles.** The article ID is the SHA-256 of the normalized text. That lays the groundwork
for idempotent resubmission: the same article will return the stored report with zero LLM calls.

**Typed errors at every boundary.** Errors form a hierarchy (`LLMError` → `LLMRateLimited`, `LLMTimeout`,
`LLMServerError`, `LLMBadOutput`, `LLMRequestError`, …), and they're mapped to exit codes in one place only. No
bare `except`, no blind `except Exception`, both enforced by the linter.

**Config is validated before money is spent.** All settings flow through one `pydantic-settings` model, with a
`FACTCHECK_` prefix and per-step model, reasoning effort, prompt version and output cap. Validation happens at
startup, so an even `votes_k` (which allows a tie) is rejected before the first API call.

## Quality bar

| | |
| --- | --- |
| **Types** | Pyright **strict** on `src/` and `tests/`; Python 3.13 syntax (PEP 695 generics, `type` aliases) |
| **Lint / format** | Ruff with bugbear, async pitfalls, no-blind-except and pytest-style rules |
| **Tests** | Full offline suite (unit and integration) passes in CI; `uv run pytest -q` prints the count. Plus `live`-marked tests against the real API |
| **Gates** | pre-commit runs ruff + pyright on every commit; GitHub Actions runs lint, format, typecheck and tests on every push |
| **Logging** | structlog, with `article_id`, `claim_id`, `prompt_id` and `model` bound as context on every line |
| **Container** | Slim Docker image with a cached dependency layer, non-root user, JSON logs |

```bash
uv run pytest              # offline suite
uv run pytest -m live      # real OpenAI calls (paid)
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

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

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
  <img src="docs/images/architecture.svg" alt="Architecture: the browser talks to the FastAPI API over HTTP and gets live updates over SSE; the API and the CLI reach Postgres, which is the job queue, through the Store port; several resumable workers take leases and write results, running the pure pipeline, which renders versioned prompts and calls OpenAI through an LLM client with retries and pacing; the evals harness scores the pipeline.">
</picture>

<sub>Editable source: [docs/architecture.excalidraw](docs/architecture.excalidraw).</sub>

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

---

<div align="center">

Built by [**@easily-mistaken**](https://github.com/easily-mistaken). Questions, ideas or opportunities: open an issue or reach out on GitHub.

</div>
