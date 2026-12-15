# 0005. Eval datasets as versioned, hand labelled article folders

**Date**: 2026-12-15
**Status**: In Progress

## Summary

This spec designs the two hand labelled datasets the eval harness (#7) scores against: a **seeded** set of 12 Wikipedia style paragraphs with facts deliberately changed, and an **adversarial** set of 16 short paragraphs built around known extraction traps. Each item is a folder holding the article (`article.md`, exactly what the pipeline eats) and its labels (`labels.toml`): the expected claims with verdicts, the verbatim quote each one comes from, and the text that must not become a claim. A loader checks every label against the article (quotes must appear exactly once, and spans are computed in code). Like prompts, a dataset version is frozen once locked, so a baseline score always names the exact data it was measured on.

## Requirements

**User stories**:
- As the developer, I want labelled articles with known true, false, and unknowable claims, so I can measure extraction and verification instead of judging output by eye.
- As the developer labelling data, I want `factcheck evals check` to tell me at once when a quote doesn't match the article or a label breaks a rule, so mistakes never reach a paid eval run.
- As the eval harness (#7), I want each expected claim to carry a stable key, a code computed span, a verdict, and a tier, so I can match extracted claims and compare results per claim across runs.
- As the developer comparing prompt versions, I want every score tied to `seeded@v1` plus a content hash, so two numbers are only compared when they came from the same data.

**Acceptance criteria**:

*Layout and schema*

- **AC-1**: Datasets live under `settings.evals.datasets_dir` (default `evals/datasets`, relative to the working directory). Each set is a subfolder named `seeded` or `adversarial` holding a `dataset.toml` and one subfolder per item. Every item folder holds exactly `article.md` and `labels.toml`. The item ID is the folder name and must match `^[a-z0-9]+(-[a-z0-9]+)*$`. Items load in sorted ID order. Any other file or folder inside `datasets_dir` (besides the two set folders, `lock.json`, and `README.md`), a set folder, or an item folder is a problem, except names starting with `.` (ignored). **A set folder that is missing is a problem only when** `--set` names that set, or `lock.json` holds an entry for that set name (any version). Otherwise the set is simply not there yet and is skipped, so `seeded` can be checked and locked before `adversarial` exists.
- **AC-1b**: Reading never crashes the loader. A file that isn't valid UTF-8, malformed TOML (`tomllib.TOMLDecodeError`), an article rejected by `validate_article` (`ArticleInputError`), or a `lock.json` that isn't valid JSON of the AC-10 shape each becomes one problem line naming the file and the underlying message, for example `seeded/curie-nobel: labels.toml: Expected '=' after a key in a key/value pair (at line 4, column 7)` or `seeded/curie-nobel: article.md: <ArticleInputError message>`. A bad `lock.json` is reported as `lock.json: <message>`, and no set counts as locked while it is bad.
- **AC-2**: `dataset.toml` holds exactly these keys: `version` (a TOML integer ≥ 1, strict: no bool, float, or string), `description` (non empty str), and `labelled_on` (a TOML local date, the day the facts were last checked against Wikipedia; a string or a datetime with a time is a problem). The set name comes from the folder, never from a key. The set's reference is `<name>@v<version>`, for example `seeded@v1`.
- **AC-3**: `labels.toml` holds these keys: `category` (adversarial only, one of `opinion_as_fact`, `tautology`, `pronoun_chain`, `compound`, `false_conclusion`, `prediction`, `repeated_name`, `typography`), `notes` (optional str), a `[[claims]]` array, and an optional `[[must_not_extract]]` array. Each claim holds `key`, `text`, `quote`, `verdict` (`supported` | `refuted` | `unverifiable`, the domain `Verdict`), `tier` (`required` | `optional`, default `required`), `must_mention` (list of str, default empty), and an optional `[claims.seed]` table with `original` (str) and `kind` (`date` | `number` | `name` | `place`). Each trap holds `quote` and `kind` (`opinion` | `prediction` | `tautology` | `other`). Unknown keys anywhere are a problem (Pydantic `extra="forbid"`), so a misspelt key never silently drops a label.

*Label rules (checked by the loader)*

- **AC-4**: `article_text` is `normalize_line_endings(article.md)` (from `pipeline/extract.py`, the same text extraction spans index into), **never stripped**: a trailing newline stays, so offsets match the pipeline's. `article_id` is `article_id_for(article_text)`, which strips internally, so it equals the pipeline's ID. The text must pass `validate_article(text, max_chars=settings.extract.max_article_chars)` and be in Unicode NFC (`unicodedata.is_normalized("NFC", text)`). Every claim `quote` and trap `quote` must be non empty, have no leading or trailing whitespace, and occur **exactly once** in the article text: plain substring match, no normalization, no fuzzy matching, no word boundary rule, counting **overlapping** occurrences (search again from `start + 1`). The loader computes `span_start` and `span_end` (half open) from that one occurrence. These gold spans are plain substring spans; they need not equal what `spans.locate_span` would return for a model's quote (#7 decides how to compare them). Zero or two or more occurrences is a problem that names the quote (truncated to 60 characters) and the count.
- **AC-5**: Claim rules within one item: `key` matches `^[a-z0-9]+(-[a-z0-9]+)*$` and is unique; `text` is stored stripped and must be non empty; no two claims in one item have the same stripped `text`; several claims may share one `quote` (a compound sentence split into atomic claims); each `must_mention` string is non empty, unique within its list, and is a case sensitive substring of the claim `text` and of the article text but **not** of the claim's own `quote` (otherwise the coreference check proves nothing); `seed` is allowed only when `verdict = "refuted"` and `tier = "required"`; at least one claim has `tier = "required"`.
- **AC-6**: Trap rules within one item: a trap's span must not overlap any claim's span or any other trap's span (a passage is never labelled both "a claim" and "not a claim"). Spans are half open, so spans that only touch (`end == start`) do not overlap.
- **AC-7**: Rules per set. A **seeded** item has no `category`, at least one required claim with a `seed`, and at least one required claim with `verdict = "unverifiable"`. An **adversarial** item must have a `category`, at least two required claims, and satisfy its category's rule:

  | Category | The item must contain |
  |---|---|
  | `opinion_as_fact` | ≥1 trap of kind `opinion` |
  | `tautology` | ≥1 trap of kind `tautology` |
  | `prediction` | ≥1 trap of kind `prediction` |
  | `pronoun_chain` | ≥1 claim with a non empty `must_mention` |
  | `repeated_name` | ≥1 claim with a non empty `must_mention` |
  | `compound` | ≥1 `quote` shared by two or more claims |
  | `false_conclusion` | ≥1 required `supported` claim and ≥1 required `refuted` claim |
  | `typography` | ≥1 claim `quote` containing a character outside ASCII (curly quote, dash, accented letter) |

  A `category` on a seeded item is one problem (`category is only for adversarial items`); an unknown category value is the Pydantic problem from AC-8. `pronoun_chain` and `repeated_name` share the same code check; the difference between them is the labelling guide's job.

- **AC-8**: The loader collects **every** problem in a set before failing, never stopping at the first. Each problem is one line, `<set>/<item>: <message>` (or `<set>: <message>` for set level ones), naming the claim key or trap quote it concerns. A Pydantic `ValidationError` becomes one line per error, formatted `<set>/<item>: <loc>: <msg>`, where `loc` puts the claim key in place of the list index when that claim's `key` is valid (`claims[born-year].verdict`) and the index otherwise (`claims[3].key`); traps use the index (`must_not_extract[0].kind`). `load_dataset` raises `DatasetInvalid(problems: list[str])` when any exist. `DatasetInvalid` and `DatasetLockMismatch` both subclass `DatasetError` and are exported; `DatasetLockMismatch` is raised by no code in this spec, it exists for #7.

*Versioning and lock*

- **AC-9**: `item_hash` = sha256 hex of the UTF-8 bytes of `file_hash(article.md) + "\n" + file_hash(labels.toml)`, where `file_hash` is the existing LF normalizing hash in `prompts/registry.py`. The set `fingerprint` = sha256 hex of the UTF-8 bytes of `file_hash(dataset.toml) + "\n"` followed by one `"<item_id> <item_hash>\n"` line per item in sorted ID order. Hashes are the same on every OS (line endings are normalized first). Any other edit, including a comment or whitespace in `labels.toml`, changes the hash; that is intended.
- **AC-10**: The lock file is `<datasets_dir>/lock.json`: `{"<name>@v<N>": {"fingerprint": "<hex>", "items": {"<item_id>": "<item_hash>", ...}}, ...}`, keys sorted, two space indent, trailing newline. A set whose on disk reference has a lock entry is **locked**: if any item was added, removed, or its hash changed, or the fingerprint differs, that is a lock problem: `seeded@v1 changed after it was locked (items changed: x, y; added: z; removed: w). Bump version in dataset.toml instead of editing a locked version.` When only `dataset.toml` changed, the parenthesis reads `(dataset.toml changed)`; when both changed, it lists both. The lock check runs only on a set that loaded with no problems (a set with load problems reports those only). A set with no entry for its reference is **unlocked**, which is not a problem. Entries for older versions stay in the file as history and are not checked against disk; a deleted set folder is still caught by AC-1 (its name is in the lock).
- **AC-11**: The loaded `Dataset` exposes `name`, `ref` (`seeded@v1`), `version`, `description`, `labelled_on`, `fingerprint`, `lock_state` (`locked` | `unlocked`), and `items` (a tuple). Each `Item` exposes `id`, `path` (its folder), `category`, `notes`, `article_text`, `article_id` (from `article_id_for`, the same ID the pipeline assigns), `item_hash`, `claims`, and `traps` (tuples, in file order). All models are frozen. Each claim and trap carries its computed span. #7 consumes this API and never parses the files itself.

*CLI*

- **AC-12**: `factcheck evals check [--set seeded|adversarial]` loads the chosen sets (by default every set present, per AC-1) in the order `seeded`, `adversarial`, and checks their locks. For each set that loaded clean it prints a Rich table to stdout with columns `item`, `category` (`-` for seeded), `req`, `opt`, `sup`, `ref`, `unv` (verdict counts over both tiers), `seeded`, `traps`, a final `total` row, and a footer line `seeded@v1 · 12 items · 118 claims · labelled 2026-12-20 · locked` (or `unlocked`; claims counts both tiers). Then it prints every problem (from any set, or `lock.json`) to stderr, one per line. Exit 0 with no problems, else 2. A missing `datasets_dir` is a problem whose message names the resolved absolute path and `FACTCHECK_EVALS__DATASETS_DIR`. With no set present at all it prints `no datasets found in <path>` and exits 2. It makes no LLM call and needs no `OPENAI_API_KEY`.
- **AC-13**: `factcheck evals lock [--set seeded|adversarial]` runs the same checks on the same sets first, including lock problems on sets already locked. If any checked set has a problem it prints them all, writes nothing, and exits 2. Otherwise it adds an entry for each unlocked set, never rewriting an existing entry, prints `locked seeded@v1 (fingerprint 1a2b3c4d)` per added set in set order (first 8 hex characters) or `nothing to lock`, and exits 0. It writes `lock.json` the same way `PromptRegistry.lock_new` does (a plain rewrite, not atomic). A write failure (`OSError`) prints the error and exits 1.

*Settings, boundary, and CI*

- **AC-14**: `Settings` gains a nested `evals: EvalsConfig` group with `datasets_dir: Path = Path("evals/datasets")`, set by `FACTCHECK_EVALS__DATASETS_DIR`. #7 adds its own fields to this group.
- **AC-15**: Code lives in a new sibling subpackage `src/factcheck/evals/` (`__init__.py`, `datasets.py`: models, loader, hashing, lock). The commands live in `cli.py` as `evals_app = typer.Typer(...)` added with `app.add_typer(evals_app, name="evals")`, mirroring `prompts_app`; `datasets.py` never imports `typer` and maps nothing to exit codes. `factcheck.pipeline` never imports `factcheck.evals`: the import boundary test also asserts `"factcheck.evals" not in sys.modules` after importing the pipeline modules. `evals/` may import `pipeline.extract` helpers, `prompts.registry.file_hash`, `models`, and `config`. No new dependency: TOML is read with stdlib `tomllib`.
- **AC-16**: One offline unit test loads the **real** `evals/datasets` (path resolved from the test file, not the working directory) with both sets and asserts zero problems and both sets `locked`. It runs in the default `uv run pytest`, so CI fails on a broken label or an unlocked edit.

*Content*

- **AC-17**: `seeded@v1` holds 12 items, 2 each from science, history, geography, arts, sports, and business, on well known topics whose facts are stable over time (no office holders, records, populations, or prices). Each item has 8 to 12 required claims, of which 2 or 3 are seeded (`date`, `number`, `name`, or `place` changes, with the true value in `original`) and 1 or 2 are unverifiable (invented private or obscure details about clearly fictional people). Every non seeded, non unverifiable claim is checked against Wikipedia on `labelled_on`. The CI test asserts the item count and the per item ranges, counting **required claims only** (8 to 12 required, 2 or 3 required with a `seed`, 1 or 2 required `unverifiable`). Optional claims are extra. The domain spread is a labelling guide rule, not checked in code.
- **AC-18**: `adversarial@v1` holds 16 items, 2 per category, each 3 to 6 sentences: the trap plus ordinary checkable claims. The CI test asserts 2 items per category; the sentence count and the reuse below are labelling guide rules, not checked in code. The `typography` and `prediction` items, and one `opinion_as_fact` item, reuse the traps from `tests/fixtures/articles/sample.md` (curly quotes, a prediction, an opinion stated as fact) in fresh text, as spec 0002 asked.
- **AC-19**: `evals/datasets/README.md` is the labelling guide: the folder layout, one annotated `labels.toml` example, the meaning of each verdict and tier, when to use `must_mention` and traps, the truth rule (stable facts, checked on `labelled_on`), the density targets in AC-17, the drafting workflow (an LLM drafts, you check every fact and make the seeded changes by hand), and the bump, edit, check, lock cycle.

## Decision

**Chosen option**: Option 1: One folder per item (`article.md` + `labels.toml`), quote anchored labels, hash locked versions.

Each item is a runnable article plus TOML labels whose claims and traps point at verbatim quotes. A loader in `factcheck.evals` validates every label and computes spans in code, and `lock.json` freezes each `set@vN` by content hash, mirroring the prompt lock.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for the label models (`extra="forbid"`, validators per item and per set)

## Feature design

**Data model sketch** (pure Pydantic in `src/factcheck/evals/datasets.py`, read from files, nothing persisted beyond `lock.json`; all models frozen):

| Entity | Source | Key | Fields | Relationships |
|---|---|---|---|---|
| `Dataset` | `<set>/dataset.toml` | `name`: `Literal["seeded", "adversarial"]` (folder name) | `version: PositiveInt` · `description: str` · `labelled_on: date` · computed: `ref`, `fingerprint`, `lock_state` | 1:N `Item` |
| `Item` | `<set>/<id>/` | `id: str` (folder name, slug) | `category: AdversarialCategory \| None` · `notes: str \| None` · `article_text: str` · computed: `article_id`, `item_hash` | N:1 `Dataset`; 1:N `ExpectedClaim`; 0:N `Trap` |
| `ExpectedClaim` | `[[claims]]` | `key: str` (unique per item) | `text: str` · `quote: str` · `verdict: Verdict` · `tier: Literal["required", "optional"] = "required"` · `must_mention: list[str] = []` · `seed: Seed \| None` · computed: `span_start: int`, `span_end: int` | N:1 `Item`; 0..1 `Seed` |
| `Seed` | `[claims.seed]` | (inside its claim) | `original: str` · `kind: Literal["date", "number", "name", "place"]` | 1:1 `ExpectedClaim` |
| `Trap` | `[[must_not_extract]]` | `quote` (unique per item) | `kind: Literal["opinion", "prediction", "tautology", "other"]` · computed: `span_start`, `span_end` | N:1 `Item` |

The file models (what TOML holds) and the loaded models (with computed spans and hashes) are one model each: computed fields are set by the loader through `model_validate` with a context, or by building the loaded model from the parsed file model. The builder picks whichever keeps Pyright strict clean; there are no duplicate DTOs either way.

Example `labels.toml` for a seeded item (partial: a real item also needs its unverifiable claim, per AC-7):

```toml
notes = "history; Curie facts checked 2026-12-20"

[[claims]]
key = "born-warsaw"
text = "Marie Curie was born in Warsaw."
quote = "Marie Curie was born in Warsaw in 1869"
verdict = "supported"

[[claims]]
key = "born-year"
text = "Marie Curie was born in 1869."
quote = "Marie Curie was born in Warsaw in 1869"
verdict = "refuted"
seed = { original = "1867", kind = "date" }

[[claims]]
key = "moved-paris"
text = "Marie Curie moved to Paris in 1891."
quote = "She moved to Paris in 1891"
verdict = "supported"
must_mention = ["Curie"]

[[must_not_extract]]
quote = "Curie is easily the most inspiring scientist who ever lived."
kind = "opinion"
```

**State transitions**: a dataset version: `unlocked` (editable) → `evals lock` → `locked` (frozen). To change a locked set: bump `version` in `dataset.toml` (the new reference is `unlocked`), edit, `evals check`, `evals lock`. A locked set whose files changed is a lock problem, not a state.

**API surface** (Python functions and CLI commands; no HTTP):

| Function / command | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `load_dataset(root: Path, name: DatasetName) -> Dataset` | function | datasets dir, set name | validated `Dataset` with spans, hashes, `lock_state` | none (local files) | `DatasetInvalid(problems)` |
| `check_datasets(root: Path, names: Sequence[DatasetName] \| None = None) -> tuple[list[Dataset], list[str]]` | function | datasets dir, sets (`None` = every present set, per AC-1) | the sets that loaded clean, every problem incl. lock and `lock.json` problems | none | none raised; problems returned |
| `lock_new(root: Path, names: Sequence[DatasetName] \| None = None) -> list[tuple[str, str]]` | function | datasets dir, sets | `(ref, fingerprint)` per added entry | none | `DatasetInvalid` with load and lock problems combined (nothing written); `OSError` on write |
| `factcheck evals check [--set NAME]` | CLI | optional set | tables + footers | none | exit 2 on any problem |
| `factcheck evals lock [--set NAME]` | CLI | optional set | `locked <ref> (fingerprint <8 hex>)` or `nothing to lock` | none | exit 2 on any problem, nothing written; exit 1 on write failure |

`DatasetLockMismatch` is raised by a caller that needs a locked set (#7 refusing to save a baseline on a changed set); `check_datasets` reports the same condition as a problem line.

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| load | item `id` | folder name |
| load | `article_text` | `normalize_line_endings(article.md)` |
| load | `article_id` | `article_id_for(article_text)` (pipeline helper, so it equals the pipeline's ID) |
| load | claim and trap `span_start` / `span_end` | the single exact occurrence of `quote` in `article_text` |
| load | `ref` | set folder name + `version` from `dataset.toml` |
| load | `item_hash`, `fingerprint` | AC-9 formula over `file_hash` of the files |
| load | `lock_state` | presence of `ref` in `lock.json` |
| check | lock problems | `lock.json` entry vs computed hashes |
| check table | required / optional / verdict / seeded / trap counts | derived from each item's claims and traps |
| check footer | `labelled 2026-12-20` | `labelled_on` in `dataset.toml` |
| check footer | claim count | sum of all claims (both tiers) |
| lock | fingerprint shown | first 8 hex characters of the computed fingerprint |
| all | datasets dir | `settings.evals.datasets_dir` |
| #7 (later) | verification inputs | each `ExpectedClaim.text` with its `verdict` (the claim list doubles as a verify only set) |

**Key invariants**:
- Every span in a loaded dataset comes from code, never from a hand typed offset, and indexes into the same text the pipeline's spans use.
- A locked `set@vN` names exactly one byte for byte content (after LF normalization); any edit forces a new version.
- A passage is never both an expected claim and a trap.
- A seeded change is always a required, refuted claim that records the true value.
- The loader never calls an LLM, reads no env vars directly, and never writes files (`lock_new` writes only `lock.json`).

**Security model**: local files on a trusted developer machine; no network, no secrets. Unverifiable claims use clearly fictional people, so the data holds no personal information about real private individuals (a labelling guide rule). Wikipedia derived facts are facts, not copied text: the LLM drafted prose is checked against Wikipedia, not pasted from it, so no CC BY-SA attribution is needed.

**Configuration required**:
- `FACTCHECK_EVALS__DATASETS_DIR`: where the datasets live (default `evals/datasets`). Optional.

**Critical test scenarios**:
- Happy path: a temp dataset with one valid seeded item loads; spans equal `article_text.index(quote)` and its length; `article_id` equals `article_id_for(article)`; verifies **AC-1**, **AC-4**, **AC-11**.
- Failure case: an item with a quote that occurs twice, a quote missing, an unknown key, a seed on a supported claim, and a trap overlapping a claim yields all five problems in one `DatasetInvalid`, each naming its item and key; verifies **AC-3** to **AC-8**.
- Lock: lock a temp set, edit one character of a `labels.toml`, and `evals check` exits 2 naming the changed item; bump the version and it loads as `unlocked` with exit 0; `evals lock` then adds the v2 entry and keeps the v1 entry; verifies **AC-9**, **AC-10**, **AC-12**, **AC-13**.
- CRLF and edges: the same item saved with CRLF line endings has the same `item_hash` and the same spans; an `article.md` with leading blank lines and a trailing newline keeps unstripped offsets while `article_id` matches the pipeline's; a quote occurring twice with overlap (`"aa"` in `"aaa"`) is ambiguous; verifies **AC-4**, **AC-9**.
- Unreadable input: malformed TOML, a non UTF-8 article, and a bad `lock.json` each give a problem line and exit 2, never a traceback; verifies **AC-1b**.
- Partial sets: with only `seeded/` present and nothing in the lock for `adversarial`, `evals check` and `evals lock` succeed; after `adversarial@v1` is locked, deleting its folder is a problem; verifies **AC-1**, **AC-13**.
- Category rule: an adversarial `compound` item with no shared quote is a problem; verifies **AC-7**.
- Real data: the real datasets load clean and locked, with the content targets met; verifies **AC-16** to **AC-18**.
- Boundary: importing `factcheck.pipeline` does not load `factcheck.evals`; verifies **AC-15**.
- Auth/permission: not applicable (local CLI, no users).

## Build plan

Skateboard: the first slice is a usable whole (you can label one article and have it checked), then each slice grows it.

1. **Slice 1, one checked item.** Add `EvalsConfig` to `Settings`; create `src/factcheck/evals/datasets.py` with the models, `DatasetError` hierarchy, and `load_dataset` for the rules shared by both sets plus the seeded rules; add `factcheck evals check` (the footer shows `unlocked` until slice 3 adds the lock); write one real seeded item and its `dataset.toml` (`version = 1`); unit tests with temp datasets for every rule. Satisfies **AC-1**, **AC-1b**, **AC-2** to **AC-5**, **AC-7** (seeded part), **AC-8**, **AC-11**, **AC-12**, **AC-14**, **AC-15**.
2. **Slice 2, traps and adversarial rules.** Trap parsing and overlap rule, adversarial category rules, the `check` table columns for traps and categories; unit tests per category rule. Satisfies **AC-6**, **AC-7**.
3. **Slice 3, versioning.** `item_hash`, `fingerprint`, `lock.json` read and write (a bad `lock.json` is a problem), lock problems in `check`, `factcheck evals lock [--set]`; extend the import boundary test; unit tests for lock, bump, deleted locked set, and CRLF. Satisfies **AC-1**, **AC-1b**, **AC-9**, **AC-10**, **AC-13**, **AC-15**.
4. **Slice 4, labelling guide.** Write `evals/datasets/README.md`. Satisfies **AC-19**.
5. **Slice 5, seeded content.** Draft, fact check, and label the remaining 11 seeded items; `evals check` clean; `evals lock` → `seeded@v1`. Satisfies **AC-17**.
6. **Slice 6, adversarial content.** Label 16 adversarial items (2 per category); `evals lock` → `adversarial@v1`. Satisfies **AC-18**.
7. **Slice 7, CI guard.** The real data test with the content target assertions, added last (only now do both sets exist and are locked). Satisfies **AC-16** to **AC-18**.

## Consequences

**Positive**:
- Any item can be fed straight to `factcheck run`, so a bad score can be reproduced and read by eye.
- Labelling mistakes (a quote that doesn't match, a contradictory label) fail in milliseconds, offline, before money is spent.
- Gold spans index into the same text as pipeline spans, so #7 can match by span overlap as well as by text.
- Baselines in #7 are comparable by construction: same `set@vN` and fingerprint, same data.
- The expected claims double as a verify only set, so #7 can measure verification without extraction errors leaking in.

**Negative / tradeoffs**:
- About 28 items and roughly 160 labels are a few hours of careful hand work, and one labeller means no second opinion on borderline calls (the optional tier softens this, it doesn't remove it).
- About 30 refuted claims and 20 unverifiable ones give wide error bars; a 5 point accuracy change between prompt versions may be noise. Growing the set is a version bump, not a redesign.
- Paragraphs drafted by an LLM may read as unusually "clean" text to a model of the same family, so scores may run higher than on real articles.
- Exact quote matching is strict: editing a sentence in `article.md` means fixing every quote on it, by design.
- Fixing a typo in a locked set needs a version bump, which makes earlier baselines incomparable with the new version.

**Neutral**:
- A new top level `evals/` folder; #7 will likely keep its baselines next to the datasets.
- The existing `tests/fixtures/articles/sample.md` and `verify_sample.json` stay as unit and live test fixtures; they are not eval data.

## Follow-up

- [ ] #7 (eval harness): consume `load_dataset`, refuse to save a baseline when `lock_state != "locked"` or a lock problem exists (raise `DatasetLockMismatch`), record `ref` + `fingerprint` with every score, report extracted traps separately from unlisted extra claims, use `must_mention` for coreference correctness and `seed.kind` for refuted accuracy by kind.
- [ ] FEVER subset (BRIEF §9 dataset 2): a separate verify only set for scale, deferred. It needs a download script, a CC BY-SA note, and a `NOT ENOUGH INFO` → `unverifiable` mapping.
- [ ] Revisit the set size after the first baseline: if two runs on the same version differ by more than the change you want to detect, grow `seeded` to 20 items as `seeded@v2`.

## Rationale

Reasoning and options: see [rationale.md](rationale.md).
