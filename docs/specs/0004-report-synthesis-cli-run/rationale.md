# 0004. Report synthesis with code written counts, and the `factcheck run` command: rationale

Decision record for [index.md](index.md). `/develop` doesn't need this file.

## Context

Features #3 and #4 turn an article into claims and then into verdicts with vote breakdowns, but nothing yet tells a reader what it all adds up to. BRIEF §5.3 sketches a synthesis prompt ("treat all verdicts as final", "use the totals exactly as given"). It also says counts are computed in code and checked in code, but it doesn't say what "checked" means or what happens when the check fails.

Checking model written counts after the fact is weaker than it looks. The summary is meant to name the most significant claims, and claims carry their own numbers (a year, "two different sciences"). Any rule loose enough to allow those numbers also lets a wrong small count through when the same number appears in some claim. Short articles have small totals, so that covers most wrong counts. A correct number under the wrong label ("2 supported" when 2 were refuted) passes any per number check. Models also write counts as words ("three claims") as often as digits.

The synthesis step also sits after two steps that can end badly. Verification can leave claims `failed` (an outage, not a judgment, per spec 0003), and extraction can legitimately find zero claims (an opinion piece). BRIEF §4 refuses to synthesise while any claim is unverified, and a summary of zero claims has nothing for a model to say.

Finally, the skateboard goal for Release 1 is one command that fact checks an article end to end. Today you need `factcheck verify` and have no summary. The scope's Done when line asks for one command that prints claims, verdicts, votes, and the summary, with the summary's numbers checked in code against the real totals.

## Options considered

### Option 1: Code writes the count sentence, the model writes commentary without counts

Code builds the first sentence from the totals. The model adds 1 to 3 sentences on the significant claims, told to state no counts. Code rejects commentary holding a claim count phrase or a number found in no claim. One retry, with the problems fed back; on a second failure, no summary and exit 1.

**Pros**:
- Counts are correct by construction: no wrong count, no label swap, no missing total.
- The model keeps the one job only it can do, judging which claims matter.
- The check shrinks to two simple rules, and feeding problems back makes the retry useful.

**Cons**:
- Departs from BRIEF §5.3's wording (no totals in the prompt, no "use the totals exactly as given").
- The count sentence reads the same in every report.
- A count stated without the word "claim" nearby ("2 were refuted") passes if 2 appears in some claim. It still can't change the code written count sentence before it.

### Option 2: Model writes all the prose, code checks every number against totals and claim text

The BRIEF prompt as written. Each number in the summary must be a total or appear in a claim, and the total must be stated.

**Pros**:
- Keeps the BRIEF prompt and the most natural prose.

**Cons**:
- Wrong small counts pass whenever the same number appears in any claim (the sample article's "two different sciences" admits 2), so it misses exactly the errors it's meant to catch on short articles.
- Label swaps pass, and the "total stated" rule leaks the same way.

### Option 3: Prose with placeholders that code fills in

The model writes `{refuted}` style placeholders and code substitutes the counts.

**Pros**:
- Counts are correct by construction, as in Option 1.

**Cons**:
- Placeholder prose is brittle (unknown or misspelled placeholders), and bare numbers outside placeholders still need a scan.
- More moving parts than Option 1 for the same guarantee.

### Option 4: Summary written entirely in code

A template states the totals and lists the refuted claims. No LLM call.

**Pros**:
- Free, deterministic, always correct.

**Cons**:
- Can't judge which claims are "most significant", the one thing BRIEF asks the model for.
- Drops the `synth@v1` prompt this project wants to version and evaluate.

## Rationale

BRIEF says counts are computed in code, and that numbers in the summary must match the real totals. The surest way to meet both is to never let the model write a count. An independent cross check of an earlier draft (Option 2) showed why checking after the fact falls short. Claim text is full of small numbers, so any rule that allows numbers quoted from claims also allows wrong counts that happen to share them, and short articles have small counts. Option 1 removes the problem instead of policing it. Option 3 gives the same guarantee with more fragile parts, and Option 4 gives up the judgment the model is there for.

The commentary check still matters: it keeps the model from sneaking counts back in or inventing figures. A count phrase rule ("number near the word claim") catches the usual way a model states a count. The "only numbers from claims" rule lets the commentary quote a year from a refuted claim while catching made up figures. Feeding the problems back on retry matters because a rejected commentary is usually a style habit, not sampling noise. An identical retry tends to repeat it.

On failure, honesty beats a fallback. A commentary that fails twice points at a prompt problem, which the eval harness (#7) should see as a failure. The verdicts you paid for are still printed and `report_error` says why the report is missing. Skipping synthesis when any claim failed follows BRIEF §4, which refuses to report on an incomplete verdict set, and it keeps "failed" out of the prompt entirely.

Small calls made in this spec, each with its runner up:
- **Output layout**: table, then a summary panel, then the footer with a fourth `report` line. The footer stays last, as in `verify`. Runner up: summary after the footer, which buries it under the metadata.
- **Number normalization**: thousands commas only, compared as `Decimal`, so `1,867`, `1867`, and `1867.0` match. Runner up: string comparison, which would reject `1,867` against a claim reading `1867`.
- **Up front prompt check**: render both `verify@v1` and `synth@v1` before extract, so a missing synth prompt costs nothing. Runner up: render synth just before its call, which wastes the extract and verify spend.
- **Retry feedback inside `synth@v1`**: the problems block lives in the versioned template behind `{% if problems %}`, so all prompt text stays in Jinja and is locked. Runner up: a separate `synth_retry@v1` prompt, one more file to version for one paragraph.
- **Live test**: one end to end run on the existing `sample.md` fixture. Runner up: a dedicated synthesis fixture with hand set verdicts, deferred to the eval datasets (#6).
