# Eval datasets: labelling guide

These are the hand labelled articles the eval harness scores against. Design: [spec 0005](../../docs/specs/0005-eval-datasets/index.md). This guide is how you add or change an item without breaking a frozen version.

## Layout

```
evals/datasets/
  README.md            this guide
  lock.json            frozen versions (written by `factcheck evals lock`, never by hand)
  seeded/
    dataset.toml       version, description, labelled_on
    marie-curie/
      article.md       exactly what the pipeline reads
      labels.toml      the expected claims and the traps
  adversarial/
    dataset.toml
    opinion-paris/
      article.md
      labels.toml
```

The item ID is the folder name: lowercase letters, digits, and single `-` between words (`marie-curie`). An item folder holds exactly those two files. Names starting with `.` are ignored. Anything else is reported as a problem.

`dataset.toml` holds three keys and nothing else:

```toml
version = 1                      # a whole number, 1 or more
description = "What this set is for."
labelled_on = 2026-12-15         # a bare TOML date (no quotes, no time): the day you checked the facts
```

The set's reference is `<folder>@v<version>`, for example `seeded@v1`. Every score the harness saves names this reference and its fingerprint.

## An annotated `labels.toml`

```toml
# category = "compound"          # adversarial items only (see the categories below)
notes = "history; facts checked against Wikipedia (Marie Curie) on 2026-12-15"   # optional, free text

[[claims]]
key = "born-year"                # unique in this item, same rules as an item ID
text = "Marie Curie was born in 1869."               # the atomic claim, written as a full sentence
quote = "She was born in Warsaw in 1869"             # copied from article.md, character for character
verdict = "refuted"              # supported | refuted | unverifiable
# tier = "required"              # required (the default) | optional
must_mention = ["Curie"]         # words the extracted claim must contain (see below)
seed = { original = "1867", kind = "date" }          # only on a fact you changed on purpose

[[must_not_extract]]             # a trap: text that must not become a claim
quote = "Curie is easily the most inspiring scientist who ever lived."
kind = "opinion"                 # opinion | prediction | tautology | other
```

Rules the checker enforces, so you don't need to remember them:

- **Quotes** are copied exactly from the article: no leading or trailing spaces, and each one must appear **exactly once** in the article. If a phrase appears twice, quote a longer piece that is unique. You never type an offset; the checker computes every span.
- Several claims may share one quote. That is how you split a compound sentence into atomic claims.
- No two claims in an item have the same `text`, and no two share a `key`.
- A trap's quote must not overlap any claim's quote or another trap's. A passage is either a claim or a trap, never both.
- Unknown keys are errors, so a typo like `verdcit` is caught instead of silently ignored.
- The article must be UTF-8 in Unicode NFC (an editor's normal output), not empty, and under the article size limit.

## Verdicts and tiers

| Verdict | Use it when |
|---|---|
| `supported` | the claim is true, and you checked it against Wikipedia on `labelled_on` |
| `refuted` | the claim is false. In the seeded set every refuted claim is one you changed on purpose, with a `seed` |
| `unverifiable` | nobody can check it: an invented private detail about a clearly fictional person |

| Tier | Meaning |
|---|---|
| `required` | a good extractor must find this claim. Recall is scored on these |
| `optional` | a reasonable extractor may or may not split it out this way. Finding it is not an error, missing it is not a miss |

Use `optional` for borderline calls (a background clause, a claim that overlaps a required one) rather than forcing a yes or no.

## `must_mention` and traps

**`must_mention`** checks coreference. When the quote says "She moved to Paris", the extracted claim should still say who moved. List the name the claim must contain. Each entry must appear in the claim `text` and in the article, but **not** in the quote (otherwise the check proves nothing).

**Traps** (`[[must_not_extract]]`) are passages that look like claims but are not checkable facts:

- `opinion`: a judgement stated as fact ("the best city in the world")
- `prediction`: a claim about the future ("will surely keep growing")
- `tautology`: true by definition ("a bachelor is unmarried")
- `other`: anything else that should not be extracted (a question, an instruction)

## The two sets

### `seeded`: deliberately changed facts

Wikipedia style paragraphs on well known topics. Targets per item (the CI test checks the numbers, counting required claims only):

- **8 to 12 required claims**
- **2 or 3 seeded**: required, refuted, with `seed.original` holding the true value and `seed.kind` one of `date`, `number`, `name`, `place`
- **1 or 2 unverifiable**: an invented detail about a clearly fictional person
- no `category`

Across the set: 12 items, 2 each from science, history, geography, arts, sports, and business.

### `adversarial`: known extraction traps

Short paragraphs (3 to 6 sentences): one trap plus ordinary checkable claims. Each item has a `category`, at least two required claims, and passes its category's check:

| Category | What it tests | The item must contain |
|---|---|---|
| `opinion_as_fact` | an opinion phrased as a fact | a trap of kind `opinion` |
| `tautology` | a sentence true by definition | a trap of kind `tautology` |
| `prediction` | a statement about the future | a trap of kind `prediction` |
| `pronoun_chain` | "she ... her ... it" across sentences | a claim with `must_mention` |
| `repeated_name` | two people or things sharing a name | a claim with `must_mention` |
| `compound` | one sentence holding several facts | a quote shared by two or more claims |
| `false_conclusion` | true premises, false conclusion | a required supported claim and a required refuted claim |
| `typography` | curly quotes, dashes, accents | a claim quote with a character outside ASCII |

Two items per category, 16 in all. The `typography` and `prediction` items, and one `opinion_as_fact` item, reuse the traps from `tests/fixtures/articles/sample.md` (curly quotes, a prediction, an opinion stated as fact) in fresh text.

## The truth rule

Only label facts that will not drift: births, deaths, founding dates, discoveries, geography, completed events. Skip office holders, records, populations, prices, and anything with "current" in it. Check every `supported` claim against Wikipedia on the day you set as `labelled_on`. Unverifiable claims are about invented people only, never about a real private person.

## Drafting workflow

You may have an LLM draft the paragraph, then you own every label:

1. Draft the paragraph from facts you list (not by pasting Wikipedia text).
2. Check every fact against Wikipedia yourself. Fix or drop anything you can't confirm.
3. Make the seeded changes **by hand**, and write the true value in `seed.original`.
4. Add the invented detail about a fictional person.
5. Write `labels.toml`, copying quotes straight from `article.md`.
6. Run `uv run factcheck evals check` until it is clean.

## The bump, edit, check, lock cycle

A locked version is frozen: changing any byte of its files (even a comment or a space) makes `evals check` fail. This is on purpose: a score is only comparable to another score on the same bytes.

- **Before the first lock** you can edit freely. Run `uv run factcheck evals check` as you go.
- **To freeze** a set: `uv run factcheck evals lock` (or `--set seeded`). Commit `lock.json` with the data.
- **To change a locked set**: bump `version` in its `dataset.toml` (so `seeded@v1` becomes `seeded@v2`), make your edits, run `evals check`, then `evals lock`. The old entry stays in `lock.json` as history.
- A typo fix in a locked set is still a bump. Scores on `v1` and `v2` are then not comparable, and that is the honest outcome.

`evals check` and `evals lock` make no LLM call and need no API key. Exit code 0 means clean, 2 means a problem (each one printed on its own line, naming the item and the claim key or trap).
