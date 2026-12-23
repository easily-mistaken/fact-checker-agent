# factcheck

Extracts the atomic factual claims in an English article, verifies each with several LLM votes, and reports per claim verdicts with text spans plus a short summary. Design source: [docs/BRIEF.md](docs/BRIEF.md). Scope: [docs/scope/scope.md](docs/scope/scope.md).

## Stack

- **Language / Runtime**: Python 3.13, asyncio throughout (`AsyncOpenAI`, `TaskGroup`, `Semaphore`)
- **Layout**: `src/` layout, one package `factcheck`: `llm/` (contract + OpenAI adapter + fake, plus the shared retry policy and per model rate limiter: [spec 0011](docs/specs/0011-rate-limit-retry-policy/index.md)), `pipeline/`, `prompts/` (versioned Jinja), `evals/` (eval dataset loader and hash lock, judge, scoring, the `evals run` harness, run records and baselines; data in `evals/datasets/`), `store.py` (the `Store` port and its errors), `db/` (Postgres schema, Alembic migrations, `PostgresStore`, which is also the job queue: [spec 0008](docs/specs/0008-job-queue-leases/index.md)), `worker/` (the resumable pipeline worker: [spec 0009](docs/specs/0009-resumable-pipeline-worker/index.md)), `api/` (the HTTP API over the `Store` port: [spec 0010](docs/specs/0010-article-api/index.md), plus the live event stream: [spec 0014](docs/specs/0014-live-verdict-stream/index.md)), `models.py`, `config.py`, `cli.py`
- **Key dependencies**: `openai` (Responses API, Structured Outputs), Pydantic + pydantic-settings, Jinja2, Typer + Rich, structlog, rapidfuzz (fuzzy span matching), SQLAlchemy 2 Core (async, no ORM) + psycopg 3 + Alembic on Postgres 17 ([spec 0007](docs/specs/0007-data-model/index.md)); FastAPI + uvicorn (plain, not `[standard]`) for the API, httpx in the dev group for its tests ([spec 0010](docs/specs/0010-article-api/index.md))
- **Package manager**: uv (`pyproject.toml` + `uv.lock`)
- **Tooling** (config in `pyproject.toml`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`): Ruff (lint + format), Pyright strict, pre-commit (ruff check, ruff format, pyright on every commit), GitHub Actions CI on push (ruff, pyright, pytest via uv, with a Postgres 17 service so the `db` tests run)

## Build approach

Skateboard: ship the smallest usable whole first (a CLI that fact checks one article), then grow it release by release, each one still working.

## Commands

```bash
uv sync                           # install
uv run factcheck --help           # CLI (ping, extract, verify, run, submit, status, worker, serve, openapi, prompts lock, evals check, evals lock, evals run, db upgrade, db current)
uv run factcheck extract article.md # extract claims with spans (--json for JSON, - reads stdin; needs OPENAI_API_KEY)
uv run factcheck verify article.md # extract, then k votes per claim (--json; exit 1 if any claim failed; needs OPENAI_API_KEY)
uv run factcheck run article.md   # end to end: extract, verify, then summary (--json adds report + report_error; exit 1 on failed claims or no summary; needs OPENAI_API_KEY)
uv run factcheck ping --all-models # one typed call per step's model (needs OPENAI_API_KEY)
uv run factcheck prompts lock     # freeze new prompt versions in prompts/lock.json
uv run factcheck evals check      # check the eval datasets' labels and locks (--set seeded|adversarial; exit 2 on any problem; no API key)
uv run factcheck evals lock       # freeze new dataset versions in evals/datasets/lock.json
uv run factcheck evals run        # score extraction and verification on the datasets (--set, --step extract|verify, --item, --save-baseline, --against, --json; paid, use --item to keep it cheap; exit 1 on a failed item step or abort; logs warnings only unless FACTCHECK_LOG_LEVEL is set; needs OPENAI_API_KEY)
docker compose up -d              # local Postgres 17 (databases factcheck and factcheck_test; URLs in .env.example)
uv run factcheck submit article.md # queue an article and print its ID (--json, --retry-failed; - reads stdin; needs FACTCHECK_DATABASE_URL)
uv run factcheck status <id>      # stored status, attempts, last error, claim counts, summary (--json)
uv run factcheck worker           # work queued articles until SIGTERM or Ctrl+C (--once stops when none is claimable; paid; exit 2 bad config or prompt, 1 LLM or store failure)
uv run factcheck serve            # HTTP API on 127.0.0.1:8000 until SIGTERM (--host, --port, or FACTCHECK_API__*; no LLM calls; run workers beside it; OpenAPI at /docs; exit 2 bad config, 1 store failure)
uv run factcheck openapi > web/openapi.json   # after an API route or schema change, then pnpm --dir web gen:api (no DB or key)
uv run factcheck db upgrade       # apply Alembic migrations to FACTCHECK_DATABASE_URL (db current prints the revision; exit 2 bad config, 1 connection/migration failure)
uv run alembic revision --autogenerate -m "..."  # new migration after editing db/schema.py (alembic.ini holds no URL)
uv run pytest                     # offline tests (live and chaos tests excluded; db tests skip unless FACTCHECK_TEST_DATABASE_URL is set)
uv run pytest -m live             # live OpenAI tests (paid)
uv run pytest -m chaos            # fault injection SIGKILL layer: real worker processes killed mid article (spec 0012; POSIX only; its own CI step)
uv run pytest tests/db/chaos --chaos-seed 3   # replay one chaos seed; --chaos-runs M runs M seeds from it (default: seeds 1 to 5 in process, 1 for -m chaos)
uv run ruff check . && uv run ruff format .   # lint + format
uv run pyright                    # strict typecheck
uv run pre-commit install         # once per clone: hooks run ruff + pyright on commit (and Biome + tsc when web/ changes)
pnpm --dir web install            # frontend deps (Node 24 from web/.nvmrc, pnpm pinned by packageManager)
pnpm --dir web build              # tsc -b, then vite build into web/dist, which factcheck serve hands out (FACTCHECK_API__WEB_DIR)
pnpm --dir web dev                # Vite dev server on :5173, proxying /articles and /health to factcheck serve on :8000 (start serve too, or the home page shows "Couldn't reach the server.")
pnpm --dir web gen:api            # regenerate web/src/lib/api.gen.ts from web/openapi.json (CI fails when it is stale)
pnpm --dir web test               # Vitest (jsdom): token parity, contrast, colour literals, components, axe, keyboard
pnpm --dir web test:e2e           # Playwright (Chromium) smoke test on the built page: axe in both themes, motion, widths, focus
pnpm --dir web check:dist         # fail if web/dist loads anything from another host
```

## Specs

Stored in `docs/specs/`. Format: `docs/specs/NNNN-title/index.md`.

## Rules

- Architecture: Clean Architecture, lightweight: ports as typing.Protocol (LLMClient, Store), adapters at the edges, pure functions inside the core (e.g. majority vote, agreement, span location). No extra layers, use-case classes, or duplicate DTOs.
- Dependency rule: `pipeline/` imports only `llm.client`, `prompts.registry`, `models`, `config`; never `openai`, `typer`, `fastapi`, `sqlalchemy`, `psycopg`, `alembic`, `factcheck.store`, or `factcheck.evals` (enforced by `tests/unit/test_import_boundary.py`).
- `store.py` (the `Store` port) imports only `models`; `db/` never imports `typer`, `rich`, `openai`, `fastapi`, or `factcheck.evals`. `PostgresStore` maps every SQLAlchemy and psycopg error to a `StoreError` type, and its data writes are idempotent (`ON CONFLICT`, compare and set updates), so a redelivered call is harmless.
- `worker/` imports only `pipeline`, `llm.client`, `prompts.registry`, `store` (the port), `models`, and `config`; never `openai`, `typer`, `rich`, `fastapi`, `sqlalchemy`, `psycopg`, `alembic`, `factcheck.db`, or `factcheck.evals` (enforced by `tests/unit/test_import_boundary.py`). Worker conventions: [src/factcheck/worker/AGENTS.md](src/factcheck/worker/AGENTS.md).
- `api/` imports only `store` (the port), `models`, `config`, and `pipeline.extract`, plus `fastapi`, `starlette`, and `pydantic`; never `openai`, `typer`, `rich`, `uvicorn`, `sqlalchemy`, `psycopg`, `alembic`, `factcheck.db`, `factcheck.worker`, `factcheck.evals`, or `factcheck.cli` (enforced by `tests/unit/test_import_boundary.py`). `cli.py` is the composition root: the only place that builds `PostgresStore` and runs uvicorn, and it imports FastAPI lazily inside `serve`. API conventions: [src/factcheck/api/AGENTS.md](src/factcheck/api/AGENTS.md).
- Job queue ([spec 0008](docs/specs/0008-job-queue-leases/index.md)): a worker takes an article with `Store.claim_next` and gets a `Lease`. Every status write (`transition`, `mark_failed`, `requeue`) passes its `lease_token` and raises `LeaseLost` once the lease is gone (a repeat included), which means stop; only `create_article` and `requeue_failed` need no token. Lease times come from the database clock, never the worker's. Settings are `FACTCHECK_QUEUE__*` (`config.QueueConfig`).
- Event log ([spec 0014](docs/specs/0014-live-verdict-stream/index.md)): every state change `PostgresStore` writes appends one `article_events` row (seq from `articles.event_seq`) in the same transaction, and `Store.events_after` reads them in seq order. Status writes fold the bump into their own `UPDATE` (`STATUS_RETURNING`); data writes call `_append_event` last. Lock a claim row before its article row. A new write path must append its event too (the chaos oracle checks the log).
- Schema changes: edit `db/schema.py` (SQLAlchemy Core, every CHECK named with its short name, no native ENUMs), then add an Alembic revision; never edit an applied revision. `alembic check` must stay clean (a `db` test enforces it).
- Every LLM call goes through `LLMClient.complete` with a Pydantic schema and a `prompt_id`. IDs and spans are computed in code, never by the LLM.
- LLM retries and pacing live only in `RetryingLLMClient` (`llm/retry.py` over `llm/limiter.py`, [spec 0011](docs/specs/0011-rate-limit-retry-policy/index.md)), which `build_llm_client` returns: the SDK runs with `max_retries=0`, and no pipeline step retries an `LLMError` itself (synth and the judge retry only their own content checks). `llm.retry` and `llm.limiter` import no `openai`, `typer`, `rich`, `sqlalchemy`, or `fastapi` (enforced by `tests/unit/test_import_boundary.py`). Limits are per process: set `FACTCHECK_LLM__RPM`, `FACTCHECK_LLM__TPM`, and `FACTCHECK_LLM__MODEL_LIMITS` to about the key's limit divided by the number of workers.
- `evals/` may import `pipeline`, `llm.client`, `prompts.registry`, `models`, and `config`; it never imports `typer` or `rich` and maps no exit codes (enforced by `tests/unit/test_import_boundary.py`).
- Prompts are `prompts/<name>/v<N>.j2`, ID `<name>@v<N>`. Never edit a locked version; add `v<N+1>` and run `prompts lock`.
- A new variable in an eval step's prompt template (`extract`, `judge`, `verify`) also goes in `PROBE_VARIABLES` in `cli.py`, which renders each prompt before any spend; a test fails otherwise.
- Eval datasets are `evals/datasets/<set>/<item>/` (`article.md` + `labels.toml`; labelling guide in `evals/datasets/README.md`), set ID `<set>@v<N>`. Quotes anchor labels and spans are computed in code. Never edit a locked version; bump `version` in `dataset.toml` and run `evals lock`. CI fails on a broken label or an unlocked edit.
- Eval runs write a record to `evals/runs/` (git ignored). Baselines live in `evals/baselines/<set>@v<N>/` and are committed; only `evals run --save-baseline` writes them, from a complete run on a locked dataset and locked prompts. Never hand edit a baseline; save a new one.
- Types: Pyright strict on `src/` and `tests/`; every function annotated, no implicit `Any`. Use 3.13 syntax (`type` aliases, PEP 695 generics). Keep the scaffold layout; new edges are sibling subpackages, not new layers.
- Errors: typed exception hierarchy per boundary (like `LLMError` → `LLMRateLimited`, `LLMTimeout`, `LLMServerError`; `ConfigError`; `PromptError`; `StoreError` → `StoreUnavailable`, `ArticleNotFound`, `ClaimNotFound`, `StoreIntegrityError`, `LeaseLost`; `MigrationError`). No bare `except`. Map errors to exit codes in `cli.py` only (0 ok, 1 run/LLM failure, 2 bad input/config), later to HTTP codes in `api/` only.
- Config: all settings go through `config.Settings` (pydantic-settings, `FACTCHECK_` prefix, nested `__`), validated at startup before any LLM spend. No `os.environ` reads elsewhere.
- Suppressions: `# pyright: ignore[<rule>]` / `# noqa: <rule>` only with the rule named and a comment saying why; never a bare ignore.
- Logging: structlog only; bind `article_id`, `claim_id`, `prompt_id`, `model` via `structlog.contextvars`. Never log a lease token.
- Tests: pytest + pytest-asyncio, unit and integration, offline via `FakeLLMClient`; real API calls only in `tests/live/` marked `live`; Postgres tests in `tests/db/` marked `db`, run against `FACTCHECK_TEST_DATABASE_URL` (never the dev database) and skipped when it is unset; they move time by raw SQL on one row (`expire_lease`, `make_available` in `tests/db/db_support.py`), never by sleeping. LLM pacing and retry tests run on `VirtualClock` (`tests/unit/llm_support.py`), never real sleeps.
- Fault injection suite ([spec 0012](docs/specs/0012-fault-injection-suite/index.md)): `tests/db/chaos/` runs the real worker under seeded faults and checks it with an oracle that reads only stored rows and the call log. It is the one scoped exception to the `VirtualClock` rule: chaos retries really wait a few milliseconds, because it proves correctness, not timing (spec 0011's tests keep proving timing). Lease time there still moves only by raw SQL on one row (`expire_lease_if_owned`). Chaos conventions: [tests/db/chaos/AGENTS.md](tests/db/chaos/AGENTS.md).
- Commits: Conventional Commits (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`).
- Design system: build all UI to `design.md` (art direction and the maximalist product bar); token values live in CSS.

## Git

- integration: on
- branch prefix: feat/
- commit: per-milestone

## Agent skills

- [pydantic](.agents/skills/pydantic/): `pydantic/skills`, models, validators, settings, serialization
- [openai-docs](.agents/skills/openai-docs/): `openai/skills`, current OpenAI API docs, models, Responses API usage
- [uv](.agents/skills/uv/): `astral-sh/agent-plugins`, dependencies, lockfile, running commands
- [fastapi](.agents/skills/fastapi/): `fastapi/fastapi`, path operations, `Annotated` dependencies, Pydantic models, responses, body limits
- [pnpm](.agents/skills/pnpm/): `antfu/skills`, the pnpm commands, workspaces, overrides, and patches for `web/`
- [vite](.agents/skills/vite/): `antfu/skills`, Vite 8 config, plugins, and the Rolldown build
- [vitest](.agents/skills/vitest/): `antfu/skills`, Vitest tests, mocking, filtering
- [react-router-declarative-mode](.agents/skills/react-router-declarative-mode/): `remix-run/agent-skills`, `BrowserRouter`, `Routes`, `Link`, URL params
- [shadcn](.agents/skills/shadcn/): `shadcn-ui/ui`, adding and restyling shadcn/ui parts (`web/src/components/ui/`)
- [vercel-react-best-practices](.agents/skills/vercel-react-best-practices/): `vercel-labs/agent-skills`, React rendering and bundle performance
- [tailwind-4-docs](.agents/skills/tailwind-4-docs/): `Lombiq/Tailwind-Agent-Skills`, Tailwind v4 docs, utilities and variants, v3 to v4 gotchas
- [playwright-best-practices](.agents/skills/playwright-best-practices/): `currents-dev/playwright-best-practices-skill`, stable Playwright tests, axe in the browser, CI
- [accessibility](.agents/skills/accessibility/): `addyosmani/web-quality-skills`, WCAG 2.2 audits, keyboard and screen reader support

Offer again at fault injection testing (crash/resume, duplicate delivery): crystaldba/postgres-mcp
Declined: openapi-typescript (no official skill or MCP), docker/skills@docker-compose-patterns, fastapi/typer@typer, wispbit-ai/skills@sqlalchemy-alembic, wshobson/agents@fastapi-templates, wshobson/agents@python-testing-patterns, wshobson/agents@github-actions-templates, laurigates/claude-plugins@ruff-linting, mattpocock/skills@setup-pre-commit
MCP servers: @playwright/mcp (recommended, Microsoft's official browser MCP, for `/check verify` on the UI), openai-docs (recommended, `claude mcp add --scope user --transport http openai-docs https://developers.openai.com/mcp`), Pyright LSP Claude Code plugin (recommended), crystaldba/postgres-mcp (recommended, held until fault injection testing)

## Context files

<!-- Nested AGENTS.md files are listed here as they are created -->

- [src/factcheck/worker/AGENTS.md](src/factcheck/worker/AGENTS.md): the resumable pipeline worker (resume from stored rows, failure policy, heartbeat, shutdown)
- [src/factcheck/api/AGENTS.md](src/factcheck/api/AGENTS.md): the article API (routes, error mapping, body limit, request log, app wiring)
- [web/AGENTS.md](web/AGENTS.md): the frontend (tokens and design.md, marks, hand drawn shapes, the /design page, the paste and live results pages, generated API types, the build `factcheck serve` hands out)
- [tests/db/chaos/AGENTS.md](tests/db/chaos/AGENTS.md): the fault injection suite (seeded faults, the oracle, duplicate delivery staging, SIGKILL victims)

_Drafted by /audit from the repo, worth a quick human pass. Edit freely: once a line stops matching this draft, later runs treat it as curated and will flag rather than overwrite it._
