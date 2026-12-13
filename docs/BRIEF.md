# Fact-Checking Agent: Project Brief

A service that takes an article, extracts its factual claims, verifies each one with several LLM votes, and returns per-claim verdicts plus a short summary. The goal is to get the harness right: a multi-step LLM pipeline with structured output, parallel calls, partial failure, retries, idempotency, voting and evals.

---

## 1. Problem and scope

**Input:** an English article with 5–30 verifiable factual claims.
**Output:** for each claim, a verdict (`supported | refuted | unverifiable`), a confidence, a short justification, the vote breakdown, and the text span in the article (so a UI can highlight it). Plus a 2–4 sentence summary of the whole article.

| In scope (v1)                                                                     | Out of scope (v1, added later)                                 |
| --------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| Verify using the **model's internal knowledge**                                   | Web search as a tool (v2)                                      |
| **Majority voting** (self-consistency) for each claim                             | Multi-agent patterns                                           |
| **Correctness over latency**, including under partial failure and non-determinism | Guardrails for untrusted input (assume a trusted source in v1) |

### What counts as a factual claim

A claim is **non-opinionated and independently checkable**:

- "New Delhi is the capital of India" ✅
- "X is a good boy" ❌ (opinion)

The extraction prompt must define this explicitly; "extract claims" alone gives arbitrary results.

**An atomic claim** is one fact that can be verified independently and is **self-contained** (references resolved, no pronouns pointing outside the claim).

- Source text: "Sachin Tendulkar is a great cricketer. He has 100 international centuries."
- Claim: "Sachin Tendulkar has 100 international centuries." (opinion dropped, "he" resolved)

---

## 2. Requirements and numbers

### Functional

1. Submit an article and get an ID back right away.
2. Pipeline: **extract atomic claims → verify each with k votes → synthesise a report**.
3. Check status and fetch the result: per-claim verdicts with spans, plus the summary.
4. No starvation: enough capacity for peaks and bursts.

### Non-functional

- Load: **~1 article/min** average (1,440/day), **avg 20 claims**, **peak 20 articles in flight**.
- Latency: not latency-critical, **~90 s budget** per article.
- Correctness > latency. Must survive partial failure and resume without redoing work.

### LLM calls per article

```
1 (extract, sequential) + k·n (verify, parallel) + 1 (synthesise, sequential)
k = 3 votes, n = 20 claims  →  1 + 60 + 1 = 62 calls
```

The two sequential calls set the latency floor. Expect **~20–40 s per article** with bounded parallelism, given LLM tail latency and retries.

### Storage

| Item              | Size                |
| ----------------- | ------------------- |
| Metadata          | ~500 B              |
| Claims            | ~1 KB each          |
| Raw article       | ~20 KB              |
| Raw LLM responses | ~2 KB × 60 ≈ 120 KB |
| **Per article**   | **~140 KB**         |

~200 MB/day, ~73 GB/year. Small enough to share an existing database rather than provision a new one.

### Tokens and cost (rough)

| Call       | Input                          | Output                  | Count |
| ---------- | ------------------------------ | ----------------------- | ----- |
| Extract    | ~5K (a 20 KB article) + prompt | ~2K (20 claims as JSON) | 1     |
| Verify     | ~300–400                       | ~100                    | 60    |
| Synthesise | ~2–3K                          | ~200                    | 1     |
| **Total**  | **≈ 30–35K tokens/article**    |                         |       |

- **Steady state:** ~62 calls/min, about 1 a second.
- **Peak:** 20 articles × 60 verify calls = **1,200 calls in a burst**. This is what hits rate limits; size concurrency against the provider's RPM/TPM limits.

---

## 3. Architecture

```mermaid
flowchart LR
  U[Client] -->|POST /articles| API[API service]
  API -->|insert article, status=queued<br/>+ outbox row, one transaction| DB[(Postgres:<br/>articles, claims, votes, reports)]
  DB -->|outbox relay / CDC| Q[[Queue]]
  Q --> W[Workers<br/>min..max, max capped by LLM rate limit]
  W -->|1 · extract| L1((LLM))
  W -->|2 · k votes per claim, bounded parallel| L2((LLM / several models))
  W -->|3 · synthesise| L3((LLM))
  W -->|persist after every step| DB
  U -.->|GET /articles/id · poll or SSE| API
```

**Design decisions:**

