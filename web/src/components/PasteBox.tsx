import { type FormEvent, useId } from "react";
import { Button } from "./Button";
import { RoughShape } from "./RoughShape";

/**
 * Where an article is pasted (spec 0013, AC-7): a labelled textarea, a live character count against
 * `maxChars`, and a submit button that is disabled while the text is over the limit.
 * Characters are counted as code points, the way the API counts them, not UTF-16 units. While
 * `submitting`, the button is disabled and reads "Sending…", so a double click cannot send twice.
 */

export interface PasteBoxProps {
  value: string;
  onChange: (value: string) => void;
  maxChars: number;
  onSubmit: (value: string) => void;
  label?: string;
  /** A send is in flight (spec 0015, AC-6). */
  submitting?: boolean;
}

const numbers = new Intl.NumberFormat("en");

export function charCount(text: string): number {
  return [...text].length;
}

export function PasteBox({
  value,
  onChange,
  maxChars,
  onSubmit,
  label = "Article text",
  submitting = false,
}: PasteBoxProps) {
  const id = useId();
  const countId = `${id}-count`;
  const count = charCount(value);
  const over = count > maxChars;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!over && !submitting) {
      onSubmit(value);
    }
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-3" data-over={over || undefined}>
      <label htmlFor={id} className="font-record text-label font-bold text-ink uppercase">
        {label}
      </label>
      <div className="relative">
        <textarea
          id={id}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          aria-describedby={countId}
          aria-invalid={over || undefined}
          rows={10}
          placeholder="Paste the article you want checked…"
          className="block w-full resize-y rounded-md bg-paper-raised p-4 font-print text-body text-ink placeholder:text-graphite"
        />
        {/* Drawn after the textarea so its background never covers the border. */}
        <RoughShape
          shape="box"
          seedKey="paste-box"
          width={600}
          height={240}
          tone={over ? "refuted" : "border"}
          stroke={over ? "ink" : "pencil"}
          className="pointer-events-none absolute inset-0 size-full"
        />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p id={countId} className={`m-0 font-record text-label ${over ? "text-refuted font-bold" : "text-graphite"}`}>
          {numbers.format(count)} / {numbers.format(maxChars)} characters
          {over && <span>{` · ${numbers.format(count - maxChars)} over the limit`}</span>}
        </p>
        <Button type="submit" disabled={over || submitting} seedKey="paste-box-submit">
          {submitting ? "Sending…" : "Check this article"}
        </Button>
      </div>
    </form>
  );
}
