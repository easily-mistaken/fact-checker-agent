import type { ReactNode } from "react";

/**
 * A handwritten line from the checker above the proof (spec 0015, AC-9, AC-14, AC-17): the duplicate
 * note, the paused live updates, and the extraction flags. The `MarginNote` hand, not a new look.
 */
export function PageNote({ children }: { children: ReactNode }) {
  return <p className="m-0 font-hand text-note text-graphite">{children}</p>;
}

/** An error line under a control (AC-5, AC-7, AC-18): announced at once, in the record voice. */
export function AlertLine({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="m-0 font-record text-label font-bold text-refuted">
      {children}
    </p>
  );
}