- **Async.** The API stores the article, enqueues it and returns `processing`. The client polls or subscribes over SSE. The bottleneck is the external rate limit, not compute.
- **Write to the DB and enqueue atomically** (transactional outbox or CDC). Otherwise a crash between the two leaves an article that is never processed.
- **Workers autoscale on queue length, with the maximum capped by the LLM rate limit.** Uncapped autoscaling just produces more 429s.
- **One article per worker** as the default.
- **Persist claims as soon as they're extracted**, for resumption after a crash, observability, and showing users what's being checked. The pipeline is idempotent through stored state.
- **One verify call per claim, in parallel.** Batching several claims per call risks dropped items; if batching, check the count returned and retry the missing ones.
- **429s:** exponential backoff with jitter, respect `Retry-After`, keep in-flight calls under the limit (semaphore, not fixed batches).
- **Queue choice:** for long LLM jobs, SQS needs the visibility timeout extended with a heartbeat; Kafka parallelism = number of partitions; a Postgres-backed queue (`SELECT … FOR UPDATE SKIP LOCKED`) avoids extra infrastructure for a prototype.
- **No claim dedup early.** It only pays off with homogeneous input.

### Data model (starting point)

```text
articles(id, body, status, created_at, updated_at, error)
  status: queued → extracting → verifying → synthesising → done | failed

claims(id, article_id, idx, text, quote, span_start, span_end, status, verdict, confidence, created_at)
  status: pending → verified | failed
  -- id generated in code (never by the LLM); idx = order in the article

votes(id, claim_id, model, attempt, verdict, confidence, justification, raw_response, latency_ms, tokens_in, tokens_out)

reports(article_id, summary, supported, refuted, unverifiable, prompt_versions, created_at)
```

- Store **prompt version and model ID on every vote and report**, so any result can be explained and reproduced.

### API

```text
POST /articles                  {body}            → 202 {id, status}
GET  /articles/{id}                               → status + claims + report (when done)
GET  /articles/{id}/events      (SSE)             → status changes, claim verdicts as they land
```

---

## 4. Pipeline

```python
async def process(article_id):
    article = db.get_article(article_id)

    # 1. Extract: only if not already done (resumption)
    if not db.has_claims(article_id):
        db.set_status(article_id, "extracting")
        raw = await llm(EXTRACT_PROMPT_V1, article.body, schema=ClaimList)
        claims = [locate_span(article.body, c) for c in raw.claims]  # offsets computed in code
        db.insert_claims(article_id, claims)                          # IDs assigned here

    # 2. Verify: bounded concurrency, only pending claims
    db.set_status(article_id, "verifying")
    sem = asyncio.Semaphore(MAX_IN_FLIGHT)          # sized from the provider's rate limit
    pending = db.claims(article_id, status="pending")
    await asyncio.gather(*(verify_claim(c, sem) for c in pending))

    # 3. Check completeness in code, not via the LLM
    missing = db.claims(article_id, status__ne="verified")
    if missing: raise Retryable(f"{len(missing)} claims unverified")

    # 4. Synthesise
    db.set_status(article_id, "synthesising")
    report = await llm(SYNTH_PROMPT_V1, db.verdicts(article_id), temperature=0.2)
    db.save_report(article_id, report); db.set_status(article_id, "done")

async def verify_claim(claim, sem):
    votes = []
    for i in range(K):
        async with sem:
            votes.append(await with_retry(lambda: llm(VERIFY_PROMPT_V1, claim.text, schema=Verdict)))
    db.save_votes(claim.id, votes)
    db.set_verdict(claim.id, majority(votes), confidence=agreement(votes))
```

**Pipeline rules:**

1. **Content-addressed ID** (`hash(article_text)`): resubmitting the same article returns the stored report with no LLM calls.
2. **Flat task list:** each task is one _(claim, sample)_ pair, so a failed vote is retried without redoing the claim's other votes.
3. **Resume from any state**, not just `done`: if claims exist, skip extraction (extraction is non-deterministic, so re-running it gives a different claim list).
4. **Persist each vote as it completes**, keyed by `(article_id, claim_id, sample_index)` with a unique constraint; on resume, run only the missing tasks.
5. **`extracting` and `failed` statuses**, with the error and a retry count, so a poison article doesn't loop forever.
6. **Lease on the article** (insert-if-absent or row lock) so a double submit doesn't start two runs.
7. Identical text from different users shares one result. Revisit if articles can be private.

---

## 5. Prompts

Version every prompt (e.g. `extract@v1`) and run the eval set on each change.

### 5.1 Claim extraction (the most important prompt)

