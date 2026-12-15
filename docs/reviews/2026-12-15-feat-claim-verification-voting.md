# Review, feat/claim-verification-voting, 2026-12-15

**Reviewed by**: Sonnet 5.5 (author on a different model)
**Scope**: 20 files, branch vs main
**Verdict**: Approve with nits

## Summary
This change adds the verify step. Each claim gets k votes, a pure `tally` picks a strict majority, and a new `factcheck verify` command prints verdicts with vote counts. It also maps a provider 400 "Request blocked." to `LLMRefused`. The code follows the spec (AC-1 to AC-17) and the AGENTS.md rules closely. Pyright and ruff are clean, and the offline suite passes. I found no blockers or majors, only a few small risks.

## Minor
### 🟡 Retry constant is coupled to a Literal, `src/factcheck/pipeline/verify.py:28`
**Problem**: `BAD_OUTPUT_RETRIES` is a plain int, but `_ATTEMPTS` is fixed at `(1, 2)` and `Vote.attempts` is `Literal[1, 2]`. If someone sets it to 2, `_ATTEMPTS[: 1 + 2]` silently still allows only one retry.
**Why it matters**: The constant looks tunable but is not, so a later change (the #12 shared policy) could be silently ignored.
**Suggested fix**: Add a short comment saying it must stay 0 or 1, or assert it at import time.

### 🟡 Blocked output mapping matches on the code only, `src/factcheck/llm/openai_client.py:108`
**Problem**: Any 400 with `code == "invalid_response"` becomes `LLMRefused`, which becomes a failed vote and never aborts the run.
**Why it matters**: If the provider reuses this code for a request that is truly wrong, you would spend k calls per claim before seeing exit 1, instead of an early abort. The failure still surfaces, so the risk is cost, not correctness.
**Suggested fix**: Accept it as is, or also match the message text "Request blocked." to keep the mapping narrow.

### 🟡 No cost guard on claims times k, `src/factcheck/pipeline/verify.py:128`
**Problem**: Every (claim, sample) task is created at once, with no cap on the number of claims.
**Why it matters**: The semaphore limits calls in flight, but a long article with the `many_claims` flag still spends n times k calls with no warning.
**Suggested fix**: Print the planned call count or a notice in the CLI when `many_claims` is set. This can wait for a later release.

## Nits
- ⚪ `src/factcheck/cli.py:316`, the `LLMIncomplete` hint for extraction is shown for any `LLMIncomplete`, which is fine today because verify never raises it, but it would mislead if that changes.
- ⚪ `src/factcheck/models.py:~170`, `Vote.error` stores the full provider message and goes out in `--json`. This matches AC-9, but it is worth a thought if the output is ever shared.

## Strengths
- `tally` and `winning_verdict` are small pure functions, and the model validators (`Vote`, `ClaimVerdict`, `VerificationResult`) make impossible states unrepresentable.
- The abort path is done correctly. `except*` re-raises a bare `LLMRequestError`, and a mixed group stays an `ExceptionGroup`, with tests for both.
- The CLI checks the verify prompt before paying for extraction, and it closes the client in `finally`.
- Logging never includes claim text, reasoning or exception messages in the new code.

## Test coverage
Good. Voting edges, the retry paths, each transient error type, the abort, empty input, concurrency, confidence clamping, model validators, the CLI (table, JSON, exit codes, client close), the new 400 mapping and the prompt lock are all covered offline. A live test covers AC-15 and is marked `live`. I found no new logic without a test.
