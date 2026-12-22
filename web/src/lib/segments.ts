/**
 * Cut an article into paragraphs, and each paragraph into plain and marked pieces (spec 0013, AC-19).
 *
 * - Paragraphs split on blank lines. Each paragraph keeps the blank line after it as its last plain piece,
 *   so joining every piece of every paragraph gives the body back exactly.
 * - A claim belongs to the paragraph where its span `[spanStart, spanEnd)` starts. A span that runs past
 *   the end of its paragraph's text is marked only up to that end; the rest stays plain.
 * - When two spans overlap, the one that starts first (then the lower `idx`) keeps its mark; the other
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

export function segmentArticle(body: string, claims: readonly SpanClaim[]): Segments {
  if (body.length === 0) {
    return { paragraphs: [], unplaced: [...claims].sort((a, b) => a.idx - b.idx).map((c) => c.id) };
  }
  const ranges = paragraphRanges(body);
  const unplaced = new Set<string>();
  const placed: { claim: SpanClaim; start: number; end: number }[] = [];

  const byStart = [...claims].sort(
    (a, b) => (a.spanStart ?? Number.POSITIVE_INFINITY) - (b.spanStart ?? Number.POSITIVE_INFINITY) || a.idx - b.idx,
  );
  let reachedEnd = 0;
  for (const claim of byStart) {
    const { spanStart: start, spanEnd: end } = claim;
    if (start === null || end === null || start < 0 || end > body.length || end <= start) {
      unplaced.add(claim.id);
      continue;
    }
    if (start < reachedEnd) {
      unplaced.add(claim.id); // overlaps a span that started earlier
      continue;
    }
    reachedEnd = end;
    placed.push({ claim, start, end });
  }

  const paragraphs: Paragraph[] = ranges.map((range) => {
    const pieces: Piece[] = [];
    const claimIds: string[] = [];
    let cursor = range.start;
    for (const p of placed) {
      if (p.start < range.start || p.start >= range.end) {
        continue;
      }
      const markEnd = Math.min(p.end, range.textEnd);
      if (markEnd <= p.start) {
        unplaced.add(p.claim.id); // starts in the blank line between paragraphs
        continue;
      }
      if (p.start > cursor) {
        pieces.push(body.slice(cursor, p.start));
      }
      pieces.push({ claimId: p.claim.id, text: body.slice(p.start, markEnd) });
      claimIds.push(p.claim.id);
      cursor = markEnd;
    }
    if (cursor < range.end) {
      pieces.push(body.slice(cursor, range.end));
    }
    return { pieces, claimIds };
  });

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
