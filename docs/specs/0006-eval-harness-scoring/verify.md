# Verify: Eval harness & scoring · spec 0006 · updated 2026-12-16
_Steps derived from spec 0006 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

Paid steps are marked **(paid)**. Use `--item` to keep them cheap. Offline steps use a temp datasets folder (`FACTCHECK_EVALS__DATASETS_DIR`) and no API key.

## Commands

### Checks before any spend (exit 2, no LLM call)
- [ ] `factcheck evals run --item nope` → exit 2, `--item nope: not in the chosen sets` on stderr, no plan line → AC-2
- [ ] Break one label in a temp set, then `factcheck evals run` → exit 2, the problem printed as in `evals check` → AC-2
- [ ] `OPENAI_API_KEY= factcheck evals run --step verify` with no key in `.env` → exit 2, key message → AC-2
- [ ] Copy the prompts to a temp folder, edit a locked `verify@v1.j2`, point the registry at it → `evals run --step verify` exits 2 with `locked file changed` → AC-2
- [ ] `factcheck evals run --against x.json` (step `all`) → exit 2, `--against needs exactly one set and one step` → AC-2
- [ ] `--against` a baseline whose `fingerprint`, `step`, or `dataset_ref` differs from the run → exit 2 naming the field → AC-2
- [ ] `factcheck evals run --save-baseline --item marie-curie` → exit 2, `drop --item` → AC-2
- [ ] On an unlocked temp set, `--save-baseline` → exit 2, `run factcheck evals lock` → AC-2
- [ ] With `FACTCHECK_ALLOW_UNLOCKED_PROMPTS=true` and a prompt missing from `prompts/lock.json`, `--save-baseline` → still exit 2 → AC-2

### Plan line and runs
- [ ] `factcheck evals run --set seeded` (paid) → stderr starts `seeded@v1 · 12 items · up to 426 calls before retries (12 extract, 12 judge, 402 verify at k=3)` → AC-1, AC-3
- [ ] `factcheck evals run` (paid) → seeded runs first, then adversarial, one record each in `evals/runs/` → AC-1, AC-3, AC-13
- [ ] `factcheck evals run --step verify --item marie-curie` (paid) → only verify calls; footer `partial (filtered)`; exit 0 → AC-1, AC-11, AC-17
- [ ] `--step extract` (paid) → no `verify@v1` call; record has `verification: null`, `k: null` → AC-1, AC-4
- [ ] `--json` (paid) → stdout parses as one JSON array with `run_id, record_path, complete, filtered, aborted, extraction, verification, compared, baselines_saved`; plan line still on stderr → AC-16

### Scores (check a record by hand)
- [ ] In a record, each extract item has one `matches` entry per extracted claim; `kind`, `atomic`, `coref_ok` follow AC-6 → AC-4, AC-6
- [ ] Recompute `recall`, `precision`, `trap_rate`, `atomicity`, `coreference`, `span_located_rate` from the record's items by hand → they match `extraction` → AC-7
- [ ] adversarial record → `extraction.by_category` has one entry per category; seeded record → empty → AC-8
- [ ] Verify step claims carry the label `key` as `claim_id`, the gold span, `span_match: exact` → AC-9
- [ ] Recompute `accuracy`, `confusion`, `by_agreement`, `refuted_by_seed_kind` from the record → they match `verification` → AC-10

### Failures, abort, exit codes (offline, fake client)
- [ ] One item's extraction raises `LLMTimeout` → its verify step still completes, `items 1 of 2`, `complete: false`, exit 1 → AC-11, AC-17
- [ ] The judge returns an unknown key twice → that item's extract step fails with `JudgeInvalid` listing the problem, `attempts` stops at 2 → AC-5, AC-11
- [ ] An `LLMRequestError` on a verify call → `aborted: {step: verify, ...}` in the record, the later set never starts, exit 1 → AC-12, AC-17
- [ ] A file where `evals/runs` should be → `Cannot write the run record`, footer says `(not written)`, exit 1 → AC-13, AC-17

