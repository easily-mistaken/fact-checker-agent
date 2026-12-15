# Verify: Report synthesis & CLI run · spec 0004 · updated 2026-12-15

_Steps derived from spec 0004 acceptance criteria (AC-1 to AC-16) and its Value sourcing table. `/check verify` runs these; `/test` locks the durable ones. Commands that call the real API are marked (paid)._

## UI / manual

- [x] (paid) `uv run factcheck run tests/fixtures/articles/sample.md` → verdict table, then a `summary (synth@v1)` panel opening `Checked N claims: S supported, R refuted, U unverifiable.`, then the three line footer plus `report llm · model … · attempts 1|2 · tokens in/out …/… · latency … ms`; exit 0 → AC-11, AC-12, AC-14
- [x] In that run, the counts in the panel's first sentence equal the footer's `supported / refuted / unverifiable` line → AC-3 (counts come from `verification.totals`)
- [x] In that run, every number in the commentary (after the first sentence) appears in some claim row of the table, and no phrase like `two claims` appears → AC-6
- [x] (paid) `uv run factcheck run --json tests/fixtures/articles/sample.md | jq '.report_error, .report.source, .report.attempts'` → `null`, `"llm"`, `1` or `2`; stdout is JSON only → AC-13
- [x] (paid) `printf 'I think cats are lovely.' | uv run factcheck run -` → stderr `No claims found…`, an empty table, a `summary (template)` panel with `No checkable factual claims were found in this article.`, footer line `report template · model none · attempts 0 · tokens in/out 0/0 · latency 0 ms`; exit 0 → AC-2, AC-12
- [x] `FACTCHECK_SYNTH__PROMPT=v99 uv run factcheck run tests/fixtures/articles/sample.md` → exit 2 naming `synth@v99`, and no extract call is made (no `llm.call` log line) → AC-11
- [x] (paid) `FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS=16 uv run factcheck run tests/fixtures/articles/sample.md` → table with `failed` rows, no summary panel, stderr `N claim(s) failed…`, `Try raising FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS.`, then `Summary skipped.`; exit 1 → AC-11, AC-14
- [x] (paid) `FACTCHECK_SYNTH__MAX_OUTPUT_TOKENS=16 uv run factcheck run --json tests/fixtures/articles/sample.md` → `report_error` is `"LLMIncomplete"`, stderr has `Try raising FACTCHECK_SYNTH__MAX_OUTPUT_TOKENS.`; exit 1 → AC-8, AC-13, AC-14
- [x] (paid) the same `verify` run with failed claims prints the same stderr as before this feature (byte for byte, minus `Summary skipped.`, which only `run` adds) → AC-14
- [x] Logs of any run hold `synth.*` events with counts and types only; no article, claim, or commentary text → AC-15

## Commands

- [x] `uv run pytest tests/unit/test_numbers.py` → the AC-5 scanner table and the AC-6 problem order pass → AC-5, AC-6
- [x] `uv run pytest tests/unit/test_synth.py` → preconditions, template, rendering, retry paths, error propagation, `Report` validators, logs → AC-1 to AC-4, AC-7 to AC-10, AC-15
- [x] `uv run pytest tests/unit/test_cli_run.py tests/unit/test_cli_verify.py` → `run` output, JSON, exit codes, and the unchanged `verify` → AC-11 to AC-14
- [x] `uv run factcheck prompts lock` → `nothing to lock`; `src/factcheck/prompts/lock.json` holds `synth@v1` → AC-10
- [x] (paid) `uv run pytest -m live tests/live/test_run_live.py` → passes with every claim verified and `source = "llm"` → AC-16
- [x] `uv run pyright && uv run ruff check .` → clean → all

## Value sourcing

- [x] Count sentence ← `verification.totals`: vary the article (sample vs one with a refuted claim) and confirm the sentence tracks the footer each time
- [x] `verdicts_json` `idx`, `claim` ← `extraction.claims`: `test_prompt_holds_normalized_article_and_minimal_verdicts` sees claim texts in `idx` order
- [x] `verdicts_json` `verdict`, `confidence` ← `ClaimVerdict`: same test sees lowercase verdicts and `high`/`medium`/`low`, with no justification or votes
- [x] Prompt `article_text` ← LF normalized, stripped input: a CRLF article renders with no `\r` (same test)
- [x] `problems` on retry ← attempt 1's `commentary_problems`, or `[]` after `LLMBadOutput`: `test_a_count_gets_one_retry_with_the_problems_fed_back`, and identical messages in `test_bad_output_then_check_failure_is_a_mixed_double_failure`
- [x] Allowed numbers ← every claim's text, not only refuted ones: a commentary quoting a year from a supported claim passes
- [x] `Report.commentary` ← stripped `SynthAnswer.commentary`; `summary` ← count sentence + space + commentary (validator enforces it)
- [x] `Report.model`, `prompt_id`, `raw_response` ← passing attempt's `LLMResult`: the footer's `report … model` shows the provider snapshot, not the alias
- [x] `Report.tokens_in/out` ← sum over attempts, 0 for a bad output: `test_bad_output_then_pass_counts_zero_tokens_for_the_bad_attempt`
- [x] `Report.latency_ms` ← `perf_counter` from first call to last: on a live run it is close to the synth `llm.call` latency, and not counted in footer line 3
- [x] Footer lines 1 to 3 ← existing `verification_footer`: identical to `factcheck verify` on the same article
- [x] `report_error` and exit code ← `totals.failed` and the caught exception type: one case each for `claims_failed`, `summary_check_failed`, and an `LLMError` name

## Acceptance-criteria coverage

- AC-1 preconditions · AC-2 template · AC-3 count sentence · AC-4 call and rendering · AC-5 scanner · AC-6 problems · AC-7 shared retry · AC-8 other errors · AC-9 `Report` fields · AC-10 prompt and lock · AC-11 command flow · AC-12 table, panel, footer · AC-13 JSON · AC-14 exit codes and stderr · AC-15 logging · AC-16 live test: each covered by at least one step above.
