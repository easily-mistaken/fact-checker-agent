import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { ClaimView, Vote } from "../lib/verdict";
import { Button } from "./Button";
import { ClaimCard, voteLine } from "./ClaimCard";
import { MarginNote } from "./MarginNote";
import { foldRuns, MarginNoteGroup } from "./MarginNoteGroup";
import { charCount, PasteBox } from "./PasteBox";
import { ProofLayout } from "./ProofLayout";
import { RoughShape, shapePaths } from "./RoughShape";
import { Scorecard } from "./Scorecard";
import { Stamp, stampText } from "./Stamp";
import { retryText, StatusLine, statusText } from "./StatusLine";
import { SummaryBox } from "./SummaryBox";
import { UnplacedClaimNote } from "./UnplacedClaimNote";
import { VerdictLabel } from "./VerdictLabel";
import { VerdictMark } from "./VerdictMark";
import { VoteTally } from "./VoteTally";

function claim(overrides: Partial<ClaimView> = {}): ClaimView {
  return {
    id: "c1",
    idx: 1,
    text: "The town has 4,212 residents.",
    status: "verified",
    verdict: "supported",
    agreement: 1,
    confidence: "high",
    justification: "Matches the census.",
    votes: [
      { sampleIdx: 0, status: "ok", verdict: "supported" },
      { sampleIdx: 1, status: "ok", verdict: "supported" },
      { sampleIdx: 2, status: "ok", verdict: "supported" },
    ],
    spanStart: null,
    spanEnd: null,
    ...overrides,
  };
}

describe("VerdictMark (AC-4)", () => {
  it.each(["supported", "refuted", "unverifiable", "pending", "failed"] as const)(
    "%s renders its class, a hidden label, and the real text",
    (state) => {
      const { container } = render(
        <p>
          before{" "}
          <VerdictMark state={state} claimNumber={2}>
            the claim text
          </VerdictMark>
        </p>,
      );
      const mark = container.querySelector(".mark");
      expect(mark).toHaveClass("mark", `mark-${state}`);
      expect(mark?.tagName).toBe("SPAN");
      expect(mark).toHaveTextContent(`${state} claim 2: the claim text`);
      expect(mark?.querySelector(".visually-hidden")).toHaveTextContent(`${state} claim 2`);
    },
  );

  it("is a focusable in page link when given an href", async () => {
    render(
      <VerdictMark state="refuted" claimNumber={3} href="#claim-c3">
        £18 million
      </VerdictMark>,
    );
    // jsdom trims the hidden label's trailing space when it computes the name; browsers keep it.
    const link = screen.getByRole("link", { name: /^refuted claim 3:\s?£18 million$/ });
    expect(link).toHaveAttribute("href", "#claim-c3");
    await userEvent.tab();
    expect(link).toHaveFocus();
  });

  it("marks draw in only with animateIn", () => {
    const { container } = render(
      <>
        <VerdictMark state="supported" claimNumber={1} animateIn>
          a
        </VerdictMark>
        <VerdictMark state="supported" claimNumber={2}>
          b
        </VerdictMark>
      </>,
    );
    const [first, second] = container.querySelectorAll(".mark");
    expect(first).toHaveAttribute("data-animate-in");
    expect(second).not.toHaveAttribute("data-animate-in");
  });
});

