# 0002. Claim extraction with code located spans

**Date**: 2026-12-14
**Status**: In Progress

## Summary

This spec designs the first pipeline step: one LLM call (`extract@v1`) turns an article into a list of atomic, self contained factual claims, each with a `quote` copied from the article. Your code, not the model, then finds where each quote sits in the article (exact, then normalized, then fuzzy match), assigns IDs and order, drops duplicates and empty items, and flags suspicious results (no claims, too many claims). It ships as a pure `extract_claims()` function plus a `factcheck extract` command, so you can read real output before the eval harness exists.

## Context

Extraction is the most important step: verification can't fix a claim that was never extracted, and a vague or pronoun laden claim ("He scored 100 centuries") can't be verified on its own. BRIEF §5.1 fixes the shape (one call, `text` plus `quote`), and spec 0001 fixes the plumbing (`LLMClient.complete`, versioned prompts, `Settings`).

Three forces shape the design:

- **LLMs can't count characters.** A UI later highlights each claim in the article, so every claim needs a character span, and it has to be computed in code from the quote. Models routinely "tidy" quotes (curly to straight quotes, collapsed whitespace, a capitalised first letter, a dropped word), so plain `find` alone leaves many claims without a span.
- **Non determinism and cost.** Re-running extraction gives a different claim list (BRIEF §4 rule 3), so one call must be enough and must never be retried blindly. Every claim costs k=3 verify calls, so duplicates and runaway claim counts cost money.
- **Downstream contracts.** #4 (verification) consumes the claims; #8 (data model) will persist them with content addressed article IDs and provenance (prompt ID, model, tokens); #7 (evals) measures recall, precision, atomicity, and span located rate. The result shape has to carry what those need now, so nothing gets retrofitted.

Input is trusted in v1 (BRIEF §1); prompt injection is out of scope.

## Requirements

**User stories**:
- As the pipeline, I want an article turned into typed, ordered, self contained claims with spans, so verification and the report have stable inputs.
- As the developer, I want `factcheck extract article.md` to show me the claims, spans, and cost, so I can judge `extract@v1` by eye before evals exist.

**Acceptance criteria**:
- **AC-1**: `extract_claims(article_text, client=..., settings=...)` returns an `ExtractionResult` whose `claims` are `Claim` objects, each with non empty stripped `text` and `quote`, a uuid4 `id`, the result's `article_id`, and `idx` running `0..n-1`. The order is stable by `span_start`, and claims with no span come last in the model's order.
- **AC-2**: On the sample fixture with the real model (live test), checked against `tests/fixtures/articles/sample.expected.json`:
  - no claim's first word is a bare pronoun (case sensitive whole word: `He`, `She`, `It`, `They`, `This`, `These`, `His`, `Her`, `Its`, `Their`);
  - no claim's span overlaps the fixture's opinion or prediction sentence;
  - at least one claim's `text` contains the pronoun chain's entity;
  - the claim count falls within the file's `min_claims` and `max_claims`;
  - at least 80% of claims have a located span.
