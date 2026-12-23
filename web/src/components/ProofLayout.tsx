import { Fragment } from "react";
import { cn } from "../lib/cn";
import { isMarked, segmentArticle } from "../lib/segments";
import { type ClaimView, claimAnchor, claimNumber, claimState, markAnchor } from "../lib/verdict";
import { MarginNote } from "./MarginNote";
import { UnplacedClaimNote } from "./UnplacedClaimNote";
import { VerdictMark } from "./VerdictMark";

/**
 * The proof (spec 0013, AC-7, AC-8, AC-11, AC-19): the article in print, its claims marked on the text,
 * and each paragraph followed in the DOM by its margin notes, so tab order is reading order. From 1024px
 * the notes sit in a column beside their paragraph; below that they stack under it. Claims with no place
 * in the text follow the article as unplaced notes.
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
  className?: string;
}

export function ProofLayout({
  body,
  claims,
  animateIn = false,
  animateIds,
  linkMarks = true,
  className,
}: ProofLayoutProps) {
  const segments = segmentArticle(body, claims);
  const byId = new Map(claims.map((c) => [c.id, c]));
  const unplaced = segments.unplaced.flatMap((id) => {
    const claim = byId.get(id);
    return claim === undefined ? [] : [claim];
  });

  return (
    <div className={cn("flex flex-col gap-8", className)}>
      <div className="proof-grid">
        {segments.paragraphs.map((paragraph, p) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: paragraphs come from one body, in a fixed order
          <Fragment key={p}>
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
                    key={piece.claimId}
                    id={linkMarks ? markAnchor(claim.id) : undefined}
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
            <div className="proof-notes flex flex-col gap-5">
              {paragraph.claimIds.flatMap((id) => {
                const claim = byId.get(id);
                return claim === undefined ? [] : [<MarginNote key={id} claim={claim} />];
              })}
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