describe("RoughShape (AC-5)", () => {
  it("draws identical paths for the same key on every render", () => {
    const first = render(<RoughShape shape="box" seedKey="hp-01" width={200} height={100} />);
    const a = [...first.container.querySelectorAll("path")].map((p) => p.getAttribute("d"));
    first.unmount();
    const second = render(<RoughShape shape="box" seedKey="hp-01" width={200} height={100} />);
    const b = [...second.container.querySelectorAll("path")].map((p) => p.getAttribute("d"));
    expect(a.length).toBeGreaterThan(0);
    expect(b).toEqual(a);
  });

  it("draws different paths for a different key", () => {
    expect(shapePaths("check", "hp-01", 22, 22)).not.toEqual(shapePaths("check", "hp-02", 22, 22));
  });

  it.each(["box", "check", "cross", "question", "tally", "line"] as const)(
    "%s is decorative, stretched, and stroked with tokens",
    (shape) => {
      const { container } = render(<RoughShape shape={shape} seedKey="k" width={40} height={20} tone="refuted" />);
      const svg = container.querySelector("svg");
      expect(svg).toHaveAttribute("aria-hidden", "true");
      expect(svg).toHaveAttribute("viewBox", "0 0 40 20");
      expect(svg).toHaveAttribute("preserveAspectRatio", "none");
      expect(svg?.getAttribute("style")).toContain("var(--refuted)");
      for (const path of svg?.querySelectorAll("path") ?? []) {
        expect(path).toHaveAttribute("stroke", "currentColor");
        expect(path).toHaveAttribute("vector-effect", "non-scaling-stroke");
        expect(path.getAttribute("style")).toContain("var(--stroke-pencil)");
      }
    },
  );
});

describe("VoteTally (AC-6)", () => {
  const v = (...vs: Vote[]) => vs;

  it("draws two green strokes and one dashed in light pencil, named with the failure", () => {
    render(
      <VoteTally
        votes={v(
          { sampleIdx: 2, status: "failed", verdict: null },
          { sampleIdx: 0, status: "ok", verdict: "supported" },
          { sampleIdx: 1, status: "ok", verdict: "supported" },
        )}
        verdict="supported"
        agreement={2 / 3}
        seedKey="c1"
      />,
    );
    const tally = screen.getByRole("img", { name: "2 of 3 votes say supported, 1 failed" });
    const strokes = [...tally.querySelectorAll("svg")];
    expect(strokes.map((s) => s.getAttribute("style"))).toEqual([
      expect.stringContaining("var(--supported)"),
      expect.stringContaining("var(--supported)"),
      expect.stringContaining("var(--graphite)"),
    ]);
    const dashes = strokes.map((s) => s.querySelector("path")?.getAttribute("stroke-dasharray") ?? null);
    expect(dashes).toEqual([null, null, "3 3"]);
    expect(strokes[0]?.querySelector("path")?.getAttribute("style")).toContain("var(--stroke-pencil)");
  });

  it("draws bold ink when every vote agreed", () => {
    render(<VoteTally votes={claim().votes} verdict="supported" agreement={1} seedKey="c1" />);
    const path = screen.getByRole("img").querySelector("path");
    expect(path?.getAttribute("style")).toContain("var(--stroke-ink)");
  });

  it("names a split and a pending claim", () => {
    render(
      <>
        <VoteTally
          votes={v(
            { sampleIdx: 0, status: "ok", verdict: "supported" },
            { sampleIdx: 1, status: "ok", verdict: "unverifiable" },
            { sampleIdx: 2, status: "ok", verdict: "refuted" },
          )}
          verdict="unverifiable"
          agreement={1 / 3}
          seedKey="c2"
        />
        <VoteTally votes={null} verdict={null} agreement={null} seedKey="c3" />
      </>,
    );
    expect(screen.getByRole("img", { name: "1 of 3 votes say unverifiable, no majority" })).toBeInTheDocument();
    const pending = screen.getByRole("img", { name: "votes not in yet" });
    expect(pending.querySelectorAll("svg")).toHaveLength(0);
  });
});

