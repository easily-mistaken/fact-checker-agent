/**
 * API fixtures for the results page (spec 0015, AC-26), typed with the generated types and built from the
 * committed Harbour Point sample: span offsets come from the sample's `indexOf`, never typed by hand.
 * The Playwright test answers routes with them, and the Vitest tests reuse them.
 */

import type { components } from "../src/lib/api.gen.ts";
import { SAMPLE_BODY, SAMPLE_CLAIMS, SAMPLE_SUMMARY } from "../src/pages/sample.ts";

type Schemas = components["schemas"];
type ArticleResource = Schemas["ArticleResource"];
type ClaimOut = Schemas["ClaimOut"];
type VoteOut = Schemas["VoteOut"];
type SampleClaim = (typeof SAMPLE_CLAIMS)[number];

export const ARTICLE_ID = "3f9a1c0e5b7d2468ace013579bdf2468ace013579bdf2468ace013579bdf2468";
export const FAILED_ID = "9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d9c8b7a6f5e4d3c2b1a0f9e8d";
export const UNKNOWN_ID = "0000000000000000000000000000000000000000000000000000000000000000";
export const MAX_ARTICLE_CHARS = 50_000;
export const BODY = SAMPLE_BODY;
export const CREATED_AT = "2026-12-23T10:00:00Z";
export const MODEL = "gpt-5.5-mini";
export const PROMPT_ID = "verify@v3";

function votesFor(claim: SampleClaim): VoteOut[] | null {
  if (claim.votes === null) {
    return null;
  }
  return claim.votes.map((vote) =>
    vote.status === "failed"
      ? {
          sample_idx: vote.sampleIdx,
          status: "failed",
          verdict: null,
          self_confidence: null,
          reasoning: null,
          error_type: "LLMTimeout",
          model: MODEL,
          prompt_id: PROMPT_ID,
        }
      : {
          sample_idx: vote.sampleIdx,
          status: "ok",
          verdict: vote.verdict,
          self_confidence: (80 + vote.sampleIdx * 5) / 100,
          reasoning: `Vote ${vote.sampleIdx + 1} weighed the record for claim ${claim.idx + 1}.`,
          error_type: null,
          model: MODEL,
          prompt_id: PROMPT_ID,
        },
  );
}

function counts(votes: VoteOut[]): Schemas["VerdictCounts"] {
  const of = (verdict: Schemas["Verdict"]) => votes.filter((v) => v.status === "ok" && v.verdict === verdict).length;
  return {
    supported: of("supported"),
    refuted: of("refuted"),
    unverifiable: of("unverifiable"),
    failed: votes.filter((v) => v.status === "failed").length,
  };
}

/** A sample claim as the API shows it, with its tally (or pending when it has none). */
export function claimOut(claim: SampleClaim): ClaimOut {
  const votes = votesFor(claim);
  const placed = claim.spanStart !== null && claim.spanEnd !== null;
  return {
    id: claim.id,
    idx: claim.idx,
    text: claim.text,
    quote: placed ? BODY.slice(claim.spanStart ?? 0, claim.spanEnd ?? 0) : claim.text,
    span_start: claim.spanStart,
    span_end: claim.spanEnd,
    span_match: placed ? "exact" : "none",
    span_score: placed ? 100 : null,
    status: claim.status,
    verdict: claim.verdict,
    agreement: claim.agreement,
    confidence: claim.confidence,
    justification: claim.justification,
    counts: votes === null ? null : counts(votes),
    votes,
  };
}

/** The same claim before any vote: what an `extraction` event lists. */
export function pendingClaim(claim: ClaimOut): ClaimOut {
  return {
    ...claim,
    status: "pending",
    verdict: null,
    agreement: null,
    confidence: null,
    justification: null,
    counts: null,
    votes: null,
  };
}

/**
 * Every sample claim, finished: the sample's pending and failed claims are given verdicts, so the
 * finished article is plainly CHECKED. The claim with no span stays unplaced.
 */
export const DONE_CLAIMS: ClaimOut[] = SAMPLE_CLAIMS.map((claim) => {
  if (claim.status === "verified") {
    return claimOut(claim);
  }
  const verdict = claim.status === "pending" ? "supported" : "unverifiable";
  return claimOut({
    ...claim,
    status: "verified",
    verdict,
    agreement: 1,
    confidence: "medium",
    justification: `Finished for the fixture: ${verdict}.`,
    votes: [0, 1, 2].map((sampleIdx) => ({ sampleIdx, status: "ok", verdict })),
  });
});

