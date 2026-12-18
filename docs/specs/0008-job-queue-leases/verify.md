# Verify: Job queue & outbox · spec 0008 · updated 2026-12-18
_Steps derived from spec 0008 acceptance criteria and its Value sourcing table. `/check verify` runs these; `/test` locks the durable ones._

You'll need `docker compose up -d`, plus `FACTCHECK_TEST_DATABASE_URL` (and `FACTCHECK_DATABASE_URL` for the migration steps) set as in `.env.example`.

## Commands
- [ ] `uv run pytest -q tests/unit/test_config.py -k queue` → defaults are 60, 20, 2.0, 3; `heartbeat_s=40, lease_s=60` is rejected, naming `FACTCHECK_QUEUE__HEARTBEAT_S` and `FACTCHECK_QUEUE__LEASE_S` → AC-1
- [ ] `FACTCHECK_QUEUE__HEARTBEAT_S=40 FACTCHECK_QUEUE__LEASE_S=60 uv run factcheck evals check` → exit 2, and the message names both env vars → AC-1
- [ ] `uv run pytest -q tests/unit/test_storage_models.py` → a `verifying` article with no lease, or a `done` one with a lease, fails validation; `Lease` rejects an uppercase or unhyphenated token; the transition table has `queued → failed` and no `failed → queued` → AC-2
- [ ] `uv run factcheck db upgrade` twice, then `uv run factcheck db current` → `0002` both times, and `uv run alembic check` reports no new operations → AC-3
- [ ] `psql ... -c '\d articles'` → `lease_token uuid`, `lease_owner text`, `lease_expires_at timestamptz`, `available_at timestamptz not null default now()`, the four `ck_articles_lease_*` CHECKs, and both partial indexes → AC-3
- [ ] `uv run pytest -q tests/db/test_migrations.py -k 0002` → a row left `verifying` at revision 0001 comes back `queued` with no lease after upgrading → AC-3
- [ ] `uv run pytest -q tests/unit/test_store_port.py` → the port has exactly the specced methods; `transition` and `mark_failed` need a keyword `lease_token`; `mark_failed` returns `None`; `LeaseLost` is a `StoreError` carrying `article_id` → AC-4
- [ ] `uv run pytest -q tests/db/test_articles.py -k claim_next_rejects` → a blank, 201 character, or NUL `worker_id`, `lease_s` 0 or 86401, or `max_attempts` 0 or 101 raises `ValueError` and leaves the row unchanged → AC-5
- [ ] `uv run pytest -q tests/db/test_queue.py -k "expired_lease or unleased or sweep"` → below the cap an expired lease is requeued and reclaimed (attempts 2); at the cap it fails as `LeaseExpired`, "lease expired after attempt 1"; an unleased `queued` row at the cap fails as `AttemptsExhausted`, "requeued after attempt 1, the cap"; each recovery logs one `queue.lease_recovered` with the old owner → AC-6
- [ ] `uv run pytest -q tests/db/test_articles.py -k "claim_sets or oldest or nothing_queued"` → the token stored in the row equals `Lease.token`; `lease_expires_at` is about `lease_s` past the database clock; an older `available_at` is claimed first; nothing claimable returns `None` → AC-7
- [ ] `for i in $(seq 20); do uv run pytest -q -k racing tests/db/test_queue_guarantees.py; done` → every run passes: 10 claimers on 1 article get 1 lease; 10 on 5 claim each once; 2 on 1 expired lease recover it once, with attempts up by exactly 1 → AC-8
- [ ] `uv run pytest -q tests/db/test_queue.py -k heartbeat` → the lease is extended on the database clock; a late heartbeat with the right token still extends an expired, unswept lease; a wrong token returns `False`; a missing article raises `ArticleNotFound` → AC-9
- [ ] `uv run pytest -q tests/db/test_articles.py -k "refused or wrong_token or terminal or no_longer_counts"` → `to == "queued"` and `to == "failed"` raise `ValueError`; a wrong token raises `LeaseLost`; a repeated `done` raises `LeaseLost`; `transition` leaves `attempts` alone → AC-10
- [ ] `uv run pytest -q tests/db/test_articles.py -k "mark_failed or never_started"` → fails a claimed `queued` article; truncates the error to 1000 characters; clears the lease; a repeat raises `LeaseLost` → AC-11
- [ ] `uv run pytest -q tests/db/test_queue.py -k requeue_` → `delay_s=30` hides the article until `available_at` passes (moved by raw SQL); `refund_attempt=True` restores the attempts from before the claim; errors and stored rows are kept; a bad delay (negative, NaN, infinite, over 86400) raises `ValueError` → AC-12
- [ ] `uv run pytest -q tests/db/test_queue.py -k requeue_failed` → `failed` goes back to `queued` with attempts 0, keeping the extraction and the last error; from any other status it returns `False` and changes nothing → AC-13
- [ ] `uv run pytest -q tests/db/test_constraints.py -k lease` → each of the six bad lease rows is rejected by the named CHECK → AC-14
- [ ] `uv run pytest -q tests/db/test_queue_guarantees.py -k "stale_worker or crash_loop"` → the crash and fence run and the crash loop run both pass as written in AC-15 → AC-15
- [ ] `uv run pytest -q tests/db` → every spec 0007 test, the resume matrix included, passes on the claim helper → AC-16
- [ ] `uv run pytest -q tests/db/test_queue_guarantees.py -k queue_events` → every `queue.*` event fires with its fields and level, and no lease token appears in the captured logs → AC-16

