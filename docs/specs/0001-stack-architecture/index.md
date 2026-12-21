# 0001. Stack and architecture for the fact checking service

**Date**: 2026-12-13
**Status**: Accepted
**Amended by**: [0011](../0011-rate-limit-retry-policy/index.md) (SDK retries are now 0; `build_llm_client` returns `RetryingLLMClient` over `AsyncOpenAI(max_retries=0)`; the semaphore moves into `RateLimiter`; `sdk_max_retries` removed; where this spec's text below differs from 0011, 0011 governs)

## Summary

This spec sets the foundation every later feature builds on. It is one Python package (`factcheck`) with a pure pipeline core and swappable edges. The same pipeline runs from a CLI first (Release 1), then from an API plus a worker (Release 3). Every LLM call goes through one small adapter over the official OpenAI SDK. Model IDs, reasoning effort, and prompt versions are settings, so the evals in M1 can compare them without code changes. The first build is a scaffold that installs, runs, and makes one typed model call.

## Decision

**Chosen option**: Option 1: Pure pipeline core on the OpenAI SDK, one package (see [rationale.md](rationale.md)).

Build a single `factcheck` package: a pipeline core that knows only small interfaces (`LLMClient`, later `Store`), with the OpenAI Responses API behind the `LLMClient` adapter, versioned Jinja prompt files, typed settings, and a Typer CLI. FastAPI, the worker, and Postgres plug in as edges in Release 3 without touching the core.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.claude/skills/pydantic/`) · `openai-docs` (`openai/skills`, `.claude/skills/openai-docs/`) · `uv` (`astral-sh/agent-plugins`, `.claude/skills/uv/`)

## Proposed stack

| Layer | Choice | Reason |
|---|---|---|
| Architecture pattern | Modular monolith: one package, separate processes per surface (CLI, API, worker) | One person, ~1 article a minute; the hard part is correctness, not scale. |
| Language / runtime | Python 3.13, asyncio throughout (`AsyncOpenAI`, `asyncio.TaskGroup`, `Semaphore`) | Already decided in BRIEF §10; 3.13 is fully supported by every dependency below. |
| Package manager | uv (`pyproject.toml` + `uv.lock`, `.python-version` pinned to 3.13) | One tool for the Python version, the venv (virtual environment), the lockfile, and running commands. |
| Layout | `src/` layout, one package `factcheck` | Tests import the installed package, not stray files; grows into API and worker without a restructure. |
| LLM provider | OpenAI (only key available) | A second provider arrives with cross model voting (M4) as a second adapter. |
| LLM client | Official `openai` SDK behind an in house `LLMClient` adapter | Retries, semaphore, and voting stay in your code, where you can measure and fault inject them. |
| LLM API | Responses API, `client.responses.parse(text_format=Model)` → `output_parsed` | OpenAI's recommended API for new code, with strict schema (Structured Outputs) support. |
| Extraction model | `gpt-6.2-sol`, reasoning effort `low` (setting) | Strong enough for atomic splitting and pronoun resolution; M1 compares it with `gpt-6.1-terra` and keeps the cheaper one if scores are close. |
| Verification model | `gpt-6-luna`, reasoning effort `none` (setting) | Cheapest tier with the highest rate limits for the 1,200 call burst; M1 compares it with `gpt-6.1-terra` and switches only if Luna is clearly worse. |
| Synthesis model | `gpt-6.1-terra`, reasoning effort `none` (setting) | Short prose; your code checks the numbers either way. |
| Prompts | Versioned Jinja2 files in the package, ID `<name>@v<N>`, never edited once used | Plain git diffs, and every result carries the exact prompt ID. |
| Config & secrets | pydantic-settings, nested per step groups, env vars + git ignored `.env`, committed `.env.example` | Typed and validated before any LLM spend; per step groups extend cleanly to a vote model list in M4. |
| CLI | Typer + Rich | Commands from type hinted functions; Rich prints the results table. |
| Logging | structlog: pretty in a terminal, JSON in the service | `article_id`, `claim_id`, `prompt_id`, `model` bound as context on every line; feeds tracing later (M6). |
| Tests | pytest + pytest-asyncio, `FakeLLMClient`, one opt in `live` marked test | Deterministic and offline by default; the same fake powers fault injection (M3). |
| Web framework (Release 3) | FastAPI | Already decided in BRIEF §10. |
| Primary DB (Release 3) | Postgres 17 | Already decided; one DB for data and, if #9 picks it, the queue. |
| DB access (Release 3) | SQLAlchemy 2 async + psycopg 3 + Alembic | SQLAlchemy Core tables with no ORM classes, behind the `Store` port, so raw SQL is used where it matters (`ON CONFLICT`, `FOR UPDATE SKIP LOCKED`); real migrations. Details in [spec 0007](../0007-data-model/index.md). |
| Local infra (Release 3) | Docker Compose, `postgres:17` with a named volume | One command up or down; easy to reset between fault injection runs. |
| Hosting | Local only; a `Dockerfile` (uv based) ships with the scaffold | No user facing surface before Release 5; picking a host is deferred. |
| Queue | Decided in spec for #9 (job queue & outbox) | Not decided here. |
| Frontend (Release 5) | Decided in specs for #14 and #16 | Not decided here; this spec only fixes that the UI consumes the HTTP/SSE API. |
| Observability | structlog now; tracing deferred to M6 | Token usage and latency are captured per call from day one (see the adapter contract). |

### Package layout (target)

```text
pyproject.toml  uv.lock  .python-version  .env.example  .gitignore  Dockerfile
src/factcheck/
  config.py            # Settings, StepConfig, get_settings()
  logging.py           # structlog setup (stderr, contextvars)
  models.py            # domain models, pure Pydantic (Claim, Vote, Verdict, Report, PingResult, ...)
  cli.py               # Typer app: `factcheck ...`
  llm/
    __init__.py        # build_llm_client(settings) factory
    client.py          # Message, LLMResult, LLMClient protocol, LLMError hierarchy
    openai_client.py   # OpenAILLMClient (Responses API)
    fake.py            # FakeLLMClient (tests, fault injection)
  prompts/
    registry.py        # prompt_id → template, render(), lock check
    lock.json          # {"extract@v1": "<sha256>", ...}
    ping/v1.j2  extract/v1.j2  verify/v1.j2  synth/v1.j2
  pipeline/            # pure core: extract, verify, synthesise (features 3 to 5)
  api/  worker/  db/   # added in Release 3, never imported by pipeline/
tests/
  unit/                # offline, FakeLLMClient (default run)
  live/                # marked `live`, real API, opt in
```

Rule: `pipeline/` imports only `llm/client.py` (the protocol and types), `prompts/registry.py`, `models.py`, and config values passed in. It never imports `openai`, FastAPI, SQLAlchemy, or Typer. `models.py` is the one home for domain types; `db/` and `api/` import it in Release 3.

### LLM adapter contract

```python
Effort = Literal["none", "low", "medium", "high"]

class Message(BaseModel):
    role: Literal["system", "user"]
    content: str

class LLMResult(BaseModel, Generic[T]):
    parsed: T                # the validated Pydantic object
    model: str               # snapshot ID the provider reports (response.model), not the requested alias
    prompt_id: str           # echoed from the call, e.g. "verify@v1"
    tokens_in: int
    tokens_out: int          # includes reasoning tokens
    latency_ms: int
    raw_response: str        # response.model_dump_json(), stored on votes later

class LLMClient(Protocol):
    async def complete(
        self, *, prompt_id: str, messages: list[Message], schema: type[T],
        model: str, reasoning_effort: Effort | None, max_output_tokens: int,
        temperature: float | None = None, seed: int | None = None,
    ) -> LLMResult[T]: ...
```

- **Who does what**: the pipeline calls `registry.render(prompt_id, **vars) -> list[Message]`, then `client.complete(...)`. The adapter never renders prompts; it echoes `prompt_id` into the result.
- **Construction**: `build_llm_client(settings)` in `llm/__init__.py` builds `AsyncOpenAI(timeout=settings.llm.timeout_s, max_retries=settings.llm.sdk_max_retries)` and one shared `asyncio.Semaphore(settings.llm.max_in_flight)`, and wraps both in `OpenAILLMClient`. The adapter holds the semaphore around each request, so the cap holds for every caller (CLI, worker, evals) and is testable with the fake.
- **One request per call.** Release 1 relies on the SDK's built in retries (default 2). Feature #12 (rate limit & retry policy) sets them to 0 and owns retries in code.
- **Errors**: every failure raises a subclass of `LLMError` and never returns a partial result: `LLMRateLimited(retry_after)`, `LLMTimeout`, `LLMServerError`, `LLMBadOutput` (parse or schema failure), `LLMRefused` (model refusal), `LLMIncomplete` (stopped at `max_output_tokens`; reasoning tokens count against it). In Release 1 these surface once the SDK gives up; the caller fails that step (or that one vote) and counts it. Retrying `LLMBadOutput` once is #12's job.
- **`temperature` and `seed`** are optional and omitted from the request when `None`. Reasoning models may reject `temperature`; whether voting uses them is #4's decision. Having them in the signature now avoids breaking the contract later.
- `LLMResult` carries everything BRIEF §3 asks to store per vote (model, prompt version, tokens, latency, raw response), so the data model spec only has to persist it.

### Fake client

`FakeLLMClient(script)`: `script` maps a `prompt_id` to a queue of `LLMResult` or `LLMError` instances (popped in order), or to a callable `(call) -> LLMResult | LLMError`. It records every call (`.calls`, the arguments plus a timestamp), uses the same semaphore and error types as the real adapter, and accepts an optional per call delay so concurrency caps and timeouts can be tested. #4, #12, and #13 build on this API.

### Prompt versioning

- ID `<name>@v<N>` maps to the file `prompts/<name>/v<N>.j2`. Each file renders to a single user message (no system role, matching the BRIEF §5 prompts), using Jinja2 `StrictUndefined` (a missing variable is an error, never an empty string).
- The active version per step comes from settings; `Settings.prompt_id(step)` returns the full ID (e.g. `extract@v1`), and the pipeline passes it to `render` and `complete`.
- `prompts/lock.json` is `{"<name>@v<N>": "<sha256>"}`, hashed over the file's bytes with line endings normalized to LF. `uv run factcheck prompts lock` adds entries for unlocked files and never rewrites an existing one.
- A version is frozen once it has a lock entry (commit it with the entry before any eval or real run). A unit test checks every version file on disk: a locked file whose hash changed fails; an unlocked file is allowed (still editable, so typos can be fixed). `render` refuses an unlocked prompt unless `FACTCHECK_ALLOW_UNLOCKED_PROMPTS=true` (dev only).
- `ping@v1` ("Reply with ok=true and answer set to the word pong.") with schema `PingResult(answer: str, ok: bool)` ships in the package, so `ping` exercises the registry as well as the API.

### Configuration

`Settings` (pydantic-settings, `env_prefix="FACTCHECK_"`, `env_nested_delimiter="__"`, reads `.env` from the working directory) with a nested `StepConfig(model, effort, prompt, max_output_tokens)` for each of `extract`, `verify`, `synth`, plus `ping`. An `llm` group holds the client settings. `get_settings()` caches one instance; tests and evals build `Settings(...)` explicitly and pass it in, so values like `votes_k` can be overridden per run.

| Env var | Purpose | Default |
|---|---|---|
| `OPENAI_API_KEY` | OpenAI credential (standard SDK name, read without the prefix, secret) | required for LLM commands only |
| `FACTCHECK_EXTRACT__MODEL` / `__EFFORT` / `__PROMPT` / `__MAX_OUTPUT_TOKENS` | Extraction step | `gpt-6.2-sol` / `low` / `v1` / `8000` |
| `FACTCHECK_VERIFY__MODEL` / `__EFFORT` / `__PROMPT` / `__MAX_OUTPUT_TOKENS` | Verification step | `gpt-6-luna` / `none` / `v1` / `1000` |
| `FACTCHECK_SYNTH__MODEL` / `__EFFORT` / `__PROMPT` / `__MAX_OUTPUT_TOKENS` | Synthesis step | `gpt-6.1-terra` / `none` / `v1` / `1000` |
| `FACTCHECK_PING__...` | Ping step | verify's model and effort, prompt `v1`, `200` |
| `FACTCHECK_VOTES_K` | Votes per claim (odd) | `3` |
| `FACTCHECK_LLM__MAX_IN_FLIGHT` | Global LLM concurrency cap | `16` (feature #12 sizes it from RPM/TPM) |
| `FACTCHECK_LLM__TIMEOUT_S` | Per request timeout | `60` |
| `FACTCHECK_LLM__SDK_MAX_RETRIES` | SDK retries until #12 lands | `2` |
| `FACTCHECK_ALLOW_UNLOCKED_PROMPTS` | Dev only: render prompts without a lock entry | `false` |
| `FACTCHECK_LOG_FORMAT` | `auto` (pretty on a TTY, JSON otherwise), `pretty`, `json` | `auto` |
| `FACTCHECK_LOG_LEVEL` | Log level | `INFO` |
| `FACTCHECK_DATABASE_URL` | Postgres DSN (Release 3) | unset until #8 |

Validation: field values (an even `votes_k`, a non positive cap, an unknown effort) fail when `Settings` is built. The API key is checked lazily by `build_llm_client`, so `--help`, offline tests, and the Docker default command run without it; any command that calls the LLM fails fast with a clear message before its first request.

### CLI contract

- Entry point: `[project.scripts] factcheck = "factcheck.cli:app"`.
- `factcheck ping [--all-models]`: see the scaffold criteria below.
- `factcheck prompts lock`: adds lock entries for unlocked prompt files.
- `factcheck check <path | ->` (reserved now, built in #5): reads the article from a file or stdin; prints a Rich table by default, or the full result as JSON with `--json`.
- Exit codes: `0` success, `1` run or LLM failure, `2` bad input or config.
- Tables and `--json` go to stdout; logs go to stderr.

### Logging

structlog writes to stderr. Context (`article_id`, `claim_id`, `prompt_id`, `model`) is bound through `structlog.contextvars`, so it follows each asyncio task. The format follows `FACTCHECK_LOG_FORMAT` (`auto`: pretty on a terminal, JSON when piped or in a container). Rich output for tables uses its own stdout console, separate from logs.

### Tooling

- Build backend `uv_build`. Runtime deps: `openai`, `pydantic`, `pydantic-settings`, `jinja2`, `typer`, `rich`, `structlog`. Dev group: `pytest`, `pytest-asyncio` (`asyncio_mode = "auto"`). Lint, format, and type tools come in feature #2.
- pytest config registers the `live` marker and sets `addopts = "-m 'not live'"`; live tests run with `uv run pytest -m live`.
- `.gitignore`: `.env`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `docs/.agent-cache/`.
- `Dockerfile`: `python:3.13-slim` with uv copied in; `uv sync --frozen --no-dev`; default command `factcheck --help`.

### Scaffold: done when (scope feature #1)

- The repo is a git repo (`git init` is the first scaffold step), with `uv.lock` and `prompts/lock.json` committed.
- `uv sync` installs from a clean clone, and `uv run pytest` passes offline with no API key: settings validation, prompt rendering and lock check, and the adapter driven through `FakeLLMClient` (including that the semaphore cap holds).
- `uv run factcheck ping` renders `ping@v1`, calls the ping step's model through `OpenAILLMClient` with `PingResult`, and prints the parsed object plus the model snapshot, prompt ID, tokens, and latency. It passes only if a `PingResult` came back parsed.
- `uv run factcheck ping --all-models` does the same for each distinct model across the extract, verify, and synth steps (deduplicated), using that step's effort. It prints a pass/fail table and exits `1` if any model fails. This confirms Structured Outputs work on each one.
- `uv run pytest -m live` runs the same check as `ping` as a test.
- `docker build` succeeds and the image's default command prints `factcheck --help`.

## Consequences

**Positive**:
- The CLI, worker, eval harness, and fault injection all drive one pipeline through the same interfaces, so a fix lands everywhere.
- Every call records model, prompt ID, tokens, and latency from day one, so cost and reproducibility don't need a retrofit.
- Swapping a model or prompt version is a settings change, which is exactly what the M1 comparisons need.

**Negative / tradeoffs**:
- You hand write what Instructor or PydanticAI would give you (validation retry, provider switching). That is deliberate here, but it's code to own and test.
- The model IDs `gpt-6.2-sol`, `gpt-6-luna`, `gpt-6.1-terra` come from a single web check and aren't independently confirmed. Strict Structured Outputs support per model isn't documented as a matrix. `factcheck ping --all-models` is the gate; if a model fails it, change the setting, not the code.
- Responses API only: moving to an OpenAI compatible third party endpoint later may mean a Chat Completions adapter.
- Temperature is not sent by default; steps use reasoning effort instead. This supersedes the `temperature=0.2` for synthesis in BRIEF §4 and §5.3. Reasoning models may reject `temperature`, and the summary's numbers are checked in code anyway. How votes are made to differ is #4's decision.
- Reasoning effort values (`none`, `low`) are also unconfirmed per model; `ping --all-models` exercises each step's effort and catches a rejected value.

**Neutral**:
- `api/`, `worker/`, `db/`, `compose.yaml`, and the SQLAlchemy/Alembic dependencies arrive with Release 3 (features #8 to #11), not in the scaffold (Skateboard: ship only what the current release runs).
- Lint, format, type checking, and pre commit hooks are chosen in feature #2 (`/audit`).

## Follow-up

- [ ] Decide in #4 (claim verification) how k votes get independent samples when the verify model is a reasoning model (temperature support, prompt variation, or seed), since self consistency voting depends on it.
- [ ] Confirm the three model IDs and prices on your OpenAI dashboard before the first paid run (`ping --all-models` checks they exist and parse).
- [ ] M1: run the extraction eval on `gpt-6.2-sol` vs `gpt-6.1-terra` (keep the cheaper if close), and the verification eval on `gpt-6-luna` vs `gpt-6.1-terra` (accuracy and unverifiable rate; switch only if Luna is clearly worse).
- [ ] `pydantic`, `openai-docs`, `uv` skill conventions are not yet in root `AGENTS.md` `## Agent skills`; they apply project wide and belong at root level (written by `/audit` in feature #2).
- [ ] Record in `AGENTS.md` (via `/audit` or `/sync`): declined for now, skills `fastapi/fastapi@fastapi`, `fastapi/typer@typer`, `docker/skills@docker-compose-patterns`, `wispbit-ai/skills@sqlalchemy-alembic`, `wshobson/agents@fastapi-templates`.
- [ ] Connect the official OpenAI docs MCP server (your step, in Claude settings): `claude mcp add --scope user --transport http openai-docs https://developers.openai.com/mcp`
- [ ] At Release 3, consider the `crystaldba/postgres-mcp` server for live queries against the dev database.

## Rationale

Reasoning, options, and references: see [rationale.md](rationale.md).
