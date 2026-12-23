import { describe, expect, it } from "vitest";
import { DONE_CLAIMS, MIXED_CLAIMS, PENDING_CLAIMS, REPORT, resource } from "../../e2e/fixtures";
import { deriveTotals, foldEvent, type ResultState, replaceResource, startState } from "./fold";

const queued = () => startState(resource("queued"));
const extracted = (): ResultState =>
  foldEvent(
    foldEvent(queued(), { event: "snapshot", id: 4, data: resource("verifying", { claims: PENDING_CLAIMS }) }),
    {
      event: "status",
      id: 5,
      data: { status: "verifying", attempts: 0, next_attempt_at: null, error: null },
    },
  );

describe("foldEvent (AC-11)", () => {
  it("replaces the whole resource on a snapshot and takes its id", () => {
    const next = foldEvent(queued(), { event: "snapshot", id: 7, data: resource("extracting") });
    expect(next.resource.status).toBe("extracting");
    expect(next.lastSeq).toBe(7);
  });

  it("applies status: status, attempts, next attempt, and error", () => {
    const error = { type: "LLMTimeout", message: null };
    const next = foldEvent(queued(), {
      event: "status",
      id: 1,
      data: { status: "failed", attempts: 3, next_attempt_at: null, error },
    });
    expect(next.resource).toMatchObject({ status: "failed", attempts: 3, error });
    expect(next.lastSeq).toBe(1);
  });

  it("applies extraction: the flags and every claim, pending", () => {
    const extraction = { flags: ["many_claims" as const], duplicates_dropped: 1, invalid_dropped: 0 };
    const next = foldEvent(queued(), { event: "extraction", id: 2, data: { extraction, claims: PENDING_CLAIMS } });
    expect(next.resource.extraction).toEqual(extraction);
    expect(next.resource.claims?.every((c) => c.status === "pending")).toBe(true);
  });

  it("replaces one claim by id, in place, and records it as live", () => {
    const claim = DONE_CLAIMS[2];
    if (claim === undefined) throw new Error("fixture");
    const next = foldEvent(extracted(), { event: "claim", id: 6, data: claim });
    expect(next.resource.claims?.[2]).toEqual(claim);
    expect(next.resource.claims?.map((c) => c.id)).toEqual(PENDING_CLAIMS.map((c) => c.id));
    expect([...next.liveIds]).toEqual([claim.id]);
  });

  it("ignores a claim id that is not in the list, but moves past its id", () => {
    const claim = { ...(DONE_CLAIMS[0] ?? PENDING_CLAIMS[0]), id: "nope" } as (typeof DONE_CLAIMS)[number];
    const before = extracted();
    const next = foldEvent(before, { event: "claim", id: 6, data: claim });
    expect(next.resource).toBe(before.resource);
    expect(next.liveIds.size).toBe(0);
    expect(next.lastSeq).toBe(6);
  });

  it("applies report", () => {
    expect(foldEvent(queued(), { event: "report", id: 3, data: REPORT }).resource.report).toEqual(REPORT);
  });

  it("returns the same state for a message at or below lastSeq, so a repeat changes nothing", () => {
    const claim = DONE_CLAIMS[0];
    if (claim === undefined) throw new Error("fixture");
    const once = foldEvent(extracted(), { event: "claim", id: 6, data: claim });
    expect(foldEvent(once, { event: "claim", id: 6, data: claim })).toBe(once);
    expect(foldEvent(once, { event: "report", id: 2, data: REPORT })).toBe(once);
  });

  it("lets a snapshot after deltas win, even with a lower id", () => {
    const claim = DONE_CLAIMS[0];
    if (claim === undefined) throw new Error("fixture");
    const later = foldEvent(extracted(), { event: "claim", id: 9, data: claim });
    const snapped = foldEvent(later, { event: "snapshot", id: 3, data: resource("queued") });
    expect(snapped.resource.claims).toBeNull();
    expect(snapped.lastSeq).toBe(3);
  });

  it("keeps live ids when the whole resource is replaced", () => {
    const claim = DONE_CLAIMS[0];
    if (claim === undefined) throw new Error("fixture");
    const live = foldEvent(extracted(), { event: "claim", id: 6, data: claim });
    expect(replaceResource(live, resource("done", { claims: DONE_CLAIMS })).liveIds).toBe(live.liveIds);
  });
});

describe("deriveTotals (AC-11)", () => {
  it("is null before the claims are known", () => {
    expect(deriveTotals(null)).toBeNull();
  });

  it("counts each claim by its shown state", () => {
    expect(deriveTotals(MIXED_CLAIMS)).toEqual({
      supported: 2,
      refuted: 2,
      unverifiable: 2,
      failed: 1,
      pending: 1,
      done: 7,
      total: 8,
    });
  });

  it("counts a verified claim with no verdict as failed", () => {
    const claim = { ...(DONE_CLAIMS[0] ?? PENDING_CLAIMS[0]), verdict: null } as (typeof DONE_CLAIMS)[number];
    expect(deriveTotals([claim])).toMatchObject({ failed: 1, done: 1, total: 1, supported: 0 });
  });
});
