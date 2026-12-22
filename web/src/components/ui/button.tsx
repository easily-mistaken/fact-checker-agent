/**
 * The shadcn/ui button part (Radix `Slot`, `cva` variants), copied in and restyled to the proof tokens.
 * Updates from upstream are manual (spec 0013, consequences). Our `Button` in `../Button.tsx` adds the
 * hand drawn border; use that one in pages.
 */

import { cva, type VariantProps } from "class-variance-authority";
import { Slot } from "radix-ui";
import type { ComponentProps } from "react";
import { cn } from "../../lib/cn";

export const buttonVariants = cva(
  [
    "relative inline-flex min-h-11 cursor-pointer items-center justify-center gap-2 rounded-md px-5",
    "font-record text-label font-bold uppercase select-none",
    // Only the hover background eases, and only with motion allowed: a colour transition would also ease
    // the focus ring in from the text colour (AC-8, AC-10).
    "motion-safe:transition-[background-color] disabled:cursor-not-allowed disabled:text-graphite",
  ].join(" "),
  {
    variants: {
      variant: {
        // Text sits on paper, never on a fill (AC-2): the stamp blue word and border carry "primary".
        primary: "bg-paper-raised text-stamp-ink hover:bg-paper",
        secondary: "bg-paper-raised text-ink hover:bg-paper",
      },
    },
    defaultVariants: { variant: "primary" },
  },
);

export type ButtonVariant = NonNullable<VariantProps<typeof buttonVariants>["variant"]>;

export function ButtonBase({
  className,
  variant,
  asChild = false,
  ...props
}: ComponentProps<"button"> & VariantProps<typeof buttonVariants> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : "button";
  return <Comp data-slot="button" className={cn(buttonVariants({ variant }), className)} {...props} />;
}
