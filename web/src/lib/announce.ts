/**
 * What the result page says to a screen reader (spec 0015, AC-22): each status change at once, and
 * progress at most once every `ANNOUNCE_EVERY_MS`, only when the count moved, never once finished.
 * Single verdicts are not announced. The first words land `FIRST_ANNOUNCE_MS` after mount, so a screen
 * reader does not swallow text already in the region when it appears.
 */

import { useEffect, useRef, useState } from "react";
import type { ArticleResource } from "./api";
import type { ClaimTotals } from "./fold";

export const ANNOUNCE_EVERY_MS = 5_000;
export const FIRST_ANNOUNCE_MS = 500;

type Status = ArticleResource["status"];

export function statusAnnouncement(status: Status, totals: ClaimTotals | null, errorType: string | null): string {
  switch (status) {
    case "queued":
      return "Queued for checking";
    case "extracting":
      return "Finding the claims";
    case "verifying":
      return totals === null ? "Checking the claims" : `Checking ${totals.total} claims`;
    case "synthesising":
      return "Writing the summary";
    case "done": {
      if (totals === null) {
        return "Checked";
      }
      const failed = totals.failed > 0 ? `, ${totals.failed} failed` : "";
      return `Checked: ${totals.supported} supported, ${totals.refuted} refuted, ${totals.unverifiable} unverifiable${failed}`;
    }
    case "failed":
      return errorType === null ? "Could not finish" : `Could not finish: ${errorType}`;
  }
}

export function progressAnnouncement(totals: ClaimTotals): string {
  return `${totals.done} of ${totals.total} claims checked`;
}

/** The words for the page's one polite live region. */
export function useAnnouncer(status: Status, totals: ClaimTotals | null, errorType: string | null): string {
  const [ready, setReady] = useState(false);
  const [message, setMessage] = useState("");
  const said = useRef<{ status: Status | null; done: number | null; at: number }>({
    status: null,
    done: null,
    at: Number.NEGATIVE_INFINITY,
  });
  const final = status === "done" || status === "failed";
  const done = totals?.done ?? null;
  const statusWords = statusAnnouncement(status, totals, errorType);

  useEffect(() => {
    const timer = setTimeout(() => setReady(true), FIRST_ANNOUNCE_MS);
    return () => clearTimeout(timer);
  }, []);

  // Each status change, at once. Its words carry the count, so it also counts as the latest progress.
  useEffect(() => {
    if (!ready || said.current.status === status) {
      return;
    }
    said.current = { ...said.current, status, done };
    setMessage(statusWords);
  }, [ready, status, statusWords, done]);

  // Progress, throttled: when the count moves, say it now if the last progress was long enough ago, or
  // at the end of the wait otherwise (with the count as it stands then).
  useEffect(() => {
    if (!ready || final || totals === null || done === null || said.current.done === done) {
      return;
    }
    const wait = said.current.at + ANNOUNCE_EVERY_MS - Date.now();
    const speak = () => {
      said.current = { ...said.current, done, at: Date.now() };
      setMessage(progressAnnouncement(totals));
    };
    if (wait <= 0) {
      speak();
      return;
    }
    const timer = setTimeout(speak, wait);
    return () => clearTimeout(timer);
  }, [ready, final, totals, done]);

  return ready ? message : "";
}
