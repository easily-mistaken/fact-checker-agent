# 0007. Postgres data model and the idempotent Store port

**Date**: 2026-12-16
**Status**: Accepted
**Amended by**: [0008](../0008-job-queue-leases/index.md) (lease fenced `transition` and `mark_failed`, attempts counted per claim, `requeue_failed`); [0011](../0011-rate-limit-retry-policy/index.md) (`ck_votes_attempts` widened to `attempts >= 1`, `Vote.attempts` is `PositiveInt`; where this spec's text below differs from 0011, 0011 governs)

## Summary

This spec designs the first persistence layer. There are five Postgres tables: articles, extractions, claims, votes, and reports. The article ID is the hash of its text (content addressed), so sending the same text twice can never create two articles. Every write is safe to repeat, so a crashed or duplicated worker can never cause harm: an ok vote is final, and only a failed vote can be replaced. The database itself refuses rows that break the rules. A small `Store` interface (a Python protocol, so the pipeline never sees SQL) wraps the tables. The queue (#9), the worker (#10), and the API (#11) all build on it.

## Requirements

**User stories**:
- As the worker (#10), I want to read exactly which steps and (claim, sample) votes are still missing for an article, so I can resume from any state without paying twice for an LLM call.
- As the API (#11), I want resubmitting the same text to return the stored article, so a duplicate submit makes zero LLM calls.
- As the developer, I want every vote and report to carry its prompt version and model ID, so any stored result can be explained and reproduced.
- As the developer, I want `factcheck db upgrade` and a one command local Postgres, so I can bring the schema up without hand written SQL.

**Acceptance criteria**:

*Infrastructure and config*

- **AC-1**: `compose.yaml` at the repo root runs one `postgres:17` service:
  - a named volume `pgdata`, port `5432`, and user, password, and database all `factcheck`;
  - a `pg_isready` healthcheck;
  - `POSTGRES_INITDB_ARGS=--encoding=UTF8 --locale=C.UTF-8`, so `convert_to(body, 'UTF8')` in `ck_articles_id_hash` hashes the same bytes Python does;
  - an init script `docker/postgres/init.sql` (mounted into `/docker-entrypoint-initdb.d/`) that also creates the database `factcheck_test` with `ENCODING 'UTF8'`.

  Runtime dependencies gain `sqlalchemy[asyncio]>=2.0`, `psycopg[binary]>=3.2`, and `alembic>=1.14` (via `uv add`). `.env.example` gains `FACTCHECK_DATABASE_URL=postgresql+psycopg://factcheck:factcheck@localhost:5432/factcheck` and `FACTCHECK_TEST_DATABASE_URL=postgresql+psycopg://factcheck:factcheck@localhost:5432/factcheck_test`, each with a one line comment.
- **AC-2**: In `config.Settings`:
  - `database_url` becomes `SecretStr | None` (default `None`), so it never prints in logs or reprs;
  - a new `db_pool_size: PositiveInt = 10` is added;
  - a new method `Settings.require_database_url() -> str` returns the secret value. It raises `ConfigError` naming `FACTCHECK_DATABASE_URL` when the URL is unset or does not start with `postgresql+psycopg://`, and the message shows that expected prefix. Every DB entry point calls it before any connection is opened.

*Schema*

- **AC-3**: `src/factcheck/db/schema.py` holds one SQLAlchemy Core `MetaData` with exactly the five tables, columns, types, nullability, defaults, keys, and named constraints in **Data model sketch** below. `MetaData` uses this naming convention: `pk_%(table_name)s`, `fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s`, `uq_%(table_name)s_%(column_0_name)s`, `ck_%(table_name)s_%(constraint_name)s`, `ix_%(table_name)s_%(column_0_name)s`. Every `CheckConstraint` is declared with its **short** name only (`name="id_hex"`, never `name="ck_articles_id_hex"`), so the convention produces the full names in **CHECK constraints** below exactly once. Every CHECK has a name; none is anonymous. There are no ORM mapped classes and no native Postgres ENUM types.
- **AC-4**: Alembic lives in `src/factcheck/db/migrations/` (`env.py`, `script.py.mako`, `versions/`). The packaged code carries it.
  - A root `alembic.ini` sets only `script_location = src/factcheck/db/migrations`, `file_template = %%(rev)s_%%(slug)s` (so a new revision file is named like `0002_add_runs.py`), and logging. It holds no URL.
  - `env.py` takes the URL from `config.attributes["url"]` when set (the CLI in AC-5 and the test fixture in AC-20 set it), and falls back to `Settings().require_database_url()` only for the bare `alembic` command. It calls `fileConfig` only when `config.config_file_name` is not `None`. It runs migrations online with a sync engine (`postgresql+psycopg` works sync and async), and sets `target_metadata` to the `MetaData` from AC-3.
  - Exactly one revision, `0001_initial` (`revision = "0001"`), creates the whole schema. Its `downgrade` drops it.
  - After `upgrade head`, an autogenerate comparison against the metadata finds no differences (`alembic check` passes).
- **AC-5**: `factcheck db upgrade` runs Alembic `upgrade head`, and `factcheck db current` prints the current revision (or `none`). Both:
  - build the Alembic `Config` in code (no ini file), with `script_location` taken from the installed `factcheck.db.migrations` package path, so they work from any working directory, and set `config.attributes["url"] = settings.require_database_url()`;
  - exit 2 on `ConfigError` (message on stderr);
  - exit 1 on a connection or migration failure, printing the exception type and the message with the password masked (`***`);
  - exit 0 otherwise.

  `upgrade` run twice in a row is a no op the second time and exits 0.

*Domain types (pure, in `models.py` and `pipeline/extract.py`)*

- **AC-6**: `pipeline/extract.py` gains `canonical_article_text(text: str) -> str`, which returns `normalize_line_endings(text).strip()` (Postgres text cannot hold `\x00`; `create_article` rejects it, AC-9). For every string `t`, `article_id_for(t) == article_id_for(canonical_article_text(t))`, and `canonical_article_text` is idempotent. `extract_claims` is unchanged. Given a canonical body, its spans index into that body.
- **AC-7**: `models.py` gains:
  - `type ArticleStatus = Literal["queued", "extracting", "verifying", "synthesising", "done", "failed"]`;
  - `ExtractionResult.tokens_in`, `tokens_out`, and `latency_ms` tighten from `int` to `NonNegativeInt`, matching the columns' CHECKs (every value the pipeline produces already satisfies this);
  - `class Article(BaseModel)` with `id` (64 hex pattern), `body` (`min_length=1`), `status: ArticleStatus`, `k` (`PositiveInt`, an `AfterValidator` requiring odd), `attempts: NonNegativeInt`, `last_error_type: str | None`, `last_error: str | None`, `created_at: datetime`, `updated_at: datetime`. A validator requires `last_error_type` to be set when `status == "failed"`;
  - `class VoteTask(BaseModel)` with `claim: Claim` and `sample_idx: NonNegativeInt`;
  - `class UntalliedClaim(BaseModel)` with `claim: Claim` and `votes: list[Vote]` (exactly the stored votes, `sample_idx` order);
  - `class ArticleResult(BaseModel)` with `article: Article`, `extraction: ExtractionResult | None`, `verdicts: list[ClaimVerdict]`, and `report: Report | None`. Validators: `verdicts` and `report` are empty or `None` when `extraction` is `None`; `verdicts` is in claim `idx` order and holds only IDs from `extraction.claims`. There is no rule tying `report` to `article.status`: a report can legally sit beside `synthesising`, `done`, `failed`, or `queued` (a requeue after the report was saved);
  - `ALLOWED_FROM: Mapping[ArticleStatus, frozenset[ArticleStatus]]` and a pure `can_transition(src: ArticleStatus, dst: ArticleStatus) -> bool`, exactly as in **State transitions** below.

*Store port and adapter*

- **AC-8**: `src/factcheck/store.py` defines the port:
  - the `Store` `typing.Protocol` with exactly the async methods in **API surface**, plus `aclose()`;
  - the errors `StoreError(Exception)`, `StoreUnavailable(StoreError)` (connection refused, pool timeout, server shutdown), `ArticleNotFound(StoreError)` (has `article_id`), `ClaimNotFound(StoreError)` (has `claim_id`), and `StoreIntegrityError(StoreError)` (a DB constraint or data error rejected a write that passed the code checks: psycopg `IntegrityError` and `DataError`, such as a `\x00` in a model text field; it carries the constraint name, or `None` for a data error).

  `store.py` imports only `models`. Existence checks (`ArticleNotFound`, `ClaimNotFound`) are a `SELECT` inside the method's transaction before the write, never an FK error mapped afterwards. `src/factcheck/db/store.py` holds `PostgresStore`, the only implementation. It is built with `await PostgresStore.connect(settings)` (async engine, `pool_size = settings.db_pool_size`, `pool_pre_ping=True`). It maps every SQLAlchemy and psycopg exception to the `StoreError` types, so no SQLAlchemy type crosses its public methods. Each method runs in its own transaction (`async with engine.begin()`); write methods use the default READ COMMITTED, and the read methods (`get_article`, `vote_tasks`, `untallied_claims`, `get_result`) run every statement in one `REPEATABLE READ` transaction, so a multi statement read sees one snapshot. Precondition violations (a bug in the caller) raise `ValueError` and write nothing.
- **AC-9**: `create_article(body, *, k)` raises `ValueError` when the body is empty, contains `\x00`, or `body != canonical_article_text(body)`, or when `k` is not odd or not in `1..99`. Otherwise it runs `INSERT ... ON CONFLICT (id) DO NOTHING RETURNING *` with `id = article_id_for(body)`, `status = 'queued'`, and `attempts = 0`, and returns `(Article, created)`. On conflict `RETURNING` gives no row, so a second `SELECT` in the same transaction reads the stored article (under READ COMMITTED the losing insert waits for the winner's commit, so that row is visible) and returns it with `created = False`; it keeps its own `k` and status. Ten concurrent calls with the same body create exactly one row, and exactly one call returns `created = True`.
- **AC-10**: `transition(article_id, to)` is one compare and set `UPDATE`:
  - It changes the row only when `can_transition(current, to)` holds and the **stored state guard** for `to` (State transitions) holds, in the same statement.
  - It sets `updated_at = now()`, and adds 1 to `attempts` exactly when the current status is `queued` and `to` is not `queued`.
  - It returns `True` when a row changed. It returns `False` for an illegal or guarded move, a racing loser, or `to == current`.
  - It raises `ArticleNotFound` when there is no row (a `SELECT` after an `UPDATE` that changed 0 rows tells "no row" apart from "not allowed"), and raises `ValueError` for `to == "failed"` (use `mark_failed`).
  - A guard reads the statement's snapshot, so under a race it can return `False` spuriously. That is safe because extractions, verified claims, and reports only ever appear, never disappear: callers treat `False` as "read the article again, then decide".
  - It does not fence runs. A stale worker that was requeued can still call `transition` or `mark_failed`; stopping that is the lease's job in #9 (Follow-up).

  Of two concurrent `transition(id, "extracting")` calls on a queued article, exactly one returns `True`, and `attempts` goes up by exactly 1.
- **AC-11**: `mark_failed(article_id, *, error_type, error)` moves `extracting`, `verifying`, or `synthesising` to `failed`. It sets `last_error_type` and `last_error` (the Store truncates it to its first 1000 characters; callers pass `str(exc)` whole) and `updated_at`, and returns `True`. From any other status it returns `False` and changes nothing; with no row it raises `ArticleNotFound`. A later `transition(id, "queued")` keeps `last_error_type`, `last_error`, `attempts`, the extraction, the claims, and every vote.
- **AC-12**: `save_extraction(result)` raises `ValueError` before writing when any `claim.article_id != result.article_id`, the claims' `idx` values are not exactly `0..n-1` in list order, or any `claim.id` is not a canonical lowercase UUID string (`str(uuid.UUID(id)) == id`). Then it writes, in one transaction:
  - the `extractions` row with `INSERT ... ON CONFLICT (article_id) DO NOTHING`;
  - only if that row was inserted, every claim in `result.claims` with `status = 'pending'` and null tally fields.

  It returns `True` if it inserted and `False` if an extraction already existed; then nothing else is written and the first extraction's claims stay. It raises `ArticleNotFound` when the article row is missing. A zero claim `ExtractionResult` stores the extraction row and no claims, and later reads see extraction as done.
- **AC-13**: `vote_tasks(article_id)` returns, ordered by claim `idx` then `sample_idx`, one `VoteTask` for every claim whose status is `pending` or `failed` and every `sample_idx` in `0..article.k-1` that has no vote row with `status = 'ok'`. It returns `[]` when there is no extraction or every claim is verified. Claims rebuilt for a task equal the stored ones field for field (the `uuid` column is read back as `str(uuid)`).

  `untallied_claims(article_id) -> list[UntalliedClaim]` returns, in `idx` order, every claim whose status is `pending` or `failed` and that has exactly `k` stored votes, with those votes. This is how the worker finds a tally owed after a crash between the last `save_vote` and `save_claim_tally`, and a `failed` claim whose failed votes have since been replaced by ok ones (it has no vote task left, but still needs a retally). It returns `[]` when there is no extraction. Both methods raise `ArticleNotFound` when there is no article.
- **AC-14**: `save_vote(vote)`:
  - first reads the claim with `SELECT ... FOR SHARE` (and its article's `k`); raises `ClaimNotFound` when the claim is missing, and `ValueError` when `vote.sample_idx >= k`;
  - returns `False` and writes nothing when the claim is `verified` (its votes are final inputs to a final tally);
  - otherwise runs `INSERT ... ON CONFLICT (claim_id, sample_idx) DO UPDATE SET` every column except `claim_id`, `sample_idx`, and `created_at` from `EXCLUDED`, plus `updated_at = now()`, `WHERE votes.status = 'failed'`, `RETURNING claim_id`;
  - returns `True` when `RETURNING` gave a row (inserted, or a failed vote replaced, by an ok or a newer failed one), and `False` when it gave none (an `ok` vote was already stored). That stored row is unchanged byte for byte, including `raw_response` and `updated_at`.

  A second (claim, sample) row can never exist; the primary key enforces it.
- **AC-15**: `save_claim_tally(verdict)` first locks the claim with `SELECT ... FOR UPDATE` (so no `save_vote`, which takes `FOR SHARE`, can change its votes between the check and the write). It raises `ClaimNotFound` when the claim is missing, and `ValueError` before writing when:
  - the claim does not have exactly `k` stored votes;
  - `verdict.counts` differs from the counts of the stored votes (same rule as `VerdictCounts.of_votes`);
  - `verdict.votes` differs from the stored votes on `(sample_idx, status, verdict)`.

  Otherwise it sets the claim's `status`, `verdict`, `agreement`, `confidence`, `justification`, and `updated_at` with `WHERE status <> 'verified'`, and returns whether a row changed. `verified` is final: a later tally returns `False`. A `failed` claim can be retallied to `verified` or `failed`; a retally from `failed` to `failed` rewrites the same values and returns `True` (harmless on redelivery).
- **AC-16**: `save_report(report)` raises `ArticleNotFound` when there is no article, and `ValueError` when the extraction is missing, any claim is not `verified`, or `report.totals` differs from the counts of the stored claim verdicts (`failed` 0). Otherwise it runs `INSERT ... ON CONFLICT (article_id) DO NOTHING` and returns whether it inserted. The first report wins.
- **AC-17**: `get_article(article_id)` returns the `Article` or `None`. `get_result(article_id)` returns `None` when there is no article. Otherwise it returns an `ArticleResult` with:
  - the `ExtractionResult` rebuilt from `extractions` plus `claims` (`idx` order), or `None`;
  - one `ClaimVerdict` per claim whose status is `verified` or `failed`, with its `k` votes in `sample_idx` order and `counts` from those votes (pending claims appear only in `extraction.claims`; their votes are read through `untallied_claims`);
  - the `Report` or `None`.

  A round trip (save the extraction, k votes per claim, every tally, and the report, then `get_result`) returns `ExtractionResult`, `ClaimVerdict`, `Vote`, and `Report` objects equal to the ones saved (`==` on the Pydantic models), including `raw_response` byte for byte and float fields exactly. Timestamps come back timezone aware (`timestamptz`) and compare equal as aware values.

*Guarantees*

- **AC-18**: The database rejects invalid rows on its own. Each named CHECK, unique, and foreign key constraint in the sketch is covered by at least one `db` test that writes a violating row with raw SQL (not via the Store) and expects the `IntegrityError` naming that constraint. Among them: a wrong `articles.id` hash, an even `k`, an ok vote without a verdict, a span with only a start, a span with only an end, a verified claim without a justification, a pending claim with a verdict, a template report with tokens, an unknown status value, and a second vote for the same (claim, sample). Every CHECK that relates nullable columns is written with explicit `IS NULL` / `IS NOT NULL` tests (a CHECK that evaluates to NULL passes), and the one sided null cases are among the tests.
- **AC-19**: Resume from any state is shown by a `db` test that builds each of these stored states and asserts what `vote_tasks`, `get_result`, and the guarded transitions report:
  - queued, nothing stored;
  - extracting, with no extraction;
  - extracting, with an extraction but status not yet moved;
  - verifying, with some votes ok, some failed, and some missing;
  - verifying, with every claim verified;
  - synthesising, with no report;
  - synthesising, with a report;
  - failed, then requeued.

  - verifying, with every vote of a claim stored but no tally yet (`untallied_claims` lists it);
  - verifying, with a `failed` claim whose failed votes were replaced by ok ones (no vote task, listed by `untallied_claims`).

  `vote_tasks` must never return a (claim, sample) that already has an ok vote. `transition(id, "verifying")` must succeed from `queued` exactly when an extraction exists.

*Tests, boundaries, logging*

- **AC-20**: Tests that need Postgres:
  - live in `tests/db/` and are marked `db` (marker registered in `pyproject.toml`). They read the URL from `FACTCHECK_TEST_DATABASE_URL` through a small `pydantic_settings.BaseSettings` class in `tests/db/conftest.py`, and are skipped with the reason `FACTCHECK_TEST_DATABASE_URL not set` when it is unset, so plain `uv run pytest` stays green offline;
  - a session fixture runs `upgrade head` once against the test URL (passed through `config.attributes["url"]`, never the dev URL), and a function fixture runs `TRUNCATE articles CASCADE` before each test;
  - CI adds a `postgres:17` service container to the existing job with `POSTGRES_DB=factcheck_test` and health options, and sets `FACTCHECK_TEST_DATABASE_URL`, so the `db` tests run on every push.
- **AC-21**: The import boundary test still holds for `pipeline/` (no `sqlalchemy`, `psycopg`, `alembic`, or `factcheck.store`). New checks:
  - `factcheck.store` loads no `sqlalchemy` or `psycopg`;
  - `factcheck.db` (every module) loads no `typer`, `rich`, `openai`, `fastapi`, or `factcheck.evals`.
- **AC-22**: `PostgresStore` logs through structlog only, binding `article_id` (and `claim_id` on vote and tally writes). Events:
  - `store.article_created` (info): `created`;
  - `store.transition` (info): `to`, `changed`;
  - `store.article_failed` (warning): `error_type`;
  - `store.extraction_saved` (info): `inserted`, `claims`;
  - `store.vote_saved` (debug): `sample_idx`, `status`, `written`;
  - `store.claim_tallied` (debug): `status`, `changed`;
  - `store.report_saved` (info): `inserted`, `source`.

  The article body, claim text, quotes, reasoning, summaries, error messages, raw responses, and the database URL are never logged.

## Decision

**Chosen option**: Option 1: One result per article, five normalized tables mapped with SQLAlchemy Core to the existing Pydantic models, and DB enforced invariants behind a granular idempotent `Store` port.

Add `db/` (schema, Alembic migrations, `PostgresStore`) and `store.py` (the port). Every write is idempotent through primary keys and `ON CONFLICT`, and the status of an article can only move to a state its stored rows justify.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for the new `Article`, `VoteTask`, and `ArticleResult` models and their validators · `uv` (`astral-sh/agent-plugins`, `.agents/skills/uv/`) for adding the three dependencies and the lockfile

## Feature design

**Data model sketch** (Postgres 17; every FK is `ON DELETE CASCADE`; every enum is `text` plus a named CHECK; every `*_at` is `timestamptz NOT NULL DEFAULT now()`):

```mermaid
erDiagram
  articles ||--o| extractions : "extracted once"
  extractions ||--o{ claims : "yields"
  claims ||--o{ votes : "k samples"
  articles ||--o| reports : "summarised once"
```

| Table | Column | Type | Null | Rules |
|---|---|---|---|---|
| **articles** | `id` | `text` | no | **PK**. `ck_articles_id_hex`: `id ~ '^[0-9a-f]{64}$'`. `ck_articles_id_hash`: `id = encode(sha256(convert_to(body, 'UTF8')), 'hex')` |
| | `body` | `text` | no | canonical text (AC-6). `ck_articles_body_nonempty`: `length(body) > 0` |
| | `status` | `text` | no | default `'queued'`. `ck_articles_status`: in the six `ArticleStatus` values |
| | `k` | `smallint` | no | `ck_articles_k_odd`: `k BETWEEN 1 AND 99 AND k % 2 = 1`. Set from `Settings.votes_k` at insert, never updated |
| | `attempts` | `integer` | no | default `0`. `ck_articles_attempts`: `attempts >= 0` |
| | `last_error_type` | `text` | yes | `ck_articles_failed_has_error`: `status <> 'failed' OR last_error_type IS NOT NULL` |
| | `last_error` | `text` | yes | at most 1000 characters (truncated in code) |
| | `created_at`, `updated_at` | `timestamptz` | no | `updated_at` set by the Store on every update |
| **extractions** | `article_id` | `text` | no | **PK**, FK → `articles.id`. A row exists if and only if extraction is done |
| | `prompt_id`, `model` | `text` | no | provenance from `ExtractionResult` |
| | `flags` | `text[]` | no | default `'{}'`. `ck_extractions_flags`: `flags <@ ARRAY['no_claims','many_claims']` |
| | `duplicates_dropped`, `invalid_dropped` | `integer` | no | `ck_extractions_counts`: both `>= 0` |
| | `tokens_in`, `tokens_out`, `latency_ms` | `integer` | no | `ck_extractions_usage`: all `>= 0` |
| | `raw_response` | `text` | no | verbatim |
| | `created_at` | `timestamptz` | no | |
| **claims** | `id` | `uuid` | no | **PK**, generated in code (`Claim.id`) |
| | `article_id` | `text` | no | FK → `extractions.article_id` (a claim cannot exist without its extraction) |
| | `idx` | `integer` | no | `uq_claims_article_id` on `(article_id, idx)`. `ck_claims_idx`: `idx >= 0` |
| | `text`, `quote` | `text` | no | `ck_claims_text_nonempty`: both `length > 0` |
| | `span_start`, `span_end` | `integer` | yes | `ck_claims_span`: both null, or both set with `0 <= span_start < span_end` |
| | `span_match` | `text` | no | in `exact, normalized, fuzzy, none`. `ck_claims_span_match`: `(span_match = 'none') = (span_start IS NULL)` |
| | `span_score` | `double precision` | yes | `ck_claims_span_score`: `(span_score IS NULL) = (span_start IS NULL)` |
| | `status` | `text` | no | default `'pending'`, in `pending, verified, failed` |
| | `verdict` | `text` | yes | in `supported, refuted, unverifiable` |
| | `agreement` | `double precision` | yes | `0..1` |
| | `confidence` | `text` | yes | in `high, medium, low` |
| | `justification` | `text` | yes | `ck_claims_tally`: `status = 'verified'` if and only if `verdict`, `agreement`, `confidence`, and `justification` are all set; otherwise all four null |
| | `created_at`, `updated_at` | `timestamptz` | no | |
| **votes** | `claim_id` | `uuid` | no | **PK part**, FK → `claims.id` |
| | `sample_idx` | `smallint` | no | **PK part**: `pk_votes` on `(claim_id, sample_idx)`. `>= 0`; `< articles.k` checked in code (AC-14) |
| | `status` | `text` | no | in `ok, failed` |
| | `verdict` | `text` | yes | in the three verdicts |
| | `self_confidence` | `double precision` | yes | `0..1` |
| | `reasoning` | `text` | yes | |
| | `attempts` | `smallint` | no | in `1, 2` |
| | `error_type`, `error` | `text` | yes | `ck_votes_outcome`: ok means `verdict`, `self_confidence`, `reasoning`, and `raw_response` set and both errors null; failed means `verdict`, `self_confidence`, and `reasoning` null, both errors set, and `tokens_in = tokens_out = 0` |
| | `prompt_id`, `model` | `text` | no | per vote provenance (BRIEF §3) |
| | `tokens_in`, `tokens_out`, `latency_ms` | `integer` | no | all `>= 0` |
| | `raw_response` | `text` | yes | verbatim |
| | `created_at`, `updated_at` | `timestamptz` | no | |
| **reports** | `article_id` | `text` | no | **PK**, FK → `articles.id` |
| | `summary` | `text` | no | `length > 0` |
| | `commentary` | `text` | yes | |
| | `source` | `text` | no | in `llm, template` |
| | `supported`, `refuted`, `unverifiable` | `integer` | no | all `>= 0` (`failed` is always 0 for a report, so it is not stored) |
| | `prompt_id`, `model`, `raw_response` | `text` | yes | |
| | `attempts` | `smallint` | no | `0..2` |
| | `tokens_in`, `tokens_out`, `latency_ms` | `integer` | no | all `>= 0` |
| | `created_at` | `timestamptz` | no | `ck_reports_source`: `llm` means `commentary`, `prompt_id`, `model`, and `raw_response` set, `attempts` in `1, 2`, and a count sum above 0; `template` means those four null, `attempts`, tokens, and latency all 0, and a count sum of 0 |

**CHECK constraints** (full name as created; declared with the short name after `ck_<table>_`). Nullable relations use explicit `IS NULL` tests, never bare comparisons that can evaluate to NULL:

| Name | Expression |
|---|---|
| `ck_articles_id_hex` | `id ~ '^[0-9a-f]{64}$'` |
| `ck_articles_id_hash` | `id = encode(sha256(convert_to(body, 'UTF8')), 'hex')` |
| `ck_articles_body_nonempty` | `length(body) > 0` |
| `ck_articles_status` | `status IN ('queued','extracting','verifying','synthesising','done','failed')` |
| `ck_articles_k_odd` | `k BETWEEN 1 AND 99 AND k % 2 = 1` |
| `ck_articles_attempts` | `attempts >= 0` |
| `ck_articles_failed_has_error` | `status <> 'failed' OR last_error_type IS NOT NULL` |
| `ck_extractions_flags` | `flags <@ ARRAY['no_claims','many_claims']::text[]` |
| `ck_extractions_counts` | `duplicates_dropped >= 0 AND invalid_dropped >= 0` |
| `ck_extractions_usage` | `tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0` |
| `ck_claims_idx` | `idx >= 0` |
| `ck_claims_text_nonempty` | `length(text) > 0 AND length(quote) > 0` |
| `ck_claims_span` | `(span_start IS NULL AND span_end IS NULL) OR (span_start IS NOT NULL AND span_end IS NOT NULL AND span_start >= 0 AND span_start < span_end)` |
| `ck_claims_span_match` | `span_match IN ('exact','normalized','fuzzy','none') AND (span_match = 'none') = (span_start IS NULL)` |
| `ck_claims_span_score` | `(span_score IS NULL) = (span_start IS NULL)` |
| `ck_claims_status` | `status IN ('pending','verified','failed')` |
| `ck_claims_verdict` | `verdict IS NULL OR verdict IN ('supported','refuted','unverifiable')` |
| `ck_claims_agreement` | `agreement IS NULL OR (agreement >= 0 AND agreement <= 1)` |
| `ck_claims_confidence` | `confidence IS NULL OR confidence IN ('high','medium','low')` |
| `ck_claims_tally` | `(status = 'verified' AND verdict IS NOT NULL AND agreement IS NOT NULL AND confidence IS NOT NULL AND justification IS NOT NULL) OR (status <> 'verified' AND verdict IS NULL AND agreement IS NULL AND confidence IS NULL AND justification IS NULL)` |
| `ck_votes_sample_idx` | `sample_idx >= 0` |
| `ck_votes_status` | `status IN ('ok','failed')` |
| `ck_votes_verdict` | `verdict IS NULL OR verdict IN ('supported','refuted','unverifiable')` |
| `ck_votes_self_confidence` | `self_confidence IS NULL OR (self_confidence >= 0 AND self_confidence <= 1)` |
| `ck_votes_attempts` | `attempts IN (1, 2)` |
| `ck_votes_usage` | `tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0` |
| `ck_votes_outcome` | `(status = 'ok' AND verdict IS NOT NULL AND self_confidence IS NOT NULL AND reasoning IS NOT NULL AND raw_response IS NOT NULL AND error_type IS NULL AND error IS NULL) OR (status = 'failed' AND verdict IS NULL AND self_confidence IS NULL AND reasoning IS NULL AND error_type IS NOT NULL AND error IS NOT NULL AND tokens_in = 0 AND tokens_out = 0)` |
| `ck_reports_summary_nonempty` | `length(summary) > 0` |
| `ck_reports_counts` | `supported >= 0 AND refuted >= 0 AND unverifiable >= 0` |
| `ck_reports_attempts` | `attempts BETWEEN 0 AND 2` |
| `ck_reports_usage` | `tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0` |
| `ck_reports_source` | `(source = 'llm' AND commentary IS NOT NULL AND prompt_id IS NOT NULL AND model IS NOT NULL AND raw_response IS NOT NULL AND attempts IN (1, 2) AND supported + refuted + unverifiable > 0) OR (source = 'template' AND commentary IS NULL AND prompt_id IS NULL AND model IS NULL AND raw_response IS NULL AND attempts = 0 AND tokens_in = 0 AND tokens_out = 0 AND latency_ms = 0 AND supported + refuted + unverifiable = 0)` |

Text IDs (`articles.id` and every `article_id`) are `text`, not `char(64)`: `ck_articles_id_hex` fixes the length, and `text` avoids blank padding quirks. The extraction and report foreign keys inherit the hex rule through the key. The table above is authoritative where it and the column table differ.

No extra secondary indexes in this feature: every Store query goes through a primary key or `uq_claims_article_id`. The queue (#9) adds any index it needs on `articles.status`.

**State transitions** (`articles.status`; `ALLOWED_FROM` in `models.py`, the guards in the `PostgresStore.transition` SQL):

```mermaid
stateDiagram-v2
  [*] --> queued: create_article
  queued --> extracting
  queued --> verifying: guard extraction exists
  queued --> synthesising: guard all claims verified
  extracting --> verifying: guard extraction exists
  verifying --> synthesising: guard all claims verified
  synthesising --> done: guard report exists
  extracting --> failed: mark_failed
  verifying --> failed: mark_failed
  synthesising --> failed: mark_failed
  extracting --> queued: requeue
  verifying --> queued: requeue
  synthesising --> queued: requeue
  failed --> queued: requeue
  done --> [*]
```

| `to` | Allowed from | Stored state guard |
|---|---|---|
| `queued` | `extracting`, `verifying`, `synthesising`, `failed` | none |
| `extracting` | `queued` | none |
| `verifying` | `queued`, `extracting` | an `extractions` row exists |
| `synthesising` | `queued`, `verifying` | an `extractions` row exists and no claim has status other than `verified` (zero claims passes) |
| `done` | `synthesising` | a `reports` row exists |
| `failed` | `extracting`, `verifying`, `synthesising` | only via `mark_failed` |

`done` is terminal. Leaving `queued` adds 1 to `attempts` (a run started). The attempt cap and when to requeue belong to #10. Claim status: `pending → verified | failed`, then `failed → verified | failed` on retally; `verified` is final. Vote status: insert `ok | failed`, then `failed → ok | failed` on replace; `ok` is final.

**API surface** (the `Store` protocol, `src/factcheck/store.py`; all methods `async`; there is no HTTP surface in this feature):

| Method | Key inputs | Returns | Key errors |
|---|---|---|---|
| `create_article` | `body: str`, `k: int` (kw) | `tuple[Article, bool]` (article, created) | `ValueError` (body not canonical or empty), `StoreUnavailable` |
| `get_article` | `article_id: str` | `Article \| None` | `StoreUnavailable` |
| `transition` | `article_id: str`, `to: ArticleStatus` | `bool` changed | `ArticleNotFound`, `ValueError` (`to == "failed"`) |
| `mark_failed` | `article_id`, `error_type: str`, `error: str` (kw) | `bool` changed | `ArticleNotFound` |
| `save_extraction` | `result: ExtractionResult` | `bool` inserted | `ArticleNotFound` |
| `vote_tasks` | `article_id` | `list[VoteTask]` | `ArticleNotFound` |
| `untallied_claims` | `article_id` | `list[UntalliedClaim]` | `ArticleNotFound` |
| `save_vote` | `vote: Vote` | `bool` written | `ClaimNotFound`, `ValueError` (`sample_idx >= k`); `False` when the claim is verified or an ok vote is stored |
| `save_claim_tally` | `verdict: ClaimVerdict` | `bool` changed | `ValueError` (votes do not match), `ClaimNotFound` |
| `save_report` | `report: Report` | `bool` inserted | `ArticleNotFound`, `ValueError` (no extraction, claims not all verified, totals differ) |
| `get_result` | `article_id` | `ArticleResult \| None` | `StoreUnavailable` |
| `aclose` | | `None` | |

CLI: `factcheck db upgrade` and `factcheck db current` (AC-5).

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| `create_article` | `articles.id` | `article_id_for(body)` in `pipeline/extract.py`, checked again by `ck_articles_id_hash` |
| `create_article` | `articles.body` | caller passes `canonical_article_text(raw)` (AC-6); the API (#11) does this on submit |
| `create_article` | `articles.k` | `k` argument, which callers take from `Settings.votes_k` at submit time |
| `create_article` | `status`, `attempts`, timestamps | column defaults (`queued`, 0, `now()`) |
| `transition` | `attempts + 1` | current row status is `queued` (same `UPDATE`) |
| `mark_failed` | `last_error_type`, `last_error` | arguments from #10: the exception class name and `str(exc)`; the Store keeps the first 1000 characters (AC-11) |
| `save_extraction` | every `extractions` column | `ExtractionResult` fields (spec 0002) |
| `save_extraction` | claim rows | `ExtractionResult.claims` (`Claim` fields); `status = 'pending'` by default |
| `vote_tasks` | the missing (claim, sample) pairs | `articles.k`, `claims.status`, and the `votes` rows with `status = 'ok'` |
| `untallied_claims` | claims owing a tally, with their votes | `claims.status` in pending or failed, and a stored vote count equal to `articles.k` |
| `vote_tasks`, `untallied_claims`, `get_result` | `Claim.id` as `str` | `str(uuid)` of the `uuid` column |
| `save_vote` | every `votes` column | `Vote` fields (spec 0003); `sample_idx` bound from `articles.k` |
| `save_claim_tally` | claim tally columns | `ClaimVerdict.status`, `verdict`, `agreement`, `confidence`, `justification` (spec 0003), checked against the stored votes |
| `save_report` | `supported`, `refuted`, `unverifiable` | `Report.totals`, checked against the claim verdicts |
| `save_report` | other `reports` columns | `Report` fields (spec 0004) |
| `get_result` | `ClaimVerdict.counts` | derived: `VerdictCounts.of_votes` over the stored votes |
| `get_result` | `Report.totals.failed` | constant 0 (a report exists only with every claim verified) |
| `get_result` | `ExtractionResult.claims` order | `claims.idx` ascending |
| every method | the DB URL and pool size | `Settings.require_database_url()` and `Settings.db_pool_size` (AC-2) |
| `PostgresStore.connect` | the test DB URL | `FACTCHECK_TEST_DATABASE_URL` via the test settings class (AC-20) |

**Key invariants**:
- One article per canonical text: `articles.id` is the sha256 of `body`, and the DB checks it.
- At most one extraction, one report, one claim per `(article_id, idx)`, and one vote per `(claim_id, sample_idx)` (primary and unique keys).
- An `ok` vote and a `verified` claim are never overwritten (`WHERE` clauses in AC-14 and AC-15).
- Status reflects stored rows: `verifying` or later implies an extraction; `synthesising` or `done` implies every claim is verified; `done` implies a report (guards in AC-10).
- Every row matches its Pydantic model's validator; the row local rules are mirrored as CHECKs (AC-18).
- Exactly `k` votes per claim before a tally is checked in code (AC-15), because it spans rows.

**Security model**: No users, tenants, or auth exist yet (Release 3 keeps the BRIEF's rule that identical text from different users shares one result). The DB holds no PII by design, but article bodies are user supplied text. Access is one database role from `FACTCHECK_DATABASE_URL`, held as a `SecretStr` and never logged (AC-2, AC-22). No row level security: the API (#11) is the only external entry point. Bodies and model outputs are stored but never logged.

**Configuration required**:
- `FACTCHECK_DATABASE_URL`: the `postgresql+psycopg://` DSN for the app and `factcheck db upgrade` (secret).
- `FACTCHECK_DB_POOL_SIZE`: connections in the async pool, default 10.
- `FACTCHECK_TEST_DATABASE_URL`: tests only; a disposable database that `db` tests truncate.

**Critical test scenarios**:
- Happy path: create, then `extracting`, save the extraction, then `verifying`, save k votes per claim and tally them, then `synthesising`, save the report, then `done`. `get_result` equals the saved objects. Verifies **AC-9**, **AC-10**, **AC-12**, **AC-14**, **AC-15**, **AC-16**, **AC-17**.
- Duplicate submit: ten concurrent `create_article` calls with the same text give one row and one `created = True`. Verifies **AC-9**.
- Redelivery: a second `save_extraction` and a second ok `save_vote` for the same keys return `False` and change nothing. Verifies **AC-12**, **AC-14**.
- Retry after failure: a failed vote is replaced by an ok one, the claim moves from `failed` to `verified` on retally, and an ok vote is never replaced. Verifies **AC-11**, **AC-14**, **AC-15**.
- Racing workers: two concurrent `transition(id, "extracting")` calls give exactly one `True`, and `attempts == 1`. Verifies **AC-10**.
- Bad writes: raw SQL violating each named constraint is rejected. Verifies **AC-18**.
- Resume matrix: every state in AC-19. Verifies **AC-19**.
- Auth/permission: not applicable (no users). The nearest check is that no log line contains the body or the URL. Verifies **AC-22**.

## Build plan

Skateboard: the first slice is a thin but whole path from compose to a stored, read back article. Then the rest of the tables' writes grow on it. The schema is the whole target and lands as one migration in slice 1, because every later slice reads it.

1. Add the dependencies (`uv add`), `compose.yaml`, `docker/postgres/init.sql`, and the `.env.example` lines, plus the `db` pytest marker. Satisfies **AC-1**, **AC-20**.
2. `Settings.database_url` as `SecretStr`, `db_pool_size`, and `require_database_url()`, with unit tests. Satisfies **AC-2**.
3. `canonical_article_text`, the `models.py` additions (`ArticleStatus`, `Article`, `VoteTask`, `UntalliedClaim`, `ArticleResult`, `ALLOWED_FROM`, `can_transition`, and `NonNegativeInt` on the `ExtractionResult` usage fields), with unit tests over the whole transition table. Satisfies **AC-6**, **AC-7**.
4. `db/schema.py` (all five tables, the naming convention, every named constraint), Alembic setup, and the `0001_initial` revision. Satisfies **AC-3**, **AC-4**.
5. `factcheck db upgrade` and `db current` in `cli.py`, with exit code mapping and password masking. Satisfies **AC-5**.
6. `store.py` (protocol and errors) and `PostgresStore.connect`, `aclose`, `create_article`, `get_article`, `transition`, `mark_failed`, and the `tests/db/conftest.py` fixtures. The skateboard is done: an article is stored, read back, and moved through statuses against real Postgres. Satisfies **AC-8**, **AC-9**, **AC-10**, **AC-11**, **AC-20**.
7. `save_extraction`, `vote_tasks`, and `untallied_claims`. Satisfies **AC-12**, **AC-13**.
8. `save_vote`, `save_claim_tally`, and `save_report`. Satisfies **AC-14**, **AC-15**, **AC-16**.
9. `get_result` and the round trip test. Satisfies **AC-17**.
10. The constraint rejection tests and the resume matrix test. Satisfies **AC-18**, **AC-19**.
11. The CI Postgres service and env var, the import boundary additions, and the structlog events with a test asserting no body, text, or URL in captured logs. Satisfies **AC-20**, **AC-21**, **AC-22**.

## Consequences

**Positive**:
- Feature #10 gets resume for free: `vote_tasks` names exactly the missing paid calls, and the guarded transitions refuse a status the stored rows don't back.
- Duplicate submits, redelivered messages, and racing workers are all harmless, because every write is a keyed `ON CONFLICT` or a compare and set.
- Every stored result carries prompt and model provenance on each vote, the extraction, and the report.
- No second model class per table: models.py stays the one home for domain types.

**Negative / tradeoffs**:
- Checking an article again under new prompts needs a delete and resubmit (one cascading `DELETE`). History across prompt versions isn't kept; evals cover prompt comparisons.
- The row rules live twice (Pydantic validators and CHECK constraints). A rule change needs both a model edit and a migration, and the AC-18 tests are what keep them from drifting.
- The tally is stored on `claims`, not recomputed, so it could drift from the votes. `save_claim_tally` checks it against the stored votes to prevent that.
- `db` tests need Docker locally (or skip), and CI gets slightly slower with a Postgres service.
- Raw responses make storage about 140 KB per article with no retention job; fine at portfolio volume, and revisit if it grows.

**Neutral**:
- The Alembic migrations ship inside the package. `alembic.ini` exists only for writing new revisions with `uv run alembic revision --autogenerate`.
- `verify_claims` still reads `Settings.votes_k`. #10 must pass `article.k` instead.

## Follow-up

- [ ] #9 (queue & outbox) adds lease or outbox columns or tables, and any `articles.status` index, as additive migrations. It also owns **run fencing**: `transition` and `mark_failed` do not stop a stale, requeued worker from writing, so #9 decides the fence (for example a lease token or an expected `attempts` value passed to those methods, an additive parameter).
- [ ] #10 (worker) tallies every claim from `untallied_claims` before trying `synthesising`, runs single (claim, sample) votes from `vote_tasks` with `article.k` (not `Settings.votes_k`), decides the attempt cap and when to requeue (including crash recovery through `transition(id, "queued")`), and decides whether `pipeline/` may import `factcheck.store`.
- [ ] #11 (API) canonicalizes the submitted text with `canonical_article_text` before `create_article`, and maps `ArticleResult` to the BRIEF §3 response.
- [ ] Record in `AGENTS.md` via `/sync`: the `factcheck db upgrade`, `db current`, and `docker compose up -d` commands; the `db` marker and `FACTCHECK_TEST_DATABASE_URL`; the rule "`db/` never imports typer, rich, openai, or evals"; and `store.py` as the second port.
- [ ] Release 3 tool offer is owed per `AGENTS.md`: `docker/skills@docker-compose-patterns` and the `crystaldba/postgres-mcp` server.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).
