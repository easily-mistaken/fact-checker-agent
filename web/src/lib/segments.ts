/**
 * Cut an article into paragraphs, and each paragraph into plain and marked pieces (spec 0013, AC-19).
 *
 * - Paragraphs split on blank lines. Each paragraph keeps the blank line after it as its last plain piece,
 *   so joining every piece of every paragraph gives the body back exactly.
 * - A claim belongs to the paragraph where its span `[spanStart, spanEnd)` starts. A span that runs past
 *   the end of its paragraph's text is marked only up to that end; the rest stays plain.
 * - When spans overlap, each character goes to the shortest span that covers it (then the lower `idx`), so
 *   a narrow claim nested in a wider one keeps its words and the wider one keeps the rest: "born in Warsaw"
 *   supported inside "born in Warsaw in 1869" refuted marks "in 1869" refuted. A claim can so show in
 *   several pieces; its first piece carries `first`. Whitespace at a piece's edges stays plain.
 * - A claim left with no characters (another claim of the same or a shorter span covers all of its words)
 *   goes to `unplaced`, with the claims that have no span or offsets outside the body.
 */

export interface SpanClaim {
  id: string;
  idx: number;
  spanStart: number | null;
  spanEnd: number | null;
}

export interface MarkedPiece {
  claimId: string;
  text: string;
  /** The claim's first piece in the text: it carries the claim's anchor and its full label. */
  first: boolean;
}

export type Piece = string | MarkedPiece;

export interface Paragraph {
  pieces: Piece[];
  /** The claims marked in this paragraph, in reading order. */
  claimIds: string[];
}

export interface Segments {
  paragraphs: Paragraph[];
  /** Claims with no place in the text, in `idx` order. */
  unplaced: string[];
}

interface Range {
  start: number;
  /** End of the paragraph's text, before its blank line. */
  textEnd: number;
  /** End of the range, after its blank line: ranges tile the body. */
  end: number;
}

const BLANK_LINE = /\n[ \t]*\n\s*/g;

function paragraphRanges(body: string): Range[] {
  const ranges: Range[] = [];
  const leading = body.length - body.trimStart().length;
  let start = 0;
  BLANK_LINE.lastIndex = leading;
  for (let m = BLANK_LINE.exec(body); m !== null; m = BLANK_LINE.exec(body)) {
    const end = m.index + m[0].length;
    ranges.push({ start, textEnd: m.index, end });
    start = end;
  }
  if (start < body.length || ranges.length === 0) {
    ranges.push({ start, textEnd: body.length, end: body.length });
  }
  return ranges;
}

export function isMarked(piece: Piece): piece is MarkedPiece {
  return typeof piece !== "string";
}

interface Placed {
  claim: SpanClaim;
  start: number;
  /** Clipped to the end of the paragraph's text. */
  end: number;
}

/** Who owns `[from, to)`: the shortest covering span, then the lower `idx`. */
function owner(placed: readonly Placed[], from: number, to: number): Placed | null {
  let best: Placed | null = null;
  for (const p of placed) {
    if (p.start > from || p.end < to) {
      continue;
    }
    if (
      best === null ||
      p.end - p.start < best.end - best.start ||
      (p.end - p.start === best.end - best.start && p.claim.idx < best.claim.idx)
    ) {
      best = p;
    }
  }
  return best;
}

const EDGE_SPACE = /^(\s*)([\s\S]*?)(\s*)$/;

export function segmentArticle(body: string, claims: readonly SpanClaim[]): Segments {
  if (body.length === 0) {
    return { paragraphs: [], unplaced: [...claims].sort((a, b) => a.idx - b.idx).map((c) => c.id) };
  }
  const ranges = paragraphRanges(body);
  const unplaced = new Set<string>();
  const placed: Placed[] = [];

  for (const claim of claims) {
    const { spanStart: start, spanEnd: end } = claim;
    if (start === null || end === null || start < 0 || end > body.length || end <= start) {
      unplaced.add(claim.id);
      continue;
    }
    const range = ranges.find((r) => start >= r.start && start < r.end);
    const markEnd = range === undefined ? start : Math.min(end, range.textEnd);
    if (markEnd <= start) {
      unplaced.add(claim.id); // starts in the blank line between paragraphs
      continue;
    }
    placed.push({ claim, start, end: markEnd });
  }

  // Cut the body at every span edge, give each cut to its owner, and join neighbours with one owner.
  const edges = [...new Set(placed.flatMap((p) => [p.start, p.end]))].sort((a, b) => a - b);
  const runs: { claimId: string; start: number; end: number }[] = [];
  for (let i = 0; i + 1 < edges.length; i++) {
    const from = edges[i] as number;
    const to = edges[i + 1] as number;
    const best = owner(placed, from, to);
    if (best === null) {
      continue;
    }
    const last = runs.at(-1);
    if (last !== undefined && last.claimId === best.claim.id && last.end === from) {
      last.end = to;
    } else {
      runs.push({ claimId: best.claim.id, start: from, end: to });
    }
  }
  const owning = new Set(runs.map((r) => r.claimId));
  for (const p of placed) {
    if (!owning.has(p.claim.id)) {
      unplaced.add(p.claim.id); // every word of it belongs to a shorter span
    }
  }

  const seen = new Set<string>();
  const paragraphs: Paragraph[] = ranges.map((range) => {
    const pieces: Piece[] = [];
    const claimIds: string[] = [];
    let cursor = range.start;
    for (const run of runs) {
      if (run.start < range.start || run.start >= range.end) {
        continue;
      }
      const [, lead = "", core = "", trail = ""] = EDGE_SPACE.exec(body.slice(run.start, run.end)) ?? [];
      if (core.length === 0) {
        continue; // only whitespace: it stays plain
      }
      const coreStart = run.start + lead.length;
      if (coreStart > cursor) {
        pieces.push(body.slice(cursor, coreStart));
      }
      const first = !seen.has(run.claimId);
      seen.add(run.claimId);
      pieces.push({ claimId: run.claimId, text: core, first });
      if (first) {
        claimIds.push(run.claimId);
      }
      cursor = run.end - trail.length;
    }
    if (cursor < range.end) {
      pieces.push(body.slice(cursor, range.end));
    }
    return { pieces, claimIds };
  });

  // A claim whose runs were all whitespace has no mark either.
  for (const p of placed) {
    if (!seen.has(p.claim.id)) {
      unplaced.add(p.claim.id);
    }
  }

  const order = new Map(claims.map((c) => [c.id, c.idx]));
  const unplacedIds = [...unplaced].sort((a, b) => (order.get(a) ?? 0) - (order.get(b) ?? 0));
  return { paragraphs, unplaced: unplacedIds };
}

/** Every piece's text, joined: the body back (the AC-19 round trip). */
export function joinSegments(segments: Segments): string {
  return segments.paragraphs
    .flatMap((p) => p.pieces)
    .map((piece) => (isMarked(piece) ? piece.text : piece))
    .join("");
}
