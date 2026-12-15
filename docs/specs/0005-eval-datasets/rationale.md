# 0005. Eval datasets as versioned, hand labelled article folders: rationale

Decision record for [index.md](index.md). `/develop` doesn't need this file.

## Context

Release 1 ships a working pipeline (extract, verify by k votes, synthesise), but the only way to judge it today is to read its output by eye. Release 2 is about measuring it: BRIEF §9 asks for extraction recall, precision, atomicity, coreference correctness, and span located rate, and for verification accuracy, a confusion matrix, the unverifiable rate, and accuracy by agreement level. None of these can be computed without ground truth: articles whose claims, verdicts, and non claims are known in advance.

The ground truth has to serve two steps that fail differently. Extraction fails by missing a claim, splitting one badly, extracting an opinion or a prediction, or losing who "she" is. Verification fails by getting a verdict wrong or hedging to `unverifiable`. Labels that only list verdicts can't measure extraction, and labels that only list claim text make matching extracted claims fuzzy and coreference invisible. Spec 0002 already computes spans in code from model quotes, and the matching decision belongs to #7, which needs labels rich enough to support either text or span matching.

The data will change. Labels get fixed, items get added, and prompts and models change all the time (BRIEF: "run the eval set on each change"). A score is only meaningful next to the exact data it came from, and a silently edited label makes every older baseline quietly incomparable. The project already solved the same problem for prompts with a hash lock.

The constraints are one developer labelling by hand, a small budget per eval run, no new infrastructure, and the project rules: Pydantic models, Pyright strict, typed errors, settings through `Settings`, IDs and spans computed in code, offline tests in CI.

## Options considered

### Option 1: One folder per item, TOML labels, quote anchored, hash locked

Each item is `<set>/<id>/article.md` plus `labels.toml`. Expected claims and traps point at verbatim quotes, and the loader computes spans and rejects anything ambiguous. A `dataset.toml` holds an integer version, and `lock.json` freezes each `set@vN` by content hash, like `prompts/lock.json`.

**Pros**:
- The article file is exactly the pipeline's input, so any item runs through `factcheck run` as is.
- Quote anchors give #7 exact gold spans and make coreference checkable, without hand typed offsets.
- TOML is in the standard library, allows comments, and diffs cleanly per item.
- Locking reuses a pattern the project already has and tests.

**Cons**:
- Two files per item and a lock step to learn; more ceremony than a single file.
- Exact quote matching makes article edits tedious (every quote on an edited sentence must be fixed).
- TOML arrays of tables get verbose at about 10 claims per item.

### Option 2: One JSONL file per set, versioned by git

Each line holds an article string, its claims with verdicts, and its traps. The version is whatever commit you're on.

**Pros**:
- Simplest to load (one file, one loop) and the same format as the existing fixtures.
- No lock step at all.

**Cons**:
- Articles become escaped strings, so they can't be run or read directly, and offsets are hard to check by eye.
- No comments, and a one line JSON object per article is painful to hand edit and review.
- A commit SHA changes on unrelated commits, so it can't say whether two runs used the same data; a silent label edit goes unnoticed.

### Option 3: An eval framework's dataset format

Store items in the format an eval framework expects (one sample per claim, with input, target, and metadata) and let the framework load it.

**Pros**:
- Ready made loading, and possibly scoring, from a maintained tool.
- A familiar format if you later adopt that framework for #7.

**Cons**:
- Ties the data to a #7 decision that hasn't been made yet.
- The sample per claim shapes fit verification, but not extraction against a whole article with traps, tiers, and coreference.
- Adds a dependency and its conventions to a project whose rule is a small pure core with thin edges.

## Rationale

The labels have to measure extraction, not just verification, and that drives everything else. Extraction is scored against a whole article, so the item has to be the article, not the claim. That rules out Option 3's claim per sample shape and favours keeping the article as a real file (Option 1) over an escaped string (Option 2). Anchoring each expected claim to a verbatim quote, with spans computed by the same code path the pipeline uses, gives #7 gold spans for free and follows the project rule that spans are computed in code, never typed or generated. Making exact matching strict (a quote must occur exactly once) moves label errors to labelling time, where `evals check` reports them all at once, instead of eval time, where they'd look like model errors.

The required and optional tiers, the explicit traps, `must_mention`, and the seed metadata each exist because a metric in BRIEF §9 needs them. Tiers keep granularity disagreements out of recall and precision. Traps let #7 tell "extracted an opinion" apart from "extracted a valid claim nobody labelled". `must_mention` makes coreference a deterministic check. `seed.kind` gives refuted accuracy by kind of change. Deliberately unverifiable claims give the confusion matrix its third class, so the unverifiable rate measures correct hedging as well as false hedging.

Versioning mirrors the prompt lock because the failure it prevents is the same: a frozen artifact edited in place makes old numbers lie. An integer version alone relies on remembering to bump it, and a commit SHA moves for unrelated reasons. A content hash checked in CI turns forgetting into a failing build. Exit code 2 for every dataset problem follows `AGENTS.md` (2 is bad input), even though `prompts lock` exits 1; dataset problems are input problems, not run failures.

**Decisions made while writing** (picks, with the runner up):
- **Code home is `src/factcheck/evals/datasets.py`**, a sibling subpackage per the layout rule; the label types stay out of `models.py`, which holds pipeline domain types. Runner up: `models.py`, which would mix eval only types into the pipeline's imports.
- **Settings group `evals.datasets_dir`** (`FACTCHECK_EVALS__DATASETS_DIR`), so #7 can add its own fields to the same group. Runner up: a CLI `--root` flag only, which breaks the rule that settings go through `Settings`.
- **Hashes reuse `prompts.registry.file_hash`** (LF normalized), so a Windows checkout gives the same hashes. Runner up: raw bytes, which would make the lock fail on CRLF checkouts.
- **Problems are collected, not raised one by one**, because a labelling session typically produces several mistakes at once. Runner up: fail fast, which costs one check run per mistake.
- **Category rules per adversarial item** (AC-7) are checked in code so a mislabelled category is caught. Runner up: categories as free tags, which lets a `compound` item with no split claims count as coverage.
- **Article must be NFC and pass `validate_article`**, so every item is a valid pipeline input and exact quote matching isn't confused by decomposed accents. Runner up: normalize on load, which would make spans index into text that differs from the file.
- **Content targets are asserted only in the real data test**, not the loader, so a set can be labelled item by item without the loader failing on an incomplete set. Runner up: loader minimums, which block the first slice.
- **No CC BY-SA attribution**: prose is LLM drafted and only checked against Wikipedia, not copied, and facts themselves aren't copyrighted. Runner up: adapting real Wikipedia text, which needs attribution and risks memorised wording.
