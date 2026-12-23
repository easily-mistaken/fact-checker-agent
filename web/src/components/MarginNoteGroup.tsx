import { cn } from "../lib/cn";
import { type ClaimView, claimNumber, claimState } from "../lib/verdict";
import { MarginNote } from "./MarginNote";
import { RoughShape } from "./RoughShape";

/**
 * A run of supported margin notes folded into one line, such as "4 supported · claims 1, 3, 5, 6". Supported
 * claims need the least reading, so a long article's margin shows mostly the notes that do. It opens to the
 * run's own folded notes, in reading order. `foldRuns` decides the runs; a lone supported note stays alone.
 */

/** A note on its own, or a run of two or more supported notes side by side in reading order. */
export type NoteSlot = { kind: "note"; claim: ClaimView } | { kind: "group"; claims: ClaimView[] };

export function foldRuns(claims: readonly ClaimView[]): NoteSlot[] {
  const slots: NoteSlot[] = [];
  let run: ClaimView[] = [];
  const flush = () => {
    if (run.length > 1) {
      slots.push({ kind: "group", claims: run });
    } else if (run[0] !== undefined) {
      slots.push({ kind: "note", claim: run[0] });
    }
    run = [];
  };
  for (const claim of claims) {
    if (claimState(claim.status, claim.verdict) === "supported") {
      run.push(claim);
    } else {
      flush();
      slots.push({ kind: "note", claim });
    }
  }
  flush();
  return slots;
}

export interface MarginNoteGroupProps {
  claims: readonly ClaimView[];
  /** A claim in the run that a "Show in the article" link points at: the group opens to show it. */
  selectedId?: string | null;
  className?: string;
}

export function MarginNoteGroup({ claims, selectedId = null, className }: MarginNoteGroupProps) {
  const numbers = claims
    .map(claimNumber)
    .sort((a, b) => a - b)
    .join(", ");
  const key = claims.map((c) => c.id).join(":");
  return (
    <details
      className={cn("margin-fold flex flex-col gap-1", className)}
      data-state="supported"
      open={claims.some((c) => c.id === selectedId)}
    >
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-x-1.5">
        <span aria-hidden="true" className="fold-mark font-record text-label text-graphite">
          ▸
        </span>
        <RoughShape shape="check" seedKey={`group:${key}`} width={22} height={22} stroke="ink" tone="supported" />
        <span className="min-w-0 flex-1 font-record text-label font-bold text-supported uppercase">
          {`${claims.length} supported · claims ${numbers}`}
        </span>
      </summary>
      <div className="flex flex-col gap-1 border-rule border-l ps-3">
        {claims.map((claim) => (
          <MarginNote key={claim.id} claim={claim} foldable selected={claim.id === selectedId} />
        ))}
      </div>
    </details>
  );
}
