/**
 * The written system and the tokens never drift (spec 0013, AC-1), and every contrast pair passes in both
 * themes (AC-2). Reads `design.md` at the repo root and `tokens.css` beside this file.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { type ColourTable, contrastRatio, parseContrastTable, parseDesignTokens, parseTokensCss } from "./tokenFiles";

const ROOT = join(__dirname, "..", "..", "..");
const designMd = readFileSync(join(ROOT, "design.md"), "utf8");
const tokensCss = readFileSync(join(__dirname, "tokens.css"), "utf8");

const css = parseTokensCss(tokensCss);
const doc = parseDesignTokens(designMd);

const AC2_PAIRS = [
  ["--ink", "--paper", 4.5],
  ["--ink", "--paper-raised", 4.5],
  ["--graphite", "--paper", 4.5],
  ["--graphite", "--paper-raised", 4.5],
  ["--supported", "--paper", 4.5],
  ["--supported", "--paper-raised", 4.5],
  ["--refuted", "--paper", 4.5],
  ["--refuted", "--paper-raised", 4.5],
  ["--stamp-ink", "--paper", 4.5],
  ["--stamp-ink", "--paper-raised", 4.5],
  ["--ink", "--supported-fill", 4.5],
  ["--border", "--paper", 3],
  ["--border", "--paper-raised", 3],
  ["--stamp-ink", "--paper", 3],
] as const;

describe("token parity (AC-1)", () => {
  it("finds tokens in both files", () => {
    expect(Object.keys(css.light).length).toBeGreaterThan(30);
    expect(Object.keys(css.dark)).toHaveLength(13);
    expect(Object.keys(doc.colours)).toHaveLength(13);
  });

  it("records every colour token with the same paper and chalkboard values", () => {
    expect(Object.keys(doc.colours).sort()).toEqual(Object.keys(css.dark).sort());
    for (const [name, { light, dark }] of Object.entries(doc.colours)) {
      expect(css.light[name], `${name} paper`).toBe(light);
      expect(css.dark[name], `${name} chalkboard`).toBe(dark);
    }
  });

  it("gives the toggle's dark choice exactly the system's chalkboard values", () => {
    expect(css.darkChoice).toEqual(css.dark);
  });

  it("fails when the two chalkboard blocks drift", () => {
    const drifted = parseTokensCss(tokensCss.replace(/(data-theme="dark"\] \{[\s\S]*?--ink: )#ece8df/, "$1#ece8de"));
    expect(drifted.darkChoice).not.toEqual(drifted.dark);
  });

  it("records every other token with the same value, and none is missing from either file", () => {
    const cssOther = Object.keys(css.light).filter((name) => !(name in css.dark));
    expect(Object.keys(doc.scale).sort()).toEqual(cssOther.sort());
    for (const [name, value] of Object.entries(doc.scale)) {
      expect(css.light[name], name).toBe(value);
    }
  });

  it("fails when tokens.css changes a value but design.md does not", () => {
    const drifted = parseTokensCss(tokensCss.replace("--graphite: #5e6470;", "--graphite: #5e6471;"));
    expect(drifted.light["--graphite"]).not.toBe(doc.colours["--graphite"]?.light);
  });
});

describe("contrast (AC-2)", () => {
  const table = parseContrastTable(designMd);

  it("holds exactly the AC-2 pairs", () => {
    expect(table.map((row) => [row.foreground, row.background, row.needs])).toEqual(
      AC2_PAIRS.map(([fg, bg, needs]) => [fg, bg, needs]),
    );
  });

  for (const [theme, values] of [
    ["paper", css.light],
    ["chalkboard", { ...css.light, ...css.dark }],
  ] as [string, ColourTable][]) {
    it.each(AC2_PAIRS)(`%s on %s meets %s:1 in ${theme}`, (fg, bg, needs) => {
      const ratio = contrastRatio(values[fg] ?? "", values[bg] ?? "");
      expect(ratio).toBeGreaterThanOrEqual(needs);
    });
  }

  it("records each ratio as computed, floored to one decimal", () => {
    const dark = { ...css.light, ...css.dark };
    for (const row of table) {
      const paper = Math.floor(contrastRatio(css.light[row.foreground] ?? "", css.light[row.background] ?? "") * 10);
      const chalk = Math.floor(contrastRatio(dark[row.foreground] ?? "", dark[row.background] ?? "") * 10);
      expect(row.paper * 10, `${row.foreground} on ${row.background}, paper`).toBeCloseTo(paper, 5);
      expect(row.chalkboard * 10, `${row.foreground} on ${row.background}, chalkboard`).toBeCloseTo(chalk, 5);
    }
  });

  it("fails when graphite is lightened below the limit", () => {
    const lighter: ColourTable = { ...css.light, "--graphite": "#9a9fa8" };
    expect(contrastRatio(lighter["--graphite"] ?? "", lighter["--paper"] ?? "")).toBeLessThan(4.5);
  });

  it("keeps --rule under 3:1, so it can never pass as a border", () => {
    expect(contrastRatio(css.light["--rule"] ?? "", css.light["--paper"] ?? "")).toBeLessThan(3);
    expect(contrastRatio(css.dark["--rule"] ?? "", css.dark["--paper"] ?? "")).toBeLessThan(3);
  });

  it("computes the WCAG reference ratios", () => {
    expect(contrastRatio("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrastRatio("#777777", "#ffffff")).toBeCloseTo(4.48, 2);
  });
});
