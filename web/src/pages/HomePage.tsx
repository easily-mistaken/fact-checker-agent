import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { Button } from "../components/Button";
import { PasteBox } from "../components/PasteBox";
import { ProofLayout } from "../components/ProofLayout";
import { Stamp } from "../components/Stamp";
import {
  COULD_NOT_REACH,
  DATABASE_DOWN,
  failureText,
  getHealth,
  type SubmittedArticle,
  submitArticle,
} from "../lib/api";
import { EXAMPLES, type ExampleArticle } from "./examples";
import { AlertLine } from "./PageNote";
import { SAMPLE_BODY, SAMPLE_CLAIMS } from "./sample";

/**
 * `/` (spec 0015, AC-5 to AC-7): what the tool does, the paste box, and a taste of the proof on the
 * sample. The paste box waits for `GET /health`, which gives the article size limit. Submitting goes to
 * `/check/<id>`; a refused submit keeps the text and says why. Example articles fill the paste box in one
 * click, so you can see a check work without finding an article first.
 */

// The sample's first two paragraphs: two claims that hold up, one it caught wrong, and one it couldn't settle.
const SAMPLE_EXCERPT = SAMPLE_BODY.split("\n\n").slice(0, 2).join("\n\n");
const EXCERPT_CLAIMS = SAMPLE_CLAIMS.filter((c) => c.spanEnd !== null && c.spanEnd <= SAMPLE_EXCERPT.length);

type HealthState = { kind: "loading" } | { kind: "ready"; maxChars: number } | { kind: "error"; message: string };

/** Router state `/check/:id` reads once: the submit response (spec 0015, AC-8). */
export interface CheckRouteState {
  submitted: SubmittedArticle;
}

export function HomePage() {
  const navigate = useNavigate();
  const [health, setHealth] = useState<HealthState>({ kind: "loading" });
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const pasteArea = useRef<HTMLDivElement>(null);

  const loadHealth = useCallback((signal?: AbortSignal) => {
    setHealth({ kind: "loading" });
    getHealth(signal).then(
      (result) => {
        if (result.ok) {
          setHealth({ kind: "ready", maxChars: result.data.max_article_chars });
        } else {
          const database = result.kind === "http" && result.status === 503;
          setHealth({ kind: "error", message: database ? DATABASE_DOWN : COULD_NOT_REACH });
        }
      },
      () => undefined, // aborted: the page went away
    );
  }, []);

  useEffect(() => {
    const abort = new AbortController();
    loadHealth(abort.signal);
    return () => abort.abort();
  }, [loadHealth]);

  const pickExample = useCallback((example: ExampleArticle) => {
    setText(example.body);
    setSubmitError(null);
    // Move to the filled box, so the next step (Check this article) is right there.
    const box = pasteArea.current?.querySelector("textarea");
    box?.scrollIntoView?.({ block: "center" });
    box?.focus({ preventScroll: true });
  }, []);

  async function submit(body: string) {
    setSubmitting(true);
    setSubmitError(null);
    const result = await submitArticle(body);
    if (result.ok) {
      const state: CheckRouteState = { submitted: result.data };
      navigate(`/check/${result.data.id}`, { state });
      return;
    }
    setSubmitting(false);
    setSubmitError(failureText(result));
  }

  return (
    <div className="flex flex-col gap-12">
      <title>factcheck</title>
      <section className="flex flex-col gap-8">
        <div className="flex flex-col gap-5">
          <h1 className="m-0 text-h2 wide:text-h1">Every claim, marked on the page.</h1>
          <p className="m-0 max-w-[60ch] text-article text-ink">
            Paste an article and factcheck pulls out each factual claim, puts it to several independent votes, and marks
            the verdict right on the text: a highlight for what holds up, a strike for what doesn't, a pencil line for
            what can't be settled.
          </p>
        </div>
        <div
          ref={pasteArea}
          className="flex max-w-3xl flex-col gap-3"
          aria-busy={health.kind === "loading" || undefined}
        >
          {health.kind === "loading" && <p className="m-0 font-record text-label text-graphite">Getting ready…</p>}
          {health.kind === "error" && (
            <div className="flex flex-col items-start gap-3">
              <AlertLine>{health.message}</AlertLine>
              <Button variant="secondary" seedKey="home-health-retry" onClick={() => loadHealth()}>
                Try again
              </Button>
            </div>
          )}
          {health.kind === "ready" && (
            <>
              <PasteBox
                value={text}
                onChange={setText}
                maxChars={health.maxChars}
                onSubmit={(body) => void submit(body)}
                submitting={submitting}
              />
              {submitError !== null && <AlertLine>{submitError}</AlertLine>}
              <ExamplePicker onPick={pickExample} disabled={submitting} />
            </>
          )}
        </div>
      </section>

      <section aria-labelledby="home-sample" className="flex flex-col gap-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h2 id="home-sample" className="m-0 text-h2">
            A proof, marked up
          </h2>
          <Stamp status="done" />
        </div>
        <p className="m-0 max-w-[60ch] text-body text-ink">
          A made up local news story. The checker confirmed the lighthouse date and the census, struck through the sea
          wall's cost, and drew a pencil line under a claim no record can settle.
        </p>
        <ProofLayout body={SAMPLE_EXCERPT} claims={EXCERPT_CLAIMS} linkMarks={false} />
      </section>
    </div>
  );
}

function ExamplePicker({ onPick, disabled }: { onPick: (example: ExampleArticle) => void; disabled: boolean }) {
  return (
    <section aria-labelledby="home-examples" className="flex flex-col gap-3 pt-2">
      <h2 id="home-examples" className="m-0 font-record text-label font-bold text-graphite uppercase">
        Or try an example
      </h2>
      <ul className="m-0 grid list-none gap-3 p-0 wide:grid-cols-3">
        {EXAMPLES.map((example) => (
          <li key={example.id} className="flex flex-col gap-2">
            <Button
              variant="secondary"
              seedKey={`example-${example.id}`}
              disabled={disabled}
              onClick={() => onPick(example)}
              aria-describedby={`example-${example.id}-teaser`}
            >
              {example.title}
            </Button>
            <p id={`example-${example.id}-teaser`} className="m-0 font-hand text-note text-graphite">
              {example.teaser}
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}
