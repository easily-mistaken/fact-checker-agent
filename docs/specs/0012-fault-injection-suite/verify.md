# Verify: fault injection suite · spec 0012 · updated 2026-12-21
_Steps derived from spec 0012 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

Every command needs `FACTCHECK_TEST_DATABASE_URL` set (see `.env.example`) and `docker compose up -d`, except where a step says otherwise.

## Commands
- [ ] `uv run pytest tests/db/chaos/test_chaos_inprocess.py -v` → 5 cases `test_chaos_inprocess[seed=1]` to `[seed=5]` plus the 2 oracle self tests pass, in a few seconds → AC-1, AC-2, AC-3, AC-4, AC-5, AC-7, AC-11, AC-12
- [ ] `uv run pytest tests/db/chaos/test_chaos_inprocess.py::test_chaos_inprocess --chaos-runs 100` → all 100 seeds pass (each seed gets its own LLM fault rate in [0.10, 0.30], store faults, and at least one duplicate delivery) → AC-1, AC-8
- [ ] `uv run pytest -m chaos -v` → the 4 kill scenarios (`test_kill_on_extract`, `test_kill_mid_verify`, `test_kill_on_synth`, `test_double_kill_mid_verify`) and the database name guard test pass; then `ps aux | grep chaos_worker` lists no process → AC-6, AC-7, AC-10, AC-11
- [ ] `uv run pytest -m chaos --chaos-runs 10` → all 40 kill runs pass (the seeded c, p, m kill stages vary per seed) → AC-6, AC-8
- [ ] `uv run pytest tests/db/chaos --collect-only -q --chaos-seed 3` → only `seed=3` cases are collected; `--chaos-runs 3 --chaos-seed 7` collects seeds 7, 8, 9 → AC-8
- [ ] `uv run pytest tests/db/chaos --chaos-runs 0` → usage error `--chaos-runs must be at least 1` → AC-8 (interface)
- [ ] Temporarily add a forced problem to one in process test, run `--chaos-seed 3` twice → both failure messages show the same seed, a replay command that reruns exactly that case, the same `faults injected` list, and per article expected and stored verdicts with vote counts; do the same for `test_kill_mid_verify` and see the last 40 log lines of each worker → AC-8, AC-9
- [ ] With `FACTCHECK_TEST_DATABASE_URL` unset: `uv run pytest tests/db/chaos` and `uv run pytest -m chaos` → every chaos test is skipped, none fails, no key is asked for → AC-10
- [ ] `uv run pytest` (default) → no `chaos` test runs (`-m 'not live and not chaos'`); `.github/workflows/ci.yml` has a separate `uv run pytest -m chaos` step after `Test` → AC-10
- [ ] `git diff main -- src/` → empty: the suite changed no production code → AC-10

## Value sourcing checks
- [ ] Expected spans: in `chaos_support.ChaosArticle.span`, spans come from `body.index(sentence)`, never from stored rows; break one sentence's quote in the fake and the run reports an `AC-2 ... span` problem → AC-2
- [ ] Expected verdict: `llm_verdict` hashes the claim text with sha256 (not `hash()`); the kill layer passing proves victim, survivors, and the oracle agree across processes → AC-2, AC-6
- [ ] Tally check: break a stored `agreement` by raw SQL after a run and `check_run` reports `stored tally ... differs` → AC-2
- [ ] Kill condition and snapshot: the kill message and snapshot show `c`, `p`, `m` and ok votes per claim matching the (b) shape `[k]*c + [p] + [0]*rest` → AC-6, AC-7
- [ ] Database guard: `chaos_worker.py` with a URL whose database name lacks `test` exits 2 before connecting (covered by `test_worker_refuses_a_database_without_test_in_its_name`) → AC-10

## Acceptance-criteria coverage
- AC-1 … steps 1, 2 · AC-2 … step 1, value checks 1 to 3 · AC-3 … step 1 · AC-4 … step 1 · AC-5 … step 1 · AC-6 … steps 3, 4, value check 4 · AC-7 … steps 1, 3, value check 4 · AC-8 … steps 2, 4, 5, 6, 7 · AC-9 … step 7 · AC-10 … steps 3, 8, 9, 10, value check 5 · AC-11 … steps 1, 3 · AC-12 … step 1