describe("labels, notes, and cards (AC-7)", () => {
  it("labels every state with its claim number", () => {
    render(<VerdictLabel state="pending" claimNumber={5} />);
    expect(screen.getByText("pending · claim 5")).toBeInTheDocument();
  });

  it("shows the confidence word only when set, and the note by state", () => {
    const { rerender } = render(<MarginNote claim={claim()} />);
    expect(screen.getByText("high confidence")).toBeInTheDocument();
    expect(screen.getByText("Matches the census.")).toBeInTheDocument();
    rerender(<MarginNote claim={claim({ status: "pending", verdict: null, confidence: null, votes: null })} />);
    expect(screen.queryByText(/confidence/)).toBeNull();
    expect(screen.getByText("checking…")).toBeInTheDocument();
    rerender(<MarginNote claim={claim({ status: "verified", verdict: null, confidence: null })} />);
    expect(screen.getByText("failed · claim 2")).toBeInTheDocument();
    expect(screen.getByText("couldn't check this one")).toBeInTheDocument();
  });

  it("folds the note under a one line summary, open only for verdicts that need reading", async () => {
    const { container, rerender } = render(<MarginNote claim={claim()} foldable />);
    const details = container.querySelector("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(within(details.querySelector("summary") as HTMLElement).getByText("supported · claim 2")).toBeVisible();
    await userEvent.click(screen.getByText("supported · claim 2"));
    expect(details.open).toBe(true);
    expect(screen.getByText("Matches the census.")).toBeVisible();
    for (const verdict of ["refuted", "unverifiable"] as const) {
      rerender(<MarginNote claim={claim({ id: verdict, verdict })} foldable />);
      expect((container.querySelector("details") as HTMLDetailsElement).open).toBe(true);
    }
  });

  it("keeps the label size beside the verdict colour on labels and buttons", () => {
    render(
      <>
        <VerdictLabel state="refuted" claimNumber={7} />
        <Button>Check it</Button>
      </>,
    );
    expect(screen.getByText("refuted · claim 7")).toHaveClass("text-label", "text-refuted");
    expect(screen.getByRole("button", { name: "Check it" })).toHaveClass("text-label", "text-stamp-ink");
  });

  it("folds runs of two or more supported notes, keeping reading order", () => {
    const s1 = claim({ id: "s1" });
    const s2 = claim({ id: "s2" });
    const s3 = claim({ id: "s3" });
    const r = claim({ id: "r", verdict: "refuted" });
    const p = claim({ id: "p", status: "pending", verdict: null });
    const slots = foldRuns([s1, s2, r, s3, p]);
    expect(slots.map((x) => (x.kind === "note" ? x.claim.id : x.claims.map((c) => c.id)))).toEqual([
      ["s1", "s2"],
      "r",
      "s3",
      "p",
    ]);
    expect(foldRuns([])).toEqual([]);
  });

  it("shows a supported run as one folded line that opens to its notes", async () => {
    const { container } = render(<MarginNoteGroup claims={[claim({ id: "a", idx: 2 }), claim({ id: "b", idx: 0 })]} />);
    const group = container.querySelector("details") as HTMLDetailsElement;
    expect(group.open).toBe(false);
    await userEvent.click(screen.getByText("2 supported · claims 1, 3"));
    expect(group.open).toBe(true);
    expect(group.querySelectorAll(":scope > div > details")).toHaveLength(2);
  });

  it("folds a compact claim card to one line that opens to the rest, and opens it when selected", async () => {
    const { container, rerender } = render(<ClaimCard claim={claim()} compact />);
    const card = screen.getByRole("article");
    expect(card).toHaveAttribute("id", "claim-c1");
    const row = container.querySelector("details") as HTMLDetailsElement;
    expect(row.open).toBe(false);
    expect(within(row.querySelector("summary") as HTMLElement).getByText("supported · claim 2")).toBeInTheDocument();
    await userEvent.click(screen.getByText(claim().text));
    expect(row.open).toBe(true);
    expect(screen.getByText("Matches the census.")).toBeVisible();
    rerender(<ClaimCard claim={claim({ id: "sel" })} compact selected />);
    expect((container.querySelector("details") as HTMLDetailsElement).open).toBe(true);
  });

  it("gives a claim card its anchor, its text, and a link back to the mark", () => {
    render(<ClaimCard claim={claim()} />);
    const card = screen.getByRole("article");
    expect(card).toHaveAttribute("id", "claim-c1");
    expect(within(card).getByText("The town has 4,212 residents.")).toBeInTheDocument();
    expect(within(card).getByRole("link", { name: "Show in the article: claim 2" })).toHaveAttribute(
      "href",
      "#mark-c1",
    );
  });

  it("drops the link back for a claim with no mark", () => {
    render(<ClaimCard claim={claim()} placed={false} />);
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("says why a claim is unplaced", () => {
    const { rerender } = render(<UnplacedClaimNote claim={claim()} reason="no-span" />);
    expect(screen.getByText("Not marked: couldn't find these words in the text.")).toBeInTheDocument();
    rerender(<UnplacedClaimNote claim={claim()} reason="overlap" />);
    expect(screen.getByText("Not marked: these words overlap a claim marked in the text.")).toBeInTheDocument();
  });

  it("turns the summary's counts into toggle buttons when it can filter", async () => {
    const onFilter = vi.fn();
    const summary = "Checked 5 claims: 3 supported, 2 refuted, 0 unverifiable. One date is wrong.";
    render(<SummaryBox summary={summary} filter="refuted" onFilter={onFilter} />);
    expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(summary);
    expect(screen.getByRole("button", { name: "3 supported" })).toHaveAttribute("aria-pressed", "false");
    const refuted = screen.getByRole("button", { name: "2 refuted" });
    expect(refuted).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "0 unverifiable" })).toBeNull();
    await userEvent.click(refuted);
    expect(onFilter).toHaveBeenCalledWith("refuted");
  });

  it("shows the summary under a heading", () => {
    render(<SummaryBox summary="Checked 8 claims." />);
    expect(screen.getByRole("heading", { name: "Summary" })).toBeInTheDocument();
    expect(screen.getByText("Checked 8 claims.")).toBeInTheDocument();
  });
});

