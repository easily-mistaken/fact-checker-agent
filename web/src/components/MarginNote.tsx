import { cn } from "../lib/cn";
import { type ClaimState, type ClaimView, claimNumber, claimState, noteFor, type Sign, signFor } from "../lib/verdict";
import { RoughShape, type Tone } from "./RoughShape";
import { VerdictLabel } from "./VerdictLabel";
import { VoteTally } from "./VoteTally";

/**
 * The checker's note in the margin beside a paragraph (spec 0013, AC-7): the hand drawn sign, the record
 * label, the vote tally, the confidence word when set, and a short handwritten note. `foldable` puts the
 * note in a native `<details>`: the sign, label, and tally stay as its one line summary, and the confidence
 * and note open on demand. A folded note starts open only when it needs reading (refuted, unverifiable,
 * failed), so a long article's margin stays short.
 */

export interface MarginNoteProps {
  claim: ClaimView;
  /** Fold the confidence and note under a one line summary. */
  foldable?: boolean;
  /** The claim a "Show in the article" link points at: opened and boxed in stamp ink. */
  selected?: boolean;
  className?: string;
}

/** The states whose folded note starts open: the ones an editor has to act on. */
export function opensByDefault(state: ClaimState): boolean {
  return state === "refuted" || state === "unverifiable" || state === "failed";
}

const SIGN_TONE: Record<Sign, Tone> = { check: "supported", cross: "refuted", question: "graphite" };

export function MarginNote({ claim, foldable = false, selected = false, className }: MarginNoteProps) {
  const state = claimState(claim.status, claim.verdict);
  const sign = signFor(state);
  const note = noteFor(state, claim.justification);
  const head = (
    <>
      {sign !== null ? (
        <RoughShape shape={sign} seedKey={claim.id} width={22} height={22} stroke="ink" tone={SIGN_TONE[sign]} />
      ) : (
        <RoughShape shape="line" seedKey={claim.id} width={22} height={22} tone="graphite" />
      )}
      <VerdictLabel state={state} claimNumber={claimNumber(claim)} />{" "}
      <VoteTally votes={claim.votes} verdict={claim.verdict} agreement={claim.agreement} seedKey={claim.id} />
    </>
  );
  const body = (
    <>
      {claim.confidence !== null && (
        <span className="font-record text-label text-graphite uppercase">{claim.confidence} confidence</span>
      )}
      {note !== null && <p className="m-0 font-hand text-note text-ink">{note}</p>}
    </>
  );
  if (foldable) {
    return (
      <details
        className={cn("margin-fold flex flex-col gap-1", className)}
        data-state={state}
        data-selected={selected ? "" : undefined}
        open={selected || opensByDefault(state)}
      >
        <summary className="flex min-h-11 cursor-pointer list-none flex-wrap items-center gap-x-1.5">
          <span aria-hidden="true" className="fold-mark font-record text-label text-graphite">
            ▸
          </span>
          {head}
        </summary>
        <div className="flex flex-col gap-1 pb-1">{body}</div>
      </details>
    );
  }
  return (
    <div className={cn("flex flex-col gap-1", className)} data-state={state}>
      <div className="flex flex-wrap items-center gap-2">{head}</div>
      {body}
    </div>
  );
}