/** The sample as it stands: one pending, one failed, the rest verified. */
export const MIXED_CLAIMS: ClaimOut[] = SAMPLE_CLAIMS.map(claimOut);

export const PENDING_CLAIMS: ClaimOut[] = DONE_CLAIMS.map(pendingClaim);

function totals(claims: ClaimOut[]): Schemas["Totals"] {
  const of = (verdict: Schemas["Verdict"]) => claims.filter((c) => c.status === "verified" && c.verdict === verdict);
  return {
    supported: of("supported").length,
    refuted: of("refuted").length,
    unverifiable: of("unverifiable").length,
    failed: claims.filter((c) => c.status === "failed" || (c.status === "verified" && c.verdict === null)).length,
    pending: claims.filter((c) => c.status === "pending").length,
  };
}

export const REPORT: Schemas["ReportOut"] = {
  summary: SAMPLE_SUMMARY,
  commentary: null,
  source: "llm",
  totals: { supported: 3, refuted: 2, unverifiable: 3, failed: 0 },
};

export interface ResourceOptions {
  id?: string;
  claims?: ClaimOut[] | null;
  flags?: Schemas["ExtractionFlag"][];
  attempts?: number;
  nextAttemptAt?: string | null;
  error?: Schemas["ArticleError"] | null;
  report?: Schemas["ReportOut"] | null;
}

/** An `ArticleResource` in `status`, with the claims given (null: not extracted yet). */
export function resource(status: Schemas["ArticleStatus"], options: ResourceOptions = {}): ArticleResource {
  const claims = options.claims === undefined ? null : options.claims;
  return {
    id: options.id ?? ARTICLE_ID,
    status,
    k: 3,
    attempts: options.attempts ?? 0,
    created_at: CREATED_AT,
    updated_at: CREATED_AT,
    next_attempt_at: options.nextAttemptAt ?? null,
    error: options.error ?? null,
    body: BODY,
    extraction: claims === null ? null : { flags: options.flags ?? [], duplicates_dropped: 0, invalid_dropped: 0 },
    totals: claims === null ? null : totals(claims),
    claims,
    report: options.report ?? null,
  };
}

export function submitted(article: ArticleResource, created: boolean): Schemas["SubmittedArticle"] {
  return { ...article, created };
}

export const DONE = resource("done", { claims: DONE_CLAIMS, report: REPORT });

/** A failed article that got two verdicts in before it stopped. */
export const FAILED = resource("failed", {
  id: FAILED_ID,
  claims: PENDING_CLAIMS.map((c, i) => (i < 2 ? (DONE_CLAIMS[i] ?? c) : c)).map((c) => ({ ...c })),
  attempts: 3,
  error: { type: "LLMTimeout", message: "the verify call timed out after 60s" },
});

export interface SseMessage {
  event: "snapshot" | "status" | "extraction" | "claim" | "report" | "end";
  id?: number;
  data: unknown;
}

/** One Server Sent Events body, as `factcheck serve` writes it. */
export function sseBody(messages: readonly SseMessage[]): string {
  return messages
    .map((m) => `event: ${m.event}\n${m.id === undefined ? "" : `id: ${m.id}\n`}data: ${JSON.stringify(m.data)}\n\n`)
    .join("");
}

function statusEvent(status: Schemas["ArticleStatus"]): Schemas["StatusEvent"] {
  return { status, attempts: 0, next_attempt_at: null, error: null };
}

/** A whole run: a queued snapshot, then the status, the extraction, one claim each, the report, and end. */
export function happyStream(id = ARTICLE_ID, startSeq = 1): SseMessage[] {
  let seq = startSeq;
  const next = () => {
    seq += 1;
    return seq;
  };
  return [
    { event: "snapshot", id: seq, data: resource("queued", { id }) },
    { event: "status", id: next(), data: statusEvent("extracting") },
    {
      event: "extraction",
      id: next(),
      data: { extraction: { flags: [], duplicates_dropped: 0, invalid_dropped: 0 }, claims: PENDING_CLAIMS },
    },
    { event: "status", id: next(), data: statusEvent("verifying") },
    ...DONE_CLAIMS.map((claim): SseMessage => ({ event: "claim", id: next(), data: claim })),
    { event: "status", id: next(), data: statusEvent("synthesising") },
    { event: "report", id: next(), data: REPORT },
    { event: "status", id: next(), data: statusEvent("done") },
    { event: "end", data: { status: "done" } },
  ];
}
