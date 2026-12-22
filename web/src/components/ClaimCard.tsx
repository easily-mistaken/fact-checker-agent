import { cn } from "../lib/cn";
import { type ClaimView, claimAnchor, claimNumber, claimState, markAnchor, noteFor } from "../lib/verdict";
import { RoughShape } from "./RoughShape";
import { VerdictLabel } from "./VerdictLabel";
import { VoteTally } from "./VoteTally";

/**
 * One claim in the claim list (spec 0013, AC-7): the claim's text, its label, tally, confidence word, the
 * handwritten note, and a "show in the article" link back to its mark. Marks link here (`#claim-<id>`).
 */

export interface ClaimCardProps {
  claim: ClaimView;
  /** False for a claim with no mark in the text: the card then has no link back. */
  placed?: boolean;
  headingLevel?: 3 | 4;
  className?: string;
}

export function ClaimCard({ claim, placed = true, headingLevel = 3, className }: ClaimCardProps) {
  const state = claimState(claim.status, claim.verdict);
  const note = noteFor(state, claim.justification);
  const Heading = headingLevel === 3 ? "h3" : "h4";
  return (
    <article
      id={claimAnchor(claim.id)}
      className={cn("relative flex scroll-mt-6 flex-col gap-3 rounded-md bg-paper-raised p-5", className)}
      data-state={state}
    >
      <RoughShape
        shape="box"
        seedKey={claim.id}
        width={400}
        height={200}
        className="pointer-events-none absolute inset-0 size-full"
      />
      <div className="relative flex flex-wrap items-center gap-3">
        <Heading className="m-0">
          <VerdictLabel state={state} claimNumber={claimNumber(claim)} />
        </Heading>
        <VoteTally votes={claim.votes} verdict={claim.verdict} agreement={claim.agreement} seedKey={claim.id} />
        {claim.confidence !== null && (
          <span className="font-record text-label text-graphite uppercase">{claim.confidence} confidence</span>
        )}
      </div>
      <p className="relative m-0 font-print text-body text-ink">{claim.text}</p>
      {note !== null && <p className="relative m-0 font-hand text-note text-ink">{note}</p>}
      {placed && (
        <a
          href={`#${markAnchor(claim.id)}`}
          className="relative inline-flex min-h-11 items-center self-start font-record text-label font-bold text-stamp-ink uppercase underline underline-offset-4"
        >
          Show in the article<span className="visually-hidden">{`: claim ${claimNumber(claim)}`}</span>
        </a>
      )}
    </article>
  );
}
