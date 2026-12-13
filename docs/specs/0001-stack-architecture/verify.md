# Verify: Stack & architecture · spec 0001 · updated 2026-12-13

_Steps derived from spec 0001 "Scaffold: done when" (D1 to D6, in the order listed there). `/check verify` runs these; `/test` locks the durable ones._

## UI / manual

- [x] Look at `uv run factcheck ping` output → one table row: model, effort, `pass`, the snapshot the provider reports in `response.model` (as of 2026-12-13 OpenAI returns the bare alias for these models, not a dated ID), parsed `{"answer":"pong","ok":true}`, tokens in/out, latency in ms → D3
- [x] Look at the stderr log line for that call → `llm.call` event with `prompt_id`, `model`, `snapshot`, tokens, latency; JSON when piped, pretty on a terminal → D3

## Commands

- [x] `git ls-files uv.lock src/factcheck/prompts/lock.json` → both listed (committed) → D1
- [x] Fresh clone, no `OPENAI_API_KEY`: `uv sync --locked && uv run pytest` → all pass, 1 live test deselected → D2
- [x] With a real key in `.env`: `uv run factcheck ping` → exit 0, row shows `pass` → D3
- [x] `uv run factcheck ping --all-models` → one row per distinct model (gpt-6.2-sol at effort low, gpt-6-luna and gpt-6.1-terra at effort none), all `pass`, exit 0 → D4
- [x] `FACTCHECK_SYNTH__MODEL=no-such-model uv run factcheck ping --all-models` → that row `fail LLMRequestError`, the others pass, exit 1 → D4
- [x] `uv run pytest -m live` → 1 passed → D5
- [x] `docker build -t factcheck . && docker run --rm factcheck` → build succeeds, prints `factcheck --help` → D6
- [x] No key: `uv run factcheck ping` (run from a folder without `.env`) → exit 2, message names `OPENAI_API_KEY`, no request made → config validation
- [x] `FACTCHECK_VOTES_K=4 uv run factcheck ping` → exit 2, validation error names `votes_k` → config validation
- [x] Edit a character in `src/factcheck/prompts/ping/v1.j2`, then `uv run pytest tests/unit/test_prompts.py` → lock check fails; revert the edit → passes → prompt versioning

## Acceptance-criteria coverage

- D1 (git repo, `uv.lock` and `prompts/lock.json` committed) · covered by the `git ls-files` step
- D2 (`uv sync` from clean clone, offline `pytest` passes) · fresh clone step
- D3 (`ping` renders `ping@v1`, typed call, prints parsed object and metadata) · `ping` command step, both manual steps
- D4 (`ping --all-models` deduped, per step effort, pass/fail table, exit 1 on failure) · both `--all-models` steps
- D5 (`pytest -m live` runs the ping check) · live test step
- D6 (`docker build`, default command prints help) · docker step
