import { cn } from "../lib/cn";
import { type ClaimView, claimAnchor, claimNumber, claimState, markAnchor, noteFor, type Vote } from "../lib/verdict";
import { RoughShape } from "./RoughShape";
import { VerdictLabel } from "./VerdictLabel";
import { VoteTally } from "./VoteTally";

/**
 * One claim in the claim list (spec 0013, AC-7): the claim's text, its label, tally, confidence word, the
 * handwritten note, and a "show in the article" link back to its mark. Marks link here (`#claim-<id>`).
 * Once its votes are in, a native `<details>` lists each one (spec 0015, AC-20). `selected` draws the box
 * in stamp ink, for the card a mark's link points at (AC-21); `tabIndex={-1}` lets that link focus it.
 */

export interface ClaimCardProps {
  claim: ClaimView;
  /** False for a claim with no mark in the text: the card then has no link back. */
  placed?: boolean;
  headingLevel?: 3 | 4;
  /** The card the URL hash names (spec 0015, AC-21). */
  selected?: boolean;
  /** List the votes in a `<details>` once they are in (default true). */
  showVotes?: boolean;
  className?: string;
}

/** One vote's line: "Vote 2: refuted, self confidence 0.85", or "Vote 3: failed (LLMTimeout)". */
export function voteLine(vote: Vote): string {
  const n = vote.sampleIdx + 1;
  if (vote.status === "failed" || vote.verdict === null) {
    return `Vote ${n}: failed${vote.errorType ? ` (${vote.errorType})` : ""}`;
  }
  const confidence =
    vote.selfConfidence === null || vote.selfConfidence === undefined
      ? ""
      : `, self confidence ${vote.selfConfidence.toFixed(2)}`;
  return `Vote ${n}: ${vote.verdict}${confidence}`;
}

function VoteList({ votes }: { votes: readonly Vote[] }) {
  const sorted = [...votes].sort((a, b) => a.sampleIdx - b.sampleIdx);
  return (
    <details className="relative">
      <summary className="inline-flex min-h-11 cursor-pointer items-center font-record text-label font-bold text-stamp-ink uppercase">
        {`Show the ${votes.length} ${votes.length === 1 ? "vote" : "votes"}`}
      </summary>
      <ol className="m-0 mt-2 flex list-none flex-col gap-3 p-0">
        {sorted.map((vote) => {
          const failed = vote.status === "failed" || vote.verdict === null;
          return (
            <li key={vote.sampleIdx} className="flex flex-col gap-1">
              <p className="m-0 font-record text-label text-ink">{voteLine(vote)}</p>
              {!failed && vote.reasoning ? <p className="m-0 font-print text-body text-ink">{vote.reasoning}</p> : null}
              {!failed && vote.model !== undefined ? (
                <p className="m-0 font-record text-label text-graphite">
                  {vote.promptId === undefined ? vote.model : `${vote.model} · ${vote.promptId}`}
                </p>
              ) : null}
            </li>
          );
        })}
      </ol>
    </details>
  );
}

export function ClaimCard({
  claim,
  placed = true,
  headingLevel = 3,
  selected = false,
  showVotes = true,
  className,
}: ClaimCardProps) {
  const state = claimState(claim.status, claim.verdict);
  const note = noteFor(state, claim.justification);
  const Heading = headingLevel === 3 ? "h3" : "h4";
  return (
    <article
      id={claimAnchor(claim.id)}
      className={cn("relative flex scroll-mt-6 flex-col gap-3 rounded-md bg-paper-raised p-5", className)}
      data-state={state}
      data-selected={selected || undefined}
      tabIndex={-1}
    >
      <RoughShape
        shape="box"
        seedKey={claim.id}
        width={400}
        height={200}
        tone={selected ? "stamp-ink" : "border"}
        stroke={selected ? "ink" : "pencil"}
        className="pointer-events-none absolute inset-0 size-full"
      />
      <div className="relative flex flex-wrap items-center gap-3">
        <Heading className="m-0">
          <VerdictLabel state={state} claimNumber={claimNumber(claim)} />
        </Heading>
        <VoteTally votes={claim.votes} verdict={claim.verdict} agreement={claim.agreement} seedKey={claim.id} />
        {claim.confidence !== null && (
          <span className="font-record text-label text-graphite uppercase">{claim.confidence} confidence</span>
        )}
      </div>
      <p className="relative m-0 font-print text-body text-ink">{claim.text}</p>
      {note !== null && <p className="relative m-0 font-hand text-note text-ink">{note}</p>}
      {showVotes && claim.votes !== null && claim.votes.length > 0 && <VoteList votes={claim.votes} />}
      {placed && (
        <a
          href={`#${markAnchor(claim.id)}`}
          className="relative inline-flex min-h-11 items-center self-start font-record text-label font-bold text-stamp-ink uppercase underline underline-offset-4"
        >
          Show in the article<span className="visually-hidden">{`: claim ${claimNumber(claim)}`}</span>
        </a>
      )}
    </article>
  );
}
