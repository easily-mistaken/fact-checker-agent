import { cn } from "../lib/cn";
import type { ClaimState } from "../lib/verdict";

/**
 * The record voice label: the verdict word and the claim number, such as "SUPPORTED · CLAIM 2"
 * (spec 0013, AC-7). Pending and failed claims get a label too. Never set on a fill (AC-2).
 */

export interface VerdictLabelProps {
  state: ClaimState;
  claimNumber: number;
  className?: string;
}

const TONE: Record<ClaimState, string> = {
  supported: "text-supported",
  refuted: "text-refuted",
  unverifiable: "text-graphite",
  pending: "text-graphite",
  failed: "text-graphite",
};

export function VerdictLabel({ state, claimNumber, className }: VerdictLabelProps) {
  return (
    <span className={cn("font-record text-label font-bold uppercase", TONE[state], className)} data-state={state}>
      {state} · claim {claimNumber}
    </span>
  );
}
