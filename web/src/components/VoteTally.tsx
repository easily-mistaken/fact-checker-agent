import { tallyName, type Verdict, type Vote } from "../lib/verdict";
import { RoughShape, type Tone } from "./RoughShape";

/**
 * One hand drawn stroke per vote, in sample order (spec 0013, AC-6). An ok vote strokes in its verdict's
 * colour; a failed vote is a dashed graphite stroke. Bold ink when every vote agreed, lighter pencil
 * otherwise (an extra cue only). The words are the accessible name, so colour never carries the count.
 */

export interface VoteTallyProps {
  votes: readonly Vote[] | null;
  verdict: Verdict | null;
  agreement: number | null;
  /** The claim ID: every stroke's seed comes from it. */
  seedKey: string;
}

const TONE: Record<Verdict, Tone> = { supported: "supported", refuted: "refuted", unverifiable: "graphite" };

export function VoteTally({ votes, verdict, agreement, seedKey }: VoteTallyProps) {
  const name = tallyName(votes, verdict);
  const sorted = votes === null ? [] : [...votes].sort((a, b) => a.sampleIdx - b.sampleIdx);
  const stroke = agreement === 1 ? "ink" : "pencil";
  return (
    <span role="img" aria-label={name} title={name} className="inline-flex h-6 items-center gap-0.5 align-middle">
      {sorted.map((vote) => (
        <RoughShape
          key={vote.sampleIdx}
          shape="tally"
          seedKey={`${seedKey}:vote:${vote.sampleIdx}`}
          width={10}
          height={22}
          stroke={stroke}
          tone={vote.status === "failed" || vote.verdict === null ? "graphite" : TONE[vote.verdict]}
          dashed={vote.status === "failed"}
          className="tally-stroke"
        />
      ))}
    </span>
  );
}
