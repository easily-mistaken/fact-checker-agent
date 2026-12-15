# Verify: eval datasets · spec 0005 · updated 2026-12-15
_Steps derived from spec 0005 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

## Commands
- [ ] `uv run factcheck evals check` with no `OPENAI_API_KEY` set → a `seeded@v1` table (columns item, category, req, opt, sup, ref, unv, seeded, traps, plus a total row), footer `seeded@v1 · N items · M claims · labelled 2026-12-15 · unlocked`, exit 0 → AC-12, AC-2, AC-11
- [ ] In `seeded/marie-curie/labels.toml`, change one quote to text not in the article → `evals check` exits 2, stderr names `seeded/marie-curie: claim <key>: quote "…" occurs 0 times` → AC-4, AC-8
- [ ] Add `colour = "red"` to a claim → one stderr line `seeded/marie-curie: claims[<key>].colour: Extra inputs are not permitted` → AC-3, AC-8
- [ ] Break the TOML (delete an `=`) → one problem line naming `labels.toml` and the parser message, no traceback → AC-1b
- [ ] Put a `seed` on a supported claim, and a trap whose quote overlaps a claim → both problems listed together in one run → AC-5, AC-6, AC-8
- [ ] Add a stray file `seeded/notes.txt` and a folder `seeded/Bad_Name` → each reported; a `.DS_Store` is ignored → AC-1
- [ ] `uv run factcheck evals check --set adversarial` before that folder exists → exit 2, `adversarial: set folder is missing (…)`; without `--set` it is skipped → AC-1
- [ ] `FACTCHECK_EVALS__DATASETS_DIR=/nope uv run factcheck evals check` → exit 2, message names the absolute path and the env var → AC-12, AC-14
- [ ] In a temp copy: `evals lock` → `locked seeded@v1 (fingerprint xxxxxxxx)`, `lock.json` has sorted keys, two space indent, trailing newline; `evals lock` again → `nothing to lock` → AC-13, AC-10
- [ ] After locking, add a comment line to one `labels.toml` → `evals check` and `evals lock` exit 2 with `seeded@v1 changed after it was locked (items changed: <id>). Bump version…`; `lock.json` unchanged → AC-9, AC-10, AC-13
- [ ] Edit only `dataset.toml`'s description → the message reads `(dataset.toml changed)` → AC-10
- [ ] Bump `version = 2` → check shows `seeded@v2 … unlocked`, exit 0; `evals lock` adds `seeded@v2` and keeps `seeded@v1` → AC-10, AC-13
- [ ] Save an item with CRLF line endings → same `item_hash` and same spans as LF → AC-9, AC-4
- [ ] Make `lock.json` invalid JSON → `lock.json: <message>` problem, sets show `unlocked`, `evals lock` writes nothing → AC-1b, AC-10
- [ ] `uv run pytest tests/unit/test_import_boundary.py` → importing the pipeline never loads `factcheck.evals` → AC-15
- [ ] Once both sets are locked: `uv run pytest` includes the real data test, which passes with both sets `locked`, 12 seeded items in range, and 2 adversarial items per category → AC-16, AC-17, AC-18

## Value sourcing
- [ ] Item `id` is the folder name: rename a folder → the table row changes → load / item id
- [ ] `article_id` equals the pipeline's: `uv run python -c` loading `marie-curie` and comparing with `article_id_for(Path(...).read_text())`; add leading blank lines to the article → still equal, while spans shift by the added characters → load / article_id, article_text
- [ ] Every claim span: `article_text[span_start:span_end] == quote` for each claim and trap in both sets → load / spans
- [ ] `ref` follows the folder and `version`: bump the version → footer shows `@v2` → load / ref
- [ ] `lock_state` follows `lock.json`: delete the entry → `unlocked` → load / lock_state
- [ ] Table counts: hand count one item's required, optional, verdict, seed, and trap totals → they match its row; footer claim count includes optional claims → check table / footer
- [ ] Footer date equals `labelled_on` in `dataset.toml` → check footer
- [ ] Lock output shows the first 8 hex characters of the fingerprint in `lock.json` → lock

## Content (manual)
- [ ] Every `supported` claim in every item checked against Wikipedia on `labelled_on`; every `seed.original` is the true value → AC-17
- [ ] Seeded domains: 2 each of science, history, geography, arts, sports, business → AC-17
- [ ] Adversarial items are 3 to 6 sentences; `typography`, `prediction`, and one `opinion_as_fact` item reuse the `sample.md` traps in fresh text → AC-18
- [ ] `evals/datasets/README.md` covers layout, an annotated example, verdicts and tiers, `must_mention` and traps, the truth rule, density targets, drafting workflow, and the bump, edit, check, lock cycle → AC-19

## Acceptance-criteria coverage
- AC-1 layout and partial sets · AC-1b unreadable input · AC-2 dataset.toml · AC-3 schema · AC-4 quotes and spans · AC-5 claim rules · AC-6 trap overlap · AC-7 set and category rules · AC-8 collected problems · AC-9 hashes · AC-10 lock file · AC-11 API · AC-12 check · AC-13 lock · AC-14 settings · AC-15 boundary · AC-16 real data test · AC-17 seeded content · AC-18 adversarial content · AC-19 guide
