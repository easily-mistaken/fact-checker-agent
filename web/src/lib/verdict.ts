/**
 * The verdict vocabulary the components share (spec 0013): types shaped like the API's `ClaimOut`
 * (spec 0010), the state a mark shows, and the words every label and tally speaks.
 */

export type Verdict = "supported" | "refuted" | "unverifiable";
export type ClaimStatus = "pending" | "verified" | "failed";
/** What a mark, label, or note shows: a verdict, or why there is none yet. */
export type ClaimState = Verdict | "pending" | "failed";
export type ArticleStatus = "queued" | "extracting" | "verifying" | "synthesising" | "done" | "failed";
export type Confidence = "high" | "medium" | "low";
export type VoteStatus = "ok" | "failed";

export interface Vote {
  sampleIdx: number;
  status: VoteStatus;
  verdict: Verdict | null;
  /** The detail a claim card's vote list shows (spec 0015, AC-4, AC-20); optional, so samples can leave it out. */
  selfConfidence?: number | null;
  reasoning?: string | null;
  errorType?: string | null;
  model?: string;
  promptId?: string;
}

export const VERDICTS: readonly Verdict[] = ["supported", "refuted", "unverifiable"];
export const CLAIM_STATES: readonly ClaimState[] = ["supported", "refuted", "unverifiable", "pending", "failed"];
export const ARTICLE_STATUSES: readonly ArticleStatus[] = [
  "queued",
  "extracting",
  "verifying",
  "synthesising",
  "done",
  "failed",
];

/** A claim's displayed state: its verdict once verified, `failed` for a verified claim with no verdict. */
export function claimState(status: ClaimStatus, verdict: Verdict | null): ClaimState {
  if (status === "verified") {
    return verdict ?? "failed";
  }
  return status;
}

/** The margin sign for a state: ✓ supported, ✗ refuted, ? unverifiable; pending and failed have none. */
export type Sign = "check" | "cross" | "question";

export function signFor(state: ClaimState): Sign | null {
  switch (state) {
    case "supported":
      return "check";
    case "refuted":
      return "cross";
    case "unverifiable":
      return "question";
    default:
      return null;
  }
}

/** The handwritten note under a claim: its justification, or what the checker is doing instead. */
export function noteFor(state: ClaimState, justification: string | null): string | null {
  if (state === "pending") {
    return "checking…";
  }
  if (state === "failed") {
    return "couldn't check this one";
  }
  return justification;
}

/**
 * The tally's accessible name (AC-6). N = votes with the claim's verdict, K = all votes, F = failed votes.
 * A verdict with N not more than half of the ok votes is a split that tallied unverifiable: "no majority".
 */
export function tallyName(votes: readonly Vote[] | null, verdict: Verdict | null): string {
  if (votes === null) {
    return "votes not in yet";
  }
  const k = votes.length;
  const failed = votes.filter((v) => v.status === "failed").length;
  const ok = k - failed;
  if (verdict === null) {
    if (k > 0 && failed === k) {
      return `all ${k} votes failed`;
    }
    // Not reachable from the API today (a verified claim with ok votes always has a verdict); say what is known.
    return `${k} ${k === 1 ? "vote" : "votes"}, no verdict${failed > 0 ? `, ${failed} failed` : ""}`;
  }
  const n = votes.filter((v) => v.status === "ok" && v.verdict === verdict).length;
  let name = `${n} of ${k} ${k === 1 ? "vote says" : "votes say"} ${verdict}`;
  if (failed > 0) {
    name += `, ${failed} failed`;
  }
  if (n * 2 <= ok) {
    name += ", no majority";
  }
  return name;
}

/**
 * A claim as the components take it: the API's `ClaimOut` (spec 0010) in camel case, only the fields
 * the page shows. `toClaimView` in `lib/api.ts` maps a real response onto it (spec 0015).
 */
export interface ClaimView {
  id: string;
  idx: number;
  /** The claim as extracted (`ClaimOut.text`, not `quote`). */
  text: string;
  status: ClaimStatus;
  verdict: Verdict | null;
  agreement: number | null;
  confidence: Confidence | null;
  justification: string | null;
  votes: Vote[] | null;
  spanStart: number | null;
  spanEnd: number | null;
}

/** The number a reader sees: `idx + 1`. */
export function claimNumber(claim: Pick<ClaimView, "idx">): number {
  return claim.idx + 1;
}

export function claimAnchor(claimId: string): string {
  return `claim-${claimId}`;
}

export function markAnchor(claimId: string): string {
  return `mark-${claimId}`;
}
