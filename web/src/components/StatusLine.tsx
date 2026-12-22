import type { ArticleStatus } from "../lib/verdict";
import { RoughShape } from "./RoughShape";

/**
 * Where the article is in its lifecycle (spec 0013, AC-7, AC-10): the status in the record voice, and
 * "checking…" in the hand while it is queued, extracting, verifying, or synthesising, with
 * "N of M claims done" only when both numbers are given. A pencil line draws on a loop while checking.
 */

export interface StatusLineProps {
  status: ArticleStatus;
  claimsDone?: number | null;
  claimsTotal?: number | null;
}

const CHECKING: ReadonlySet<ArticleStatus> = new Set(["queued", "extracting", "verifying", "synthesising"]);

export function isChecking(status: ArticleStatus): boolean {
  return CHECKING.has(status);
}

export function statusText(
  status: ArticleStatus,
  claimsDone: number | null = null,
  claimsTotal: number | null = null,
): string {
  if (status === "done") {
    return "checked";
  }
  if (status === "failed") {
    return "could not finish";
  }
  if (claimsDone !== null && claimsTotal !== null) {
    return `checking… ${claimsDone} of ${claimsTotal} claims done`;
  }
  return "checking…";
}

export function StatusLine({ status, claimsDone = null, claimsTotal = null }: StatusLineProps) {
  const checking = isChecking(status);
  return (
    <div role="status" className="flex flex-col gap-1" data-status={status}>
      <p className="m-0 flex flex-wrap items-baseline gap-3">
        <span className="font-record text-label font-bold text-graphite uppercase">{status}</span>{" "}
        {/* the space keeps the two words apart for a screen reader; the gap only spaces them on screen */}
        <span className={`font-hand text-note ${status === "failed" ? "text-refuted" : "text-ink"}`}>
          {statusText(status, claimsDone, claimsTotal)}
        </span>
      </p>
      {checking && (
        <RoughShape
          shape="line"
          seedKey="status-line"
          width={240}
          height={8}
          tone="graphite"
          className="pencil-loop h-2 w-60 max-w-full"
        />
      )}
    </div>
  );
}
