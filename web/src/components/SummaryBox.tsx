import type { ReactNode } from "react";
import type { Verdict } from "../lib/verdict";
import { RoughShape } from "./RoughShape";

/**
 * The report's summary in a hand drawn box (spec 0013, AC-7). The summary is print: the system wrote it.
 * With `onFilter`, the counts in its first sentence (written by code, spec 0004 AC-3: "Checked N claims:
 * S supported, R refuted, U unverifiable.") become toggle buttons that pick a verdict to list.
 */

export interface SummaryBoxProps {
  summary: string;
  heading?: string;
  headingLevel?: 2 | 3;
  /** The verdict picked now, shown pressed. */
  filter?: Verdict | null;
  /** Called with the verdict whose count was pressed. */
  onFilter?: (verdict: Verdict) => void;
  /** Shown above the summary text, such as the verdict `Scorecard`. */
  children?: ReactNode;
}

const COUNT_SENTENCE = /^(Checked \d+ claims?: )(\d+) supported, (\d+) refuted, (\d+) unverifiable\./;

const UNDERLINE: Record<Verdict, string> = {
  supported: "decoration-supported",
  refuted: "decoration-refuted",
  unverifiable: "decoration-graphite decoration-wavy",
};

function CountButton({
  count,
  verdict,
  pressed,
  onFilter,
}: {
  count: string;
  verdict: Verdict;
  pressed: boolean;
  onFilter: (verdict: Verdict) => void;
}) {
  const words = `${count} ${verdict}`;
  if (count === "0") {
    return <>{words}</>;
  }
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={() => onFilter(verdict)}
      className={`cursor-pointer border-0 bg-transparent p-0 font-print text-article text-ink underline decoration-2 underline-offset-4 aria-pressed:font-bold aria-pressed:decoration-4 ${UNDERLINE[verdict]}`}
    >
      {words}
    </button>
  );
}

export function SummaryBox({
  summary,
  heading = "Summary",
  headingLevel = 2,
  filter = null,
  onFilter,
  children,
}: SummaryBoxProps) {
  const Heading = headingLevel === 2 ? "h2" : "h3";
  const counts = onFilter === undefined ? null : COUNT_SENTENCE.exec(summary);
  return (
    <section
      className="relative flex flex-col gap-4 rounded-md bg-paper-raised p-6 shadow-[0_2px_6px_-2px_var(--sheet-shadow)]"
      aria-label={heading}
    >
      <RoughShape
        shape="box"
        seedKey="summary-box"
        width={640}
        height={160}
        className="pointer-events-none absolute inset-0 size-full"
      />
      <Heading className="relative m-0 font-record text-label font-bold text-graphite uppercase">{heading}</Heading>
      {children}
      {counts === null || onFilter === undefined ? (
        <p className="relative m-0 font-print text-article text-ink">{summary}</p>
      ) : (
        <p className="relative m-0 font-print text-article text-ink">
          {counts[1]}
          <CountButton
            count={counts[2] ?? ""}
            verdict="supported"
            pressed={filter === "supported"}
            onFilter={onFilter}
          />
          {", "}
          <CountButton count={counts[3] ?? ""} verdict="refuted" pressed={filter === "refuted"} onFilter={onFilter} />
          {", "}
          <CountButton
            count={counts[4] ?? ""}
            verdict="unverifiable"
            pressed={filter === "unverifiable"}
            onFilter={onFilter}
          />
          {summary.slice(counts[0].length - 1)}
        </p>
      )}
    </section>
  );
}
