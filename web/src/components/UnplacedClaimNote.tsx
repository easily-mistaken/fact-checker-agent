import { type ClaimView, claimNumber, claimState, noteFor } from "../lib/verdict";
import { RoughShape } from "./RoughShape";
import { VerdictLabel } from "./VerdictLabel";
import { VoteTally } from "./VoteTally";

/**
 * A claim that has no mark in the text (spec 0013, AC-7): its words were not found (no span), or its span
 * is covered word for word by shorter claims, which keep the marks. It says why, then shows the claim.
 */

export type UnplacedReason = "no-span" | "overlap";

export interface UnplacedClaimNoteProps {
  claim: ClaimView;
  reason: UnplacedReason;
}

const WHY: Record<UnplacedReason, string> = {
  "no-span": "couldn't find these words in the text",
  overlap: "these words overlap a claim marked in the text",
};

export function UnplacedClaimNote({ claim, reason }: UnplacedClaimNoteProps) {
  const state = claimState(claim.status, claim.verdict);
  const note = noteFor(state, claim.justification);
  return (
    <div className="relative flex flex-col gap-2 rounded-md p-5" data-state={state} data-reason={reason}>
      <RoughShape
        shape="box"
        seedKey={`unplaced:${claim.id}`}
        width={400}
        height={160}
        tone="border"
        dashed
        className="pointer-events-none absolute inset-0 size-full"
      />
      <p className="relative m-0 font-hand text-note text-graphite">{`Not marked: ${WHY[reason]}.`}</p>
      <div className="relative flex flex-wrap items-center gap-3">
        <VerdictLabel state={state} claimNumber={claimNumber(claim)} />
        <VoteTally votes={claim.votes} verdict={claim.verdict} agreement={claim.agreement} seedKey={claim.id} />
      </div>
      <p className="relative m-0 font-print text-body text-ink">{claim.text}</p>
      {note !== null && <p className="relative m-0 font-hand text-note text-ink">{note}</p>}
    </div>
  );
}
