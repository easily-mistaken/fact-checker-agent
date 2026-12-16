# Review, feat/eval-harness-scoring, 2026-12-16

**Reviewed by**: Claude Sonnet 5.5 (reviewer; author model not stated)
**Scope**: 28 files, branch vs main
**Verdict**: Approve with nits

## Summary
Adds `factcheck evals run`: an LLM judge (`judge@v1`) maps extracted claims to labels, pure functions compute extraction and verification scores, runs are stored as JSON records, and baselines are committed and compared with deltas. The change follows spec 0006 closely and respects the dependency rule (evals never imports typer or rich; exit codes only in `cli.py`; pipeline unchanged). I found no blockers or majors. The findings below are small robustness and clarity points.

## Minor
### 🟡 Baseline selection can crash on a structurally valid but odd file, `src/factcheck/evals/store.py:230`
**Problem**: `find_baseline` calls `prompt_version(c.baseline.prompts[step])` after the file passed shape validation. `prompts` is a plain `dict[str, str]`, so a hand edited baseline without the step key raises `KeyError`, and one with a malformed prompt ID raises `ValueError`. Both escape as a traceback instead of the AC-15 "skip with a warning".
**Why it matters**: One bad committed file breaks every `evals run` for that set, and the spec says unparsable files are skipped.
**Suggested fix**: Validate that `prompts[step]` exists and parses (in the baseline model or inside the candidate loop) and skip with a warning otherwise.

### 🟡 The judge prompt's fixed example is the seeded Curie case, `src/factcheck/prompts/judge/v1.j2:18`
**Problem**: The example "Curie was born in 1867" vs "1869" is the exact seed in `evals/datasets/seeded/marie-curie/labels.toml` (original 1867, seeded 1869). The judge is scored on data its prompt already shows.
**Why it matters**: It is a small leak and can bias that one item; it also makes the prompt hash tied to a dataset fact. Prompt v1 is already locked and baselines depend on it, so the fix is a `judge@v2` and new baselines, not an edit.
**Suggested fix**: Use a case not in any dataset in the next judge version.

### 🟡 Trap detection by the judge is unmeasured, `src/factcheck/prompts/judge/v1.j2:20`
**Problem**: `trap_rate` 0/119 cannot be told apart from "the judge never marks traps". I checked the adversarial run: only 1 of 119 extracted claims has a quote overlapping a trap quote ("Ada Lovelace was a mathematician", extracted from the opinion sentence). Calling it `extra` is defensible, since the opinion was stripped. So the 0 looks real, but nothing in the harness can show a positive.
**Why it matters**: The trap column is the headline metric for the adversarial set, and the judge rule "restates a trap passage as a claim" is vague about a claim derived from a trap with the opinion removed.
**Suggested fix**: Do the spec's judge check set follow-up, with at least one hand labelled trap hit. Tighten the trap sentence in a later judge version.

### 🟡 Judge and extract default to the same model, `src/factcheck/config.py:66`
**Problem**: `JudgeStep.model` and the extract model both default to `gpt-6.2-sol`.
**Why it matters**: A grader that shares the generator's model can share its blind spots. The spec chose it and keys baselines by judge model, so this is visible and not a defect.
**Suggested fix**: Note it in the eval docs, or default the judge to a different model when one is available.

## Nits
- ⚪ `src/factcheck/evals/store.py:192`, "1 problems" reads wrong; pluralise.
- ⚪ `src/factcheck/cli.py:807`, a tiny negative change (for example -0.004) shows `+0.00`. It matches the spec's "two decimals" rule, but the sign is then misleading; consider showing `-0.00` or a note.
- ⚪ `src/factcheck/cli.py:592`, `PROBE_VARIABLES` repeats each template's variable names by hand and the judge probe takes only the no-traps branch, so the traps block is never probe-rendered. A new template variable needs a second edit here.
- ⚪ `tests/unit/test_import_boundary.py:17`, the evals boundary test only flags typer/rich modules added beyond what `structlog` already loaded, so it is weaker than "loads neither" in AC-19.
- ⚪ `src/factcheck/cli.py` info level JSON logs go to stderr on every run; fine for stdout purity under `--json`, but noisy for terminal use. Consider a quieter default for `evals run`.

## Strengths
- Clean separation: judge validation is strict and never repairs answers (`judge.py`), scoring is pure and pooled with every ratio carrying num/den (`scoring.py`), and `Ratio` self validates.
- Failure isolation and abort semantics are correct: `_Abort` through a `TaskGroup` with `except*`, only fully finished items kept, and an incomplete run can never become a baseline.
- Before spend checks (dataset problems, lock state, stale prompts, `--against` match) are thorough and exit 2 with no calls.
- Baseline selection never picks a newer prompt, requires matching fingerprints, and notes k and settings differences.

## Test coverage
Good. Offline tests cover every AC-5 invalidity rule and the retry, metric arithmetic, verification confusion and levels, item failure and abort, record and baseline files, selection order, delta formatting, `--json`, and the import boundary, using responder style fakes as the spec asks. A live test exists. Gaps: no test for a baseline whose `prompts` lacks the step key (the Minor above), and the judge's trap handling has no positive case.
