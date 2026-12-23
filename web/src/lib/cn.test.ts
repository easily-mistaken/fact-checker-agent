import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { cn, TEXT_SIZES } from "./cn";

describe("cn", () => {
  it("keeps a custom text size beside a text colour", () => {
    expect(cn("font-record text-label font-bold", "text-refuted")).toBe(
      "font-record text-label font-bold text-refuted",
    );
    for (const size of TEXT_SIZES) {
      expect(cn(`text-${size}`, "text-ink")).toBe(`text-${size} text-ink`);
    }
  });

  it("still lets a later size or colour win over an earlier one", () => {
    expect(cn("text-label text-ink", "text-note")).toBe("text-ink text-note");
    expect(cn("text-ink", "text-supported")).toBe("text-supported");
  });

  it("knows every text size tokens.css defines", () => {
    const css = readFileSync(join(__dirname, "../styles/tokens.css"), "utf8");
    const defined = [...css.matchAll(/^\s*--text-([a-z0-9]+):/gm)].map((m) => m[1]);
    expect([...TEXT_SIZES].sort()).toEqual([...new Set(defined)].sort());
  });
});
