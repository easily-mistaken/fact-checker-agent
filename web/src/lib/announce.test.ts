import { describe, expect, it } from "vitest";
import { ANNOUNCE_EVERY_MS, FIRST_ANNOUNCE_MS, progressAnnouncement, statusAnnouncement } from "./announce";
import type { ClaimTotals } from "./fold";

const totals = (overrides: Partial<ClaimTotals> = {}): ClaimTotals => ({
  supported: 3,
  refuted: 2,
  unverifiable: 1,
  failed: 0,
  pending: 2,
  done: 6,
  total: 8,
  ...overrides,
});

describe("statusAnnouncement (spec 0015 AC-22)", () => {
  it.each([
    ["queued", "Queued for checking"],
    ["extracting", "Finding the claims"],
    ["synthesising", "Writing the summary"],
  ] as const)("says %s as %s", (status, words) => {
    expect(statusAnnouncement(status, null, null)).toBe(words);
  });

  it("names how many claims are being checked, or says the claims when the count is not known", () => {
    expect(statusAnnouncement("verifying", totals(), null)).toBe("Checking 8 claims");
    expect(statusAnnouncement("verifying", null, null)).toBe("Checking the claims");
  });

  it("gives the verdict counts when done, adding failed only when there are some", () => {
    expect(statusAnnouncement("done", totals({ pending: 0, total: 6 }), null)).toBe(
      "Checked: 3 supported, 2 refuted, 1 unverifiable",
    );
    expect(statusAnnouncement("done", totals({ failed: 2 }), null)).toBe(
      "Checked: 3 supported, 2 refuted, 1 unverifiable, 2 failed",
    );
    expect(statusAnnouncement("done", null, null)).toBe("Checked");
  });

  it("names the error type when failed, if there is one", () => {
    expect(statusAnnouncement("failed", null, "LLMTimeout")).toBe("Could not finish: LLMTimeout");
    expect(statusAnnouncement("failed", totals(), null)).toBe("Could not finish");
  });
});

describe("progressAnnouncement (spec 0015 AC-22)", () => {
  it("says done of total", () => {
    expect(progressAnnouncement(totals())).toBe("6 of 8 claims checked");
    expect(progressAnnouncement(totals({ done: 0, total: 0 }))).toBe("0 of 0 claims checked");
  });

  it("throttles to once every 5 s and waits 500 ms before the first words", () => {
    expect(ANNOUNCE_EVERY_MS).toBe(5_000);
    expect(FIRST_ANNOUNCE_MS).toBe(500);
  });
});
