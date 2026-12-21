# Review, feat/fault-injection-suite, 2026-12-21

**Reviewed by**: Sonnet 5.5 (author on a different model)
**Scope**: 13 files (12 changed plus the untracked tests/db/chaos/test_chaos_support.py), branch vs main
**Verdict**: Approve with nits

## Summary
Test-only change (nothing under src/) that adds a seeded in-process chaos layer and a SIGKILL subprocess layer over the real worker, with a shared oracle and oracle self tests. I ran it: `tests/db/chaos` 66 passed in 4s; in-process `--chaos-runs 40` all green (23s); `-m chaos` and `--chaos-runs 8` (33 kill runs) all green; no `chaos_worker` process left; ruff, format and Pyright strict clean. The four flagged departures are sound. The remaining findings are minor oracle-tightness and robustness points, none blocking.

## Ruling on the flagged departures
- (a) AC-7 counts distinct samples. Sound. A vote answered but lost to an abandon (store fault before `save_vote`) or answered by both workers in a duplicate must be re-asked, so raw counting would false-fail. Because the article must end with every owed sample stored, re-asking an already stored sample still pushes the distinct count past `k - had` in the normal case. Cost: a paid-twice owed sample is no longer detected (see Minor 1). Does not break AC-7's "no re-verification of complete claims".
- (b) Triggers on the last two articles, re-expiry while waiting, holder shielded from store faults until its next claim, re-arm on cancel: all justified by the queue ordering and the heartbeat behaviour. Shielding means no store fault lands on the stale worker's fenced writes during staging; AC-5 is still exercised on other calls. AC-4 is not weakened: the test fails when no rendezvous completed, and checks second claim, first claim before it, no successful stale status write, and a LeaseLost.
- (c) Clamping p in scenario (d): sound. I checked all c/p combinations: after (b) at least 2 votes remain owed, and `more` keeps the second victim at least one vote short of completion, so snapshot 2 is a real mid-verify state.
- (d) Raw SQL via `asyncio.to_thread` from async code: sound, and consistent with the "raw SQL on one row, never sleep a lease" rule.

## Minor
### 🟡 AC-7 distinct-sample rule can false-green when an owed sample ended as a failed vote, `tests/db/chaos/chaos_support.py:613`
**Problem**: The docstring says asking for an already stored sample "always" pushes the count past the limit. That only holds if every owed sample is later answered. If an owed sample is stored as `failed` (all retries faulted, so no request was ever "answered"), then re-asking one stored sample plus the other owed sample stays at or under `k - had`. Also, two paid answers to one owed sample are tolerated by design, so "paying twice" for it is not caught.
**Why it matters**: A narrow hole in the oracle that AC-12(a) does not exercise.
**Suggested fix**: Soften the docstring to state the assumption and the tolerated case; optionally also assert that each answered sample is not among the samples stored as ok at the snapshot (the snapshot could record which sample indexes were ok, not just counts).

### 🟡 Kill stage can become unreachable after an exhausted-retry failed vote, `tests/db/chaos/test_chaos_kill.py:164`
**Problem**: In (b)/(d) the stage is "exactly c*k+p ok votes stored". `llm.max_attempts` defaults to 4 and the fault rate is 10 percent, so about 1e-4 per answered request exhausts retries and stores a `failed` vote. The ok count then never reaches the target, and the test fails after 30 s with "never reached its kill stage".
**Why it matters**: Rare, deterministic per seed (so replayable), but a confusing false failure when running many seeds.
**Suggested fix**: Raise `LLMConfig.max_attempts` for chaos settings, or mention this cause in the "never reached" message.

### 🟡 `read_call_log` can crash on a torn last line after SIGKILL, `tests/db/chaos/chaos_support.py:312`
**Problem**: `json.loads` on a partially written final line raises and aborts the oracle. Single short `write` plus `flush` makes this very unlikely, never observed in 33 runs.
**Suggested fix**: Skip an undecodable final line (and say so in the failure message).

### 🟡 Convention and bookkeeping not closed out, `AGENTS.md`, `docs/scope/scope.md:196`
**Problem**: AGENTS.md still says retry tests "never real sleeps"; the suite uses real millisecond sleeps (spec records this as a scoped exception, `/sync` follow-up not yet done). scope.md ticks "Verify it" and "Test it" while spec 0012 is still `In Progress`. `tests/db/chaos/test_chaos_support.py` is untracked and must be added to the commit.
**Suggested fix**: Do the `/sync` AGENTS.md edit (chaos commands and the scoped exception), align the spec status, and `git add` the new test file.

## Nits
- ⚪ `tests/db/chaos/chaos_support.py:239`, `duplicate_triggers` indexes past the article list when `articles == 1`; fine for 5, guard or assert.
- ⚪ `tests/db/chaos/chaos_worker.py:86`, the child returns 0 whatever `run_worker` returns; harmless today (`once=False` only returns "stopped") but the AC-11 exit-0 check would not notice a future "drained".
- ⚪ `tests/db/chaos/test_chaos_inprocess.py:421`, the stale worker must hit a fenced status write that raises `LeaseLost`; a heartbeat "lost" alone does not count. Matches the AC and passed 45+ seeds, but it is a latent flake if the worker's cancel-on-lost path changes.

## Strengths
- The oracle is independent of the code under test (spans from `body.index`, stable sha256 verdicts, stored rows plus a flushed call log), and AC-12 self tests prove it can fail, including the sabotaged `vote_tasks` case.
- Careful process hygiene: children are SIGKILLed and reaped by a fixture on any outcome, a database-name guard exits 2, hold rules apply only after the fault check, and a 10 line replay command with the fault list is in every failure message.
- 565 lines of offline unit tests pin the harness helpers (seed determinism, kill bounds, hold rules, AC-7 counting, log scanners).

## Test coverage
Covered: AC-1 to AC-12 across `test_chaos_inprocess.py`, `test_chaos_kill.py` and the offline `test_chaos_support.py`. Uncovered: the Minor 1 hole (a failed owed sample hiding a re-ask) and the unreachable kill stage in Minor 2.
