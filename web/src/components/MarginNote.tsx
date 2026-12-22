import { cn } from "../lib/cn";
import { type ClaimView, claimNumber, claimState, noteFor, type Sign, signFor } from "../lib/verdict";
import { RoughShape, type Tone } from "./RoughShape";
import { VerdictLabel } from "./VerdictLabel";
import { VoteTally } from "./VoteTally";

/**
 * The checker's note in the margin beside a paragraph (spec 0013, AC-7): the hand drawn sign, the record
 * label, the vote tally, the confidence word when set, and a short handwritten note.
 */

export interface MarginNoteProps {
  claim: ClaimView;
  className?: string;
}

const SIGN_TONE: Record<Sign, Tone> = { check: "supported", cross: "refuted", question: "graphite" };

export function MarginNote({ claim, className }: MarginNoteProps) {
  const state = claimState(claim.status, claim.verdict);
  const sign = signFor(state);
  const note = noteFor(state, claim.justification);
  return (
    <div className={cn("flex flex-col gap-1", className)} data-state={state}>
      <div className="flex flex-wrap items-center gap-2">
        {sign !== null ? (
          <RoughShape shape={sign} seedKey={claim.id} width={22} height={22} stroke="ink" tone={SIGN_TONE[sign]} />
        ) : (
          <RoughShape shape="line" seedKey={claim.id} width={22} height={22} tone="graphite" />
        )}
        <VerdictLabel state={state} claimNumber={claimNumber(claim)} />
        <VoteTally votes={claim.votes} verdict={claim.verdict} agreement={claim.agreement} seedKey={claim.id} />
      </div>
      {claim.confidence !== null && (
        <span className="font-record text-label text-graphite uppercase">{claim.confidence} confidence</span>
      )}
      {note !== null && <p className="m-0 font-hand text-note text-ink">{note}</p>}
    </div>
  );
}
