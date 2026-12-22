import type { ReactNode } from "react";
import type { ClaimState } from "../lib/verdict";

/**
 * A claim's span text, marked by its state in plain CSS (spec 0013, AC-4; classes in `styles/marks.css`):
 * supported a highlighter band, refuted a red strike, unverifiable a wavy pencil line, pending a dotted
 * pencil line, failed a dashed box. The text stays real text, and a hidden label names the verdict, so
 * the mark never depends on colour. With `href` it is an in page link; without, a plain span.
 */

export interface VerdictMarkProps {
  state: ClaimState;
  claimNumber: number;
  href?: string;
  animateIn?: boolean;
  /** An anchor for links back to this mark, such as `mark-<claim id>`. */
  id?: string;
  children: ReactNode;
}

export function VerdictMark({ state, claimNumber, href, animateIn = false, id, children }: VerdictMarkProps) {
  const className = `mark mark-${state}`;
  const label = <span className="visually-hidden">{`${state} claim ${claimNumber}: `}</span>;
  const animate = animateIn ? "" : undefined;
  if (href !== undefined) {
    return (
      <a href={href} id={id} className={className} data-state={state} data-animate-in={animate}>
        {label}
        {children}
      </a>
    );
  }
  return (
    <span id={id} className={className} data-state={state} data-animate-in={animate}>
      {label}
      {children}
    </span>
  );
}
