import { describe, expect, it } from "vitest";
import { fnv1a32, seedFor } from "./seed";

describe("fnv1a32", () => {
  it("matches the reference FNV-1a 32 bit values", () => {
    // covers: AC-5 (published test vectors)
    expect(fnv1a32("")).toBe(0x811c9dc5);
    expect(fnv1a32("a")).toBe(0xe40c292c);
    expect(fnv1a32("foobar")).toBe(0xbf9cf968);
  });

  it("hashes the UTF-8 bytes, not UTF-16 units", () => {
    // covers: AC-5
    expect(fnv1a32("é")).not.toBe(fnv1a32("\u00e9".normalize("NFD")));
    // "£" is two UTF-8 bytes, 0xc2 0xa3: hashed byte by byte.
    let expected = 0x811c9dc5;
    for (const byte of [0xc2, 0xa3]) {
      expected = Math.imul(expected ^ byte, 0x01000193) >>> 0;
    }
    expect(fnv1a32("£")).toBe(expected);
  });
});

describe("seedFor", () => {
  it("masks to 31 bits", () => {
    // covers: AC-5
    expect(seedFor("a")).toBe(0xe40c292c & 0x7fffffff);
    for (const key of ["hp-01", "button", "stamp:done", "x".repeat(200)]) {
      const seed = seedFor(key);
      expect(seed).toBeGreaterThan(0);
      expect(seed).toBeLessThanOrEqual(0x7fffffff);
    }
  });

  it("is stable for a key", () => {
    // covers: AC-5
    expect(seedFor("hp-01")).toBe(seedFor("hp-01"));
    expect(seedFor("hp-01")).not.toBe(seedFor("hp-02"));
  });
});
