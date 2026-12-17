# factcheck

Extracts the atomic factual claims in an English article, verifies each with several LLM votes, and reports per claim verdicts with text spans plus a short summary. Design source: [docs/BRIEF.md](docs/BRIEF.md). Scope: [docs/scope/scope.md](docs/scope/scope.md).

## Stack

- **Language / Runtime**: Python 3.13, asyncio throughout (`AsyncOpenAI`, `TaskGroup`, `Semaphore`)
- **Layout**: `src/` layout, one package `factcheck`: `llm/` (contract + OpenAI adapter + fake), `pipeline/`, `prompts/` (versioned Jinja), `evals/` (eval dataset loader and hash lock, judge, scoring, the `evals run` harness, run records and baselines; data in `evals/datasets/`), `models.py`, `config.py`, `cli.py`; `api/`, `worker/`, `db/` arrive in Release 3
- **Key dependencies**: `openai` (Responses API, Structured Outputs), Pydantic + pydantic-settings, Jinja2, Typer + Rich, structlog, rapidfuzz (fuzzy span matching); FastAPI + Postgres in Release 3 ([spec 0001](docs/specs/0001-stack-architecture/index.md))
- **Package manager**: uv (`pyproject.toml` + `uv.lock`)
- **Tooling** (config in `pyproject.toml`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`): Ruff (lint + format), Pyright strict, pre-commit (ruff check, ruff format, pyright on every commit), GitHub Actions CI on push (ruff, pyright, offline pytest via uv)

## Build approach

Skateboard: ship the smallest usable whole first (a CLI that fact checks one article), then grow it release by release, each one still working.

## Commands

```bash
uv sync                           # install
uv run factcheck --help           # CLI (ping, extract, verify, run, prompts lock, evals check, evals lock, evals run)
uv run factcheck extract article.md # extract claims with spans (--json for JSON, - reads stdin; needs OPENAI_API_KEY)
uv run factcheck verify article.md # extract, then k votes per claim (--json; exit 1 if any claim failed; needs OPENAI_API_KEY)
uv run factcheck run article.md   # end to end: extract, verify, then summary (--json adds report + report_error; exit 1 on failed claims or no summary; needs OPENAI_API_KEY)
uv run factcheck ping --all-models # one typed call per step's model (needs OPENAI_API_KEY)
uv run factcheck prompts lock     # freeze new prompt versions in prompts/lock.json
uv run factcheck evals check      # check the eval datasets' labels and locks (--set seeded|adversarial; exit 2 on any problem; no API key)
uv run factcheck evals lock       # freeze new dataset versions in evals/datasets/lock.json
uv run factcheck evals run        # score extraction and verification on the datasets (--set, --step extract|verify, --item, --save-baseline, --against, --json; paid, use --item to keep it cheap; exit 1 on a failed item step or abort; logs warnings only unless FACTCHECK_LOG_LEVEL is set; needs OPENAI_API_KEY)
uv run pytest                     # offline tests (live tests excluded by default)
uv run pytest -m live             # live OpenAI tests (paid)
uv run ruff check . && uv run ruff format .   # lint + format
uv run pyright                    # strict typecheck
uv run pre-commit install         # once per clone: hooks run ruff + pyright on commit
```

## Specs

Stored in `docs/specs/`. Format: `docs/specs/NNNN-title/index.md`.

## Rules

- Architecture: Clean Architecture, lightweight: ports as typing.Protocol (LLMClient, Store), adapters at the edges, pure functions inside the core (e.g. majority vote, agreement, span location). No extra layers, use-case classes, or duplicate DTOs.
- Dependency rule: `pipeline/` imports only `llm.client`, `prompts.registry`, `models`, `config`; never `openai`, `typer`, `fastapi`, `sqlalchemy`, or `factcheck.evals` (enforced by `tests/unit/test_import_boundary.py`).
- Every LLM call goes through `LLMClient.complete` with a Pydantic schema and a `prompt_id`. IDs and spans are computed in code, never by the LLM.
- `evals/` may import `pipeline`, `llm.client`, `prompts.registry`, `models`, and `config`; it never imports `typer` or `rich` and maps no exit codes (enforced by `tests/unit/test_import_boundary.py`).
- Prompts are `prompts/<name>/v<N>.j2`, ID `<name>@v<N>`. Never edit a locked version; add `v<N+1>` and run `prompts lock`.
- A new variable in an eval step's prompt template (`extract`, `judge`, `verify`) also goes in `PROBE_VARIABLES` in `cli.py`, which renders each prompt before any spend; a test fails otherwise.
- Eval datasets are `evals/datasets/<set>/<item>/` (`article.md` + `labels.toml`; labelling guide in `evals/datasets/README.md`), set ID `<set>@v<N>`. Quotes anchor labels and spans are computed in code. Never edit a locked version; bump `version` in `dataset.toml` and run `evals lock`. CI fails on a broken label or an unlocked edit.
- Eval runs write a record to `evals/runs/` (git ignored). Baselines live in `evals/baselines/<set>@v<N>/` and are committed; only `evals run --save-baseline` writes them, from a complete run on a locked dataset and locked prompts. Never hand edit a baseline; save a new one.
- Types: Pyright strict on `src/` and `tests/`; every function annotated, no implicit `Any`. Use 3.13 syntax (`type` aliases, PEP 695 generics). Keep the scaffold layout; new edges are sibling subpackages, not new layers.
- Errors: typed exception hierarchy per boundary (like `LLMError` → `LLMRateLimited`, `LLMTimeout`, `LLMServerError`; `ConfigError`; `PromptError`). No bare `except`. Map errors to exit codes in `cli.py` only (0 ok, 1 run/LLM failure, 2 bad input/config), later to HTTP codes in `api/` only.
- Config: all settings go through `config.Settings` (pydantic-settings, `FACTCHECK_` prefix, nested `__`), validated at startup before any LLM spend. No `os.environ` reads elsewhere.
- Suppressions: `# pyright: ignore[<rule>]` / `# noqa: <rule>` only with the rule named and a comment saying why; never a bare ignore.
- Logging: structlog only; bind `article_id`, `claim_id`, `prompt_id`, `model` via `structlog.contextvars`.
- Tests: pytest + pytest-asyncio, unit and integration, offline via `FakeLLMClient`; real API calls only in `tests/live/` marked `live`.
- Commits: Conventional Commits (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`).

## Git

- integration: on
- branch prefix: feat/
- commit: per-milestone

## Agent skills

- [pydantic](.agents/skills/pydantic/): `pydantic/skills`, models, validators, settings, serialization
- [openai-docs](.agents/skills/openai-docs/): `openai/skills`, current OpenAI API docs, models, Responses API usage
- [uv](.agents/skills/uv/): `astral-sh/agent-plugins`, dependencies, lockfile, running commands

Release 3 follow-up (offer again then): fastapi/fastapi@fastapi, docker/skills@docker-compose-patterns, crystaldba/postgres-mcp
Declined: fastapi/typer@typer, wispbit-ai/skills@sqlalchemy-alembic, wshobson/agents@fastapi-templates, wshobson/agents@python-testing-patterns, wshobson/agents@github-actions-templates, laurigates/claude-plugins@ruff-linting, mattpocock/skills@setup-pre-commit
MCP servers: openai-docs (recommended, `claude mcp add --scope user --transport http openai-docs https://developers.openai.com/mcp`), Pyright LSP Claude Code plugin (recommended), crystaldba/postgres-mcp (recommended, Release 3)

## Context files

<!-- Nested AGENTS.md files are listed here as they are created -->

_Drafted by /audit from the repo, worth a quick human pass. Edit freely: once a line stops matching this draft, later runs treat it as curated and will flag rather than overwrite it._
