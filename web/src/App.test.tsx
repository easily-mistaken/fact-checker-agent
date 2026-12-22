import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { describe, expect, it } from "vitest";
import { App } from "./App";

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

  it("links to both pages from the main navigation", () => {
    renderAt("/nowhere");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Check an article" })).toHaveAttribute("href", "/");
    expect(within(nav).getByRole("link", { name: "Design system" })).toHaveAttribute("href", "/design");
  });

  it("takes you to another page without a reload", async () => {
    renderAt("/");
    await userEvent.click(screen.getByRole("link", { name: "Design system" }));
    expect(window.location.pathname).toBe("/design");
    expect(screen.getByRole("heading", { level: 1, name: "The editor's proof" })).toBeInTheDocument();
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

describe("axe (AC-9)", () => {
  it.each(["/", "/nowhere"])("finds nothing at %s in the paper theme", async (path) => {
    const { container } = renderAt(path);
    expect(await axeViolations(container)).toEqual([]);
  });
});
