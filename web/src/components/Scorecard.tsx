import type { Verdict } from "../lib/verdict";
import { RoughShape, type ShapeKind, type Tone } from "./RoughShape";

/**
 * The verdict scorecard at the top of a finished check: one large count per verdict, each with its hand drawn
 * sign and word, then a bar split in proportion. The counts say how much of the article holds up at a glance.
 * With `onFilter`, a count above zero is a toggle button ("3 refuted") that picks that verdict in the claim
 * list. The bar is decoration (`aria-hidden`): the counts carry the meaning, in words as well as colour.
 */

export interface ScorecardProps {
  counts: Record<Verdict, number>;
  /** The verdict picked now, shown pressed. */
  filter?: Verdict | null;
  onFilter?: (verdict: Verdict) => void;
}

const ORDER: readonly Verdict[] = ["supported", "refuted", "unverifiable"];
const SIGN: Record<Verdict, ShapeKind> = { supported: "check", refuted: "cross", unverifiable: "question" };
const TONE: Record<Verdict, Tone> = { supported: "supported", refuted: "refuted", unverifiable: "graphite" };
const TEXT: Record<Verdict, string> = {
  supported: "text-supported",
  refuted: "text-refuted",
  unverifiable: "text-graphite",
};
/** The bar's segments: solid verdict colours, and a pencil hatch for unverifiable. */
const SEGMENT: Record<Verdict, string> = {
  supported: "bg-supported",
  refuted: "bg-refuted",
  unverifiable: "score-hatch",
};

function Tile({
  verdict,
  count,
  pressed,
  onFilter,
}: {
  verdict: Verdict;
  count: number;
  pressed: boolean;
  onFilter?: (verdict: Verdict) => void;
}) {
  const body = (
    <>
      <RoughShape
        shape={SIGN[verdict]}
        seedKey={`score:${verdict}`}
        width={36}
        height={36}
        stroke="ink"
        tone={TONE[verdict]}
      />
      <span className={`font-print text-h1 leading-none font-semibold ${TEXT[verdict]}`}>{count}</span>{" "}
      <span className="font-record text-label font-bold text-ink uppercase">{verdict}</span>
    </>
  );
  const tile = "relative flex min-h-11 items-center gap-3 rounded-md px-3 py-2";
  if (onFilter === undefined || count === 0) {
    return (
      <div className={tile} data-verdict={verdict}>
        {body}
      </div>
    );
  }
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={() => onFilter(verdict)}
      data-verdict={verdict}
      className={`${tile} cursor-pointer border-0 bg-transparent text-left hover:bg-paper aria-pressed:bg-paper motion-safe:transition-[background-color]`}
    >
      {pressed && (
        <RoughShape
          shape="box"
          seedKey={`score-pressed:${verdict}`}
          width={200}
          height={60}
          stroke="ink"
          tone="stamp-ink"
          className="pointer-events-none absolute inset-0 size-full"
        />
      )}
      {body}
    </button>
  );
}

export function Scorecard({ counts, filter = null, onFilter }: ScorecardProps) {
  const total = ORDER.reduce((sum, v) => sum + counts[v], 0);
  return (
    <div className="relative flex flex-col gap-4" data-scorecard="">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        {ORDER.map((verdict) => (
          <Tile
            key={verdict}
            verdict={verdict}
            count={counts[verdict]}
            pressed={filter === verdict}
            onFilter={onFilter}
          />
        ))}
      </div>
      {total > 0 && (
        <div aria-hidden="true" className="relative h-4 max-w-2xl p-[3px]">
          <RoughShape
            shape="box"
            seedKey="score-bar"
            width={600}
            height={16}
            stroke="ink"
            tone="border"
            className="pointer-events-none absolute inset-0 size-full"
          />
          <div className="flex size-full gap-[2px] overflow-hidden rounded-[1px]">
            {ORDER.filter((v) => counts[v] > 0).map((verdict) => (
              <div
                key={verdict}
                className={`h-full ${SEGMENT[verdict]}`}
                style={{ flexGrow: counts[verdict], flexBasis: 0 }}
                data-segment={verdict}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
