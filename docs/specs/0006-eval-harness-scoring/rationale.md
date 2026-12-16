# 0006. Rationale: eval harness with an LLM judge for claim matching

Decision record for [index.md](index.md). `/develop` builds from `index.md`; this file explains why.

## Context

Release 1 ships a pipeline that extracts claims, verifies each with k votes, and writes a summary. Spec 0005 added two locked, hand labelled datasets: `seeded@v1` (12 items) and `adversarial@v1` (16 items), with 212 expected claims in total. Each expected claim has a stable key, a verdict, a tier, and a gold span, and there are traps for text that must not become a claim. Nothing yet turns pipeline output and labels into numbers. So every prompt or model change is judged by reading output by eye, which is exactly what BRIEF M1 says to stop doing.

Scoring verification is mechanical: a claim has a label, the pipeline gives a verdict, and you compare them. Scoring extraction is not. The extractor writes its own wording ("Fleming, who was Scottish, was a physician"), and that has to be lined up with labelled claims written by a person ("Alexander Fleming was Scottish.", "Alexander Fleming was a physician."). The compound items put five expected claims on one shared quote, so the quote and the gold span can't say which claim is which. Recall, precision, atomicity, and coreference all depend on getting this lining up right. A matcher that is wrong in a consistent way produces confident, misleading numbers, which is worse than having none.

Other forces: the project's goal is to learn how to build an LLM harness well (structured output, strict validation, retries, evals). Every run spends real money (a full pass is about 700 calls). Postgres arrives only in Release 3. The datasets are small enough that deltas of a few points may be noise. Scores must stay comparable across prompt versions, which means each number has to name the data, prompts, and models it came from.

If nothing is decided, Release 2's purpose (baseline numbers before hardening and before v2 web search) goes unmet, and the M5 comparison "v1 vs v2 on the same eval set" has nothing to compare against.

## Options considered

### Option 1: LLM judge maps claims, code computes scores

One structured `judge@v1` call per item gets the article, the expected claims (key and text), the traps, and the extracted claims, and returns which expected keys (or which trap) each extracted claim states. Code validates the map strictly, retries once on a bad answer, and computes every metric from it.

**Pros**:
- Handles paraphrase, pronoun resolution, and compound splits the way a careful person would.
- Atomicity falls out of the same map (one extracted claim, several keys) with no extra call.
- Cheap: at most 28 calls per full run, small next to roughly 640 verify calls.
- Uses the same harness patterns as the rest of the project (Structured Outputs, validation in code, one retry), so building it is practice in exactly what the project is for.

**Cons**:
- Extraction scores inherit the judge's errors, and nobody measures those errors until a judge check set exists.
- Changing the judge changes extraction scores, so baselines must be keyed by the judge prompt and model too.
- Not bit for bit repeatable from run to run.

### Option 2: Deterministic matching by span overlap and fuzzy text

Candidate pairs come from overlap between the extracted span and the gold span, are scored with rapidfuzz token similarity, and are assigned one to one above a threshold.

**Pros**:
- Free and fully repeatable; no second model in the loop.
- Reuses `rapidfuzz` and the gold spans already present.

**Cons**:
- Compound items defeat span overlap (five keys, one span), and token similarity can't tell "was Scottish" from "was a physician" when both mention Fleming and penicillin.
- A threshold tuned on one item misjudges another; paraphrases and resolved pronouns drop below it.
- One to one assignment can't express a non atomic claim covering two keys, so atomicity needs a separate mechanism.

### Option 3: Hybrid, code first and the judge for leftovers

Near exact text matches are settled in code; only the unmatched pairs go to an LLM judge.

**Pros**:
- Fewer judge tokens; easy cases are repeatable.

**Cons**:
- Two matching paths that can disagree, and the code path's mistakes are hidden inside "easy" matches.
- At 28 calls per run the savings are tiny, and the complexity is permanent.

### Option 4: Embedding similarity

Both claim lists are embedded, and pairs are assigned by cosine similarity above a threshold.

**Pros**:
- Handles paraphrase better than token similarity, and is repeatable for a fixed embedding model.

**Cons**:
- Adds an embeddings API surface that `LLMClient` doesn't have.
- Cosine similarity measures topic, not "the same fact": "born in 1867" and "born in 1869" embed almost identically, and that difference is exactly what the seeded items test.
- Still needs a threshold, and still has no way to express atomicity.

## Rationale

Option 1 wins because of the specific shape of the data. The seeded items differ from the truth by a single date, number, or name, and the compound items share one quote across five keys. Both cases break any matcher that works on surface similarity (Options 2 and 4), and a hybrid (Option 3) still sends the hard cases to the judge while adding a second path to keep in step. The judge is the only option where "does this claim state that fact" is answered by something that can read. Keeping all arithmetic in code means the judge's job stays narrow and its output can be checked: a key that doesn't exist, a skipped claim, or a claim mapped to both a fact and a trap is caught and retried, never silently scored.

The judge's main risk is that its errors are not measured. That is accepted openly: baselines are keyed by the judge's prompt and model, so a judge change never passes quietly as an extraction change, and a judge check set is the first follow-up. Cost doesn't decide anything here (28 calls next to 640), and the matching rule (a key matches only when the claim states all of its fact) is written into the prompt, so recall can't be gamed by vague claims.

The other choices follow the same forces. Verification runs on gold claims because BRIEF §9 says to evaluate the steps separately, and because it makes `verify@vN` comparisons clean. JSON records and committed baselines need no new dependency, put scores next to the prompts in review, and leave room for Postgres later. Only an explicit `--save-baseline` on a complete, locked, unfiltered run can write a baseline, because a quietly replaced reference number is the failure that makes an eval harness untrustworthy. Comparison shows deltas but never fails a run: with about 30 refuted labels, a hard threshold would turn noise into red builds. Repeat runs wait until the first baselines show how big that noise actually is.
