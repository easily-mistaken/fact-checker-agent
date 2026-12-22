/**
 * Components read colours only through tokens (spec 0013, AC-3): no hex, rgb, or hsl colour literal in any
 * file under `src/components/`.
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";
import { colourLiterals } from "../test/colourLiterals";

const HERE = __dirname;
function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

describe("colour literals (AC-3)", () => {
  const sources = files(HERE);

  it("scans every component file", () => {
    expect(sources.map((p) => relative(HERE, p))).toEqual(expect.arrayContaining(["VerdictMark.tsx", "ui/button.tsx"]));
  });

  it.each(sources.map((path) => [relative(HERE, path), path]))("%s has no colour literal", (_name, path) => {
    expect(colourLiterals(readFileSync(path, "utf8"))).toEqual([]);
  });

  it("catches each kind of literal and ignores in page anchors", () => {
    // Built from parts, so this file itself passes the scan above.
    const hash = "#";
    const open = "(";
    expect(colourLiterals(`style={{ color: "${hash}fff" }}`)).toHaveLength(1);
    expect(colourLiterals(`stroke: ${hash}2A7048;`)).toHaveLength(1);
    expect(colourLiterals(`fill: rgb${open}0 0 0)`)).toHaveLength(1);
    expect(colourLiterals(`fill: hsla${open}0, 0%, 0%, 1)`)).toHaveLength(1);
    expect(colourLiterals('href="#claim-hp-01" href="#main"')).toEqual([]);
  });
});
