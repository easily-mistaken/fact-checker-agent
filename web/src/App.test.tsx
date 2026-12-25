import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ARTICLE_ID, DONE, FAILED, FAILED_ID } from "../e2e/fixtures";
import { App } from "./App";
import { THEME_KEY } from "./lib/theme";
import { articleTitle } from "./lib/title";
import { REPO_URL } from "./pages/PageShell";
import { SAMPLE_BODY } from "./pages/sample";
import { FakeEventSource } from "./test/fakeEventSource";
import { json, mockFetch } from "./test/fetchMock";

/** The heading a check of the sample shows: its name, read from its text. */
const SAMPLE_NAME = articleTitle(SAMPLE_BODY) ?? "";

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource);
  mockFetch({
    "GET /health": json(200, { status: "ok", max_article_chars: 50_000 }),
    [`GET /articles/${ARTICLE_ID}`]: json(200, DONE),
    [`GET /articles/${FAILED_ID}`]: json(200, FAILED),
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderAt(path: string) {
  window.history.pushState({}, "", path);
  return render(<App />);
}

async function axeViolations(container: HTMLElement): Promise<string[]> {
  // Contrast is off under jsdom, which cannot compute it; AC-2 and the browser test cover it.
  const results = await axe.run(container, { rules: { "color-contrast": { enabled: false } } });
  return results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

describe("routes", () => {
  it("shows the home page at /", () => {
    renderAt("/");
    expect(screen.getByRole("heading", { level: 1, name: "Every claim, marked on the page." })).toBeInTheDocument();
  });

  it("shows the design page at /design (AC-12)", () => {
    renderAt("/design");
    expect(screen.getByRole("heading", { level: 1, name: "The editor's proof" })).toBeInTheDocument();
  });

  it("shows the result page at /check/:id", async () => {
    renderAt(`/check/${ARTICLE_ID}`);
    expect(await screen.findByRole("region", { name: "The article" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: SAMPLE_NAME })).toBeInTheDocument();
    expect(screen.getByText("Fact check", { selector: "p" })).toBeInTheDocument();
    expect(SAMPLE_NAME).not.toBe("");
  });

  it.each(["/nowhere", "/design/extra", "/results/abc"])("shows the not found page at %s", (path) => {
    renderAt(path);
    expect(screen.getByRole("heading", { level: 1, name: "No page here." })).toBeInTheDocument();
    expect(screen.getByText("could not finish")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the start" })).toHaveAttribute("href", "/");
  });
});

describe("the page shell (AC-8)", () => {
  it("puts the skip link first, pointing at the main landmark", async () => {
    renderAt("/");
    await userEvent.tab();
    const skip = screen.getByRole("link", { name: "Skip to the content" });
    expect(document.activeElement).toBe(skip);
    expect(skip).toHaveAttribute("href", "#main");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main");
  });

  it("links home and to the repository from the main navigation, not to the design page", () => {
    renderAt("/nowhere");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Check an article" })).toHaveAttribute("href", "/");
    expect(within(nav).queryByRole("link", { name: "Design system" })).not.toBeInTheDocument();
    const star = within(nav).getByRole("link", { name: /^Star on GitHub\s*\(opens in a new tab\)$/ });
    expect(star).toHaveAttribute("href", REPO_URL);
    expect(star).toHaveAttribute("target", "_blank");
    expect(star).toHaveAttribute("rel", "noreferrer");
  });

  it("switches the theme from the main navigation and remembers it", async () => {
    renderAt("/");
    const nav = screen.getByRole("navigation", { name: "Main" });
    await userEvent.click(within(nav).getByRole("button", { name: "Switch to dark theme" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    await userEvent.click(within(nav).getByRole("button", { name: "Switch to light theme" }));
    expect(document.documentElement.dataset.theme).toBe("light");
    window.localStorage.clear();
    delete document.documentElement.dataset.theme;
  });

  it("takes you to another page without a reload", async () => {
    renderAt("/design");
    await userEvent.click(screen.getByRole("link", { name: "Check an article" }));
    expect(window.location.pathname).toBe("/");
    expect(screen.getByRole("textbox")).toBeInTheDocument();
  });
});

describe("the home page", () => {
  it("marks the sample's first paragraph without linking to claim cards it does not show", () => {
    const { container } = renderAt("/");
    const marks = container.querySelectorAll(".mark");
    expect(marks.length).toBeGreaterThan(0);
    expect(container.querySelectorAll("a.mark")).toHaveLength(0);
    expect(container.querySelectorAll("[id^=claim-]")).toHaveLength(0);
  });

  it("stamps the sample as checked", () => {
    renderAt("/");
    expect(screen.getByText("checked")).toBeInTheDocument();
  });
});

const INLINE = new Set(["SPAN", "A", "STRONG", "EM", "B", "I", "SMALL", "TIME", "CODE", "ABBR", "LABEL"]);

/** Pairs of side by side inline pieces whose words touch: a screen reader reads them as one word. */
function wordsRunTogether(root: HTMLElement): string[] {
  const found: string[] = [];
  for (const el of root.querySelectorAll("*")) {
    const pieces = [...el.childNodes].filter((n) => (n.textContent ?? "") !== "");
    for (let i = 0; i + 1 < pieces.length; i++) {
      const [a, b] = [pieces[i], pieces[i + 1]];
      const inline = (n: Node | undefined) =>
        n !== undefined && (n.nodeType === Node.TEXT_NODE || INLINE.has(n.nodeName));
      if (!inline(a) || !inline(b) || (a?.nodeType === Node.TEXT_NODE && b?.nodeType === Node.TEXT_NODE)) {
        continue;
      }
      const [at, bt] = [a?.textContent ?? "", b?.textContent ?? ""];
      if (/[\p{L}\p{N}…·.)]$/u.test(at) && /^[\p{L}\p{N}(-]/u.test(bt)) {
        found.push(`"${at.slice(-20)}" + "${bt.slice(0, 20)}"`);
      }
    }
  }
  return found;
}

describe("words a screen reader reads (AC-8)", () => {
  it.each(["/", "/design", "/nowhere"])("never run together at %s", (path) => {
    const { container } = renderAt(path);
    expect(wordsRunTogether(container)).toEqual([]);
  });

  it.each([`/check/${ARTICLE_ID}`, `/check/${FAILED_ID}`])("never run together at %s", async (path) => {
    const { container } = renderAt(path);
    await screen.findByRole("region", { name: "The article" });
    expect(wordsRunTogether(container)).toEqual([]);
  });

  it("names the masthead link with both of its words", () => {
    renderAt("/");
    expect(screen.getByRole("link", { name: "factcheck the editor's proof" })).toHaveAttribute("href", "/");
  });
});

describe("axe (AC-9)", () => {
  it.each(["/", "/nowhere"])("finds nothing at %s in the paper theme", async (path) => {
    const { container } = renderAt(path);
    expect(await axeViolations(container)).toEqual([]);
  });
});
