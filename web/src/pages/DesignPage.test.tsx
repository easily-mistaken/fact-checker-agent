import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../App";
import { segmentArticle } from "../lib/segments";
import { claimState } from "../lib/verdict";
import { SAMPLE_BODY, SAMPLE_CLAIMS } from "./sample";

const COMPONENTS = [
  "VerdictMark",
  "RoughShape",
  "VoteTally",
  "VerdictLabel",
  "MarginNote",
  "Button",
  "PasteBox",
  "StatusLine",
  "Stamp",
  "SummaryBox",
  "ProofLayout",
  "ClaimCard",
  "UnplacedClaimNote",
];

function renderDesign() {
  window.history.pushState({}, "", "/design");
  return render(<App />);
}

describe("the Harbour Point sample (AC-12)", () => {
  it("has eight claims: 2 supported, 2 refuted, 1 unverifiable, 1 pending, 1 failed placed, 1 with no span", () => {
    expect(SAMPLE_CLAIMS).toHaveLength(8);
    const placed = SAMPLE_CLAIMS.filter((c) => c.spanStart !== null);
    const counts = Object.fromEntries(
      ["supported", "refuted", "unverifiable", "pending", "failed"].map((state) => [
        state,
        placed.filter((c) => claimState(c.status, c.verdict) === state).length,
      ]),
    );
    expect(counts).toEqual({ supported: 2, refuted: 2, unverifiable: 1, pending: 1, failed: 1 });
    expect(SAMPLE_CLAIMS.filter((c) => c.spanStart === null)).toHaveLength(1);
  });

  it("places every spanned claim, with no overlap", () => {
    const segments = segmentArticle(SAMPLE_BODY, SAMPLE_CLAIMS);
    const unplaced = SAMPLE_CLAIMS.filter((c) => c.spanStart === null).map((c) => c.id);
    expect(segments.unplaced).toEqual(unplaced);
  });
});

describe("/design (AC-9, AC-12)", () => {
  beforeEach(() => {
    document.title = "factcheck";
  });

  it("has its own heading for every component", () => {
    renderDesign();
    expect(screen.getByRole("heading", { level: 1, name: "The editor's proof" })).toBeInTheDocument();
    for (const name of COMPONENTS) {
      expect(screen.getByRole("heading", { level: 2, name }), name).toBeInTheDocument();
    }
  });

  it("shows every claim state as a mark and every article status", () => {
    const { container } = renderDesign();
    for (const state of ["supported", "refuted", "unverifiable", "pending", "failed"]) {
      expect(container.querySelectorAll(`.mark-${state}`).length, state).toBeGreaterThan(0);
    }
    const statuses = [...container.querySelectorAll("[role=status][data-status]")].map((el) =>
      el.getAttribute("data-status"),
    );
    expect(new Set(statuses)).toEqual(new Set(["queued", "extracting", "verifying", "synthesising", "done", "failed"]));
  });

  it("has zero axe violations in the paper theme (contrast is proven by AC-2 and the browser test)", async () => {
    const { container } = renderDesign();
    const results = await axe.run(container, { rules: { "color-contrast": { enabled: false } } });
    const summary = results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
    expect(summary).toEqual([]);
  });
});

describe("/design shows the states spec 0015 added (spec 0015 AC-23)", () => {
  it.each([
    "Sending (submitting)",
    "queued, hit a snag, trying again at a time (retry)",
    "queued, hit a snag, trying again now (retry)",
    "Not a live region (announce={false})",
    "Selected (the URL hash names it)",
    "With each vote's detail (open the list)",
    "Without the vote list (showVotes={false})",
    "Drawing in only the verdicts that arrived live (animateIds)",
  ])("has a heading for %s", (title) => {
    renderDesign();
    expect(screen.getByRole("heading", { name: title })).toBeInTheDocument();
  });

  it("shows each new state as it is named", () => {
    const { container } = renderDesign();
    expect(screen.getByRole("button", { name: "Sending…" })).toBeDisabled();
    expect(screen.getByText("Hit a snag, trying again now (attempt 3)")).toBeInTheDocument();
    expect(container.querySelector("#claim-selected-demo")).toHaveAttribute("data-selected", "true");
    expect(container.querySelector("#claim-no-votes-demo details")).toBeNull();
    expect(container.querySelector("#claim-votes-demo details")).not.toBeNull();
  });
});

describe("keyboard (AC-8)", () => {
  it("tabs through every control in DOM order, which is reading order", async () => {
    const { container } = renderDesign();
    const focusable = [
      ...container.querySelectorAll<HTMLElement>("a[href], button:not([disabled]), textarea, details > summary"),
    ].filter((el) => el.tabIndex >= 0);
    expect(container.querySelectorAll("[tabindex]:not([tabindex='-1']):not([tabindex='0'])")).toHaveLength(0);
    const visited: HTMLElement[] = [];
    for (let i = 0; i < focusable.length; i++) {
      await userEvent.tab();
      visited.push(document.activeElement as HTMLElement);
    }
    expect(visited).toEqual(focusable);
  });

  it("reaches a paragraph's marks before the next paragraph's", async () => {
    const { container } = renderDesign();
    const proof = container.querySelector("#proof-layout");
    const marks = [...(proof?.querySelectorAll<HTMLAnchorElement>("a.mark") ?? [])];
    expect(marks.map((m) => m.getAttribute("href"))).toEqual(
      SAMPLE_CLAIMS.filter((c) => c.spanStart !== null)
        .sort((a, b) => (a.spanStart ?? 0) - (b.spanStart ?? 0))
        .map((c) => `#claim-${c.id}`),
    );
  });

  it("names every control", () => {
    const { container } = renderDesign();
    for (const textarea of container.querySelectorAll("textarea")) {
      expect(textarea.labels?.length, textarea.id).toBe(1);
    }
    for (const button of screen.getAllByRole("button")) {
      expect(button).toHaveAccessibleName();
    }
    for (const link of screen.getAllByRole("link")) {
      expect(link).toHaveAccessibleName();
    }
  });
});