## Value sourcing
- [ ] Claim twice in a row with a lease of 60 s, read `lease_token` from the row → a different UUID each claim, and equal to `Lease.token` (`str(uuid.uuid4())` in code) → `lease_token`
- [ ] Claim with `worker_id="host-7-ab12"` → `Article.lease_owner` and the `queue.claimed` event both say `host-7-ab12` → `lease_owner`
- [ ] Claim with `lease_s=90`, then `SELECT lease_expires_at - now()` → between 85 and 90 seconds: the database clock, not the worker's → `lease_expires_at`
- [ ] Set `max_attempts=1`, expire a lease, claim again → it fails as `LeaseExpired` instead of being requeued; with `max_attempts=3` it is requeued → sweep cap
- [ ] Claim three times across expired leases → `attempts` reads 1, 2, 3, set by the claim's own `UPDATE` → `attempts + 1`
- [ ] Create three articles, move the third one's `available_at` an hour back → it is claimed first, then the other two in creation order → which article
- [ ] Compare `last_error` after each sweep failure → it is built from the row's own `attempts` ("after attempt 1", "after attempt 3") → sweep `last_error_type`, `last_error`
- [ ] Expire a lease, call `heartbeat` before any claim → it extends; call it after another claim swept the row → `False` → which rows the sweep takes
- [ ] Recover a lease held by `worker-a` → `queue.lease_recovered` says `lease_owner="worker-a"` and the old `attempts`, not the new owner's → recovered event values
- [ ] `heartbeat(lease_s=300)` on a 10 s lease → about 300 s left by the database clock → new `lease_expires_at`
- [ ] `requeue(refund_attempt=True)` right after a claim → attempts back to its value before the claim; with `False` it keeps the claim's count → `attempts - 1`
- [ ] Move status with a token from an earlier lease → `LeaseLost`; with the current one → `True` or `False` → the fence
- [ ] A guarded move with the right token (`verifying` with no extraction) returns `False`; the same move with a wrong token raises `LeaseLost` → `LeaseLost` versus `False`
- [ ] `requeue(delay_s=30)` → `available_at - now()` is about 30 s; `delay_s=0` makes it claimable at once → `available_at` from `requeue`
- [ ] `requeue_failed` → `attempts = 0` and `available_at` about `now()` → `requeue_failed` values
- [ ] `create_article`, then `claim_next` straight away → the new article is claimed (`available_at` defaults to `now()`) → `create_article` `available_at`
- [ ] `Settings().queue.heartbeat_s` and `poll_interval_s` → 20 and 2.0, read from `FACTCHECK_QUEUE__*` (used by #10) → worker cadence
- [ ] A row left `synthesising` at revision 0001 → `queued` after `db upgrade` → migration constant

## Acceptance criteria coverage
- AC-1: config tests, CLI exit 2 · AC-2: model tests · AC-3: upgrade, `\d articles`, 0002 stranded row · AC-4: port tests · AC-5: bad `claim_next` arguments · AC-6: sweep outcomes · AC-7: claim, order, none · AC-8: racing claimers · AC-9: heartbeat · AC-10: fenced transition · AC-11: mark_failed · AC-12: requeue · AC-13: requeue_failed · AC-14: lease CHECKs · AC-15: crash and fence, crash loop · AC-16: whole `db` suite and `queue.*` logging
