import { describe, expect, it } from "vitest";
import { claimState, noteFor, signFor, tallyName, type Verdict, type Vote } from "./verdict";

function votes(...verdicts: (Verdict | "failed")[]): Vote[] {
  return verdicts.map((v, sampleIdx) =>
    v === "failed" ? { sampleIdx, status: "failed", verdict: null } : { sampleIdx, status: "ok", verdict: v },
  );
}

describe("claimState", () => {
  it("shows the verdict once verified, failed for a verified claim with no verdict", () => {
    // covers: AC-4
    expect(claimState("verified", "supported")).toBe("supported");
    expect(claimState("verified", "refuted")).toBe("refuted");
    expect(claimState("verified", "unverifiable")).toBe("unverifiable");
    expect(claimState("verified", null)).toBe("failed");
    expect(claimState("pending", null)).toBe("pending");
    expect(claimState("failed", null)).toBe("failed");
  });
});

describe("tallyName", () => {
  it.each([
    [votes("supported", "supported", "supported"), "supported", "3 of 3 votes say supported"],
    [votes("supported", "supported", "failed"), "supported", "2 of 3 votes say supported, 1 failed"],
    [votes("supported", "unverifiable", "refuted"), "unverifiable", "1 of 3 votes say unverifiable, no majority"],
    [votes("refuted", "supported", "refuted"), "refuted", "2 of 3 votes say refuted"],
    [votes("refuted", "failed", "failed"), "refuted", "1 of 3 votes say refuted, 2 failed"],
    [votes("supported", "refuted", "failed"), "unverifiable", "0 of 3 votes say unverifiable, 1 failed, no majority"],
    [votes("supported"), "supported", "1 of 1 vote says supported"],
  ] as const)("names %j with verdict %s as %s", (vs, verdict, name) => {
    // covers: AC-6
    expect(tallyName(vs, verdict)).toBe(name);
  });

  it("says every vote failed when the verdict is null and all failed", () => {
    // covers: AC-6
    expect(tallyName(votes("failed", "failed", "failed"), null)).toBe("all 3 votes failed");
  });

  it("says the votes are not in yet for a pending claim", () => {
    // covers: AC-6
    expect(tallyName(null, null)).toBe("votes not in yet");
  });
});

describe("signs and notes", () => {
  it("gives a sign only to a verdict", () => {
    // covers: AC-7
    expect(signFor("supported")).toBe("check");
    expect(signFor("refuted")).toBe("cross");
    expect(signFor("unverifiable")).toBe("question");
    expect(signFor("pending")).toBeNull();
    expect(signFor("failed")).toBeNull();
  });

  it("writes checking for pending and an apology for failed, else the justification", () => {
    // covers: AC-7 (value sourcing: the note text)
    expect(noteFor("pending", "ignored")).toBe("checking…");
    expect(noteFor("failed", "ignored")).toBe("couldn't check this one");
    expect(noteFor("supported", "Matches the census.")).toBe("Matches the census.");
    expect(noteFor("refuted", null)).toBeNull();
  });
});
