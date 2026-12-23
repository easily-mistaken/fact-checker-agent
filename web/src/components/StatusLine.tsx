import type { ArticleStatus } from "../lib/verdict";
import { RoughShape } from "./RoughShape";

/**
 * Where the article is in its lifecycle (spec 0013, AC-7, AC-10): the status in the record voice, and
 * "checking…" in the hand while it is queued, extracting, verifying, or synthesising, with
 * "N of M claims done" only when both numbers are given. A pencil line draws on a loop while checking.
 * A queued article that hit a snag says when it tries again (spec 0015, AC-16). With `announce={false}`
 * it is not a live region, for a page that announces progress itself (AC-22).
 */

/** A queued article waiting to try again: the attempt it will make, and when (null: now). */
export interface RetryWait {
  attempt: number;
  at: Date | null;
}

export interface StatusLineProps {
  status: ArticleStatus;
  claimsDone?: number | null;
  claimsTotal?: number | null;
  retry?: RetryWait | null;
  /** False drops `role="status"` (default true). */
  announce?: boolean;
}

const CHECKING: ReadonlySet<ArticleStatus> = new Set(["queued", "extracting", "verifying", "synthesising"]);

export function isChecking(status: ArticleStatus): boolean {
  return CHECKING.has(status);
}

const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });

/** "Hit a snag, trying again at <time> (attempt N)", or "… trying again now …" when `at` is null. */
export function retryText(retry: RetryWait, format: (at: Date) => string = (at) => clock.format(at)): string {
  const when = retry.at === null ? "now" : `at ${format(retry.at)}`;
  return `Hit a snag, trying again ${when} (attempt ${retry.attempt})`;
}

export function statusText(
  status: ArticleStatus,
  claimsDone: number | null = null,
  claimsTotal: number | null = null,
  retry: RetryWait | null = null,
): string {
  if (status === "done") {
    return "checked";
  }
  if (status === "failed") {
    return "could not finish";
  }
  if (status === "queued" && retry !== null) {
    return retryText(retry);
  }
  if (claimsDone !== null && claimsTotal !== null) {
    return `checking… ${claimsDone} of ${claimsTotal} claims done`;
  }
  return "checking…";
}

export function StatusLine({
  status,
  claimsDone = null,
  claimsTotal = null,
  retry = null,
  announce = true,
}: StatusLineProps) {
  const checking = isChecking(status);
  return (
    <div role={announce ? "status" : undefined} className="flex flex-col gap-1" data-status={status}>
      <p className="m-0 flex flex-wrap items-baseline gap-3">
        <span className="font-record text-label font-bold text-graphite uppercase">{status}</span>{" "}
        {/* the space keeps the two words apart for a screen reader; the gap only spaces them on screen */}
        <span className={`font-hand text-note ${status === "failed" ? "text-refuted" : "text-ink"}`}>
          {statusText(status, claimsDone, claimsTotal, retry)}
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
