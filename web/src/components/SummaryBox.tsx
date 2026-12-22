import { RoughShape } from "./RoughShape";

/** The report's summary in a hand drawn box (spec 0013, AC-7). The summary is print: the system wrote it. */

export interface SummaryBoxProps {
  summary: string;
  heading?: string;
  headingLevel?: 2 | 3;
}

export function SummaryBox({ summary, heading = "Summary", headingLevel = 2 }: SummaryBoxProps) {
  const Heading = headingLevel === 2 ? "h2" : "h3";
  return (
    <section className="relative flex flex-col gap-2 rounded-md bg-paper-raised p-6" aria-label={heading}>
      <RoughShape
        shape="box"
        seedKey="summary-box"
        width={640}
        height={160}
        className="pointer-events-none absolute inset-0 size-full"
      />
      <Heading className="relative m-0 font-record text-label font-bold text-graphite uppercase">{heading}</Heading>
      <p className="relative m-0 font-print text-article text-ink">{summary}</p>
    </section>
  );
}