describe("Button (AC-7, AC-8)", () => {
  it("is a native button that can be disabled", async () => {
    const onClick = vi.fn();
    const { rerender } = render(<Button onClick={onClick}>Go</Button>);
    const button = screen.getByRole("button", { name: "Go" });
    expect(button).toHaveAttribute("type", "button");
    await userEvent.click(button);
    expect(onClick).toHaveBeenCalledOnce();
    rerender(
      <Button onClick={onClick} disabled>
        Go
      </Button>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(onClick).toHaveBeenCalledOnce();
  });
});

function PasteBoxHarness({ maxChars, onSubmit }: { maxChars: number; onSubmit: (text: string) => void }) {
  const [value, setValue] = useState("");
  return <PasteBox value={value} onChange={setValue} maxChars={maxChars} onSubmit={onSubmit} />;
}

describe("PasteBox (AC-7)", () => {
  it("counts as you type and submits under the limit", async () => {
    const onSubmit = vi.fn();
    render(<PasteBoxHarness maxChars={10} onSubmit={onSubmit} />);
    const box = screen.getByLabelText("Article text");
    await userEvent.type(box, "Hello");
    expect(screen.getByText("5 / 10 characters")).toBeInTheDocument();
    expect(box).toHaveAccessibleDescription("5 / 10 characters");
    await userEvent.click(screen.getByRole("button", { name: "Check this article" }));
    expect(onSubmit).toHaveBeenCalledWith("Hello");
  });

  it("disables submit over the limit and says by how much", async () => {
    const onSubmit = vi.fn();
    render(<PasteBoxHarness maxChars={3} onSubmit={onSubmit} />);
    const box = screen.getByLabelText("Article text");
    await userEvent.type(box, "Hello{Enter}");
    expect(screen.getByRole("button", { name: "Check this article" })).toBeDisabled();
    expect(box).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText(/3 over the limit/)).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("counts code points, the way the API does", () => {
    expect(charCount("a😀b")).toBe(3);
  });
});

describe("StatusLine (AC-7)", () => {
  it.each([
    ["queued", null, null, "checking…"],
    ["extracting", null, null, "checking…"],
    ["verifying", 3, 8, "checking… 3 of 8 claims done"],
    ["verifying", 3, null, "checking…"],
    ["synthesising", 8, 8, "checking… 8 of 8 claims done"],
    ["done", 8, 8, "checked"],
    ["failed", null, null, "could not finish"],
  ] as const)("%s with %s of %s says %s", (status, done, total, text) => {
    expect(statusText(status, done, total)).toBe(text);
  });

  it.each([
    ["queued", null, null, "queued checking…"],
    ["verifying", 3, 8, "verifying checking… 3 of 8 claims done"],
    ["done", null, null, "done checked"],
    ["failed", null, null, "failed could not finish"],
  ] as const)("announces %s as separate words, not run together", (status, done, total, words) => {
    // The live region's text is what a screen reader reads; the flex gap spaces the words only on screen.
    render(<StatusLine status={status} claimsDone={done} claimsTotal={total} />);
    expect(screen.getByRole("status").textContent).toBe(words);
  });

  it("is a live region with a pencil line only while checking", () => {
    const { container, rerender } = render(<StatusLine status="verifying" />);
    expect(screen.getByRole("status")).toHaveTextContent("verifying");
    expect(container.querySelector(".pencil-loop")).not.toBeNull();
    rerender(<StatusLine status="done" />);
    expect(container.querySelector(".pencil-loop")).toBeNull();
  });
});

describe("Scorecard", () => {
  it("shows a large count, sign, and word per verdict, and a bar split in proportion", () => {
    const { container } = render(<Scorecard counts={{ supported: 22, refuted: 3, unverifiable: 2 }} />);
    const tiles = [...container.querySelectorAll("[data-verdict]")];
    expect(tiles.map((t) => t.textContent)).toEqual(["22 supported", "3 refuted", "2 unverifiable"]);
    expect(screen.queryAllByRole("button")).toHaveLength(0); // no onFilter: plain counts
    const segments = [...container.querySelectorAll<HTMLElement>("[data-segment]")];
    expect(segments.map((s) => [s.dataset.segment, s.style.flexGrow])).toEqual([
      ["supported", "22"],
      ["refuted", "3"],
      ["unverifiable", "2"],
    ]);
    expect(container.querySelector("[aria-hidden='true'] [data-segment]")).not.toBeNull();
  });

  it("makes each count above zero a toggle that picks its verdict", async () => {
    const onFilter = vi.fn();
    render(<Scorecard counts={{ supported: 4, refuted: 1, unverifiable: 0 }} filter="refuted" onFilter={onFilter} />);
    expect(screen.getByRole("button", { name: "1 refuted" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "4 supported" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("button", { name: "0 unverifiable" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "4 supported" }));
    expect(onFilter).toHaveBeenCalledWith("supported");
  });

  it("draws no bar when there are no verdicts yet", () => {
    const { container } = render(<Scorecard counts={{ supported: 0, refuted: 0, unverifiable: 0 }} />);
    expect(container.querySelector("[data-segment]")).toBeNull();
  });
});

describe("Stamp (AC-7)", () => {
  it.each([
    ["done", 0, "checked"],
    ["done", null, "checked"],
    ["done", 1, "partly checked · 1 claim failed"],
    ["done", 3, "partly checked · 3 claims failed"],
    ["failed", 0, "could not finish"],
    ["failed", 2, "could not finish"],
  ] as const)("%s with %s failed says %s", (status, failed, text) => {
    expect(stampText(status, failed)).toBe(text);
  });

  it.each([
    [0, 1, "1 error found"],
    [0, 3, "3 errors found"],
    [2, 1, "1 error found · 2 claims failed"],
    [0, 0, "checked"],
  ] as const)("done with %s failed and %s refuted says %s", (failed, refuted, text) => {
    expect(stampText("done", failed, refuted)).toBe(text);
  });

  it("stamps found errors in refuted red, and a failed article still could not finish", () => {
    render(<Stamp status="done" refutedClaims={3} />);
    expect(screen.getByText("3 errors found").closest("p")).toHaveClass("text-refuted", "stamp-thump");
    expect(stampText("failed", 0, 4)).toBe("could not finish");
  });

  it("shows nothing before done or failed, and defaults failed claims to 0", () => {
    for (const status of ["queued", "extracting", "verifying", "synthesising"] as const) {
      const { container, unmount } = render(<Stamp status={status} failedClaims={2} />);
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
    render(<Stamp status="done" />);
    expect(screen.getByText("checked")).toBeInTheDocument();
  });
});

describe("ProofLayout (AC-7, AC-8, AC-19)", () => {
  const body = "First para with alpha.\n\nSecond para with beta and gamma.";
  const claims = [
    claim({ id: "a", idx: 0, spanStart: body.indexOf("alpha"), spanEnd: body.indexOf("alpha") + 5 }),
    claim({
      id: "b",
      idx: 1,
      verdict: "refuted",
      spanStart: body.indexOf("beta"),
      spanEnd: body.indexOf("beta") + 4,
    }),
    claim({ id: "c", idx: 2, verdict: "unverifiable", spanStart: null, spanEnd: null }),
  ];

  it("puts each paragraph's notes right after it, then the unplaced claims", () => {
    const { container } = render(<ProofLayout body={body} claims={claims} />);
    const grid = container.querySelector(".proof-grid");
    const children = [...(grid?.children ?? [])].map((el) => el.className.split(" ")[0]);
    expect(children).toEqual(["proof-cell", "proof-notes", "proof-cell", "proof-notes"]);
    expect(grid?.children[0]?.firstElementChild).toHaveClass("proof-text");
    expect(grid?.children[1]).toHaveTextContent("supported · claim 1");
    expect(grid?.children[3]).toHaveTextContent("refuted · claim 2");
    expect(screen.getByRole("region", { name: "Claims not marked in the text" })).toHaveTextContent(
      "unverifiable · claim 3",
    );
  });

  it("links each mark to its claim card and gives it an anchor", () => {
    render(<ProofLayout body={body} claims={claims} />);
    const link = screen.getByRole("link", { name: /^supported claim 1:\s?alpha$/ });
    expect(link).toHaveAttribute("href", "#claim-a");
    expect(link).toHaveAttribute("id", "mark-a");
  });

  it("splits a wide claim around a nested one, anchoring only its first piece", () => {
    const text = "She was born in Warsaw in 1869.";
    const nested = [
      claim({ id: "wide", idx: 0, verdict: "refuted", spanStart: 0, spanEnd: text.indexOf(".") }),
      claim({ id: "narrow", idx: 1, spanStart: 0, spanEnd: text.indexOf(" in 1869") }),
    ];
    render(<ProofLayout body={text} claims={nested} />);
    expect(screen.getByRole("link", { name: /^supported claim 2:\s?She was born in Warsaw$/ })).toHaveAttribute(
      "id",
      "mark-narrow",
    );
    expect(screen.getByRole("link", { name: /^refuted claim 1:\s?in 1869$/ })).toHaveAttribute("id", "mark-wide");
    expect(screen.queryByRole("region", { name: "Claims not marked in the text" })).toBeNull();
  });

  it("marks every piece of the selected claim and opens its note, even inside a group", () => {
    const text = "In 1903 she shared the prize. Then more.";
    const parts = [
      claim({ id: "wide", idx: 0, spanStart: 0, spanEnd: text.indexOf(".") }),
      claim({ id: "mid", idx: 1, spanStart: text.indexOf("she"), spanEnd: text.indexOf(" the prize") }),
    ];
    const { container } = render(<ProofLayout body={text} claims={parts} selectedId="wide" />);
    const marks = [...container.querySelectorAll(".mark")];
    expect(marks.map((m) => m.hasAttribute("data-selected"))).toEqual([true, false, true]);
    const group = container.querySelector("details") as HTMLDetailsElement;
    expect(group.open).toBe(true);
    const note = container.querySelector("details[data-selected]") as HTMLDetailsElement;
    expect(note.open).toBe(true);
    expect(note).toHaveTextContent("supported · claim 1");
  });

  it("keeps the article text whole", () => {
    const { container } = render(<ProofLayout body={body} claims={claims} />);
    const text = [...container.querySelectorAll(".proof-text")]
      .map((p) => {
        const clone = p.cloneNode(true) as HTMLElement;
        for (const hidden of clone.querySelectorAll(".visually-hidden")) {
          hidden.remove();
        }
        return clone.textContent;
      })
      .join("");
    expect(text).toBe(body);
  });
});

// --- Spec 0015: the props the results page added (AC-23) ---

const DETAILED: Vote[] = [
  { sampleIdx: 2, status: "failed", verdict: null, errorType: "LLMTimeout", model: "m", promptId: "verify@v1" },
  {
    sampleIdx: 0,
    status: "ok",
    verdict: "supported",
    selfConfidence: 0.9,
    reasoning: "The census table agrees.",
    errorType: null,
    model: "gpt-5.5-mini",
    promptId: "verify@v3",
  },
  { sampleIdx: 1, status: "ok", verdict: "refuted", selfConfidence: null, reasoning: null, model: "gpt-5.5-mini" },
];

describe("PasteBox while submitting (spec 0015 AC-6, AC-23)", () => {
  it("disables submit, says Sending…, and never calls onSubmit", async () => {
    const onSubmit = vi.fn();
    render(<PasteBox value="Some text" onChange={() => undefined} maxChars={100} onSubmit={onSubmit} submitting />);
    const button = screen.getByRole("button", { name: "Sending…" });
    expect(button).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Article text"), "{enter}");
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("reads Check this article again once the send is over", () => {
    const { rerender } = render(
      <PasteBox value="x" onChange={() => undefined} maxChars={100} onSubmit={() => undefined} submitting />,
    );
    rerender(<PasteBox value="x" onChange={() => undefined} maxChars={100} onSubmit={() => undefined} />);
    expect(screen.getByRole("button", { name: "Check this article" })).toBeEnabled();
  });
});

describe("StatusLine retry and announce (spec 0015 AC-16, AC-22, AC-23)", () => {
  it("says when a queued article tries again, with the attempt", () => {
    const at = new Date(2026, 11, 23, 15, 4);
    expect(retryText({ attempt: 2, at }, () => "3:04 PM")).toBe("Hit a snag, trying again at 3:04 PM (attempt 2)");
    expect(retryText({ attempt: 3, at: null })).toBe("Hit a snag, trying again now (attempt 3)");
  });

  it("formats the time with the browser's clock words by default", () => {
    const at = new Date(2026, 11, 23, 15, 4);
    const expected = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(at);
    expect(retryText({ attempt: 2, at })).toBe(`Hit a snag, trying again at ${expected} (attempt 2)`);
  });

  it("uses the retry words only while queued, so counts win once the article moves on", () => {
    const retry = { attempt: 2, at: null };
    expect(statusText("queued", null, null, retry)).toBe("Hit a snag, trying again now (attempt 2)");
    expect(statusText("verifying", 1, 4, retry)).toBe("checking… 1 of 4 claims done");
    expect(statusText("queued", null, null, null)).toBe("checking…");
  });

  it("drops the live region with announce={false}, and keeps it by default", () => {
    const { rerender } = render(<StatusLine status="extracting" announce={false} />);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByText("checking…")).toBeInTheDocument();
    rerender(<StatusLine status="extracting" />);
    expect(screen.getByRole("status")).toBeInTheDocument();
  });
});

describe("ClaimCard votes, selection, and focus (spec 0015 AC-20, AC-21, AC-23)", () => {
  it("words each vote: verdict and confidence to 2 decimals, or failed with its error type", () => {
    expect(voteLine(DETAILED[1] as Vote)).toBe("Vote 1: supported, self confidence 0.90");
    expect(voteLine(DETAILED[2] as Vote)).toBe("Vote 2: refuted");
    expect(voteLine(DETAILED[0] as Vote)).toBe("Vote 3: failed (LLMTimeout)");
    expect(voteLine({ sampleIdx: 0, status: "failed", verdict: null })).toBe("Vote 1: failed");
    expect(voteLine({ sampleIdx: 4, status: "ok", verdict: "unverifiable", selfConfidence: 0 })).toBe(
      "Vote 5: unverifiable, self confidence 0.00",
    );
  });

  it("lists the votes in sample order inside a closed details element", async () => {
    render(<ClaimCard claim={claim({ votes: DETAILED })} />);
    const summary = screen.getByText("Show the 3 votes");
    const details = summary.closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    await userEvent.click(summary);
    expect(details.open).toBe(true);
    const lines = within(details)
      .getAllByRole("listitem")
      .map((li) => li.textContent);
    expect(lines).toEqual([
      "Vote 1: supported, self confidence 0.90The census table agrees.gpt-5.5-mini · verify@v3",
      "Vote 2: refutedgpt-5.5-mini",
      "Vote 3: failed (LLMTimeout)",
    ]);
  });

  it("says vote, not votes, for a single vote", () => {
    render(<ClaimCard claim={claim({ votes: [{ sampleIdx: 0, status: "ok", verdict: "supported" }] })} />);
    expect(screen.getByText("Show the 1 vote")).toBeInTheDocument();
  });

  it("shows no vote list for a pending claim, an empty tally, or with showVotes={false}", () => {
    const { rerender, container } = render(
      <ClaimCard claim={claim({ status: "pending", verdict: null, votes: null })} />,
    );
    expect(container.querySelector("details")).toBeNull();
    rerender(<ClaimCard claim={claim({ votes: [] })} />);
    expect(container.querySelector("details")).toBeNull();
    rerender(<ClaimCard claim={claim()} showVotes={false} />);
    expect(container.querySelector("details")).toBeNull();
  });

  it("keeps the list open when the claim updates", async () => {
    const { rerender } = render(<ClaimCard claim={claim({ votes: DETAILED })} />);
    await userEvent.click(screen.getByText("Show the 3 votes"));
    rerender(<ClaimCard claim={claim({ votes: DETAILED, justification: "Updated." })} />);
    expect((screen.getByText("Show the 3 votes").closest("details") as HTMLDetailsElement).open).toBe(true);
    expect(screen.getByText("Updated.")).toBeInTheDocument();
  });

  it("can take focus from script but is not in the tab order", async () => {
    render(
      <>
        <button type="button">Before</button>
        <ClaimCard claim={claim()} showVotes={false} placed={false} />
      </>,
    );
    const card = document.getElementById("claim-c1") as HTMLElement;
    expect(card.tabIndex).toBe(-1);
    card.focus();
    expect(document.activeElement).toBe(card);
    screen.getByRole("button", { name: "Before" }).focus();
    await userEvent.tab();
    expect(document.activeElement).not.toBe(card);
  });

  it("marks the selected card and draws its box in stamp ink", () => {
    const { container, rerender } = render(<ClaimCard claim={claim()} selected />);
    const card = container.querySelector("article") as HTMLElement;
    expect(card).toHaveAttribute("data-selected", "true");
    expect((card.querySelector("svg") as SVGElement).style.color).toBe("var(--stamp-ink)");
    rerender(<ClaimCard claim={claim()} />);
    expect(card).not.toHaveAttribute("data-selected");
    expect((card.querySelector("svg") as SVGElement).style.color).toBe("var(--border)");
  });
});

describe("ProofLayout animateIds (spec 0015 AC-15, AC-23)", () => {
  const body = "One fact here. Another fact there.";
  const first = claim({ id: "a", idx: 0, spanStart: 0, spanEnd: 14 });
  const second = claim({ id: "b", idx: 1, spanStart: 15, spanEnd: body.length });

  it("draws in only the marks whose claim id is in the set", () => {
    render(<ProofLayout body={body} claims={[first, second]} animateIds={new Set(["b"])} />);
    expect(document.getElementById("mark-a")).not.toHaveAttribute("data-animate-in");
    expect(document.getElementById("mark-b")).toHaveAttribute("data-animate-in");
  });

  it("still draws in every mark with animateIn, and none with neither", () => {
    const { rerender } = render(<ProofLayout body={body} claims={[first, second]} animateIn animateIds={new Set()} />);
    expect(document.querySelectorAll(".mark[data-animate-in]")).toHaveLength(2);
    rerender(<ProofLayout body={body} claims={[first, second]} />);
    expect(document.querySelectorAll(".mark[data-animate-in]")).toHaveLength(0);
  });
});
