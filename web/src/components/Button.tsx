import type { ComponentProps } from "react";
import { RoughShape } from "./RoughShape";
import { ButtonBase, type ButtonVariant } from "./ui/button";

/**
 * A native `<button>` with a hand drawn border (spec 0013, AC-7, AC-8): primary strokes in stamp ink at
 * ink weight, secondary in pencil. Disabled draws a dashed border and greys the word. At least 44px tall.
 */

export interface ButtonProps extends ComponentProps<"button"> {
  variant?: ButtonVariant;
  /** A stable key for the border's seed (a fixed name for page furniture). */
  seedKey?: string;
}

export function Button({ variant = "primary", seedKey = "button", children, type = "button", ...props }: ButtonProps) {
  const disabled = props.disabled === true;
  return (
    <ButtonBase variant={variant} type={type} {...props}>
      <RoughShape
        shape="box"
        seedKey={`${seedKey}:${variant}`}
        width={160}
        height={44}
        stroke={variant === "primary" ? "ink" : "pencil"}
        tone={disabled ? "graphite" : variant === "primary" ? "stamp-ink" : "border"}
        dashed={disabled}
        className="pointer-events-none absolute inset-0 size-full"
      />
      <span className="relative">{children}</span>
    </ButtonBase>
  );
}