- **AC-3**: Each quote is located by exact match, then normalized match, then fuzzy match (order and fallback per the span algorithm). Fuzzy runs only when the normalized quote has at least `extract.fuzzy_min_quote_chars` characters, and accepts at score `>= extract.fuzzy_min_score`. An exact or normalized hit for a quote under 4 characters counts only on word boundaries. Otherwise the span is `null`. `span_match` (`exact|normalized|fuzzy|none`) and `span_score` are recorded. For `exact`, `article_text[span_start:span_end] == quote`.
- **AC-4**: When a quote occurs more than once, exact and then normalized matching are tried from the cursor. Only if both miss are they tried again over the whole article. The cursor starts at 0, moves only on exact or normalized hits (never fuzzy), and never moves backward (`cursor = max(cursor, span_start)`).
- **AC-5**: Zero claims (the model returned none, or every item was dropped) is a success: the result has `flags` containing `no_claims` and a warning is logged. No retry happens. `factcheck extract` prints a visible notice on stderr and exits 0.
- **AC-6**: More than `extract.max_claims_warn` claims keeps every claim, adds the flag `many_claims`, and logs a warning.
- **AC-7**: Items whose `text` or `quote` is empty after stripping are dropped and counted in `invalid_dropped`. Items whose dedup key repeats an earlier one are dropped and counted in `duplicates_dropped`. The dedup key is the span normalizer's output for `text` (without the index map), then `casefold()`. Each category logs one warning with its count.
- **AC-8**: Input that is empty or whitespace only, or whose `len()` (after line ending normalization, as passed to the model) is more than `extract.max_article_chars`, raises `ArticleInputError` before any LLM call (the fake records zero calls). `factcheck extract` exits 2 with a clear message on stderr. It also exits 2 for an unreadable file or non UTF-8 input. A leading UTF-8 BOM is removed when reading.
- **AC-9**: `extract_claims` first converts CRLF and CR to LF, and works only on that text from then on: it goes into the prompt, spans index into it, and it is the text #8 must store. `article_id` is the sha256 hex digest of that text, UTF-8 encoded, with leading and trailing whitespace stripped. The same article with CRLF line endings or a trailing newline gets the same ID.
- **AC-10**: Any `LLMError` from the call fails extraction with no partial result. The error propagates unchanged after an `extract.failed` log line. `factcheck extract` prints the error type and message on stderr and exits 1. For `LLMIncomplete`, it also suggests raising `FACTCHECK_EXTRACT__MAX_OUTPUT_TOKENS`.
- **AC-11**: The single call goes through `LLMClient.complete` with `schema=ClaimList`, `prompt_id=settings.prompt_id("extract")`, and the extract step's model, effort, and `max_output_tokens`. The result carries `prompt_id`, the provider's `model` snapshot, `tokens_in`, `tokens_out`, `latency_ms`, and `raw_response` from the `LLMResult`.
- **AC-12**: `factcheck extract <path | ->` reads the article from a file or stdin. It prints a Rich table to stdout with these columns:
  - `#` (`idx`);
  - claim;
  - quote, truncated to 60 characters with `…`;
  - span: `exact 12–45`, `normalized 12–45`, `fuzzy 92.5 12–45`, or `none`.

  Every cell is a `rich.text.Text`, so markup in claim text is never interpreted. The table is followed by a footer: claim count, spans by method, dropped counts, flags, model snapshot, prompt ID, tokens in/out, latency. With `--json`, stdout holds only `ExtractionResult.model_dump_json(indent=2)` (including `raw_response`), and notices go to stderr. Logs always go to stderr.
- **AC-13**: `prompts/extract/v1.j2` encodes the BRIEF §5.1 rules plus one worked example, and is locked in `prompts/lock.json` before the feature is marked done.

## Options considered

### Option 1: One call returns text plus quote; spans located in code (exact, normalized, fuzzy)

The model returns `{text, quote}` per claim (BRIEF §5.1). Code finds each quote with three passes of decreasing strictness.

