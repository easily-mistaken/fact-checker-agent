# Verify: Data model · spec 0007 · updated 2026-12-16
_Steps derived from spec 0007 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

These steps assume local Postgres is up (`docker compose up -d`) and these two variables are exported:

```bash
export FACTCHECK_DATABASE_URL=postgresql+psycopg://factcheck:factcheck@localhost:5432/factcheck
export FACTCHECK_TEST_DATABASE_URL=postgresql+psycopg://factcheck:factcheck@localhost:5432/factcheck_test
```

## UI / manual
- [x] Run `docker compose up -d`, then `docker compose ps` → one `postgres` service, `healthy`, port 5432 → AC-1
- [x] Run `docker compose exec postgres psql -U factcheck -l` → `factcheck` and `factcheck_test` both listed, `UTF8`, `C.UTF-8` → AC-1
- [x] Look in `pyproject.toml` → it has `sqlalchemy[asyncio]`, `psycopg[binary]`, and `alembic`; `.env.example` has both URLs, each with a comment → AC-1
- [ ] Look in `alembic.ini` → it sets only `script_location`, `file_template`, and logging, with no URL → AC-4

## Commands
- [x] `uv run factcheck db upgrade` run twice → `database at revision 0001` both times, exit 0 → AC-5
- [x] `uv run factcheck db current` → `0001`, exit 0. Run it from another directory (`cd /tmp && uv run --project <repo> factcheck db current`) → same result → AC-5
- [x] `FACTCHECK_DATABASE_URL= uv run factcheck db current` (from a folder with no `.env`) → message names `FACTCHECK_DATABASE_URL` and `postgresql+psycopg://`, exit 2 → AC-2, AC-5
- [x] `FACTCHECK_DATABASE_URL=postgresql://x uv run factcheck db upgrade` → exit 2 → AC-2, AC-5
- [x] `FACTCHECK_DATABASE_URL=postgresql+psycopg://u:hunter2@127.0.0.1:1/x uv run factcheck db current` → `OperationalError: ...`, no `hunter2`, exit 1 → AC-5
- [x] `uv run alembic check` → `No new upgrade operations detected.` → AC-3, AC-4
- [x] `docker compose exec postgres psql -U factcheck -d factcheck -c '\d+ claims'` → columns, types, nullability, defaults, and the `ck_claims_*`, `uq_claims_article_id`, `fk_claims_article_id_extractions` names match the spec's Data model sketch (repeat for the other four tables) → AC-3
- [x] `uv run pytest tests/unit/test_storage_models.py` → every (src, dst) pair matches the State transitions table; `Article` and `ArticleResult` validators hold; `canonical_article_text` keeps the ID and is idempotent → AC-6, AC-7
- [x] `uv run pytest tests/unit/test_config.py -k database` → URL is a `SecretStr`, never in `repr`; `db_pool_size` defaults to 10 → AC-2
- [x] `uv run pytest tests/db/test_articles.py` → create, duplicate, 10 concurrent creates give one row, bad bodies and even `k` refused, racing starts give one winner and `attempts == 1`, `mark_failed` truncates to 1000 chars, requeue keeps everything → AC-8, AC-9, AC-10, AC-11
- [x] `uv run pytest tests/db/test_writes.py` → second extraction ignored, ok vote final byte for byte, failed vote replaced, tally checked against stored votes, verified is final, report checked against verdicts, round trip equal → AC-12 to AC-17
- [x] `uv run pytest tests/db/test_constraints.py` → every named CHECK, PK, UQ, and FK in the live schema rejects a raw SQL row by name, including the one sided null cases → AC-18
- [x] `uv run pytest tests/db/test_resume.py` → all ten stored states read back correctly; no task ever for a sample with an ok vote; `verifying` from `queued` succeeds exactly when an extraction exists → AC-19
- [x] `unset FACTCHECK_TEST_DATABASE_URL; uv run pytest` → green, `db` tests skipped with reason `FACTCHECK_TEST_DATABASE_URL not set` → AC-20
- [ ] Push the branch → the CI job starts a `postgres:17` service and the `db` tests run (not skipped) → AC-20
- [x] `uv run pytest tests/unit/test_import_boundary.py` → `pipeline/` loads no db libraries or `factcheck.store`; `factcheck.store` loads no SQLAlchemy or psycopg; `factcheck.db` loads no typer, rich, openai, fastapi, or evals → AC-21
- [x] `uv run pytest tests/db/test_logging.py` → the seven `store.*` events, each with `article_id` (and `claim_id` on vote and tally), and no body, claim text, quote, reasoning, summary, error message, raw response, or URL in any log → AC-22

