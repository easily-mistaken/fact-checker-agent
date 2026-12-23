import { Fragment, type RefObject, useEffect, useRef } from "react";
import { cn } from "../lib/cn";
import { isMarked, segmentArticle } from "../lib/segments";
import { type ClaimView, claimAnchor, claimNumber, claimState, markAnchor } from "../lib/verdict";
import { MarginNote } from "./MarginNote";
import { foldRuns, MarginNoteGroup } from "./MarginNoteGroup";
import { UnplacedClaimNote } from "./UnplacedClaimNote";
import { VerdictMark } from "./VerdictMark";

/**
 * The proof (spec 0013, AC-7, AC-8, AC-11, AC-19): the article in print, its claims marked on the text,
 * and each paragraph followed in the DOM by its margin notes, so tab order is reading order. From 1024px
 * the notes sit in a column beside their paragraph; below that they stack under it. Claims with no place
 * in the text follow the article as unplaced notes. When a paragraph's notes run longer than the
 * paragraph, the paragraph stays in view beside them (`proof-cell`, sticky only if it fits the window).
 */

export interface ProofLayoutProps {
  body: string;
  claims: readonly ClaimView[];
  /** Draw the marks in (off under reduced motion). */
  animateIn?: boolean;
  /** Draw in only the marks of these claim ids (spec 0015, AC-15): the verdicts that arrived live. */
  animateIds?: ReadonlySet<string>;
  /** Link each mark to its claim card (`#claim-<id>`); off when the page shows no claim list. */
  linkMarks?: boolean;
  /** The claim a "Show in the article" link points at: every piece of its mark and its note stand out. */
  selectedId?: string | null;
  className?: string;
}

export function ProofLayout({
  body,
  claims,
  animateIn = false,
  animateIds,
  linkMarks = true,
  selectedId = null,
  className,
}: ProofLayoutProps) {
  const segments = segmentArticle(body, claims);
  const grid = useRef<HTMLDivElement>(null);
  useStickyFit(grid);
  const byId = new Map(claims.map((c) => [c.id, c]));
  const unplaced = segments.unplaced.flatMap((id) => {
    const claim = byId.get(id);
    return claim === undefined ? [] : [claim];
  });

  return (
    <div className={cn("flex flex-col gap-8", className)}>
      <div ref={grid} className="proof-grid">
        {segments.paragraphs.map((paragraph, p) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: paragraphs come from one body, in a fixed order
          <Fragment key={p}>
            <div className="proof-cell">
              <p className="proof-text m-0 font-print text-article text-ink">
                {paragraph.pieces.map((piece, i) => {
                  if (!isMarked(piece)) {
                    // biome-ignore lint/suspicious/noArrayIndexKey: pieces of one paragraph never reorder
                    return <Fragment key={i}>{piece}</Fragment>;
                  }
                  const claim = byId.get(piece.claimId);
                  if (claim === undefined) {
                    // biome-ignore lint/suspicious/noArrayIndexKey: pieces of one paragraph never reorder
                    return <Fragment key={i}>{piece.text}</Fragment>;
                  }
                  return (
                    <VerdictMark
                      // biome-ignore lint/suspicious/noArrayIndexKey: pieces of one paragraph never reorder
                      key={i}
                      id={linkMarks && piece.first ? markAnchor(claim.id) : undefined}
                      continued={!piece.first}
                      selected={claim.id === selectedId}
                      state={claimState(claim.status, claim.verdict)}
                      claimNumber={claimNumber(claim)}
                      href={linkMarks ? `#${claimAnchor(claim.id)}` : undefined}
                      animateIn={animateIn || (animateIds?.has(claim.id) ?? false)}
                    >
                      {piece.text}
                    </VerdictMark>
                  );
                })}
              </p>
            </div>
            <div className="proof-notes flex flex-col gap-1">
              {foldRuns(
                paragraph.claimIds.flatMap((id) => {
                  const claim = byId.get(id);
                  return claim === undefined ? [] : [claim];
                }),
              ).map((slot) =>
                slot.kind === "note" ? (
                  <MarginNote key={slot.claim.id} claim={slot.claim} foldable selected={slot.claim.id === selectedId} />
                ) : (
                  <MarginNoteGroup
                    key={slot.claims.map((c) => c.id).join(":")}
                    claims={slot.claims}
                    selectedId={selectedId}
                  />
                ),
              )}
            </div>
          </Fragment>
        ))}
      </div>
      {unplaced.length > 0 && (
        <section aria-label="Claims not marked in the text" className="flex flex-col gap-4">
          {unplaced.map((claim) => (
            <UnplacedClaimNote
              key={claim.id}
              claim={claim}
              reason={claim.spanStart === null || claim.spanEnd === null ? "no-span" : "overlap"}
            />
          ))}
        </section>
      )}
    </div>
  );
}

/** Mark each paragraph that fits the window (`data-fits`), so CSS keeps only those in view while scrolling. */
function useStickyFit(grid: RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    const root = grid.current;
    if (root === null || typeof ResizeObserver === "undefined") {
      return;
    }
    const measure = () => {
      const room = window.innerHeight - 48;
      for (const text of root.querySelectorAll<HTMLElement>(".proof-text")) {
        text.toggleAttribute("data-fits", text.offsetHeight <= room);
      }
    };
    const observer = new ResizeObserver(measure);
    observer.observe(root);
    window.addEventListener("resize", measure);
    measure();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [grid]);
}
