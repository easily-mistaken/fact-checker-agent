# 0014. Live verdict stream: rationale

The decision record for [index.md](index.md). `/develop` builds from `index.md` and can skip this file.

## Context

The results page (feature 16) wants to show an article being checked as it happens: the status moving from `queued` to `done`, the claims appearing with their highlights, and each verdict landing. Today the only read is `GET /articles/{id}` (spec 0010), so a client would have to poll it and diff what it gets. The scope asks for more than a fast poll. A client must see **every** status change and verdict, **in order**, and a client that reconnects must catch up **without missing or duplicating** anything.

The stored rows can't support that as they are. `articles.status` is overwritten in place, and an article can loop. A transient failure requeues it (`requeue`), an expired lease is swept back to `queued` or to `failed` inside `claim_next`, and a `failed` article can be retried (`requeue_failed`), which runs the whole path again. Claim tallies can change too. A claim whose votes all failed is tallied `failed`, and it is tallied again (maybe `verified`) on the next attempt. Two changes between two reads look like one. A change that was later overwritten is gone. Ordering a status change against a verdict by `updated_at` depends on clock ties.

The writers are separate processes. Workers write through `PostgresStore` (spec 0008, 0009), and the API is its own process (spec 0010), so the API can't simply be told in memory. Every write is idempotent and fenced: a redelivered call or a repeated tally returns `False` instead of writing again. The fault injection suite (spec 0012) runs the real worker under 429s, timeouts, SIGKILL, and duplicate delivery, and checks the outcome with an oracle that reads only stored rows. Whatever this feature adds must keep those properties, and ideally be provable the same way.

The forces: one trusted local user (no auth, localhost), a learning and portfolio project whose point is getting the harness *correct*, the Skateboard build approach, Clean Architecture boundaries (`api/` sees only the `Store` port), and a stack that already has FastAPI 0.168 with built in SSE support. Without a decision, the page falls back to polling `GET`, which sends the whole article on every tick and still can't show changes that happened between ticks.

## Options considered

### Option 1: Event log in the store's transactions, read by a polling SSE stream

`PostgresStore` appends a numbered row to a new `article_events` table in the same transaction as each change (status writes, extraction, tally, report), and only when the change happened. Numbers come from a per article counter on `articles`, bumped under the row lock. The stream sends a snapshot, then polls `events_after(id, last_seq)` every 0.5 s and sends what it finds. A reconnect resumes from `Last-Event-ID`.

**Pros**:
- History is stored, so "every change, in order" is a fact you can check, across retries and sweeps.
- No miss and no duplicate follow from one transaction, a row lock, and a primary key, not from timing. The chaos oracle can verify the log from rows alone.
- Polling needs nothing new in `db/` beyond one read method: no held connection, no reconnect logic.
- The wake up can later become NOTIFY without changing the log or the wire format.

**Cons**:
- Every state changing write gains a statement and touches the article row, and tallies now take that row's lock.
- One query per open stream every 0.5 s, and up to 0.5 s of latency.
- A migration, and a new payload model per event kind.

### Option 2: Diff snapshots, no new table

Each open stream calls `get_result` every tick, compares it with the last one it sent, and streams the differences. Resume works by sending a fresh snapshot.

**Pros**:
- No schema change, and no change to any write path, so no risk to the worker or the chaos suite.
- Very little code: a diff over two `ArticleResource` values.

**Cons**:
- Changes between two ticks merge (`queued → extracting → verifying` shows as `verifying`), and a tally that was later overwritten is never seen. That breaks "every status change".
- Each tick reads the whole article with all claims and votes, per stream.
- "No duplicates" on reconnect can only mean "resend everything", because there is no position to resume from.

### Option 3: Event log plus LISTEN/NOTIFY

The same log as Option 1, but writers also `NOTIFY` in their transaction, and one listener connection per API process wakes the matching streams. A slow poll covers a lost notification.

**Pros**:
- Near instant delivery and no idle queries.
- The log still carries correctness, so a lost notify only delays.

**Cons**:
- A dedicated raw psycopg connection outside the SQLAlchemy pool, with its own reconnect handling and fan out code in `db/`, and a new port method that is a subscription, not a read.
- You still need the poll as a safety net, so it is strictly more code than Option 1 for a gain (under 0.5 s) a person can't see while votes take seconds each.

### Option 4: Status history table, verdicts from `claims.updated_at`

Log only status changes in a history table, and derive verdict events from the claims table's timestamps.

**Pros**:
- A smaller log: only status rows.
- Claim data stays in one place.

**Cons**:
- Ordering a verdict against a status change depends on `now()` ties within and across transactions.
- A claim tallied `failed`, then `verified` on retry, loses its first tally.
- Resume needs two cursors (a history seq and a timestamp), and "no duplicate" on the timestamp side is not guaranteed.

## Rationale

The scope's "Done when" is a correctness claim: every change, in order, no miss and no duplicate across reconnects. It is the same kind of claim the rest of this project makes about votes and leases, and it deserves the same kind of proof. Only a stored, numbered history can carry it, because the current rows forget overwritten states (retries, sweeps, failed tallies) and can't be ordered without clock ties. That rules out Options 2 and 4. Writing the event in the **same transaction** as the change, and **only when** the change happened, gives the key property for free: the existing idempotency (repeat calls return `False`) and the existing fencing (`LeaseLost`) already decide when a change happened, so redelivery and crashes can't add or lose an event. A per article counter bumped under the row lock, rather than a global sequence, keeps the numbers gapless and in commit order. A global `bigserial` hands out values before commit, so a reader could see 12, resume past 11, and lose it for good.

Between Options 1 and 3 the log is the same, so the choice is only the wake up. For one local user watching verdicts that take seconds each, a 0.5 s poll is invisible, costs a trivial indexed query, and adds nothing to `db/` except a read method. NOTIFY would add a held raw connection, reconnect logic, and fan out, and you would keep the poll anyway as the safety net. Option 1 is the Skateboard: the smallest whole that is fully correct. Because correctness never depends on the wake up, swapping in NOTIFY later is a local change (Follow-up).

The rest follows from the answers and from how browsers behave. A snapshot followed by deltas lets a new client (and an article stored before this migration, which has no events) start from a consistent state. The snapshot's number is read in the same `REPEATABLE READ` transaction as its data, so the first delta follows on exactly. Resume uses only the standard `Last-Event-ID` header, which `EventSource` sends on its own reconnects, and a bad or too large value falls back to a snapshot rather than an error, since `EventSource` can't show an error body and would retry forever. The stream ends on `done` or `failed` with an `end` event and no `id`, because an `EventSource` reconnects by itself after any close, so the client needs an explicit signal to stop. The other closes (lifetime, outage, shutdown) deliberately send no `end`, so the browser reconnects and resumes with nothing lost. Shutdown needs an explicit stop event, because uvicorn 0.58 waits without limit for open responses before it runs the lifespan shutdown. The refusals (404, 503) live in dependencies, because FastAPI starts an SSE generator in a producer task before the response goes out, so an exception inside it can no longer change the status code.

Two smaller calls. Event data stores domain values copied at write time, not references, so replay shows history as it was (the `failed` then `verified` claim replays as two different tallies). It uses its own `EventVote` shape, because `Vote` requires the error message and raw output that must not be copied into events. Deltas carry the same public shapes `GET` returns (`ClaimOut`, `ReportOut`), built by one shared helper, so the page has one model of a claim, not two.
