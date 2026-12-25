import type { ArticleStatus } from "../lib/verdict";
import { RoughShape } from "./RoughShape";

/**
 * The rubber stamp on a finished proof (spec 0013, AC-7): N ERRORS FOUND when claims were refuted, else
 * CHECKED or PARTLY CHECKED · N CLAIMS FAILED, or COULD NOT FINISH. Nothing shows before the article is
 * `done` or `failed`. Errors found stamp in refuted red; it lands with a short press (motion allowed only).
 */

export interface StampProps {
  status: ArticleStatus;
  failedClaims?: number | null;
  /** Refuted claims: the stamp says how many errors it found. */
  refutedClaims?: number | null;
}

export function stampText(
  status: ArticleStatus,
  failedClaims: number | null = 0,
  refutedClaims: number | null = 0,
): string | null {
  const failed = failedClaims ?? 0;
  const refuted = refutedClaims ?? 0;
  if (status === "failed") {
    return "could not finish";
  }
  if (status !== "done") {
    return null;
  }
  if (refuted > 0) {
    const found = `${refuted} ${refuted === 1 ? "error" : "errors"} found`;
    return failed > 0 ? `${found} · ${failed} ${failed === 1 ? "claim" : "claims"} failed` : found;
  }
  if (failed > 0) {
    return `partly checked · ${failed} ${failed === 1 ? "claim" : "claims"} failed`;
  }
  return "checked";
}

export function Stamp({ status, failedClaims = 0, refutedClaims = 0 }: StampProps) {
  const text = stampText(status, failedClaims, refutedClaims);
  if (text === null) {
    return null;
  }
  const alarm = status === "failed" || (refutedClaims ?? 0) > 0;
  const tone = alarm ? "refuted" : "stamp-ink";
  return (
    <p
      className={`stamp-thump relative m-0 inline-flex min-h-11 -rotate-3 items-center px-4 py-2 font-record text-label font-bold tracking-[0.16em] uppercase ${
        alarm ? "text-refuted" : "text-stamp-ink"
      }`}
      data-status={status}
    >
      <RoughShape
        shape="box"
        seedKey={`stamp:${status}:${alarm}`}
        width={220}
        height={48}
        stroke="ink"
        tone={tone}
        className="pointer-events-none absolute inset-0 size-full"
      />
      <span className="relative">{text}</span>
    </p>
  );
}
