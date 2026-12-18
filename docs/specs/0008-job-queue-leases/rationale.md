# 0008. Rationale: Postgres job queue with timed leases

## Context

> ⚠️ Premise note: the scope row is titled "Job queue & outbox" and asks for an article to be "picked up exactly by one worker at a time". Two parts of that framing need sharpening. First, an outbox (a table that stages messages for a separate broker) only exists to bridge a database and a different queue system; it is a means, and the real requirement is that storing and enqueueing can never come apart. Second, no lease based system can promise that only one *process* is running on an article at every instant: a worker frozen by a long pause can still be alive when its lease runs out and another takes over. What can be promised is one *owner* at a time, with the stale process unable to change status and its data writes harmless. This spec designs to those two sharper requirements.

Release 3 turns the CLI pipeline into a service. The API (#11) stores an article and returns at once, and workers (#10) process it in the background over minutes of LLM calls. Something has to hand each stored article to exactly one worker, notice when that worker dies, and give the article to someone else without paying twice for work already stored.

The forces are specific. Correctness under failure is the point of the project (the BRIEF's M3 milestone is "kill -9 mid article, duplicate delivery, every article still finishes correctly"). Volume is small, around one article a minute, and the real throughput cap is the LLM provider's rate limit, not the queue. There is one engineer, and Postgres 17 already runs locally with an idempotent `Store` port (spec 0007) that makes every data write safe to repeat. Spec 0007 left two jobs explicitly to this feature: an index on `articles.status`, and run fencing (stopping a worker that was requeued from still moving an article's status).

A job runs for minutes, so whatever holds the claim must survive that long without pinning resources, and must be released when its holder dies without any cooperation from that holder. Without a decision, #10 cannot be built: it has no way to take work, prove ownership, or recover from a crash.

## Options considered

### Option 1: The articles row is the job, with timed leases (chosen)

Add lease columns to `articles`. A worker claims the oldest queued row with `SELECT ... FOR UPDATE SKIP LOCKED` and stamps a random lease token and an expiry; it renews the expiry with heartbeats. Status writes must present the token. The next claimer sweeps expired leases back to the queue.

**Pros**:
- No new infrastructure, and store plus enqueue is one insert, so the outbox problem disappears.
- Claim, fence, and status change share one database and one transaction model, so the guarantees are testable with real Postgres in CI.
- The lease and fencing logic stays visible in about a hundred lines of SQL, which is what this learning project is for.

**Cons**:
- Hand written lease logic is code to own: the sweep, the fence, and the CHECKs all need tests.
- Workers poll; there is no push.
- Domain status and queue state share one row, so a queue concern changes the `articles` schema and the `Store` signatures.

### Option 2: A separate jobs table in Postgres

Insert a `jobs` row in the same transaction as the article, and lease jobs instead of articles. A library (procrastinate, or the pgmq extension) could supply this table and its lease logic.

**Pros**:
- A clean split between queue state and domain status; a later move to an external broker touches only the jobs side.
- A library removes most of the lease code.

**Cons**:
- Two sources of truth: `jobs.state` and `articles.status` must agree, and every crash window between them is a new bug class.
- Fencing status writes still needs the token on `articles` writes, so the seam leaks anyway.
- A library hides exactly the mechanics the project exists to learn, and adds its own schema and conventions to Alembic.

### Option 3: Redis Streams with an outbox relay

Workers read from a stream in a consumer group; `XAUTOCLAIM` reassigns messages left pending too long. The API writes an outbox row with the article, and a relay publishes it to Redis.

**Pros**:
- Push delivery with low latency, and a widely used consumer group model.
- Pending entry lists give built in redelivery.

**Cons**:
- Adds a service to run, and a relay process that is itself a failure point.
- Delivery is at least once, and Redis knows nothing of article status, so fencing still needs a token in Postgres.
- Two systems to reset between fault injection runs.

### Option 4: SQS (via LocalStack) with an outbox relay

The cloud standard: a visibility timeout that a heartbeat extends with `ChangeMessageVisibility`, and a dead letter queue after a receive count.

**Pros**:
- Closest to a production cloud deployment, with a managed dead letter queue.
- Visibility timeout plus heartbeat is the same model as a lease, so the concepts carry over.

**Cons**:
- Needs LocalStack in compose, an AWS SDK dependency, and an outbox relay.
- The receive count dead letter queue and Postgres `attempts` would both exist and could disagree.
- No hosting is chosen yet (spec 0001), so this optimizes for a deployment that does not exist.

## Rationale

The deciding force is that correctness under crashes is the product here, and every option except Option 1 splits that correctness across two systems. With Redis or SQS, the queue redelivers but cannot fence a Postgres status write, so a lease token in Postgres is needed anyway. At that point the external broker adds a relay, a service, and a second retry counter, and takes nothing away. A separate jobs table keeps one database but creates a second status to keep in step with `articles.status`, which is the exact class of crash window this feature exists to close. Making the article row the job means one row, one lock, one token, and one transaction for every state change.

A timed lease with a heartbeat beat the alternatives for holding the claim. A row lock held for the whole run would pin a pooled connection for minutes and block the `Store`'s own updates on that row. A session advisory lock ties ownership to one pooled connection, which fights SQLAlchemy's pool and is hard to fault test. The lease is plain data: it survives any connection, it can be checked inside the same `UPDATE` as a status change, and tests can expire it with one SQL statement instead of sleeping.

The smaller calls follow from the same forces. The fence is a fresh UUID per claim, not `attempts` or the worker's name, because a worker can reclaim its own expired article and must still be told apart from its earlier run. The token is a required parameter, so a forgotten fence is a type error under Pyright strict, not a silent bypass. Only status writes are fenced, because spec 0007 already made data writes idempotent with first ok wins. Fencing them too would change six signatures and add a join per vote, with no gain in correctness. The sweep lives inside `claim_next` rather than in a reaper process, so recovery runs whenever any worker is alive and there's nothing extra to keep running. It applies the `max_attempts` cap, because a worker killed by its article can never mark that article failed itself. Attempts count claims rather than moves out of `queued`, which closes the gap where a crash between claiming and the first transition would cost no attempt. `available_at` arrives now, while the migration is being written anyway, so #10 and #12 can back off without another schema change. Polling was chosen over `LISTEN/NOTIFY` because at a few articles a minute the latency gain is invisible, and a dedicated listening connection per worker is one more thing to fault test. That choice is easy to revisit, since claiming is unchanged either way.

Runner ups, for the record: a separate jobs table (Option 2) if the project ever needs to move to a broker, and `LISTEN/NOTIFY` as an addition if pickup latency ever matters.
