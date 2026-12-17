# 0007. Rationale: Postgres data model and the idempotent Store port

## Context

Release 1 and 2 run the pipeline in one process and keep nothing. Release 3 turns it into a service: an API accepts an article and returns at once, a queue hands it to a worker, and the worker persists after every step. The BRIEF's hard requirements all fall on storage. These are: resume from any state without redoing paid work (each article costs about 62 LLM calls), never store two votes for one (claim, sample), make a duplicate submit free, and stop a poison article from looping forever. The scope's done line adds: no breaking migration later.

The pipeline is not deterministic. Running extraction again gives a different claim list, so once claims exist they must be the claims, forever. The same holds for an ok vote: running it again costs money and can flip a verdict. Delivery from any queue is at least once, so every write will be attempted more than once. Workers can die between any two statements.

Two facts in the current code shape the design. The article ID hashes the stripped, LF normalized text, while spans index into the unstripped text. So two submissions differing only in edge whitespace share an ID but would get different spans. Also, the BRIEF's "skip extraction if claims exist" fails for an article with zero claims, which is a legitimate result for an opinion piece.

Spec 0001 fixed the tools: Postgres 17, SQLAlchemy 2 async with psycopg 3, Alembic, Docker Compose. AGENTS.md forbids duplicate DTOs and keeps `models.py` as the one home for domain types. The pipeline must never import SQLAlchemy. The project is a learning and portfolio project at about one article a minute, so correctness and legibility weigh far more than raw throughput.

## Options considered

### Option 1: One result per article, normalized tables, Core mapping, DB enforced invariants (chosen)

Five tables (articles, extractions, claims, votes, reports), keyed so every write is an `ON CONFLICT` or a compare and set. SQLAlchemy Core `Table` metadata maps rows to the existing Pydantic models. Row rules are mirrored as named CHECK constraints, and status moves are guarded by the stored rows. A granular idempotent `Store` protocol wraps it all.

**Pros**:
- Every BRIEF failure case (redelivery, crash, double submit) is handled by keys and guards, not by caller discipline.
- No second class per entity; the Pydantic models stay the contract.
- The extraction row is an explicit "done" marker that also covers zero claim articles.

**Cons**:
- Row rules exist twice (Pydantic and SQL) and must be kept in step.
- A prompt or model change doesn't create a new result for old text; a reprocess is a delete and resubmit.

### Option 2: Runs table per pipeline configuration

`articles` holds only the text. A `runs` table keyed by (article, prompt and model fingerprint) owns the status, claims, votes, and report. A new prompt version gives a new run, and history is kept.

**Pros**:
- Keeps results across prompt versions, which suits M4 cross model comparisons.
- A resubmit under a new config naturally reruns.

**Cons**:
- One more table and one more level in every query. Status lives on the run, so "the article's status" needs a rule for which run counts.
- Duplicates what the eval harness already does for prompt comparisons, for a use case the service doesn't yet have.

### Option 3: ORM declarative models with computed tallies

Mapped ORM classes per table with relationships. Claim tallies and report counts are computed from votes on read rather than stored.

**Pros**:
- Familiar ORM ergonomics. A computed tally can't drift from its votes.

**Cons**:
- Duplicates every domain model as a second class, which breaks the AGENTS.md rule. Async lazy loading has traps.
- With no stored claim status, "which claims are pending" has no indexable column, and every read recomputes the majority.

### Option 4: Document per article (jsonb)

One `articles` row holding the whole `ExtractionResult`, `VerificationResult`, and `Report` as jsonb, updated as the pipeline runs.

**Pros**:
- Simplest schema, and each step is one update.

**Cons**:
- No key can enforce "one vote per (claim, sample)". Concurrent vote writes become a read, modify, write race on one row. Every vote rewrites about 140 KB.
- The scope's done line asks for exactly the constraint this option cannot express.

## Rationale

The scope's done line ("one vote per (claim, sample) enforced by a constraint", "resume from any state") is a statement about keys and guards, so the decision is whatever makes those properties structural rather than conventional. Option 1 puts each one where it cannot be bypassed. The primary keys make duplicates impossible. `ON CONFLICT ... WHERE status = 'failed'` makes an ok vote final while letting a failed one be retried. The guarded transitions mean an article's status can't claim more progress than its rows show. Option 4 can't express the vote constraint at all, and option 3's computed tallies leave the worker no cheap way to find pending work.

On running an article again, the engineer chose one result per article (option 1 over option 2). That matches the BRIEF and keeps every query one level deep. The cost is real but small for this project: comparing prompts is already the eval harness's job (spec 0006), and a reprocess is a single cascading delete. If cross model runs on stored articles (M4) become a product feature, a runs table can be introduced then. That would be a breaking migration, accepted knowingly over designing for a use case that doesn't exist yet.

Mirroring row rules as CHECKs costs a second copy, but the store will have more than one writer over time (worker, API, manual psql fixes in fault injection runs). The cheapest place to stop a bad row is the database. The drift risk is handled by AC-18's one test per constraint. The extraction table exists because the BRIEF's resume marker ("claims exist") is wrong for zero claim articles. Pinning `k` on the article closes a quiet bug: a config change mid article would otherwise produce claims with mismatched vote counts, which `VerificationResult` rejects. Canonicalizing the body to exactly the hashed text makes "same ID" mean "same text, same spans".

Decisions made in design without a separate question, each with its runner up:
- **Claims reference `extractions`, not `articles`.** A claim then cannot exist without the extraction that produced it, at no cost. Runner up: FK to articles plus the transaction alone.
- **`double precision` for agreement, confidences, and span scores.** Python floats round trip exactly. Runner up: `numeric`, which needs Decimal conversion everywhere.
- **Sync Alembic env with the same `postgresql+psycopg` URL.** It's simpler than an async env.py, and psycopg 3 serves both. Runner up: async env with `run_sync`.
- **A separate `FACTCHECK_TEST_DATABASE_URL` and a `factcheck_test` database.** Tests truncate freely without touching dev data. Runner up: deriving the test DB name from the main URL, which is implicit and breaks in CI.
- **`last_error` truncated to 1000 characters.** It bounds a pathological message. Runner up: unbounded text.
- **`file_template = %%(rev)s_%%(slug)s` in `alembic.ini`.** Added during the build. A new revision file gets a short readable name that starts with its revision ID (`0002_add_runs.py`), so files sort in order. It only affects writing revisions and holds no URL. Runner up: Alembic's default name, which starts with a random hash.
- **No extra secondary indexes now.** Every query uses a key; #9 adds the status index the queue needs. Runner up: a speculative partial index on active statuses.
