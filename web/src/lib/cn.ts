import { type ClassValue, clsx } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

/**
 * The proof's own type sizes (`--text-*` in `tokens.css`). tailwind-merge only knows Tailwind's default
 * sizes, so without this it reads `text-label` as a colour and drops it next to `text-ink`.
 */
export const TEXT_SIZES = ["h1", "h2", "article", "note", "body", "label"] as const;

const twMerge = extendTailwindMerge({
  extend: { classGroups: { "font-size": [{ text: [...TEXT_SIZES] }] } },
});

/** Join class names, letting a later Tailwind utility override an earlier one (the shadcn helper). */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
