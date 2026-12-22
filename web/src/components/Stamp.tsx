import type { ArticleStatus } from "../lib/verdict";
import { RoughShape } from "./RoughShape";

/**
 * The rubber stamp on a finished proof (spec 0013, AC-7): CHECKED, PARTLY CHECKED · N CLAIMS FAILED, or
 * COULD NOT FINISH. Nothing shows before the article is `done` or `failed`.
 */

export interface StampProps {
  status: ArticleStatus;
  failedClaims?: number | null;
}

export function stampText(status: ArticleStatus, failedClaims: number | null = 0): string | null {
  const failed = failedClaims ?? 0;
  if (status === "failed") {
    return "could not finish";
  }
  if (status !== "done") {
    return null;
  }
  if (failed > 0) {
    return `partly checked · ${failed} ${failed === 1 ? "claim" : "claims"} failed`;
  }
  return "checked";
}

export function Stamp({ status, failedClaims = 0 }: StampProps) {
  const text = stampText(status, failedClaims);
  if (text === null) {
    return null;
  }
  const tone = status === "failed" ? "refuted" : "stamp-ink";
  return (
    <p
      className={`relative m-0 inline-flex min-h-11 -rotate-3 items-center px-4 py-2 font-record text-label font-bold tracking-[0.16em] uppercase ${
        status === "failed" ? "text-refuted" : "text-stamp-ink"
      }`}
      data-status={status}
    >
      <RoughShape
        shape="box"
        seedKey={`stamp:${status}`}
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
