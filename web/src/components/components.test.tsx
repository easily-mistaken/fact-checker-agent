import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { ClaimView, Vote } from "../lib/verdict";
import { Button } from "./Button";
import { ClaimCard } from "./ClaimCard";
import { MarginNote } from "./MarginNote";
import { charCount, PasteBox } from "./PasteBox";
import { ProofLayout } from "./ProofLayout";
import { RoughShape, shapePaths } from "./RoughShape";
import { Stamp, stampText } from "./Stamp";
import { StatusLine, statusText } from "./StatusLine";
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
    expect(children).toEqual(["proof-text", "proof-notes", "proof-text", "proof-notes"]);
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