### Baselines and comparison
- [ ] `factcheck evals run --save-baseline` (paid) → four files under `evals/baselines/<ref>/` with the AC-14 names; JSON has sorted keys, two space indent, trailing newline → AC-14, AC-22
- [ ] Run again with `--save-baseline` (paid) → `compared with <file>` line, a `delta` column with forced signs (`+0.00`), `replaced baseline` → AC-14, AC-15, AC-16
- [ ] Run with one item failing and `--save-baseline` → `not saved as a baseline: run incomplete (1 item step failed)`, no file written, exit 1 → AC-14, AC-17
- [ ] A baseline for `extract@v3` beside a run on `extract@v2` is never picked; an exact name with another fingerprint is skipped → AC-15
- [ ] A corrupt `verify__broken.json` in the folder → `warning: skipped ...` on stderr, the run goes on → AC-15
- [ ] `FACTCHECK_VOTES_K=5` against a k=3 baseline → `note: k differs (baseline 3, run 5)`; a changed effort → `note: settings differ (...)` → AC-15

### Settings, layout, logs
- [ ] `FACTCHECK_JUDGE__MODEL=x` changes only the judge; `factcheck ping --all-models` lists the judge's model → AC-18
- [ ] `prompts/judge/v1.j2` is in `prompts/lock.json`; `evals/runs/` is in `.gitignore` → AC-13, AC-18
- [ ] `uv run pytest tests/unit/test_import_boundary.py` → evals adds no `typer`/`rich` import; pipeline never imports evals → AC-19
- [ ] `FACTCHECK_LOG_FORMAT=json` run (paid, one item) → `evals.run_started`, `evals.run_finished` with `run_id`; `evals.judge_retry` and `evals.item_step_failed` when they happen → AC-20
- [ ] `uv run pytest` offline suite green; `uv run pytest -m live tests/live/test_evals_live.py` (paid) green → AC-21

## Value sourcing (one step per source)
- [ ] Plan counts: change `FACTCHECK_VOTES_K` to 5 → verify calls = labelled claims × 5 → plan
- [ ] Extracted claims and spans come from `extract_claims` unchanged: a record's `extraction` matches `factcheck extract <article.md> --json` in shape → extract
- [ ] Judge inputs: the prompt (in a test or a log) holds `key: text` lines and `T<i>:` traps only, never verdicts, tiers, seeds, or `must_mention` → judge
- [ ] Judge prompt and model come from `settings.judge`: set `FACTCHECK_JUDGE__PROMPT=v2` with no `v2` file → exit 2 before any call → judge
- [ ] `coref_ok` depends on `must_mention` and the extracted text: a pronoun chain item with a claim lacking the name → `coref_ok: false` → match
- [ ] Required vs optional from `tier`: an optional key matched raises `optional_keys_matched`, never `recall` → scores
- [ ] Category from `Item.category`: adversarial only → scores
- [ ] Verify `Claim` inputs from the labels: `claim_id` = key, gold span → verify
- [ ] Label per claim from `ExpectedClaim.verdict`: flip a verdict in a temp set → the confusion row moves → scores
- [ ] Agreement level from `agreement × k`: with k=5, levels read `5/5`, `4/5`, `3/5` → scores
- [ ] Seed kind from `seed.kind` → `refuted_by_seed_kind` keys are only kinds present → scores
- [ ] `run_id`, `started_at`, `finished_at` are UTC: run in a non UTC `TZ` → run id still ends in `Z` time → record
- [ ] `dataset_ref`, `fingerprint`, `lock_state` from the `Dataset` → equal `evals check` output and `lock.json` → record
- [ ] Prompt IDs, requested models, `k` from `Settings` (not provider snapshots) → record and baseline file names
- [ ] Token totals = sums over extraction, judge, verification in the record's items → record
- [ ] Baseline file name from the AC-14 rule: a model with `/` or `:` becomes `-` → baseline
- [ ] `saved_on` is the UTC date at save → baseline
- [ ] Compare picks `--against`, else the AC-15 order → compare
- [ ] Deltas = run value − baseline value per top level ratio → compare
- [ ] Folders from `settings.evals.datasets_dir`, `runs_dir`, `baselines_dir`: set each env var to a temp path → files land there → all

## Acceptance-criteria coverage
- AC-1: plan and runs · AC-2: checks before any spend · AC-3: plan line · AC-4: extract step, scores by hand · AC-5: judge failure · AC-6: matches by hand · AC-7: extraction recompute · AC-8: by category · AC-9: gold claims · AC-10: verification recompute · AC-11: failures · AC-12: abort · AC-13: record, write failure, gitignore · AC-14: baselines · AC-15: comparison · AC-16: tables and JSON · AC-17: exit codes · AC-18: settings · AC-19: boundary test · AC-20: logs · AC-21: offline and live tests · AC-22: first baselines committed
