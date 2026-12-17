# 0001. Stack and architecture: rationale

Decision record for [index.md](index.md). `/develop` doesn't need this file.

## Context

The project is a learning and portfolio service. It takes an English article, extracts 5 to 30 atomic claims, verifies each with k=3 LLM votes, and writes a short summary. It is built by one person, and the stated goal is to get the harness right: structured output, parallel calls, partial failure, retries, idempotency, voting, and evals (BRIEF §1).

Forces:
- **Already fixed**: Python, FastAPI, Pydantic, Postgres, asyncio (BRIEF §10). Only an OpenAI key is available; a second provider is a later milestone (M4).
- **Load shape**: about 62 LLM calls per article, ~1 article a minute, peaking at 20 articles in flight (a 1,200 call burst). The external rate limit is the bottleneck, not compute. Not latency critical (~90 s budget).
- **Growth path (Skateboard)**: Release 1 is a CLI with no database. Release 2 adds evals that must swap models and prompt versions. Release 3 turns the same pipeline into an async service. Release 4 injects faults into it. The structure has to survive all four without a rewrite.
- **Reproducibility**: every vote and report must record the model ID and prompt version, so any result can be explained and reproduced.
- **The retry loop is the subject**: whatever sits between the code and the provider must not hide retries, partial failures, or validation errors that the project exists to handle and measure.

Left undecided, each feature would pick its own client, config style, and prompt storage, and the CLI and worker would end up with two copies of the pipeline.

## Options considered

Compared as whole stacks around the fixed Python/FastAPI/Postgres core.

### Option 1: Pure pipeline core on the OpenAI SDK, one package (chosen)

One `factcheck` package. The pipeline depends only on a small `LLMClient` protocol, implemented by an adapter over the official `openai` SDK (Responses API), plus a fake for tests. Versioned Jinja prompt files, pydantic-settings, Typer CLI, structlog. FastAPI, the worker, and SQLAlchemy plug in as edges later.

**Pros**: retries, the semaphore, and voting are your own code, visible and fault injectable; the same core serves CLI, worker, and evals; minimal dependencies (basis: ports and adapters, also called hexagonal architecture).
**Cons**: you hand write validation retry and any future provider switch; one more interface to maintain.

### Option 2: Instructor over OpenAI, same layout

Same package structure, but LLM calls go through Instructor, which patches the client to return Pydantic models and retries on validation errors.

**Pros**: less code for structured output; multiple providers through one API, which helps M4.
**Cons**: the validation retry loop happens inside the library, so retries are harder to count, cap per (claim, sample), and fault inject. Usage accounting has to be dug out of wrapped responses.

### Option 3: PydanticAI agents

Model each step as a PydanticAI agent with typed output; the provider is swapped by model string.

**Pros**: typed outputs, many providers, and tool calling ready for v2 web search (M5).
**Cons**: an agent framework around a fixed 3 step pipeline with no tools in v1; its run loop and retries sit between you and the behavior you're trying to learn and test.

### Option 4: Script first (M0 single file), restructure at Release 3

Write the M0 spike as one file with direct SDK calls and constants for prompts, then restructure into a package when the service arrives.

**Pros**: fastest first result.
**Cons**: the restructure lands exactly when hardening (resume, idempotency) begins; evals in Release 2 would run against code about to be rewritten; prompts as constants invite editing `v1` in place.

## Rationale

The project's purpose is the harness itself, so the layer that makes LLM calls must stay thin and transparent. Option 1 keeps every retry, timeout, and parse failure in code you own, which is what features #12 (retry policy) and #13 (fault injection) need to control and observe. Options 2 and 3 are good libraries, but they move that loop inside a dependency. Option 4 saves a day now and costs a rewrite at the worst moment.

The pure core with adapters is what lets the Skateboard approach work here. The Release 1 CLI, the Release 2 eval harness, and the Release 3 worker call the same pipeline functions, with different `LLMClient` and `Store` implementations wired in (basis: ports and adapters). The fake client is also the base for deterministic tests and fault injection.

Settings driven model IDs, reasoning effort, and prompt versions follow from the reproducibility force and from your M1 plan to compare models per step. Frozen, hash locked prompt files make "`extract@v1`" mean one exact text forever (basis: immutable versioned artifacts). Per step model choice follows the cost shape: one extraction call deserves a stronger model, while 60 verify calls per article want the cheapest tier with the highest rate limit. Sizes and prices come from the landscape check (see References); the ping gate exists because those IDs weren't independently confirmed.

Release 3 choices are fixed now only where a scaffold decision depends on them. SQLAlchemy 2 async with psycopg 3 and Alembic gives typed models for CRUD and raw SQL for `ON CONFLICT` and `SKIP LOCKED` (basis: ORM for CRUD, SQL for complexity). Spec 0007 later narrowed this to SQLAlchemy Core with no ORM classes: the Store's writes are mostly `ON CONFLICT` and compare and set updates, and Pydantic models already give the typed shapes, so mapped classes would only add a second copy of each type. Postgres in Docker Compose keeps a disposable database for chaos runs. The queue and the frontend each have their own spec.

## References

**Project sources**:
- `docs/BRIEF.md` §2 (load and token numbers), §3 (architecture, data model), §7 (trade offs), §8 (milestones), §10 (open decisions)
- `docs/scope/scope.md`, feature #1 and the Skateboard build approach
- Installed skills: `pydantic` (`pydantic/skills`), `openai-docs` (`openai/skills`), `uv` (`astral-sh/agent-plugins`)

**Practices & standards**:
- Ports and adapters (hexagonal architecture): pure core, swappable edges
- Immutable versioned artifacts for prompts
- ORM for CRUD, SQL for complexity
- Boring technology: one database, no extra infrastructure before a measured need

**Links** (web verified during the landscape check, 2026-12-13):
- OpenAI models: https://developers.openai.com/api/docs/models
- OpenAI pricing: https://developers.openai.com/api/docs/pricing
- OpenAI Structured Outputs guide: https://developers.openai.com/api/docs/guides/structured-outputs
- OpenAI rate limits: https://developers.openai.com/api/docs/guides/rate-limits
- `openai` on PyPI: https://pypi.org/project/openai/
- `instructor` on PyPI: https://pypi.org/project/instructor/
- `pydantic-ai` on PyPI: https://pypi.org/project/pydantic-ai/
- `pydantic` on PyPI: https://pypi.org/project/pydantic/

### Landscape check (evidence, 2026-12-13)

Model figures as reported by the check (per 1M tokens in / out). Not independently confirmed; verify on your dashboard.

| Model | Price | Build tier limit (≈ Tier 1) |
|---|---|---|
| `gpt-6.3-astra` | $8 / $40 | 5,000 RPM / 1M TPM |
| `gpt-6.2-sol` | $2 / $10 | 5,000 RPM / 1M TPM |
| `gpt-6.1-terra` | $1 / $5 | 5,000 RPM / 1M TPM |
| `gpt-6-luna` | $0.10 / $0.50 | 5,000 RPM / 2M TPM |

Rough cost per article with the chosen defaults: extraction about $0.03, verification about $0.005, synthesis under $0.01. Batch and Flex processing exist at 50% off, but they don't fit an interactive 90 s budget; they could fit eval runs later. Full notes: `docs/.agent-cache/research/stack-architecture.md`.
