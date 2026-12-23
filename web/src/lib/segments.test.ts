import { describe, expect, it } from "vitest";
import { isMarked, joinSegments, type SpanClaim, segmentArticle } from "./segments";

function at(body: string, id: string, idx: number, quote: string): SpanClaim {
  const start = body.indexOf(quote);
  if (start < 0) {
    throw new Error(`quote not found: ${quote}`);
  }
  return { id, idx, spanStart: start, spanEnd: start + quote.length };
}

const BODY = "Alpha one. Beta two.\n\nGamma three. Delta four.\n\n\nEpsilon five.";

describe("segmentArticle", () => {
  it("splits on blank lines and joins back to the body exactly", () => {
    // covers: AC-19
    const segments = segmentArticle(BODY, []);
    expect(segments.paragraphs).toHaveLength(3);
    expect(joinSegments(segments)).toBe(BODY);
    expect(segments.unplaced).toEqual([]);
  });

  it("marks each claim in the paragraph where its span starts, in reading order", () => {
    // covers: AC-19
    const claims = [at(BODY, "b", 1, "Delta four"), at(BODY, "a", 0, "Beta two"), at(BODY, "c", 2, "Gamma")];
    const segments = segmentArticle(BODY, claims);
    expect(segments.paragraphs.map((p) => p.claimIds)).toEqual([["a"], ["c", "b"], []]);
    const second = segments.paragraphs[1]?.pieces ?? [];
    expect(second.filter(isMarked).map((p) => p.text)).toEqual(["Gamma", "Delta four"]);
    expect(joinSegments(segments)).toBe(BODY);
  });

  it("gives a nested claim its own words and the wider claim the rest", () => {
    // covers: AC-19 (amended: the shortest covering span owns each character)
    const body = "She was born in Warsaw in 1869 and moved to Paris.";
    const wide = at(body, "wide", 0, "She was born in Warsaw in 1869");
    const narrow = at(body, "narrow", 1, "She was born in Warsaw");
    const segments = segmentArticle(body, [wide, narrow]);
    const marked = segments.paragraphs[0]?.pieces.filter(isMarked) ?? [];
    expect(marked).toEqual([
      { claimId: "narrow", text: "She was born in Warsaw", first: true },
      { claimId: "wide", text: "in 1869", first: true },
    ]);
    expect(segments.paragraphs[0]?.claimIds).toEqual(["narrow", "wide"]);
    expect(segments.unplaced).toEqual([]);
    expect(joinSegments(segments)).toBe(body);
  });

  it("splits a wide claim around a claim nested in its middle", () => {
    // covers: AC-19
    const body = "In 1903 she shared the prize with Pierre and Ernest Rutherford, the first woman.";
    const wide = at(body, "wide", 0, "In 1903 she shared the prize with Pierre and Ernest Rutherford");
    const mid = at(body, "mid", 1, "she shared the prize");
    const segments = segmentArticle(body, [wide, mid]);
    const marked = segments.paragraphs[0]?.pieces.filter(isMarked) ?? [];
    expect(marked.map((p) => [p.claimId, p.text, p.first])).toEqual([
      ["wide", "In 1903", true],
      ["mid", "she shared the prize", true],
      ["wide", "with Pierre and Ernest Rutherford", false],
    ]);
    expect(joinSegments(segments)).toBe(body);
  });

  it("gives crossing spans their own words, the overlap to the shorter one", () => {
    // covers: AC-19
    const first = at(BODY, "first", 3, "Gamma three");
    const second = at(BODY, "second", 1, "three. Delta four");
    const segments = segmentArticle(BODY, [second, first]);
    const marked = segments.paragraphs[1]?.pieces.filter(isMarked) ?? [];
    expect(marked.map((p) => [p.claimId, p.text])).toEqual([
      ["first", "Gamma three"],
      ["second", ". Delta four"],
    ]);
    expect(segments.unplaced).toEqual([]);
    expect(joinSegments(segments)).toBe(BODY);
  });

  it("sends a claim with the same span as a lower idx claim to unplaced", () => {
    // covers: AC-19
    const a = { id: "a", idx: 2, spanStart: 0, spanEnd: 5 };
    const b = { id: "b", idx: 1, spanStart: 0, spanEnd: 5 };
    const segments = segmentArticle(BODY, [a, b]);
    expect(segments.paragraphs[0]?.claimIds).toEqual(["b"]);
    expect(segments.unplaced).toEqual(["a"]);
  });

  it("sends claims with no span or offsets outside the body to unplaced, in idx order", () => {
    // covers: AC-19
    const claims: SpanClaim[] = [
      { id: "none", idx: 4, spanStart: null, spanEnd: null },
      { id: "past", idx: 1, spanStart: 5, spanEnd: BODY.length + 1 },
      { id: "negative", idx: 3, spanStart: -1, spanEnd: 4 },
      { id: "empty", idx: 2, spanStart: 7, spanEnd: 7 },
    ];
    const segments = segmentArticle(BODY, claims);
    expect(segments.unplaced).toEqual(["past", "empty", "negative", "none"]);
    expect(joinSegments(segments)).toBe(BODY);
  });

  it("marks a span that runs past its paragraph only up to the paragraph's end", () => {
    // covers: AC-19
    const start = BODY.indexOf("Beta");
    const end = BODY.indexOf("Gamma") + 5;
    const segments = segmentArticle(BODY, [{ id: "x", idx: 0, spanStart: start, spanEnd: end }]);
    const marked = segments.paragraphs[0]?.pieces.filter(isMarked) ?? [];
    expect(marked.map((p) => p.text)).toEqual(["Beta two."]);
    expect(segments.paragraphs[1]?.claimIds).toEqual([]);
    expect(joinSegments(segments)).toBe(BODY);
  });

  it("keeps leading and trailing whitespace in the round trip", () => {
    // covers: AC-19
    const body = "\n\n  Lead para.\n\nTail para.\n\n";
    const segments = segmentArticle(body, [at(body, "t", 0, "Tail")]);
    expect(joinSegments(segments)).toBe(body);
    expect(segments.paragraphs).toHaveLength(2);
    expect(segments.paragraphs[1]?.claimIds).toEqual(["t"]);
  });

  it("handles an empty body and a body with no blank line", () => {
    // covers: AC-19
    expect(segmentArticle("", [{ id: "a", idx: 0, spanStart: null, spanEnd: null }])).toEqual({
      paragraphs: [],
      unplaced: ["a"],
    });
    const one = segmentArticle("Just one line.\nAnd a soft break.", []);
    expect(one.paragraphs).toHaveLength(1);
  });

  it("joins back exactly for random spans, overlaps included", () => {
    // covers: AC-19 (a seeded property check)
    let state = 42;
    const random = (n: number) => {
      state = (Math.imul(state, 1103515245) + 12345) & 0x7fffffff;
      return state % n;
    };
    const words = ["one", "two", "three", "\n\n", "\n", "  ", "four.", "£5", "é"];
    for (let round = 0; round < 200; round++) {
      const body = Array.from({ length: 5 + random(30) }, () => words[random(words.length)]).join(" ");
      const claims: SpanClaim[] = Array.from({ length: random(8) }, (_, idx) => {
        const start = random(body.length + 2) - 1;
        return { id: `c${idx}`, idx, spanStart: start, spanEnd: start + random(20) };
      });
      const segments = segmentArticle(body, claims);
      expect(joinSegments(segments)).toBe(body);
      const placed = segments.paragraphs.flatMap((p) => p.claimIds);
      expect(new Set([...placed, ...segments.unplaced]).size).toBe(claims.length);
      expect(placed.filter((id) => segments.unplaced.includes(id))).toEqual([]);
      const firsts = segments.paragraphs.flatMap((p) => p.pieces.filter(isMarked).filter((m) => m.first));
      expect(firsts.map((m) => m.claimId).sort()).toEqual([...placed].sort());
    }
  });
});
