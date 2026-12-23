import type { ReactNode } from "react";
import type { ClaimState } from "../lib/verdict";

/**
 * A claim's span text, marked by its state in plain CSS (spec 0013, AC-4; classes in `styles/marks.css`):
 * supported a highlighter band, refuted a red strike, unverifiable a wavy pencil line, pending a dotted
 * pencil line, failed a dashed box. The text stays real text, and a hidden label names the verdict, so
 * the mark never depends on colour. With `href` it is an in page link; without, a plain span. A claim
 * split around a nested claim shows in several marks; every one after the first is `continued`.
 */

export interface VerdictMarkProps {
  state: ClaimState;
  claimNumber: number;
  href?: string;
  animateIn?: boolean;
  /** An anchor for links back to this mark, such as `mark-<claim id>`. */
  id?: string;
  /** A later piece of a claim already marked earlier in the text (its label says "continued"). */
  continued?: boolean;
  /** The claim a "Show in the article" link points at: drawn with a stamp ink box. */
  selected?: boolean;
  children: ReactNode;
}

export function VerdictMark({
  state,
  claimNumber,
  href,
  animateIn = false,
  id,
  continued = false,
  selected = false,
  children,
}: VerdictMarkProps) {
  const className = `mark mark-${state}`;
  const label = (
    <span className="visually-hidden">{`${state} claim ${claimNumber}${continued ? ", continued" : ""}: `}</span>
  );
  const animate = animateIn ? "" : undefined;
  const chosen = selected ? "" : undefined;
  if (href !== undefined) {
    return (
      <a href={href} id={id} className={className} data-state={state} data-animate-in={animate} data-selected={chosen}>
        {label}
        {children}
      </a>
    );
  }
  return (
    <span id={id} className={className} data-state={state} data-animate-in={animate} data-selected={chosen}>
      {label}
      {children}
    </span>
  );
}
