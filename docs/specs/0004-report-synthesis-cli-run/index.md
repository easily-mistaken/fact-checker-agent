# 0004. Report synthesis with code written counts, and the `factcheck run` command

**Date**: 2026-12-15
**Status**: Accepted
**Amended by**: [0011](../0011-rate-limit-retry-policy/index.md) (bad output retried by the client, not as a synth attempt; AC-7 retry covers only a failed check; `SynthAttemptFailure` loses `error_type`; where this spec's text below differs from 0011, 0011 governs)

## Summary

This spec designs the last Release 1 step. Once every claim has a verdict, the summary is built in two parts. Code writes the count sentence ("Checked 9 claims: 6 supported, 2 refuted, 1 unverifiable."), so the numbers are right by construction. One model call (`synth@v1`) adds 1 to 3 sentences on which refuted or unverifiable claims matter most. Code checks that commentary: it may hold only numbers taken from the claims and must never state a claim count. A rejected commentary gets one retry that names the problems. If it fails again there's no summary and the run exits 1. A new `factcheck run` command chains extract, verify, and synthesise and prints the verdict table plus the summary.

## Requirements

**User stories**:
- As a reader, I want a short summary of what was checked and which problems matter, with counts I can trust, so I don't have to read every verdict row.
- As the developer, I want `factcheck run article.md` to fact check an article end to end in one command, so Release 1 is usable as a whole.
- As the pipeline (#8, #10), I want a `Report` that exists only when its commentary passed the check, so storage never holds an unchecked summary.

**Acceptance criteria**:
- **AC-1**: `synthesize_report(article_text, extraction, verification, *, client, settings) -> Report` lives in `pipeline/synth.py`. `ValueError` is raised before any LLM call when any of these holds:
  - `extraction.article_id != verification.article_id`;
  - `article_id_for(article_text) != extraction.article_id`;
  - the set of `verification.verdicts[*].claim_id` differs from the set of `extraction.claims[*].id`;
  - `verification.totals.failed > 0` (callers must not synthesise over failed claims; the CLI checks first).
- **AC-2**: With zero claims (`verification.totals.total == 0`), no prompt is rendered and no LLM call is made. The `Report` has `summary = "No checkable factual claims were found in this article."`, `commentary = None`, `source = "template"`, all totals 0, `prompt_id`, `model`, and `raw_response` null, `attempts = 0`, and tokens and `latency_ms` 0.
- **AC-3**: `count_sentence(totals) -> str` (pure, in `models.py` beside `VerdictCounts`, because the `Report` validator uses it and `models.py` imports nothing from `pipeline/`) returns `f"Checked {n} {noun}: {s} supported, {r} refuted, {u} unverifiable."`, where `noun` is `claim` when `n == 1`, else `claims`. Every count is written as digits, including zeros. For a passing commentary, `Report.summary` is `count_sentence(totals) + " " + commentary`.
- **AC-4**: Otherwise each attempt is one `LLMClient.complete` call with `schema=SynthAnswer`, `prompt_id=settings.prompt_id("synth")`, the synth step's `model`, `effort`, and `max_output_tokens`, no `temperature`, and no `seed`. Spec 0001 replaces BRIEF's temperature 0.2 with reasoning effort for every step. The prompt is rendered with `registry.render(prompt_id, allow_unlocked=settings.allow_unlocked_prompts, ...)`, giving one `user` message, with:
  - `article_text`: `normalize_line_endings(article_text).strip()`, the same text the `article_id` hashes;
  - `verdicts_json`: `json.dumps([...], ensure_ascii=False, indent=2)` of one object per claim in `idx` order, with keys `idx`, `claim` (the claim text), `verdict` (lowercase domain verdict), and `confidence` (`high`, `medium`, or `low`). No justification, votes, agreement, or totals;
  - `problems`: `[]` on the first attempt.

  The first attempt is rendered before its call. A `PromptError` propagates with zero calls made.
- **AC-5**: `numbers_in(text) -> set[Decimal]` (pure, in `pipeline/numbers.py`) returns every number in a text. A digit number matches `\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?`, and must not be directly preceded or followed by a letter, a digit, `_`, or a `.` that is followed by a digit. Thousands commas are dropped, and values compare as `Decimal` (`3` equals `3.0`). Number words `zero` to `twenty` count too, as whole words, case insensitive.

  | Text | Numbers |
  |---|---|
  | `1867`, `1,867`, `3.0`, `60%` | 1867, 1867, 3, 60 |
  | `Three`, `COVID-19`, `1891–1895` | 3, 19, 1891 and 1895 |
  | `B12`, `1890s`, `20th`, `second`, `half`, `1, 2` | none, none, none, none, none, 1 and 2 |
  | `twenty-one`, `9.` at a sentence end | 20 and 1, 9 |
- **AC-6**: `commentary_problems(commentary, claim_texts) -> list[str]` (pure, in `pipeline/numbers.py`) returns an empty list for a good commentary. Here `claim_texts` is the `claim` field of every entry in `verdicts_json` (all claims, not only refuted ones). Otherwise it returns one entry per problem, in this order:
  - `"commentary is empty"` when the stripped commentary is empty (no other checks run);
  - `"commentary states a claim count"` once, when any number (digit or word, as in AC-5) is followed within the next three words by `claim` or `claims`, case insensitive (`2 refuted claims`, `Two of the claims`, `one claim`);
  - `"{n} is not in any claim"` for each number in `numbers_in(commentary)`, in ascending order, that is not in the union of `numbers_in(text)` over `claim_texts`.

  `n` is printed with `format(n.normalize(), "f")` (`1867`, `60`, `3`, `3.5`). The sentence count isn't checked.
- **AC-7**: One retry is shared between two kinds of rejection: `LLMBadOutput` from the call, and a non empty `commentary_problems` on the stripped commentary. A first rejection of either kind triggers exactly one more attempt.
  - The retry is rendered again with `problems` set to the first attempt's problems list. For `LLMBadOutput` that list is empty, so the messages are identical.
  - If the retry passes, the `Report` is built from it with `attempts = 2`.
  - If it's rejected again (either kind), `SummaryCheckError` is raised. It is defined in `pipeline/synth.py` (not an `LLMError`) and carries `attempts: list[SynthAttemptFailure]`, exactly two, in order. Each has `commentary` (the stripped text, or `None` for `LLMBadOutput`), `error_type` (`"LLMBadOutput"`, or `None` for a check failure), and `problems` (the list, or `[]` for `LLMBadOutput`).
  - `str(SummaryCheckError)` holds only counts (for example `summary rejected twice: 1 check failure, 1 bad output`), never model text. `SynthAttemptFailure` is a frozen dataclass and is never dumped to JSON.
- **AC-8**: Any other `LLMError` on either attempt (`LLMRequestError`, `LLMRateLimited`, `LLMTimeout`, `LLMServerError`, `LLMRefused`, `LLMIncomplete`) propagates unchanged after a `synth.failed` log line. No retry happens in code.
- **AC-9**: A passing attempt yields a `Report` (fields under **Data model sketch**) with:
  - `source = "llm"`;
  - `commentary` the stripped text, and `summary` as in AC-3;
  - `totals` equal to `verification.totals`;
  - `prompt_id`, the provider `model` snapshot, and `raw_response` from the passing attempt's `LLMResult`;
  - `tokens_in` and `tokens_out` summed over every attempt, a `LLMBadOutput` attempt counting 0;
  - `latency_ms` the `time.perf_counter` wall time from the first call's start to the last call's end. The first attempt's rendering isn't included; the retry's rendering is.

  `Report` validators enforce every rule in the data model table.
- **AC-10**: `prompts/synth/v1.j2` holds exactly the template under **Prompt `synth@v1`** below. It adapts BRIEF §5.3 to this design: no totals, no counts, 1 to 3 sentences, plus a retry block. It is locked in `prompts/lock.json` before the feature is marked done. `SynthAnswer.commentary` carries the docstring `1 to 3 sentences on the most significant refuted or unverifiable claims. No counts, no preamble.`, which reaches the model as the schema description.
- **AC-11**: `factcheck run <path | ->` works in this order:
  1. Read the article with `read_article()`; unreadable input exits 2.
  2. Render `verify@v1` (`claim_text="x"`) and `synth@v1` (`article_text="x"`, `verdicts_json="[]"`, `problems=[]`) once, so a missing or unlocked prompt exits 2 before the extract call is paid for.
  3. Inside one `asyncio.run`, build one client and run `extract_claims`, then `verify_claims`. If `verification.totals.failed == 0`, run `synthesize_report`. Close the client with one `aclose()` in `finally`.

  The inner coroutine catches `SummaryCheckError` and any `LLMError` raised by `synthesize_report` itself. It returns them as data, `(extraction, verification, report | None, synth_error | None)`, so the table still prints. An `LLMError` from extract or verify propagates as today: exit 1 with no table, exactly as `factcheck verify` does (spec 0003 AC-14), including the extract `LLMIncomplete` hint. `ArticleInputError`, `ConfigError`, and `PromptError` exit 2.
- **AC-12**: Table mode prints, in order:
  1. the existing `verification_table` (reused unchanged);
  2. when a `Report` exists, a Rich `Panel` holding `Report.summary` as `Text`, titled `summary (<prompt_id>)` for `llm` or `summary (template)` for `template`;
  3. the existing three line `verification_footer` (unchanged; its latency and tokens stay extract plus verify only), plus, when a `Report` exists, a fourth line: `report {source} · model {model or "none"} · attempts {attempts} · tokens in/out {in}/{out} · latency {latency_ms} ms` (synth only).

  Zero extracted claims prints the existing no claims notice on stderr, an empty table, the template summary panel, and the footer.
- **AC-13**: With `--json`, stdout holds only `json.dumps(payload, indent=2, ensure_ascii=False)`, where `payload` is `{"extraction": ..., "verification": ..., "report": report.model_dump(mode="json") or None, "report_error": ...}`. `report_error` is one of:
  - `null` when a `Report` exists (including the template);
  - `"claims_failed"` when synthesis was skipped;
  - `"summary_check_failed"` on `SummaryCheckError`;
  - the `LLMError` class name (for example `"LLMTimeout"`) on a synth call error.
- **AC-14**: After the full output is printed, the exit code is:
  - 1 when any claim is `failed`. Synthesis is skipped, and the shared helper `print_failed_notice(verification)` prints the count notice plus the `FACTCHECK_VERIFY__MAX_OUTPUT_TOKENS` hint when a failed vote is `LLMIncomplete`. `factcheck verify` is refactored to call the same helper with its stderr output byte for byte unchanged, and `run` adds one line: `Summary skipped.`;
  - 1 on `SummaryCheckError`: stderr names each attempt and its problems (or `LLMBadOutput`). The rejected commentary isn't printed;
  - 1 on an `LLMError` from synthesis: stderr shows the type and message, plus `Try raising FACTCHECK_SYNTH__MAX_OUTPUT_TOKENS.` for `LLMIncomplete`;
  - 0 otherwise, including zero claims.

  A `ValueError` from `synthesize_report` is a bug and is deliberately not mapped.
- **AC-15**: Logging goes through structlog only. Article text, claim text, the commentary, the summary, and exception messages are never logged; error types and counts are. `synthesize_report` binds `article_id`, `prompt_id`, and `model` (requested). Events:
  - `synth.started` (info): `claims`;
  - `synth.template` (info): logged instead of `synth.started` for zero claims;
  - `synth.retry` (info): `reason` (`bad_output` or `check_failed`), `problem_count`;
  - `synth.check_failed` (warning): `attempts`, raised with `SummaryCheckError`;
  - `synth.failed` (error): `error_type`, `attempt`;
  - `synth.completed` (info): `source`, `attempts`, `tokens_in`, `tokens_out`, `latency_ms`.
- **AC-16**: Live test (`-m live`): `tests/live/test_run_live.py` runs extract, verify, and synthesise once on `tests/fixtures/articles/sample.md` with the real models. It passes when every claim is `verified` and `synthesize_report` returns a `Report` with `source = "llm"`. The built in retry is allowed; the test itself never reruns.

**Prompt `synth@v1`** (`prompts/synth/v1.j2`, exact text):

```jinja
You are a fact-checking editor writing a summary of findings.

Below are an article and the final verdicts for each factual claim extracted
from it. The counts of claims are written separately, by code. Write 1 to 3
sentences for a reader who wants to know which refuted or unverifiable claims
are most significant, and why they matter to the article.

Rules:
- Do not re-adjudicate any verdict. Treat all verdicts as final.
- Do not state how many claims were checked, supported, refuted, or unverifiable.
- Do not use any number that does not appear in a claim.
- If no claim was refuted or unverifiable, say in one sentence that the checked claims held up.
- Do not quote the article verbatim.
- Be concise and neutral in tone.
- Return only the sentences, no preamble.

<article>
{{ article_text }}
</article>

<verdicts>
{{ verdicts_json }}
</verdicts>
{% if problems %}

Your previous answer was rejected for these reasons:
{% for p in problems %}- {{ p }}
{% endfor %}Write it again and follow every rule.
{% endif %}
```

## Decision

**Chosen option**: Option 1: Code writes the count sentence, the model writes commentary without counts.

Build `synthesize_report()` in `pipeline/synth.py`, with the pure `numbers_in` and `commentary_problems` in `pipeline/numbers.py` and `count_sentence` in `models.py`, and expose the whole pipeline through `factcheck run`.

**Implementation skills**: `pydantic` (`pydantic/skills`, `.agents/skills/pydantic/`) for the `Report` validators · `openai-docs` (`openai/skills`, `.agents/skills/openai-docs/`) for the `SynthAnswer` Structured Outputs schema

## Feature design

**Data model sketch** (pure Pydantic in `models.py`; nothing is persisted until #8):

| Entity | Field | Type | Rules |
|---|---|---|---|
| `SynthAnswer` (LLM schema) | `commentary` | `str` | only field; docstring per AC-10; no string constraints (strict Structured Outputs); stripped and checked in code |
| `type ReportSource` | | `Literal["llm","template"]` | |
| `Report` | `article_id` | `str`, 64 hex | **PK**; equals `VerificationResult.article_id` (1:1) |
| | `summary` | `str` | `min_length=1`; `count_sentence(totals) + " " + commentary` for `llm`, the fixed sentence for `template` |
| | `commentary` | `str \| None` | the model's checked text; set if and only if `llm` |
| | `source` | `ReportSource` | `template` if and only if `totals.total == 0` |
| | `totals` | `VerdictCounts` | copy of `VerificationResult.totals`; `failed == 0` |
| | `prompt_id` | `str \| None` | set if and only if `llm` |
| | `model` | `str \| None` | provider snapshot of the passing attempt; set if and only if `llm` |
| | `attempts` | `Literal[0, 1, 2]` | `0` if and only if `template` |
| | `tokens_in`, `tokens_out` | `NonNegativeInt` | summed over all attempts; `0` for `template` |
| | `latency_ms` | `NonNegativeInt` | per AC-9; `0` for `template` |
| | `raw_response` | `str \| None` | set if and only if `llm` |
| `SynthAttemptFailure` (frozen dataclass, `pipeline/synth.py`, never dumped) | `commentary` | `str \| None` | stripped text; `None` for `LLMBadOutput` |
| | `error_type` | `str \| None` | `"LLMBadOutput"`, or `None` for a check failure |
| | `problems` | `tuple[str, ...]` | `commentary_problems` output; empty for `LLMBadOutput` |
| `SummaryCheckError(Exception)` | `attempts` | `list[SynthAttemptFailure]` | exactly 2 entries |

`Report` validator (`model_validator(mode="after")`): `totals.failed == 0`; `source == "template"` if and only if `totals.total == 0`. For `llm`: `commentary`, `prompt_id`, `model`, and `raw_response` are set, `attempts` is 1 or 2, and `summary == count_sentence(totals) + " " + commentary`. For `template`: those four are null, and `attempts`, tokens, and `latency_ms` are 0.

**State transitions**: synthesis attempt: `attempt 1` → `pass` | (`LLMBadOutput` or check failure) `attempt 2` (problems fed back) → `pass` | `SummaryCheckError`. Any other `LLMError` on either attempt ends it. Article level statuses (`synthesising`, `done`) arrive with #8 and #10.

**API surface** (Python functions and a CLI command; no HTTP until #11):

| Surface | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `synthesize_report(article_text, extraction, verification, *, client, settings)` | async function | article text, `ExtractionResult`, `VerificationResult` | `Report` | none (local) | `ValueError` (bug), `PromptError`, `SummaryCheckError`, any `LLMError` but `LLMBadOutput` |
| `count_sentence(totals)` (`models.py`) | pure function | `VerdictCounts` | `str` | none | none |
| `numbers_in(text)` | pure function | `str` | `set[Decimal]` | none | none |
| `commentary_problems(commentary, claim_texts)` | pure function | `str`, `Sequence[str]` | `list[str]` | none | none |
| `print_failed_notice(verification)` | CLI helper | `VerificationResult` | stderr lines | none | none |
| `factcheck run <PATH\|->` | CLI command | article path or stdin, `--json` | table + summary panel + footer, or JSON | none | exit 2 bad input/config/prompt; exit 1 LLM failure, failed claims, or check failure |

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| `count_sentence` | the counts | `verification.totals` (computed in code, spec 0003 AC-12) |
| `synthesize_report` | `verdicts_json` `idx`, `claim` | `extraction.claims` (`idx`, `text`), joined on `claim_id` |
| `synthesize_report` | `verdicts_json` `verdict`, `confidence` | `ClaimVerdict.verdict`, `ClaimVerdict.confidence` |
| `synthesize_report` | `article_text` in the prompt | the `article_text` argument, LF normalized and stripped (same as `article_id_for`) |
| `synthesize_report` | `problems` on retry | `commentary_problems` of attempt 1, or `[]` after `LLMBadOutput` |
| `commentary_problems` | allowed numbers | `numbers_in` of every `claim` string in `verdicts_json` |
| `Report` | `commentary` | `SynthAnswer.commentary` of the passing attempt, stripped |
| `Report` | `summary` | `count_sentence(totals) + " " + commentary`; or the fixed template sentence (AC-2) |
| `Report` | `model`, `prompt_id`, `raw_response` | passing attempt's `LLMResult` |
| `Report` | `tokens_in`, `tokens_out` | sum of each attempt's `LLMResult` tokens; 0 for a `LLMBadOutput` attempt |
| `Report` | `latency_ms` | `time.perf_counter`, per AC-9 |
| `factcheck run` | table rows, footer lines 1 to 3 | existing `verification_table` and `verification_footer` (spec 0003 AC-14) |
| `factcheck run` | footer line 4, panel | `Report` fields |
| `factcheck run` | `report_error`, exit code | `verification.totals.failed` and the caught exception type (AC-13, AC-14) |

**Key invariants**:
- Every count a reader sees is written by code; the model never states one that survives the check.
- A `Report` exists only when every claim is `verified` and the commentary passed `commentary_problems` (or it is the zero claims template).
- At most 2 synth calls per run.
- `synthesize_report` never writes IDs, spans, or verdicts; it reads them.

**Security model**: a local CLI on trusted input (BRIEF: v1 assumes a trusted source). The article enters a third prompt, so prompt injection risk is the same as in extraction, deferred to v2 there too. The OpenAI key comes from the existing `Settings`. No article, claim, commentary, or summary text is logged (AC-15), and rejected commentary is never printed (AC-14).

**Configuration required**: none new. The existing `FACTCHECK_SYNTH__MODEL`, `__EFFORT`, `__PROMPT`, and `__MAX_OUTPUT_TOKENS` settings (spec 0001) govern the step.

**Critical test scenarios**:
- Happy path: fake client returns commentary quoting a year from a refuted claim. The `Report` summary starts with the count sentence, `attempts = 1`, and `run` exits 0. Verifies **AC-3**, **AC-4**, **AC-9**, **AC-12**.
- Count sneaks in: first commentary says `Two of the claims were refuted`; the retry's rendered message lists `commentary states a claim count`; the retry passes with `attempts = 2`. Verifies **AC-6**, **AC-7**.
- Double failure: both attempts invent `1868`, giving `SummaryCheckError` with two entries. `run` prints the table, no panel, `report_error = "summary_check_failed"`, exit 1. Verifies **AC-7**, **AC-13**, **AC-14**.
- Mixed retry: `LLMBadOutput` (identical retry messages) then a check failure gives `SummaryCheckError` with entries `("LLMBadOutput", ())` and `(None, (...))`. Verifies **AC-7**.
- Skipped synthesis: one claim `failed` means zero synth calls, `report` null, `report_error = "claims_failed"`, exit 1, and `verify`'s stderr is unchanged. Verifies **AC-11**, **AC-13**, **AC-14**.
- Zero claims: template report, no synth call, exit 0. Verifies **AC-2**, **AC-12**.
- Scanner table and `count_sentence` (singular, zeros). Verifies **AC-3**, **AC-5**.
- Auth/permission: not applicable (local CLI, no users).

## Build plan

Ordered as a skateboard: get `factcheck run` printing a real summary end to end first, then harden the check and the failure paths.

1. Models and prompt: `SynthAnswer`, `ReportSource`, `Report` with its validator, `count_sentence`, and the draft `prompts/synth/v1.j2`, satisfies **AC-3**, **AC-9**, **AC-10**
2. Thin `synthesize_report()` (preconditions, zero claims template, rendering, one call, `Report` build), and the `factcheck run` command with table, panel, footer, `--json` with `report_error`, the up front prompt check, and the failed claims skip via the shared `print_failed_notice`. End to end on the fake client, satisfies **AC-1**, **AC-2**, **AC-4**, **AC-11**, **AC-12**, **AC-13**, **AC-14**
3. The commentary check: `numbers_in` and `commentary_problems`, wired into the shared retry with problems fed back, `SummaryCheckError`, `LLMError` propagation, synthesis exit codes, and logging, satisfies **AC-5**, **AC-6**, **AC-7**, **AC-8**, **AC-14**, **AC-15**
4. Offline tests (scanner table, retry paths, CLI output and exit codes, `verify` stderr unchanged), then a live run on `sample.md` and `prompts lock` for `synth@v1`, satisfies **AC-1** to **AC-16**

## Consequences

**Positive**:
- Release 1 is complete: one command fact checks an article end to end.
- Counts are right by construction; the check is small, pure, and reusable by the eval harness.
- The verdicts you paid for are always printed, and `report_error` tells scripts why a report is missing.

**Negative / tradeoffs**:
- The prompt departs from BRIEF §5.3's wording. BRIEF should get a note pointing here.
- Every summary opens with the same formulaic count sentence.
- A count written without "claim" nearby ("2 were refuted") passes when 2 appears in some claim. It still sits after the correct code written sentence, so a reader sees both.
- Any failed claim means no summary for that run. There is no claim level retry until the worker (#10).
- A third model call per article, plus a possible retry.

**Neutral**:
- `factcheck verify` stays as the verify only debugging command, with a small refactor to share `print_failed_notice`.
- `Report` is shaped for the `reports` table in #8 (`prompt_id`, `model`, tokens, raw response, `commentary`).

## Follow-up

- [ ] Eval harness (#7): track the commentary rejection rate per `synth@vN` and which problem fires most.
- [ ] Data model (#8): persist `Report`; decide whether a `SummaryCheckError` is stored as a failed report row or only as the article's error.
- [ ] BRIEF §5.3: add a note that spec 0004 replaces its prompt and the "use the totals" rule.

## Rationale

Context, options, and the reasoning behind each small call: see [rationale.md](rationale.md).