## Value sourcing
- [x] `articles.id`: in SQL, `UPDATE articles SET id = repeat('0', 64)` on a stored row → rejected by `ck_articles_id_hash`; and the stored `id` equals `article_id_for(body)` in Python, including for a body with non ASCII text (`é ✓`) → create_article / articles.id
- [x] `articles.body`: `create_article("  padded  ", k=3)` and a CRLF body → `ValueError`; `canonical_article_text(raw)` of the same text → accepted, and its ID equals `article_id_for(raw)` → create_article / articles.body
- [x] `articles.k`: create with `k=5`, then again with `k=3` for the same body → the stored article keeps `k=5`, and `vote_tasks` lists 5 samples per claim → create_article / articles.k
- [x] Defaults: a new article reads back `queued`, `attempts = 0`, timezone aware `created_at == updated_at` → create_article / status, attempts, timestamps
- [x] `attempts + 1`: `queued → extracting → queued → verifying` → `attempts == 2`; `extracting → verifying` does not add one → transition / attempts
- [x] `last_error_type`, `last_error`: `mark_failed` with a 1500 character error → stored as the first 1000 characters; the exception class name is kept as given → mark_failed
- [x] Every `extractions` column and claim row: `get_result` after `save_extraction` returns an `ExtractionResult` equal to the saved one, `raw_response` byte for byte, claim spans and `span_score` exact → save_extraction
- [x] Missing (claim, sample) pairs: vary `k` (1, 3, 5) and the mix of ok, failed, and missing votes → `vote_tasks` lists exactly the non ok samples of pending or failed claims, in `idx` then `sample_idx` order → vote_tasks
- [x] Claims owing a tally: a claim with `k - 1` votes is not listed; with `k` votes (any status) and not verified, it is → untallied_claims
- [x] `Claim.id` as `str`: an ID read back from `vote_tasks`, `untallied_claims`, and `get_result` equals the lowercase `str(uuid)` saved; an uppercase UUID is refused on save → Claim.id
- [x] Every `votes` column, `sample_idx` bound by `articles.k`: `sample_idx == k` → `ValueError`, nothing written; a saved vote reads back equal, `self_confidence` float exact → save_vote
- [x] Claim tally columns: a tally whose votes swap two verdicts (same counts) → `ValueError`; a correct tally reads back with the same `verdict`, `agreement`, `confidence`, `justification` → save_claim_tally
- [x] Report totals: a report whose totals differ from the stored claim verdicts → `ValueError`; a matching one reads back equal → save_report / supported, refuted, unverifiable
- [x] Other `reports` columns: an `llm` report and a `template` report each read back equal (provenance null on template) → save_report / other columns
- [x] `ClaimVerdict.counts` derived: after a failed vote is replaced by an ok one on a `failed` claim, `get_result` shows counts from the current stored votes → get_result / counts
- [x] `Report.totals.failed`: always 0 in `get_result` → get_result / totals.failed
- [x] Claims order: save claims, read back → `extraction.claims` in ascending `idx` → get_result / claims order
- [x] DB URL and pool size: `FACTCHECK_DB_POOL_SIZE=0` → settings fail to build; unset URL → `ConfigError` before any connection → every method / URL and pool size
- [x] Test DB URL: with `FACTCHECK_TEST_DATABASE_URL` unset, `db` tests skip; set, the fixtures migrate and truncate only that database (the dev `factcheck` database keeps its rows) → PostgresStore.connect / test URL

## Acceptance-criteria coverage
- AC-1 compose, init script, deps, `.env.example` · AC-2 settings commands and `test_config.py` · AC-3 `\d+` per table and `alembic check` · AC-4 `alembic.ini` and `alembic check` · AC-5 the `db upgrade` / `db current` commands
- AC-6, AC-7 `test_storage_models.py` · AC-8 to AC-11 `test_articles.py` · AC-12 to AC-17 `test_writes.py`
- AC-18 `test_constraints.py` · AC-19 `test_resume.py` · AC-20 skip check and CI push · AC-21 `test_import_boundary.py` · AC-22 `test_logging.py`
