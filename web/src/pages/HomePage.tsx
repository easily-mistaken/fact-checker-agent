import { Link } from "react-router";
import { ProofLayout } from "../components/ProofLayout";
import { RoughShape } from "../components/RoughShape";
import { Stamp } from "../components/Stamp";
import { SAMPLE_BODY, SAMPLE_CLAIMS } from "./sample";

/**
 * `/` until feature 16 builds the results page: what the tool does, how to run it today, and a
 * taste of the proof on the sample article.
 */

const FIRST_PARAGRAPH = SAMPLE_BODY.split("\n\n")[0] ?? "";
const FIRST_CLAIMS = SAMPLE_CLAIMS.filter((c) => c.spanEnd !== null && c.spanEnd <= FIRST_PARAGRAPH.length);

export function HomePage() {
  return (
    <div className="flex flex-col gap-12">
      <section className="grid gap-10 wide:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] wide:items-center">
        <div className="flex flex-col gap-5">
          <h1 className="m-0 text-h2 wide:text-h1">Every claim, marked on the page.</h1>
          <p className="m-0 max-w-[60ch] text-article text-ink">
            Paste an article and factcheck pulls out each factual claim, puts it to several independent votes, and marks
            the verdict right on the text: a highlight for what holds up, a strike for what doesn't, a pencil line for
            what can't be settled.
          </p>
          <p className="m-0 font-hand text-note text-graphite">
            The paste box and live results arrive with the next release. Until then, check from the command line.
          </p>
        </div>
        <div className="relative flex flex-col gap-3 rounded-md bg-paper-raised p-6">
          <RoughShape
            shape="box"
            seedKey="home-cli"
            width={420}
            height={220}
            className="pointer-events-none absolute inset-0 size-full"
          />
          <h2 className="relative m-0 font-record text-label font-bold text-graphite uppercase">Run it today</h2>
          <pre className="relative m-0 overflow-x-auto font-record text-label leading-relaxed whitespace-pre-wrap text-ink">
            {"uv run factcheck run article.md\nuv run factcheck submit article.md\nuv run factcheck worker"}
          </pre>
          <Link
            to="/design"
            className="relative inline-flex min-h-11 items-center self-start font-record text-label font-bold text-stamp-ink uppercase underline underline-offset-4"
          >
            See the design system
          </Link>
        </div>
      </section>

      <section aria-labelledby="home-sample" className="flex flex-col gap-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h2 id="home-sample" className="m-0 text-h2">
            A proof, marked up
          </h2>
          <Stamp status="done" />
        </div>
        <ProofLayout body={FIRST_PARAGRAPH} claims={FIRST_CLAIMS} linkMarks={false} />
      </section>
    </div>
  );
}
