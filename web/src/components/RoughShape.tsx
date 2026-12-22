import { useMemo } from "react";
import rough from "roughjs";
import type { Options } from "roughjs/bin/core";
import { cn } from "../lib/cn";
import { seedFor } from "../lib/seed";

/**
 * A hand drawn shape (spec 0013, AC-5): Rough.js output as React `<path>` elements.
 *
 * Drawn once at a fixed `viewBox` from a seed of `seedKey`, then stretched to its box with
 * `preserveAspectRatio="none"` and non scaling strokes, so resizing never redraws it and the same
 * key always gives the same lines. Decorative: the meaning lives in the text beside it.
 */

export type ShapeKind = "box" | "check" | "cross" | "question" | "tally" | "line";
export type Stroke = "pencil" | "ink";
/** A colour token name; the shape strokes in `var(--<tone>)`. */
export type Tone = "ink" | "graphite" | "border" | "supported" | "refuted" | "stamp-ink";

export interface RoughShapeProps {
  shape: ShapeKind;
  seedKey: string;
  width: number;
  height: number;
  stroke?: Stroke;
  tone?: Tone;
  dashed?: boolean;
  className?: string;
}

/** The balanced strength from the mood board. */
export const ROUGHNESS = 1.2;
export const BOWING = 1;

const generator = rough.generator();

function drawables(shape: ShapeKind, w: number, h: number, options: Options) {
  const g = generator;
  const inset = 2;
  switch (shape) {
    case "box":
      return [g.rectangle(inset, inset, w - inset * 2, h - inset * 2, options)];
    case "check":
      return [
        g.linearPath(
          [
            [w * 0.12, h * 0.55],
            [w * 0.4, h * 0.85],
            [w * 0.9, h * 0.12],
          ],
          options,
        ),
      ];
    case "cross":
      return [
        g.line(w * 0.15, h * 0.15, w * 0.85, h * 0.85, options),
        g.line(w * 0.85, h * 0.15, w * 0.15, h * 0.85, options),
      ];
    case "question":
      return [
        g.curve(
          [
            [w * 0.28, h * 0.3],
            [w * 0.42, h * 0.1],
            [w * 0.7, h * 0.14],
            [w * 0.72, h * 0.34],
            [w * 0.52, h * 0.5],
            [w * 0.5, h * 0.66],
          ],
          options,
        ),
        g.line(w * 0.5, h * 0.82, w * 0.5, h * 0.9, options),
      ];
    case "tally":
      return [g.line(w * 0.6, h * 0.08, w * 0.4, h * 0.92, options)];
    case "line":
      return [g.line(inset, h / 2, w - inset, h / 2, options)];
  }
}

/** The path data for a shape: a pure function of its kind, key, and size (exported for the AC-5 test). */
export function shapePaths(shape: ShapeKind, seedKey: string, width: number, height: number): string[] {
  const options: Options = {
    seed: seedFor(`${shape}:${seedKey}`),
    roughness: ROUGHNESS,
    bowing: BOWING,
    strokeWidth: 1,
  };
  return drawables(shape, width, height, options).flatMap((d) => generator.toPaths(d).map((p) => p.d));
}

export function RoughShape({
  shape,
  seedKey,
  width,
  height,
  stroke = "pencil",
  tone = "border",
  dashed = false,
  className,
}: RoughShapeProps) {
  const paths = useMemo(() => shapePaths(shape, seedKey, width, height), [shape, seedKey, width, height]);
  return (
    <svg
      aria-hidden="true"
      focusable="false"
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      width={width}
      height={height}
      className={cn("rough-shape", className)}
      style={{ color: `var(--${tone})`, overflow: "visible" }}
      data-shape={shape}
    >
      {paths.map((d, i) => (
        <path
          // biome-ignore lint/suspicious/noArrayIndexKey: the paths are a fixed list for this shape, never reordered
          key={i}
          d={d}
          fill="none"
          stroke="currentColor"
          strokeLinecap="round"
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
          strokeDasharray={dashed ? "3 3" : undefined}
          style={{ strokeWidth: `var(--stroke-${stroke})` }}
        />
      ))}
    </svg>
  );
}
