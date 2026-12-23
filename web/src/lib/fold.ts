/**
 * The result page's one state, and the one pure way a stream message changes it (spec 0015, AC-11). It
 * matches spec 0014's test fold: a snapshot replaces everything, a delta applies at most once (by id).
 */

import type { ArticleResource, ClaimOut, ExtractionEvent, ReportOut, StatusEvent } from "./api";
import { claimState } from "./verdict";

/** Where the live connection is (spec 0015, the data model): `polling` shows the "paused" note. */
export type Connection = "idle" | "open" | "reopening" | "polling" | "closed";

export interface ResultState {
  resource: ArticleResource;
  /** 0 until the first snapshot; then the id of the last applied message. */
  lastSeq: number;
  /** Claim ids whose tally arrived by a live `claim` message: their marks draw in (AC-15). */
  liveIds: ReadonlySet<string>;
  connection: Connection;
}

/** A stream message with an id. `end` carries none and never comes here: the hook handles it (AC-12). */
export type StreamMessage =
  | { event: "snapshot"; id: number; data: ArticleResource }
  | { event: "status"; id: number; data: StatusEvent }
  | { event: "extraction"; id: number; data: ExtractionEvent }
  | { event: "claim"; id: number; data: ClaimOut }
  | { event: "report"; id: number; data: ReportOut };

export type StreamEvent = StreamMessage["event"];
export const STREAM_EVENTS: readonly StreamEvent[] = ["snapshot", "status", "extraction", "claim", "report"];

const NO_IDS: ReadonlySet<string> = new Set();

export function startState(resource: ArticleResource, connection: Connection = "idle"): ResultState {
  return { resource, lastSeq: 0, liveIds: NO_IDS, connection };
}

/** Apply one stream message. Pure; a message at or below `lastSeq` returns the same state object. */
export function foldEvent(state: ResultState, message: StreamMessage): ResultState {
  if (message.event === "snapshot") {
    return { ...state, resource: message.data, lastSeq: message.id };
  }
  if (message.id <= state.lastSeq) {
    return state;
  }
  const resource = state.resource;
  switch (message.event) {
    case "status": {
      const { status, attempts, next_attempt_at, error } = message.data;
      return { ...state, lastSeq: message.id, resource: { ...resource, status, attempts, next_attempt_at, error } };
    }
    case "extraction":
      return {
        ...state,
        lastSeq: message.id,
        resource: { ...resource, extraction: message.data.extraction, claims: message.data.claims },
      };
    case "claim": {
      const claim = message.data;
      const claims = resource.claims;
      if (claims === null || !claims.some((c) => c.id === claim.id)) {
        return { ...state, lastSeq: message.id };
      }
      const liveIds = new Set(state.liveIds);
      liveIds.add(claim.id);
      return {
        ...state,
        lastSeq: message.id,
        liveIds,
        resource: { ...resource, claims: claims.map((c) => (c.id === claim.id ? claim : c)) },
      };
    }
    case "report":
      return { ...state, lastSeq: message.id, resource: { ...resource, report: message.data } };
  }
}

/**
 * Replace the whole resource (the settling read after `end`, or a poll), keeping which marks arrived live.
 * `lastSeq` stays as it is: both callers run only while no stream is open, and the next stream starts
 * with a snapshot that resets it. A retry goes through `startState` instead, which resets everything.
 */
export function replaceResource(state: ResultState, resource: ArticleResource): ResultState {
  return { ...state, resource };
}

export interface ClaimTotals {
  supported: number;
  refuted: number;
  unverifiable: number;
  failed: number;
  pending: number;
  /** supported + refuted + unverifiable + failed. */
  done: number;
  /** done + pending. */
  total: number;
}

/**
 * Count each claim by its displayed state (spec 0013: verified with no verdict counts as failed). Never
 * read from `totals` in a delta; null until the claims are known.
 */
export function deriveTotals(claims: readonly ClaimOut[] | null): ClaimTotals | null {
  if (claims === null) {
    return null;
  }
  const totals: ClaimTotals = { supported: 0, refuted: 0, unverifiable: 0, failed: 0, pending: 0, done: 0, total: 0 };
  for (const claim of claims) {
    totals[claimState(claim.status, claim.verdict)] += 1;
  }
  totals.done = totals.supported + totals.refuted + totals.unverifiable + totals.failed;
  totals.total = totals.done + totals.pending;
  return totals;
}