```text
You are a precise fact-checking assistant.

Given the article below, extract every atomic, verifiable factual claim.

Rules:
- Include only objective, checkable facts (names, dates, numbers, events, attributions).
- Exclude opinions, predictions, rhetorical questions, and tautologies.
- One fact per claim. Split compound sentences into separate claims.
- Each claim must be self-contained: resolve every pronoun and reference to the
  entity it refers to (coreference resolution). "He scored 100 centuries" →
  "Sachin Tendulkar scored 100 international centuries".
- For each claim, also return `quote`: the exact, unmodified substring of the
  article the claim comes from.

<article>
{{article_text}}
</article>
```

```python
class ExtractedClaim(BaseModel):
    text: str    # self-contained, coreference-resolved claim
    quote: str   # exact substring of the article, used to compute the span in code

class ClaimList(BaseModel):
    claims: list[ExtractedClaim]
# claim_id, span_start, span_end are added in code after parsing
```

- **Code assigns claim IDs, not the LLM.**
- **Spans are computed in code** from `quote` (`article.find(quote)`, then fuzzy match, else `null`). LLMs count characters badly.
- Use the provider's structured-output mode with the Pydantic schema.

### 5.2 Verification

```text
You are a fact-checking assistant with broad world knowledge.

Evaluate the following claim and return a verdict.

<claim>{{claim_text}}</claim>

Verdicts:
- SUPPORTED: the claim is accurate based on your knowledge
- REFUTED: the claim is demonstrably false based on your knowledge
- UNVERIFIABLE: you lack sufficient knowledge to evaluate the claim, or it is ambiguous

Rules:
- Do not hedge. Pick the single best verdict.
- If you are uncertain, prefer UNVERIFIABLE over a low-confidence SUPPORTED or REFUTED.
```

```python
class Verdict(BaseModel):
    verdict: Literal["SUPPORTED", "REFUTED", "UNVERIFIABLE"]
    confidence: float = Field(ge=0, le=1)
    reasoning: str  # 1–3 sentences
```

- **Confidence comes from vote agreement** (3/3 = high, 2/1 = medium); the model's self-reported number is a secondary signal only.
- Reasoning comes after the verdict. Optionally test reasoning-first and measure the difference.

### 5.3 Report synthesis

```text
You are a fact-checking editor writing a summary of findings.

Below are an article and the final verdicts for each factual claim extracted
from it, with pre-computed totals. Write a 2–4 sentence summary paragraph for a
reader who wants to know:
- how many claims were checked
- how many were supported, refuted, or unverifiable
- which refuted or unverifiable claims are most significant

Rules:
- Do not re-adjudicate any verdict. Treat all verdicts as final.
- Use the totals exactly as given.
- Do not quote the article verbatim.
- Be concise and neutral in tone.
- Return only the summary paragraph, no preamble.

<article>
{{article_text}}
</article>

<totals>{{totals_json}}</totals>

<verdicts>
{{verdicts_json}}
</verdicts>
```

- **"Treat all verdicts as final" is essential.** Without it, models override the majority vote.
- Low temperature (0–0.5).
- **Counts are computed in code** and passed in; check in code that numbers in the summary match.

---

## 6. Failure handling

| Failure                                      | What happens                        | Handling                                                                                                                           |
| -------------------------------------------- | ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| 429 / rate limit                             | Burst of calls rejected             | Exponential backoff with jitter. Semaphore sized from the provider's limit. Respect `Retry-After`                                  |
| Timeout / 5xx                                | One vote missing                    | Retry in code, with a cap on attempts                                                                                              |
| Malformed JSON                               | Parse fails                         | Structured-output mode with a Pydantic schema. If it still fails, retry once, then mark the vote failed                            |
| Fewer verdicts than claims (batched mode)    | Silent data loss                    | Compare the count in code and retry the missing claims                                                                             |
| Worker crashes mid-article                   | Partial state                       | Resume from stored state: skip claims and votes already done                                                                       |
| Message redelivered (at-least-once delivery) | Two workers on one article          | Every step idempotent: `INSERT … ON CONFLICT DO NOTHING`, row lock or lease on the article, heartbeat to extend visibility timeout |
| Extraction returns 0 claims                  | Empty report                        | Legitimate (opinion piece) or a failure. Log and flag for review rather than retrying blindly                                      |
| Quote not found in article                   | Can't highlight                     | Fuzzy-match. If that fails, keep the claim with `span=null` and count it in evals                                                  |
| No majority (all k votes differ)             | No verdict                          | Use an odd k. If all differ, return `unverifiable` or add a tie-breaker vote                                                       |
| Untrusted article text (v2)                  | Prompt injection inside the article | Delimiters plus an input classifier. v1 assumes a trusted source                                                                   |

