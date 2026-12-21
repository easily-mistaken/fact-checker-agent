# 0006. Eval harness with an LLM judge for claim matching and code computed scores

**Date**: 2026-12-16
**Status**: Accepted
**Amended by**: [0011](../0011-rate-limit-retry-policy/index.md) (AC-5: the judge retries only an invalid answer, so the `LLMBadOutput` retry and its error text message are gone; `LLMBadOutput` is retried by the client; where this spec's text below differs from 0011, 0011 governs)

## Summary

This spec designs `factcheck evals run`, one command that scores extraction and verification on the locked eval datasets from spec 0005. To score extraction, an LLM judge (`judge@v1`, one call per article) maps each extracted claim to the labelled claims it states. Code then computes every number from that map: recall, precision, trap rate, atomicity, coreference, and span located rate. Verification is scored on the labelled claims themselves, so extraction errors never leak into it. Each run is saved as a JSON record, and `--save-baseline` writes a small committed scores file named after the exact dataset, prompt versions, and models it measured. Later runs print their change against that file.

## Requirements

**User stories**:
- As the developer changing a prompt or model, I want one command that tells me how extraction and verification score on fixed data, so I can tell whether the change helped instead of judging output by eye.
- As the developer, I want to rerun only the step I changed (and pay only for it), so iterating on `verify@v2` doesn't buy extraction calls.
- As the developer, I want each score to show its change against a saved baseline for the same data, so I see at once what moved.
- As a reader of the repo, I want baselines committed next to the data, each naming its dataset version, fingerprint, prompt IDs, and models, so a number is never compared with one measured on something else.

**Acceptance criteria**:

*Command and checks before any spend*

- **AC-1**: `factcheck evals run [--set seeded|adversarial] [--step extract|verify|all] [--item ID]... [--save-baseline] [--against PATH] [--json]`. `--set` defaults to every present set, chosen by the same rule as `evals check` (spec 0005 AC-1), in the order `seeded`, `adversarial`; `--step` defaults to `all`. Each chosen set is one **run**, with its own run record, scores, and baselines. `--item` (repeatable) limits every chosen set to the items with those IDs; a set with none of them is skipped.
- **AC-2**: Before any LLM call the command fails with exit 2, making no call, when: `check_datasets` reports any problem for the chosen sets (each printed to stderr, as in `evals check`); an `--item` ID is in none of the chosen sets; `Settings` or the API key is invalid (`ConfigError`, as in other commands); `PromptRegistry().check_lock()` reports a problem (a locked prompt whose file changed) for a prompt the chosen steps use (`extract@vN` and `judge@vN` for extract, `verify@vN` for verify); `--against` is given and the command doesn't have exactly one chosen set and one chosen step (`--step all` with `--against` is refused), or the file is missing, isn't a valid baseline (AC-14 shape), or its `dataset_ref`, `step`, or `fingerprint` differs from the run's; or `--save-baseline` is given and any of these holds: `--item` is given, a chosen set's `lock_state` is `unlocked` (message names the set and says to run `factcheck evals lock`), or a prompt the chosen steps use isn't in `prompts/lock.json`. That last check runs even when `allow_unlocked_prompts` is true. Datasets are loaded with `max_article_chars=settings.extract.max_article_chars`.
- **AC-3**: Before any spend, each run prints one plan line to stderr: `seeded@v1 · 12 items · up to 354 calls before retries (12 extract, 12 judge, 330 verify at k=3)`. Counts cover only the chosen steps and items; verify calls = labelled claims (both tiers) × `votes_k`; judge is an upper bound (an item with zero extracted claims skips it). The one retry each judge call and each vote may take is not counted. No interactive prompt. Sets run one after another, never concurrently.

*Extraction eval*

- **AC-4**: For each item, the extract step calls `extract_claims(item.article_text, client=..., settings=...)` (the real pipeline function, unchanged). If it returned at least one claim, it makes **one** judge call with prompt `settings.prompt_id("judge")` (`judge@v1`), the `settings.judge` model, effort, and output cap, and schema `JudgeAnswer`. The prompt receives: the article text; the expected claims as `key: text` (no verdicts, tiers, seeds, `must_mention`, or quotes); the traps as `T<i>: quote` in file order, numbered from 0 (the block is left out when the item has no traps); the extracted claims as `E<idx>: text`, where `idx` is `Claim.idx` (0 based, no quotes). If extraction returned zero claims, no judge call is made, the item's `judge` is `null`, and every expected claim counts as unmatched.
- **AC-5**: `JudgeAnswer` is `{matches: [{extracted_index: int, expected_keys: list[str], trap_index: int | null}]}`. Code checks the answer against the item. It is **invalid** when: the `extracted_index` values aren't exactly `0..n-1`, each once; a key isn't one of the item's expected keys, or repeats within one list; a `trap_index` is outside `0..len(traps)-1`; or one entry has both a non empty `expected_keys` and a `trap_index`. An invalid answer, or `LLMBadOutput`, gets **one** retry (`attempts` 2). The retry sends the same messages plus one more user message listing the problems found (for `LLMBadOutput`, the error text), so the judge can correct itself. A second invalid answer, or any other `LLMError` except `LLMRequestError` (AC-12), fails the item's extract step, and the error message lists the problems. No answer is ever repaired in code. `JudgeRecord` sums tokens and latency over both attempts (an attempt whose provider returned no usage counts 0 tokens, as `VerificationResult` already does) and keeps the final attempt's `raw_response`, `model`, and answer.
- **AC-6**: Code turns a valid answer into one `ClaimMatch` per extracted claim. `kind` is `expected` when `expected_keys` is non empty, `trap` when `trap_index` is set, and `extra` otherwise. `atomic` is `len(expected_keys) == 1` for `expected` and `null` otherwise. `coref_ok` is `null` unless at least one matched key has a non empty `must_mention`. In that case it is true only when every `must_mention` string of every such key is a case sensitive substring of the extracted claim's `text`.
- **AC-7**: `ExtractionScores` pools counts over the items whose extract step completed (micro averaged, not averaged per item). Each ratio also stores its numerator and denominator, and is `null` when the denominator is 0:
  - `recall` = required expected keys matched by at least one extracted claim / required expected keys
  - `precision` = extracted claims of kind `expected` / extracted claims (an `expected` match to an optional key counts as a hit)
  - `trap_rate` = extracted claims of kind `trap` / extracted claims
  - `atomicity` = `expected` claims with `atomic` true / `expected` claims
  - `coreference` = claims with `coref_ok` true / claims with `coref_ok` not null
  - `span_located_rate` = extracted claims with `span_match != "none"` / extracted claims
  - plain counts of **extracted claims**: `extracted`, `expected` (kind `expected`), `traps` (kind `trap`), `extras` (kind `extra`), `duplicate_matches` (an expected key matched by more than one extracted claim counts once per additional claim)
  - plain counts of **labels**: `required_keys` (all required keys of the completed items), `optional_keys_matched`; and `items` (completed items)
  - An item with zero extracted claims is a completed item: it adds its required keys to `required_keys` (all unmatched) and nothing to the claim counts.
- **AC-8**: For the adversarial set, `ExtractionScores.by_category` holds the same ratios and counts per item `category` (pooled within it). For seeded it is empty.

*Verification eval*

- **AC-9**: For each item, the verify step builds one `Claim` per expected claim of **both** tiers, in file order: `id` = the claim `key`, `idx` = its position, `article_id` = `item.article_id`, `text`, `quote`, the gold `span_start` and `span_end`, `span_match = "exact"`, `span_score = 100.0`. It then calls `verify_claims(item.article_id, claims, ...)` once (the real pipeline function, unchanged). It never uses extracted claims. With `--step all`, the extract and verify steps of every item run concurrently, and the LLM client's semaphore (`llm.max_in_flight`) bounds the calls.
- **AC-10**: `VerificationScores` pools over the items whose verify step completed. Ratios carry numerator and denominator and are `null` at denominator 0:
  - `accuracy` = verified claims whose `verdict` equals the label / verified claims (a claim with `status = "failed"` is left out)
  - `failure_rate` = failed claims / all claims
  - `confusion`: rows are the label (`supported`, `refuted`, `unverifiable`), columns are the outcome (`supported`, `refuted`, `unverifiable`, `failed`), with integer counts
  - `unverifiable_rate` = verified claims predicted `unverifiable` / verified claims; `labelled_unverifiable_rate` = claims labelled `unverifiable` / all claims (shown together, so over or under use is visible)
  - `mean_agreement` = mean of `agreement` over verified claims
  - `by_agreement`: one `AgreementLevel` per level that occurs, `{level: "<top>/<k>", top, k, accuracy: Ratio}` (where `top = round(agreement × k)`, for example `"3/3"`, `"2/3"`; `accuracy.num` = correct, `accuracy.den` = verified claims at that level), sorted by `top` descending
  - `refuted_by_seed_kind`: for claims with a `seed`, one `Ratio` per `seed.kind` (`num` = predicted `refuted`, `den` = verified claims of that kind)
  - plain counts: `items`, `claims`, `verified`, `failed`, and `k`

*Failure handling*

- **AC-11**: A failed step on one item never stops the run. The item records `extraction_error` or `verification_error` (`{error_type, message}`) for that step, and its other step still runs. Scores cover the completed items and report `items` as, for example, `11 of 12`. Besides `LLMError`, these are also recorded as item step failures (`error_type` is the class name): `ArticleInputError` from `extract_claims`, `ValueError` from `verify_claims`, and `PromptError` from rendering. A run is **complete** when no `--item` filter was used and every chosen step completed on every item of the set. `complete` only decides whether a baseline may be saved: a filtered run with no failures is not complete, but it is not a failure either (its footer reads `partial (filtered)`). Failed votes and failed claims inside `verify_claims` are normal results, not step failures (spec 0003).
- **AC-12**: An `LLMRequestError` from any call (bad key, unknown model; never transient) **aborts** the run: remaining work in that run is cancelled, and the run record is written with `complete: false` and `aborted: {step, error_type, message}` (`step` names the failing call: `extract`, `judge`, or `verify`). `items` holds only the items whose steps all finished before the abort (items in flight or not started are left out). The scores cover those items, and a step's scores are `null` when no item completed it. Later sets are not started, and the command exits 1.

*Storage, baselines, and comparison*

- **AC-13**: Every run that got past the AC-2 checks writes its `RunRecord` (data model below) to `<runs_dir>/<run_id>.json`, even an incomplete or aborted one. `run_id` = UTC start time `YYYYMMDDTHHMMSSZ` + `-` + set name, with `-2`, `-3`, … appended if that file exists. The CLI makes it with `store.new_run_id(runs_dir, set_name, now)` and passes `run_id` and `started_at` into `run_eval`, which never reads the clock for them. The JSON is written with Pydantic's `model_dump_json(indent=2)`, with a trailing newline, and the parent folders are created. `evals/runs/` is added to `.gitignore`.
- **AC-14**: With `--save-baseline`, after a **complete** run, the command writes one `Baseline` file per chosen step to `<baselines_dir>/<dataset_ref>/<file>`. `<file>` is `extract__<extract prompt id>_<extract model>+<judge prompt id>_<judge model>.json` for extract, and `verify__<verify prompt id>_<verify model>_k<k>.json` for verify, using the **requested** models from `Settings`, with every character outside `[A-Za-z0-9.@-]` in a model name replaced by `-`. That makes `/` and `:` safe, and it keeps `_`, `__`, and `+` free to act as separators, since neither model names (after this step) nor prompt IDs (`<step>@v<N>`) contain them. A file with the same name is replaced (the line printed says `replaced`). The baseline also stores a `settings` snapshot of what else changes results: each used step's `effort` and `max_output_tokens`, plus `extract.fuzzy_min_score` and `extract.fuzzy_min_quote_chars` for extract. The JSON has sorted keys, a two space indent, and a trailing newline. An incomplete run writes no baseline, prints `not saved as a baseline: run incomplete (<reason>)`, and the command exits 1.
- **AC-15**: For each run and chosen step, the command compares the run with one baseline. With `--against PATH`, that file is used. Otherwise it looks in `<baselines_dir>/<dataset_ref>/` among baselines for this step whose `fingerprint` equals the run's. It takes (1) the exact match (same prompt IDs, models, and k as the run) if one exists; else (2) the one whose main prompt (`extract@vN` or `verify@vN`) has the highest version **not above** the run's, then the latest `saved_on`, then the filename; else no baseline. A baseline with a newer prompt than the run's is never picked automatically. Deltas are shown for every top level `Ratio` field of the scores plus `mean_agreement` (no deltas inside `confusion`, `by_category`, `by_agreement`, or `refuted_by_seed_kind`). Each is run value − baseline value, with two decimals and a forced sign (`recall 0.82 (+0.05)`, `+0.00` for no change, `n/a` when either side is `null`), with no colour and no judgement of better or worse. Above the deltas, a line always names the chosen baseline's file, prompts, models, and `run_id`. Notes are added when `k` or the `settings` snapshot differs, and when the run is filtered by `--item` (`deltas compare a subset with the full set`). Comparing never changes the exit code. If no baseline matches, it prints `no baseline for seeded@v1 extract`. Files that fail to parse in that folder are skipped with a warning (only `--against` is strict, per AC-2).

*Output, exit codes, settings*

- **AC-16**: Without `--json`, each run prints Rich tables to stdout. Extract shows the AC-7 metrics (value, `num/den`, delta), plus a per category table for adversarial. Verify shows the AC-10 ratios with deltas, the confusion matrix, the agreement level table, and the seed kind table. Failed items are listed by ID with their error, and a footer reads `run 20261216T140512Z-seeded · complete · record evals/runs/20261216T140512Z-seeded.json`. With `--json`, stdout holds exactly one JSON array with one object per run: `{run_id, record_path, complete, filtered, aborted, extraction, verification, compared: {extract: {path, deltas} | null, verify: {path, deltas} | null}, baselines_saved: [path]}`, where `deltas` is a flat object keyed by the metric field name (`recall`, `accuracy`, `mean_agreement`, …) with a number or `null`. Plan lines and problems still go to stderr.
- **AC-17**: The exit code is 0 when no item step failed, no run was aborted, every write succeeded, and every requested baseline was written. A run that is not complete only because of `--item` still exits 0. It is 1 when any item step failed, a run was aborted, a requested baseline was refused (AC-14), or a record or baseline write fails (`OSError`, printed). It is 2 for every AC-2 case. Exit codes are mapped in `cli.py` only.
- **AC-18**: `Settings` gains a `judge: JudgeStep` group (`model = "gpt-6.2-sol"`, `effort = "low"`, `prompt = "v1"`, `max_output_tokens = 4000`, env `FACTCHECK_JUDGE__*`). `"judge"` joins `StepName` and `STEPS`, and `ping --all-models` pings the judge's model too. `EvalsConfig` gains `runs_dir: Path = Path("evals/runs")` and `baselines_dir: Path = Path("evals/baselines")`. The prompt `prompts/judge/v1.j2` exists and is locked with `factcheck prompts lock`.

*Code layout, boundary, tests*

- **AC-19**: The code lives in `src/factcheck/evals/`: `judge.py` (the `JudgeAnswer` schema, rendering, the call with retry, answer validation), `scoring.py` (pure functions: matches to `ClaimMatch`, `ExtractionScores`, `VerificationScores`, deltas), `store.py` (run record and baseline writing, reading, and selection), and `harness.py` (`run_eval`, the async orchestration). `evals` may import `pipeline.extract`, `pipeline.verify`, `llm.client`, `prompts.registry`, `models`, and `config`. It never imports `typer` or `rich` and maps no exit codes. `pipeline` still never imports `evals`. `tests/unit/test_import_boundary.py` is extended to also assert that importing every `factcheck.evals` module loads neither `typer` nor `rich`. No new dependency.
- **AC-20**: Logging uses structlog. `run_id` is bound for the whole run; `article_id`, `prompt_id`, and `model` are bound per item and judge call. Events: `evals.run_started` (plan counts), `evals.judge_retry`, `evals.item_step_failed` (step, error_type), `evals.run_aborted`, `evals.run_finished` (complete, tokens, latency).
- **AC-21**: Offline tests drive `run_eval` and the CLI with `FakeLLMClient` and temporary datasets. Because items and votes run concurrently, the fake is scripted with responder callables that choose a reply from the call's `prompt_id` and message text (the article or the claim text), never with a queue consumed in call order. They cover each metric's arithmetic on hand built matches, every judge invalidity rule and the retry, item failure isolation, abort, the record and baseline files, and baseline selection. A live test (`tests/live/`, marked `live`) runs `evals run --set seeded --item <one id>` for each step against the real API and asserts that a record is written with scores in range.
- **AC-22**: After the build, the first baselines are committed: `seeded@v1` and `adversarial@v1`, for both steps, at the current prompt versions and default models, each from a complete run.

## Decision

**Chosen option**: Option 1: An LLM judge maps extracted claims to labels, and code computes every score.

Each item's extracted claims go to one `judge@v1` call that returns a structured map (extracted claim to expected keys, a trap, or nothing). That map is validated strictly in code, and all metrics are pure functions over it. Verification is scored separately on the gold claims. Runs are JSON records (git ignored), and baselines are small committed JSON files keyed by dataset ref, step, prompt IDs, and models.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for the judge schema, scores, run record, and baseline models · `openai-docs` (`openai/skills`, `.agents/skills/openai-docs/`) only if the judge's Structured Outputs schema needs checking (nested lists of objects, nullable int)

**Settled in this spec (made here, with the runner up):**
- Judge prompt ID is `judge@v1`, not `match@v1` as said during design: `Settings.prompt_id(step)` derives the prompt name from the step name, so the step and the prompt share one name. Runner up: a separate name mapping, one more concept for no gain.
- Matching rule given to the judge: an extracted claim matches an expected key when it states **all** of that key's fact (subject, relation, and value), however worded; it may state more, and then it lists every key it covers. A less specific claim ("Fleming discovered penicillin" against the expected key "…in 1928") does not match the more specific key. Runner up: partial credit, which makes recall fuzzy.
- Duplicate matches count as hits for precision and once for recall, and are reported as `duplicate_matches`. Runner up: counting them as false positives, which would mix the dedup quality into precision.
- Pooled (micro averaged) metrics: a 12 claim item weighs more than a 4 claim one, which is right for "what fraction of claims". Runner up: macro average per item, noisier at this size.
- Gold claim IDs are the label `key`, so the same claim has the same ID in every run's record and runs can be compared claim by claim. Runner up: a uuid per run, which breaks that.
- No temperature or seed on the judge (reasoning models may reject them). Noise is handled by keying baselines on the judge's prompt and model. Runner up: forcing `temperature=0`, which is not supported everywhere.

## Feature design

**Data model sketch** (Pydantic models in `src/factcheck/evals/`; nothing in a database; all frozen):

| Entity | Stored in | Key | Fields | Relationships |
|---|---|---|---|---|
| `RunRecord` | `evals/runs/<run_id>.json` (git ignored) | `run_id: str` | `started_at: datetime` (UTC) · `finished_at: datetime` · `dataset_ref: str` · `fingerprint: str` · `lock_state` · `steps: list[Literal["extract","verify"]]` · `item_filter: list[str] \| None` · `prompts: dict[str, str]` (step to prompt ID, chosen steps plus judge) · `models: dict[str, str]` (requested) · `settings: dict[str, object]` (the AC-14 snapshot) · `k: int \| None` · `complete: bool` · `filtered: bool` · `aborted: StepError \| None` · `tokens_in: int` · `tokens_out: int` (sums of the tokens the provider reported, across the extraction, judge, and verification results stored in `items`; failed calls with no usage count 0) · `items: list[ItemRun]` (sorted by `item_id`) · `extraction: ExtractionScores \| None` · `verification: VerificationScores \| None` (each `null` when the step wasn't chosen or no item completed it) | 1:N `ItemRun` |
| `ItemRun` | inside `RunRecord.items` | `item_id: str` | `article_id: str` · `category: str \| None` · `extraction: ExtractionResult \| None` · `judge: JudgeRecord \| None` · `matches: list[ClaimMatch]` · `extraction_error: StepError \| None` · `verification: VerificationResult \| None` · `verification_error: StepError \| None` | N:1 run · 0..1 `JudgeRecord` · 0:N `ClaimMatch` |
| `JudgeRecord` | inside `ItemRun` | (none) | `prompt_id` · `model` (snapshot) · `attempts: Literal[1, 2]` · `tokens_in` · `tokens_out` · `latency_ms` · `raw_response: str` · `answer: JudgeAnswer` | 1:1 `ItemRun` |
| `JudgeAnswer` (LLM schema) | (none) | (none) | `matches: list[JudgeMatch]`; `JudgeMatch`: `extracted_index: int` · `expected_keys: list[str]` · `trap_index: int \| None` | validated against the item (AC-5) |
| `ClaimMatch` | inside `ItemRun` | `extracted_idx: int` | `kind: Literal["expected","trap","extra"]` · `expected_keys: list[str]` · `trap_index: int \| None` · `atomic: bool \| None` · `coref_ok: bool \| None` | N:1 `ItemRun` |
| `StepError` | inside `ItemRun` / `RunRecord` | (none) | `step: Literal["extract","judge","verify"]` · `error_type: str` · `message: str` | |
| `Ratio` | inside scores | (none) | `num: int` · `den: int` · `value: float \| None` (`null` when `den == 0`) | |
| `CategoryScores` | inside `ExtractionScores` | (none) | the AC-7 ratios as `Ratio` + counts (no further nesting) | |
| `ExtractionScores` | run and baseline | (none) | the AC-7 ratios as `Ratio` + counts · `by_category: dict[AdversarialCategory, CategoryScores]` (empty for seeded) | |
| `AgreementLevel` | inside `VerificationScores` | `level: str` (`"3/3"`) | `top: int` · `k: int` · `accuracy: Ratio` | |
| `VerificationScores` | run and baseline | (none) | the AC-10 ratios as `Ratio` · `confusion: dict[Verdict, dict[Outcome, int]]` with `type Outcome = Verdict \| Literal["failed"]` · `mean_agreement: float \| None` · `by_agreement: list[AgreementLevel]` · `refuted_by_seed_kind: dict[SeedKind, Ratio]` · counts · `k` | |
| `Baseline` = `ExtractBaseline \| VerifyBaseline` (discriminated on `step`) | `evals/baselines/<dataset_ref>/<file>.json` (committed) | file name (AC-14), unique per dataset ref + step + prompt IDs + models (+ k for verify) | `dataset_ref` · `fingerprint` · `step: Literal["extract"]` or `Literal["verify"]` · `prompts: dict[str, str]` · `models: dict[str, str]` · `settings: dict[str, object]` · `k: int \| None` · `run_id` · `saved_on: date` (UTC) · `scores: ExtractionScores` (extract) or `VerificationScores` (verify) | copies one complete `RunRecord`'s scores |

`ExtractionResult` and `VerificationResult` are the existing pipeline models, embedded unchanged.

**State transitions** (one run): `planned` (AC-2 checks passed, plan printed) → `running` → `complete` | `incomplete` (some item step failed, or `--item` used) | `aborted` (`LLMRequestError`). The record is written in all three end states. Only `complete` may become a baseline.

**API surface** (Python functions and one CLI command; no HTTP):

| Function / command | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `run_eval(dataset: Dataset, *, run_id: str, started_at: datetime, steps, item_ids: Collection[str] \| None, client: LLMClient, settings: Settings) -> RunRecord` | async function | a loaded, clean `Dataset`; id and start time from the CLI | the record (not yet written) | none | never raises for an item failure; `LLMRequestError` is caught and recorded as `aborted` |
| `new_run_id(runs_dir: Path, set_name: str, now: datetime) -> str` | function | | a free `run_id` (AC-13) | | |
| `judge_item(item: Item, extraction: ExtractionResult, *, client, settings) -> JudgeRecord` | async function | item, extraction with ≥1 claim | validated record | none | `JudgeInvalid(problems)` after the retry, `LLMError` |
| `match_claims(item, extraction, answer) -> list[ClaimMatch]` | pure | | matches (AC-6) | | |
| `extraction_scores(items: Sequence[ItemRun], dataset) -> ExtractionScores` · `verification_scores(...) -> VerificationScores` | pure | completed items | scores (AC-7, AC-8, AC-10) | | |
| `write_record(record, runs_dir) -> Path` · `save_baseline(record, step, baselines_dir) -> tuple[Path, bool]` (bool = replaced) · `find_baseline(dataset_ref, fingerprint, step, baselines_dir) -> Baseline \| None` · `read_baseline(path) -> Baseline` · `deltas(run_scores, baseline_scores) -> dict[str, float \| None]` | functions | | | | `OSError`, `BaselineInvalid` |
| `factcheck evals run` | CLI | AC-1 flags | tables or JSON | needs `OPENAI_API_KEY` | exit 2 bad input (AC-2), 1 incomplete, aborted, or write failure |

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| plan | item count, call counts | `Dataset.items` (after `--item`), claim counts per item, `settings.votes_k` |
| extract | extracted claims, spans, `span_match` | `extract_claims` (spec 0002) |
| judge | expected keys, traps, article text | `Item.claims`, `Item.traps`, `Item.article_text` (spec 0005) |
| judge | prompt, model, effort, cap | `settings.prompt_id("judge")`, `settings.judge` |
| match | `kind`, `atomic`, `coref_ok` | validated `JudgeAnswer` + `ExpectedClaim.must_mention` + extracted `Claim.text` |
| scores | required vs optional | `ExpectedClaim.tier` |
| scores | category breakdown | `Item.category` |
| verify | `Claim` inputs | `ExpectedClaim` key, text, quote, gold span; `Item.article_id` |
| scores | label per claim | `ExpectedClaim.verdict` |
| scores | agreement level | `ClaimVerdict.agreement` × `VerificationResult.k` |
| scores | seed kind | `ExpectedClaim.seed.kind` |
| record | `run_id`, `started_at`, `finished_at` | UTC clock at start and end |
| record | `dataset_ref`, `fingerprint`, `lock_state` | `Dataset` |
| record | prompt IDs, requested models, `k` | `Settings` |
| record | token totals | sums of `ExtractionResult`, `JudgeRecord`, `VerificationResult` tokens |
| baseline | file name, key | AC-14 rule over `Settings` prompt IDs and models |
| baseline | `saved_on` | UTC date at save |
| compare | which baseline | `--against`, else the AC-15 selection over `baselines_dir` |
| compare | deltas | run ratio value − baseline ratio value |
| all | folders | `settings.evals.datasets_dir`, `runs_dir`, `baselines_dir` |

**Key invariants**:
- Every metric is computed in code from stored data. The LLM only answers "which labelled claim does this state"; it never produces a number.
- A judge answer is used only after it passes every AC-5 rule; it is never repaired.
- A baseline exists only for a complete run on a locked dataset with locked prompts, and it names the dataset ref, fingerprint, prompt IDs, models, and k it measured.
- Verification scores never depend on extraction output.
- The pipeline functions run unchanged; the harness adds no hooks to `pipeline/`.
- Two baselines are compared only when their fingerprints match.

**Security model**: a local CLI on a trusted developer machine, with no users, roles, or HTTP surface. The only secret is `OPENAI_API_KEY`, read through `Settings` and never written to a record. Run records hold raw provider responses and stay out of git (`.gitignore`). Baselines hold scores and IDs only. The dataset holds no personal data (spec 0005).

**Configuration required**:
- `FACTCHECK_JUDGE__MODEL`, `FACTCHECK_JUDGE__EFFORT`, `FACTCHECK_JUDGE__PROMPT`, `FACTCHECK_JUDGE__MAX_OUTPUT_TOKENS`: the judge step (defaults in AC-18). Optional.
- `FACTCHECK_EVALS__RUNS_DIR`, `FACTCHECK_EVALS__BASELINES_DIR`: where records and baselines go. Optional.
- `OPENAI_API_KEY`: already required by the paid commands.

**Critical test scenarios**:
- Happy path: a temp locked dataset of two items, a fake client scripted for extract, judge, and verify; `evals run --save-baseline` exits 0, writes one record and two baselines, and the tables show the expected ratios; verifies **AC-1**, **AC-4**, **AC-9**, **AC-13**, **AC-14**, **AC-16**, **AC-17**.
- Metric arithmetic: hand built matches covering a compound (one extracted claim, two keys), a trap hit, an extra, a duplicate, an optional match, a failing `must_mention`, and an unlocated span give the exact ratios and counts; zero extracted claims give `null` ratios; verifies **AC-6**, **AC-7**, **AC-8**.
- Verification arithmetic: scripted votes yield a known confusion matrix, `3/3` and `2/3` levels, a failed claim left out of accuracy, and a seed kind table; verifies **AC-10**.
- Bad judge: an unknown key, then a valid answer, gives `attempts = 2` and a scored item; two invalid answers fail only that item's extract step, the run is incomplete, and the exit code is 1; verifies **AC-5**, **AC-11**, **AC-17**.
- Failure case: one item's extraction raises `LLMTimeout`; its verify step still completes, extraction scores say `1 of 2`, and the record is written with `complete: false`; with `--save-baseline` no baseline is written and the refusal is printed; verifies **AC-11**, **AC-14**.
- Abort: the fake raises `LLMRequestError` on the first verify call; the record holds `aborted`, the later set is not started, and the exit code is 1; verifies **AC-12**.
- Refusals before spend: an unlocked set, an unlocked prompt with `allow_unlocked_prompts=true`, `--item` with `--save-baseline`, an unknown `--item`, a dataset problem, and a mismatched `--against` each exit 2 with **zero** fake client calls; verifies **AC-2**.
- Baseline selection: for a run on `extract@v2`, the folder holds `extract@v1`, `extract@v2` with another judge model, `extract@v3` (newer), and an `extract@v2` exact match with a different fingerprint; the run picks the `extract@v2` file with the other judge model (an exact match must share the fingerprint) and never `v3`; with that file removed it picks `v1`; deltas use a forced sign and include `n/a`; a corrupt file is skipped with a warning; `--against` with `--step all` exits 2; verifies **AC-2**, **AC-15**.
- Filtered run: `--item one-id` with every step succeeding exits 0, the footer reads `partial (filtered)`, and the compare header carries the subset note; verifies **AC-11**, **AC-15**, **AC-17**.
- Stale prompt: a locked `verify@v1.j2` edited on disk makes `evals run --step verify` exit 2 with zero calls; verifies **AC-2**.
- Retry feedback: the judge's second call carries the extra problems message; tokens of both attempts are summed in `JudgeRecord`; verifies **AC-5**.
- Plan and JSON: the plan line counts match AC-3; `--json` output parses as one array and stdout holds nothing else; verifies **AC-3**, **AC-16**.
- Settings and boundary: `FACTCHECK_JUDGE__MODEL` overrides only the judge; `ping --all-models` includes the judge's model; `factcheck.pipeline` does not import `factcheck.evals`; verifies **AC-18**, **AC-19**.
- Auth/permission: not applicable (local CLI, no users).

## Build plan

Skateboard: the first slice is already a usable whole (score verification on the real data with one command), and each later slice adds a capability without breaking it.

1. **Slice 1, verification eval.** Add `runs_dir` to `EvalsConfig`; add `evals/runs/` to `.gitignore`; `scoring.verification_scores` with `Ratio`; `harness.run_eval` for the verify step (gold claims into `Claim`, one `verify_claims` per item, item failure isolation, `LLMRequestError` abort); `store.write_record` with `run_id`; `factcheck evals run --step verify` with the AC-2 dataset, item, and config checks, the plan line, Rich tables, `--item`, `--json`, and exit codes. Offline tests. Satisfies **AC-1**, **AC-2** (not the baseline checks), **AC-3**, **AC-9**, **AC-10**, **AC-11**, **AC-12**, **AC-13**, **AC-16**, **AC-17**, **AC-19**, **AC-20**, **AC-21** (offline part).
2. **Slice 2, extraction eval.** Add `JudgeStep` and `"judge"` to `StepName`, `STEPS`, and `ping --all-models`; write `prompts/judge/v1.j2` (the matching rule from *Settled in this spec*), then `prompts lock`; `judge.py` (schema, render, call, validation, one retry); `scoring.match_claims` and `extraction_scores` with `by_category`; the extract step in `run_eval`, concurrent with verify under `--step all`; extract tables. Offline tests for every AC-5 rule and the AC-7 arithmetic. Satisfies **AC-4** to **AC-8**, **AC-11**, **AC-18**, **AC-19**, **AC-20**, **AC-21** (offline part).
3. **Slice 3, baselines and comparison.** Add `baselines_dir`; `Baseline` model, `save_baseline` (file naming, replace), `read_baseline`, `find_baseline` (selection order), `deltas`; `--save-baseline` with its before spend refusals and the after run refusal; `--against`; delta columns and the `compared` and `baselines_saved` fields in `--json`. Offline tests. Satisfies **AC-2** (baseline checks), **AC-14**, **AC-15**, **AC-16**, **AC-17**.
4. **Slice 4, live check and first baselines.** Add the `live` test; run `evals run --save-baseline` on both sets; read a sample of judge maps in the records by eye (the judge is itself unverified: see Follow-up); commit the baseline files. Satisfies **AC-21** (live part), **AC-22**.

## Consequences

**Positive**:
- One command answers "did this prompt change help", with deltas against a baseline for the exact same data.
- Paraphrased and compound claims are matched the way a person would match them, so recall and atomicity mean what they say.
- Every number is reproducible from the stored record: rescoring a record with fixed scoring code needs no API call.
- Verification is measured on fixed inputs, so `verify@v2` against `verify@v1` is a clean comparison.
- Baselines in git make every prompt change reviewable together with its scores.

**Negative / tradeoffs**:
- Extraction scores now depend on a second LLM. A judge mistake looks like an extraction mistake, and changing the judge's prompt or model makes earlier extraction baselines incomparable (they are keyed apart, so this is visible, not silent).
- The judge itself is not measured. Until a small hand checked set of judge maps exists, its error rate is unknown (Follow-up).
- A full run costs about 28 extract, up to 28 judge, and about 640 verify calls; a typo in a prompt still costs a full run unless you use `--item`.
- At about 30 refuted and 20 unverifiable labels, deltas of a few points may be noise; with no repeat runs in v1, the tool shows a delta but not whether it is significant.
- Run records grow with every run (raw responses included) and are never cleaned up automatically.

**Neutral**:
- A fourth LLM step (`judge`) joins settings, `ping`, and the prompt lock.
- New folders `evals/runs/` (ignored) and `evals/baselines/` (committed).
- The scoring functions work over plain models, so Release 3 can store the same records in Postgres without changing them.

## Follow-up

- [ ] Judge check set: hand label the correct match map for about 6 items (including both `compound` items) and add a `judge` mode that scores `judge@vN` against it, so a judge change has its own number.
- [ ] `--repeat N` with mean and min/max, once the first baselines show how much two identical runs differ (spec 0005 follow-up).
- [ ] Span agreement metric: for `expected` matches, how often the extracted span overlaps the gold span (the gold spans already exist).
- [ ] Synthesis and system metrics from BRIEF §9 (counts match, length, cost and p50/p95 latency per article) are out of scope here. Cost and latency belong with M6 observability; the token totals in each record are a start.
- [ ] Release 3: decide whether run records move into Postgres (the data model spec, #8).
- [ ] Record pruning: a `factcheck evals prune --keep N` command if `evals/runs/` grows annoying.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).