**Pros**: one call (fits the brief's latency floor and cost table); precise, sub sentence spans; no reliance on the model counting.
**Cons**: fuzzy matching adds a dependency and a threshold to tune; a paraphrased quote still ends up with no span.

### Option 2: Numbered sentences in, sentence index out

Code splits the article into sentences and numbers them. The model returns `{text, sentence_ids}`, and the span is the sentence's offsets.

**Pros**: every claim always gets a span, with no fuzzy matching.
**Cons**: spans cover whole sentences, not the clause the claim came from (a compound sentence highlights the same text for 3 claims). It needs a sentence splitter that handles abbreviations and quotes. The prompt diverges from BRIEF §5.1, and the numbering inflates input tokens.

### Option 3: Two stage decompose then decontextualize

The first call splits the text into atomic facts. Then a call per sentence (or per claim) rewrites each fact to be self contained, as in research extraction pipelines.

**Pros**: usually better atomicity and coreference on hard prose.
**Cons**: n+1 calls instead of 1, which adds latency and cost before verification even starts, plus more non determinism. It also breaks the brief's call budget. Worth revisiting only if M1 evals show coreference failures that `extract@v2` can't fix.

## Decision

**Chosen option**: Option 1: One call returns text plus quote; spans located in code.

Build `extract_claims()` in `pipeline/extract.py` around one `extract@v1` call, with span location as pure functions in `pipeline/spans.py` using an exact, normalized, rapidfuzz fuzzy cascade. Expose it through `factcheck extract`.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.claude/skills/pydantic/`) for the model validators · `openai-docs` (`openai/skills`, `.claude/skills/openai-docs/`) for Structured Outputs schema limits · `uv` (`astral-sh/agent-plugins`, `.claude/skills/uv/`) for adding `rapidfuzz`

## Rationale

The brief's call budget (1 extract call, about 2K output tokens) and the "spans computed in code" rule point straight at Option 1. Option 2 solves span location by making spans coarse, which wastes the UI's highlight. Option 3 buys quality you haven't yet measured as missing. The weakness of Option 1 (models altering quotes) is handled by the normalized pass, which costs nothing and only risks picking a differently cased copy of the same words, plus a guarded fuzzy pass. Recording `span_match` and `span_score` means M1 can measure and tune the threshold instead of guessing it.

Smaller calls made while writing this spec:
- **Normalized pass is case insensitive**: models often capitalise a quote that starts mid sentence. The per character lowercasing keeps offsets mappable. Runner up: case sensitive, which misses those quotes.
- **Cursor advances to `span_start`, not `span_end`**: claims from one compound sentence often share an overlapping quote, so advancing past the end would skip them. Runner up: `span_end`.
- **Only exact and normalized hits move the cursor, and it never moves backward**: a fuzzy hit or a whole article fallback hit can land far from the reading position, and letting it move the cursor would push later claims onto the fallback path. Runner up: every hit moves it.
- **Fuzzy searches the whole article, not from the cursor**: `partial_ratio_alignment` returns the single best window, and a cursor would need a second call. Repeats are rare for quotes of 20 or more characters. Runner up: try from the cursor first, then the whole article.
- **Dedup runs before span location**, so a dropped duplicate never moves the cursor.
- **rapidfuzz is allowed inside `pipeline/`**: it is a pure algorithm library with no I/O, so it doesn't break the core's purity. The import boundary test guards edge frameworks, not algorithms. Runner up: wrap it behind a protocol, which is ceremony with no second implementation.
- **The pipeline reads `settings.extract`** (typed `ExtractStep`) rather than `settings.step("extract")`, so the new extract only fields type check under Pyright strict.

## Feature design

**Data model sketch** (pure Pydantic in `models.py`; nothing is persisted until #8):

| Entity | Field | Type | Rules |
|---|---|---|---|
| `ExtractedClaim` (LLM schema) | `text` | `str` | self contained, pronouns resolved |
| | `quote` | `str` | verbatim substring the model copied |
| `ClaimList` (LLM schema) | `claims` | `list[ExtractedClaim]` | may be empty; no string constraints (strict Structured Outputs), so emptiness is checked in code |
| `Claim` | `id` | `str` | **PK**, `str(uuid.uuid4())`, set in code |
| | `article_id` | `str` | **FK** to `ExtractionResult.article_id` (N:1), 64 hex chars |
| | `idx` | `int`, `>= 0` | unique per article, contiguous from 0 |
| | `text`, `quote` | `str`, `min_length=1` | stripped |
| | `span_start`, `span_end` | `int \| None` | half open `[start, end)` into `article_text`; both null or both set with `0 <= start < end` |
| | `span_match` | `Literal["exact","normalized","fuzzy","none"]` | `none` if and only if the span is null |
| | `span_score` | `float \| None` | `100.0` for exact and normalized, the rapidfuzz score (1 decimal) for fuzzy, `None` for none |
| `ExtractionResult` | `article_id` | `str` | **PK**, see AC-9 |
| | `claims` | `list[Claim]` | 1:N, sorted by `idx` |
| | `flags` | `list[Literal["no_claims","many_claims"]]` | empty when nothing is suspicious |
| | `duplicates_dropped`, `invalid_dropped` | `int`, `>= 0` | |
| | `prompt_id`, `model`, `tokens_in`, `tokens_out`, `latency_ms`, `raw_response` | copied from `LLMResult` | provenance for #8 and #7 |

`Claim` enforces the span invariants in a `model_validator(mode="after")`. Verdicts, confidence, and claim `status` are added by #4.

**State transitions**: none. `extract_claims` is a single pure step; article status (`extracting`, and so on) arrives with #8 and #10.

**API surface**:

| Surface | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `extract_claims(article_text: str, *, client: LLMClient, settings: Settings) -> ExtractionResult` | async function, `pipeline/extract.py` | article text (req), client, settings | `ExtractionResult` | none (in process) | `ArticleInputError` (bad input, before spend) · any `LLMError` (propagated) · `PromptError` (prompt missing or unlocked) |
| `article_id_for(text: str) -> str` | pure function, `pipeline/extract.py` | text | sha256 hex | none | none |
| `normalize_with_map(text: str) -> NormalizedText` | pure function, `pipeline/spans.py` | text | frozen dataclass `NormalizedText(text: str, index_map: tuple[int, ...])` | none | none |
| `locate_span(article: str, norm: NormalizedText, quote: str, *, cursor: int, fuzzy_min_score: float, fuzzy_min_quote_chars: int) -> SpanMatch` | pure function, `pipeline/spans.py` | article, its precomputed normalization, quote, cursor, thresholds | frozen dataclass `SpanMatch(start: int \| None, end: int \| None, method: Literal["exact","normalized","fuzzy","none"], score: float \| None)` | none | none (a miss is `SpanMatch(None, None, "none", None)`) |
| `factcheck extract <path \| ->` `[--json]` | Typer command, `cli.py`; argument typed `str` (so `-` works), flag parameter named `json_out` | file path or `-` for stdin | table plus footer, or JSON, on stdout; notices and errors on stderr | local, uses `OPENAI_API_KEY` | exit 2: unreadable, non UTF-8, empty, or oversize input, `ConfigError` (including a missing key from `build_llm_client`), `PromptError` · exit 1: `LLMError` |

`ArticleInputError(Exception)` lives in `pipeline/extract.py`, is raised for empty or oversize input, and is mapped to exit 2 in `cli.py` only. It is based on `Exception`, not `ValueError`, so no `except ValueError` swallows it. The CLI follows the `ping` pattern: it builds the client inside `asyncio.run`, closes it with `aclose()` in `finally`, and prints errors through the stderr console. Input is read as UTF-8 with a BOM stripped: `Path(p).read_bytes().decode("utf-8-sig")` for files, `sys.stdin.buffer.read().decode("utf-8-sig")` for `-`. A `UnicodeDecodeError` or `OSError` exits 2.

**Processing order inside `extract_claims`** (each step is a small pure helper, so it can be unit tested):
1. Convert CRLF and CR to LF (AC-9). From here on, `article_text` means this text. Validate input (AC-8). Compute `article_id` (AC-9). Bind `article_id`, `prompt_id`, and `model` (the requested model name; the snapshot is only known after the call and goes in the result) via `structlog.contextvars.bound_contextvars`. Log `extract.started` (chars).
2. `render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, article_text=article_text)`, then `result: LLMResult[ClaimList] = await client.complete(...)` (AC-11). On `LLMError`: log `extract.failed` (error type), then re-raise.
3. Strip `text` and `quote`; drop and count empty items; log one warning with the count if any (AC-7).
4. Drop and count dedup key duplicates, keeping the first; log one warning with the count if any (AC-7).
5. Build `norm = normalize_with_map(article_text)` once. Locate spans in model order (AC-3, AC-4): `cursor = 0`; after an exact or normalized hit, `cursor = max(cursor, span_start)`; fuzzy hits and misses leave it unchanged.
6. Stable sort: located claims by `span_start`, then unlocated claims in model order. Assign `idx` and uuid4 `id` (AC-1).
7. Flags: `no_claims` if empty, `many_claims` if the count is more than `max_claims_warn`. Log warnings (AC-5, AC-6). Log `extract.completed` (claims, spans per method, dropped counts, tokens, latency).

**Span location algorithm** (`pipeline/spans.py`):
- **Normalizer** (`normalize_with_map`): first apply `unicodedata.normalize("NFC", ...)` to both the article and the quote. Python strings from UTF-8 files are almost always NFC already, so if NFC changes the article's length, skip the normalized and fuzzy passes for it and log `extract.article_not_nfc` once. Then, walking the article per character, emit normalized characters and record in `index_map[i]` the original offset of each one:
  - map `‘ ’ ‚ ‛ ′` to `'`, map `“ ” „ ‟ ″` to `"`, and map `‐ ‑ ‒ – — ― −` to `-`;
  - map `…` to `...` (three output chars, each mapped to the `…` offset);
  - drop zero width characters (`U+200B`, `U+200C`, `U+200D`, `U+FEFF`) and the soft hyphen (`U+00AD`), emitting nothing;
  - map NBSP, thin space, and other `str.isspace()` characters to a space, and collapse runs of spaces to one (the run maps to its first char's offset);
  - lowercase a character only when `len(c.lower()) == 1`.

  `index_map` is strictly increasing. The quote goes through the same normalizer (stripped). The dedup key (AC-7) uses this normalizer's text plus `casefold()`.
- **Matching order** (AC-4): (1) exact `article.find(quote, cursor)`; (2) normalized search starting at `bisect_left(norm.index_map, cursor)`; (3) exact `article.find(quote)` over the whole article; (4) normalized over the whole article; (5) fuzzy. Exact and normalized hits score `100.0`. A normalized hit at normalized index `i` maps back to `start = index_map[i]`, `end = index_map[i + len(nq) - 1] + 1`.
- **Short quotes**: for a quote under 4 characters (after stripping), a hit from steps 1 to 4 counts only if the characters just before `start` and at `end` in the original article are absent or not `str.isalnum()`. Otherwise keep searching for the next occurrence, then fall through to `none` (fuzzy never runs for these).
- **Fuzzy**: skip if `len(nq) < fuzzy_min_quote_chars` or `len(nq) > len(norm.text)`. Else `rapidfuzz.fuzz.partial_ratio_alignment(nq, norm.text, score_cutoff=fuzzy_min_score)`. If it returns `None`, the result is `none`. Otherwise trim spaces from both edges of the `[dest_start, dest_end)` window in normalized text. If the trimmed window is empty, the result is `none`. Map it through `index_map` as above, and keep the score rounded to 1 decimal. A fuzzy window can start or end mid word; that is accepted.
- `extract_claims` builds `norm` once per call and passes it to every `locate_span`.

**Prompt `extract@v1`** (`prompts/extract/v1.j2`, one user message, variable `article_text`): the BRIEF §5.1 text, plus:
- "List claims in the order they appear in the article."
- "`quote` must be copied character for character from the article: one contiguous passage, the shortest sentence or clause that states the fact. Do not fix spelling, punctuation, or quotation marks."
- "Attributions are facts about who said what ('X said Y' yields 'X said Y'), not claims that Y is true."
- "If the article contains no checkable facts, return an empty list."
- One worked example inside `<example>` tags: the Sachin input ("Sachin Tendulkar is a great cricketer. He has 100 international centuries, and he retired in 2013.") and its expected output (opinion dropped; two claims, with "he" resolved and the compound split; quotes verbatim).
- The article inside `<article>` tags, as in BRIEF §5.1.

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| `extract_claims` | `article_id` | derived from `article_text` (AC-9) |
| | prompt ID | `settings.prompt_id("extract")` (`FACTCHECK_EXTRACT__PROMPT`) |
| | model, effort, output cap | `settings.extract.model` / `.effort` / `.max_output_tokens` (spec 0001) |
| | `text`, `quote` | `LLMResult.parsed.claims[*]`, stripped |
| | `span_start`, `span_end`, `span_match`, `span_score` | derived by `locate_span` from `article_text` and `quote` |
| | thresholds | `settings.extract.fuzzy_min_score`, `.fuzzy_min_quote_chars` (new) |
| | `idx` | derived: sort order in step 6 |
| | `id` | `uuid.uuid4()` in code |
| | `flags` | derived from the claim count and `settings.extract.max_claims_warn` (new) |
| | `duplicates_dropped`, `invalid_dropped` | counted in steps 3 and 4 |
| | input limit | `settings.extract.max_article_chars` (new) |
| | `model` (snapshot), tokens, latency, `raw_response` | `LLMResult` fields (spec 0001 contract) |
| `factcheck extract` | article text | `Path(p).read_bytes().decode("utf-8-sig")`, or `sys.stdin.buffer.read().decode("utf-8-sig")` for `-` |
| live test (AC-2) | claim band, opinion and prediction sentences, chain entity, repeated name | `tests/fixtures/articles/sample.expected.json` (`min_claims`, `max_claims`, `excluded_sentences: list[str]`, `chain_entity`, `repeated_name`) |
| | footer counts per span method | derived from `claims[*].span_match` |
| | no claims notice | `"no_claims" in result.flags` |

**Key invariants**:
- No LLM output ever sets `id`, `idx`, `article_id`, or a span (the AGENTS.md rule).
- `Claim` span fields are consistent (both null or both set, `start < end`, `none` if and only if null), enforced by its validator.
- Spans index into the LF normalized `article_text`, which is also the exact text rendered into the prompt and the text #8 must persist. `article_id` additionally strips leading and trailing whitespace for hashing only.
- Exactly one LLM call per `extract_claims` invocation. Input errors make zero calls.
- `idx` is contiguous from 0 and unique within a result; `id` is unique across results.
- Spans may overlap (several claims from one sentence).

**Security model**: local, single user CLI and library; no auth surface. The article is trusted input in v1 (BRIEF §1), and `<article>` delimiters are the only injection measure (input classification is v2). The only secret is `OPENAI_API_KEY`, already handled by spec 0001. Article text is never logged: only its length and ID.

**Configuration required** (new fields on `ExtractStep` in `config.py`, validated at startup):
- `FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS`: input limit in characters, `PositiveInt`, default `50000`.
- `FACTCHECK_EXTRACT__MAX_CLAIMS_WARN`: `many_claims` flag threshold, `PositiveInt`, default `50`.
- `FACTCHECK_EXTRACT__FUZZY_MIN_SCORE`: fuzzy accept score, `float = Field(default=90.0, ge=1, le=100)` (0 would accept anything).
- `FACTCHECK_EXTRACT__FUZZY_MIN_QUOTE_CHARS`: shortest normalized quote eligible for fuzzy matching, `PositiveInt`, default `20`.
- Add all four to `.env.example`.

**Critical test scenarios**:
- Happy path (fake client, scripted `ClaimList` for the fixture): typed claims, ordered `idx`, uuid4 IDs, provenance copied, one recorded call with `schema=ClaimList` and `prompt_id="extract@v1"`. Verifies **AC-1**, **AC-11**.
- Span passes (pure unit tests on `normalize_with_map` and `locate_span`):
  - an exact quote gives `exact`;
  - curly versus straight quotes, double spaces, `…` versus `...`, a soft hyphen in the article, or a capitalised first letter give `normalized`, with `article[start:end]` covering the original text;
  - a quote with one changed word (at least 20 chars) gives `fuzzy` with a score of 90 or more, and the window has no edge spaces;
  - a score below the threshold gives `none`;
  - a 10 char quote that only fuzzy matches gives `none`;
  - a quote longer than the article gives `none`;
  - the quote `he` does not match inside `the`;
  - non ASCII text before the quote keeps offsets correct.

  Verifies **AC-3**.
- Repeats and cursor:
  - the same name quoted by claims 1 and 3 lands on two different occurrences;
  - a normalized hit after the cursor beats an exact hit before it;
  - a fuzzy hit does not move the cursor, and a fallback hit never moves it backward.

  Verifies **AC-4**.
- Ordering: the model returns claims out of article order, and the result is sorted by span with unlocated claims last. Verifies **AC-1**.
- Zero claims: empty `ClaimList` gives `no_claims`, a warning, exactly one call, and the CLI exits 0 with the notice. Verifies **AC-5**.
- Many claims: 51 claims with defaults gives `many_claims`, with all 51 kept. Verifies **AC-6**.
- Dropping: a blank `quote` item and a case variant duplicate give `invalid_dropped == 1` and `duplicates_dropped == 1`. Verifies **AC-7**.
- Failure case: an empty file, whitespace only stdin, or text one character over the limit gives exit 2 and zero fake calls; non UTF-8 bytes give exit 2. Verifies **AC-8**.
- Failure case: the fake raises `LLMIncomplete` or `LLMRateLimited`, so `extract_claims` raises the same type and the CLI exits 1 with the hint for `LLMIncomplete`. Verifies **AC-10**.
- Article ID and line endings:
  - `"a\r\nb\n"` and `"a\nb"` hash the same;
  - a CRLF article's spans index the LF text that was rendered into the prompt.

  Verifies **AC-9**.
- CLI:
  - the table and footer print, and a claim containing `[x]` prints literally;
  - `--json` stdout parses back into `ExtractionResult`, even with zero claims (the notice goes to stderr);
  - stdin with `-` works;
  - a BOM prefixed file gives the same `article_id` as one without.

  Verifies **AC-12**, **AC-8**.
- Prompt: `extract@v1` renders with `article_text`, and the lock test passes. Verifies **AC-13**.
- Live (`tests/live/test_extract_live.py`, marked `live`): fixture `tests/fixtures/articles/sample.md` passes the AC-2 checks against `sample.expected.json`. The fixture is about 150 hand written words, containing a pronoun chain, a compound sentence, an opinion, a prediction, a repeated name, and curly quotes. Verifies **AC-2**.
- Auth/permission: not applicable (local CLI, no users).

## Build plan

Skateboard: slice 1 is a thin but complete `factcheck extract` you can run on a real article; later slices make it accurate and robust without changing its surface.

1. Add the domain models (`ExtractedClaim`, `ClaimList`, `Claim` with its span validator, `ExtractionResult`) to `models.py`, and the four new `ExtractStep` settings to `config.py` and `.env.example`. Satisfies **AC-1**, **AC-3**, **AC-8**.
2. Write the draft `prompts/extract/v1.j2` (rules, ordering, quote fidelity, attributions, empty list, one example), unlocked for now (`FACTCHECK_ALLOW_UNLOCKED_PROMPTS=true` while drafting). Satisfies **AC-13**.
3. Build `pipeline/extract.py`: input validation and `ArticleInputError`, `article_id_for`, the single `complete` call, a basic exact only `locate_span`, sort and assign `idx` and IDs, the `no_claims` flag, and log events. Satisfies **AC-1**, **AC-5**, **AC-8**, **AC-9**, **AC-10**, **AC-11**.
4. Add `factcheck extract <path | ->` with the Rich table, footer, `--json`, the zero claims notice, and exit code mapping (`ArticleInputError`, `ConfigError`, `PromptError`, and read or decode errors give 2; `LLMError` gives 1 with the `LLMIncomplete` hint). This is the usable skateboard. Satisfies **AC-5**, **AC-8**, **AC-10**, **AC-12**.
5. `uv add rapidfuzz`. Build `pipeline/spans.py` with `normalize_with_map`, the five step matching order, the short quote word boundary rule, the guarded and trimmed fuzzy pass, and the cursor rule. Record `span_match` and `span_score`, and show them in the CLI span column and footer. Satisfies **AC-3**, **AC-4**, **AC-12**.
6. Add stripping, invalid item dropping, normalized duplicate dropping, the `many_claims` flag, their counts, and warnings. Satisfies **AC-6**, **AC-7**.
7. Write `tests/fixtures/articles/sample.md` with `sample.expected.json`, and the offline unit and CLI tests listed in Critical test scenarios (fake client). Until step 8 locks the prompt, these tests build `Settings(allow_unlocked_prompts=True)`. Satisfies **AC-1**, **AC-3** to **AC-12**.
8. Add `tests/live/test_extract_live.py` and run it (`uv run pytest -m live`). Iterate the draft prompt until AC-2 passes. Then run `uv run factcheck prompts lock` and commit `lock.json` with the prompt. Satisfies **AC-2**, **AC-13**.

## Consequences

**Positive**:
- One call per article, as the brief budgets; spans are precise to the clause, and how each was found is recorded for M1.
- `ExtractionResult` already carries everything #4, #7, and #8 need (IDs, order, spans, provenance, flags), so they consume it unchanged.
- `factcheck extract` gives a cheap loop for prompt work before the eval harness exists.

**Negative / tradeoffs**:
- A new runtime dependency (`rapidfuzz`, a compiled extension) and a threshold that is a guess until M1 measures it.
- Fuzzy spans can be confidently wrong on near duplicate sentences. The 20 character guard and the recorded score limit this but don't eliminate it.
- Case insensitive normalized matching could pick a differently cased occurrence of the same words; this is acceptable, since the text is identical.
- Dedup runs before span location and keeps the first copy, even when a later duplicate's quote would have been locatable. This is accepted so dropped items never move the cursor.
- Dedup only catches identical wording. Paraphrased duplicates still cost extra verify calls (semantic dedup is out of scope per BRIEF §7).
- Articles over 50,000 characters are refused rather than chunked; long form input needs a later decision.
- The extraction call isn't retried on `LLMBadOutput` until #12, so one bad output fails the run.

**Neutral**:
- `pipeline/` gains `rapidfuzz` as its first third party import. The AGENTS.md dependency rule line needs a matching note (see Follow-up).
- `factcheck check` (#5) will call `extract_claims` directly; `factcheck extract` stays as a debugging command.
- A simpler path exists (exact plus normalized only, with fuzzy added after M1 measures the span located rate). Build plan slices 3 and 5 allow shipping that way first, but fuzzy stays in scope for this feature.
- #8 must persist the LF normalized article text, not the raw upload, or stored spans won't line up.

## Follow-up

- [ ] `/sync`: update the AGENTS.md dependency rule to allow pure algorithm libraries (`rapidfuzz`) in `pipeline/`, and add `rapidfuzz` to Key dependencies.
- [ ] `/sync`: record in AGENTS.md `Declined:` the Agent Skill and MCP search for `rapidfuzz` (declined 2026-12-14).
- [ ] M1 (#7): tune `fuzzy_min_score` and `fuzzy_min_quote_chars` from stored `span_match`/`span_score`, and compare zero shot versus the worked example as `extract@v2` if coreference scores are weak.
- [ ] #6 (eval datasets): reuse the fixture's edge cases (pronoun chain, compound, opinion, prediction, repeated name, curly quotes) in the adversarial set.
- [ ] #12: decide whether `LLMBadOutput` on the extract call gets the single retry that verify votes get.
- [ ] Later: a decision for articles over `max_article_chars` (chunking with cross chunk coreference) if real inputs need it.