---

## 7. Design trade-offs

| Decision        | Options                                       | Choice                                                                                                                                                        |
| --------------- | --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Sync vs async   | Streaming sync, or queue + poll/SSE           | Async: bursts exceed rate limits and correctness comes first                                                                                                  |
| Queue           | Postgres `SKIP LOCKED`, Redis, SQS, Kafka     | Postgres-backed for the prototype (no extra infra); see open decisions                                                                                        |
| Votes           | Same model k times vs k different models      | Start with one model. Same-model voting fixes random errors, not systematic ones (3/3 can agree and be wrong), which is the case for cross-model voting later |
| Weighted voting | Trust a domain-strong model more              | Learn weights from the eval set rather than picking them by hand                                                                                              |
| Verify batching | One call per claim vs several claims per call | One per claim. If batched, validate the count and retry                                                                                                       |
| Synthesis       | LLM vs deterministic template                 | LLM for the prose only; counts always come from code                                                                                                          |
| Dedup           | None / exact / semantic                       | None in v1                                                                                                                                                    |

Also track the **unverifiable rate** per model and prompt version: "prefer unverifiable when uncertain" can make the system look accurate by abstaining.

---

## 8. Milestones

| #      | Milestone                                                                                                                 | Done when                                                                                                       |
| ------ | ------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| **M0** | **Spike script.** One file: extract → verify ×3 → majority → print a table. No DB                                         | Runs end to end on one article                                                                                  |
| **M1** | **Eval set and harness** (§9). Run it on every prompt or model change; store scores with the prompt version               | Baseline numbers for extraction and verification                                                                |
| **M2** | **Service.** FastAPI + Postgres + queue + worker. Statuses, persistence after every step, polling endpoint                | Submit 5 articles concurrently; all finish; results are queryable                                               |
| **M3** | **Failure hardening.** Fault injection: random 429s, timeouts, worker kill -9 mid-article, duplicate delivery             | Every article still finishes correctly. No duplicate votes. Already-verified claims aren't re-run after a crash |
| **M4** | **Cross-model voting.** 2–3 providers, weighted vs unweighted                                                             | A comparison table: accuracy, cost, latency per article                                                         |
| **M5** | **v2: web search tool.** Search evidence for each claim, majority vote over the top results. Policy for when search fails | v1 vs v2 comparison on the same eval set                                                                        |
| **M6** | **Observability.** Traces (Langfuse or similar), tokens, cost per article, p50/p95 latency                                | One query answers "what did article X cost and why was it slow"                                                 |
| **M7** | **UI and SSE.** Highlight spans by verdict colour; stream verdicts as they arrive                                         | Working demo                                                                                                    |

Shortest path to a working result: **M0 → M1 → M3** (hardening the spike script before the service exists). M2 and M7 make it a complete product.

---

## 9. Evals

### Datasets

1. **Seeded articles (main set).** 10–20 Wikipedia-style paragraphs with some facts deliberately changed (dates, numbers, names), so true/false is known. Hand-label the expected claim list for each.
2. **FEVER.** Established fact-verification dataset with `SUPPORTS / REFUTES / NOT ENOUGH INFO` labels, mapping directly to the three verdicts. For testing the verify step at scale.
3. **Adversarial set.** Opinions dressed up as facts, tautologies, pronoun chains, compound sentences, true facts with a false conclusion.

### Metrics

| Step         | Metric                                                                                                                                                         |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Extraction   | Recall (expected claims found), precision (no opinions or tautologies), atomicity (one fact per claim), coreference correctness, span-located rate             |
| Verification | Accuracy against labels, confusion matrix, **unverifiable rate**, vote agreement, accuracy by agreement level (are 3/3 votes actually more accurate than 2/1?) |
| Synthesis    | Counts match the verdicts (checked in code), no verdict overridden, length within 2–4 sentences                                                                |
| System       | Cost and tokens per article, p50/p95 latency, retries per article, completion rate under fault injection                                                       |

Evaluate extraction separately: verification can't fix a claim that was never extracted.

---

## 10. Open decisions

- [x] Language and stack: Python, FastAPI, Pydantic, Postgres, asyncio.
- [ ] Queue for the prototype: Postgres `SKIP LOCKED` (simplest), Redis, or SQS via LocalStack.
- [ ] Models: which provider(s) for extraction (stronger model) and verification (cheaper model is fine, many calls). Cross-model voting needs at least two providers' API keys. (I have OPENAI_API_KEY)
