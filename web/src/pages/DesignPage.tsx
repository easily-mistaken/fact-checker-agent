import { type ReactNode, useEffect, useState } from "react";
import { Button } from "../components/Button";
import { ClaimCard } from "../components/ClaimCard";
import { MarginNote } from "../components/MarginNote";
import { MarginNoteGroup } from "../components/MarginNoteGroup";
import { PasteBox } from "../components/PasteBox";
import { ProofLayout } from "../components/ProofLayout";
import { RoughShape, type ShapeKind } from "../components/RoughShape";
import { Stamp } from "../components/Stamp";
import { StatusLine } from "../components/StatusLine";
import { SummaryBox } from "../components/SummaryBox";
import { UnplacedClaimNote } from "../components/UnplacedClaimNote";
import { VerdictLabel } from "../components/VerdictLabel";
import { VerdictMark } from "../components/VerdictMark";
import { VoteTally } from "../components/VoteTally";
import { segmentArticle } from "../lib/segments";
import { ARTICLE_STATUSES, CLAIM_STATES, type ClaimView, claimAnchor, type Vote } from "../lib/verdict";
import { SAMPLE_BODY, SAMPLE_CLAIMS, SAMPLE_SUMMARY } from "./sample";

/**
 * `/design` (spec 0013, AC-12): the tokens, then every component in every state, each under its own
 * heading, on the Harbour Point sample. The axe and keyboard tests and the browser smoke test run here.
 */

const MAX_CHARS = 50_000;

const SECTIONS = [
  ["tokens", "Tokens"],
  ["verdict-mark", "VerdictMark"],
  ["rough-shape", "RoughShape"],
  ["vote-tally", "VoteTally"],
  ["verdict-label", "VerdictLabel"],
  ["margin-note", "MarginNote"],
  ["button", "Button"],
  ["paste-box", "PasteBox"],
  ["status-line", "StatusLine"],
  ["stamp", "Stamp"],
  ["summary-box", "SummaryBox"],
  ["proof-layout", "ProofLayout"],
  ["claim-card", "ClaimCard"],
  ["unplaced-claim-note", "UnplacedClaimNote"],
] as const;

const COLOUR_TOKENS = [
  ["--paper", "page background"],
  ["--paper-raised", "cards, paste box"],
  ["--ink", "text"],
  ["--stamp-ink", "stamps, focus ring, links"],
  ["--graphite", "unverifiable, secondary text"],
  ["--rule", "decorative hairlines only"],
  ["--border", "control borders, hand drawn shapes"],
  ["--supported", "✓ sign, supported label and tally"],
  ["--supported-fill", "highlighter band"],
  ["--refuted", "✗ sign, strike, refuted label and tally"],
  ["--refuted-fill", "reserved"],
] as const;

const SPACING = [
  "--space-1",
  "--space-2",
  "--space-3",
  "--space-4",
  "--space-5",
  "--space-6",
  "--space-7",
  "--space-8",
];

const SHAPES: ShapeKind[] = ["box", "check", "cross", "question", "tally", "line"];

function claim(idx: number): ClaimView {
  const found = SAMPLE_CLAIMS[idx];
  if (found === undefined) {
    throw new Error(`no sample claim ${idx}`);
  }
  return found;
}

function v(...verdicts: (Vote["verdict"] | "failed")[]): Vote[] {
  return verdicts.map((verdict, sampleIdx) =>
    verdict === "failed" ? { sampleIdx, status: "failed", verdict: null } : { sampleIdx, status: "ok", verdict },
  );
}

/** A token's live value in the current theme, read from the page, so the swatch never copies a value. */
function useTokenValues(names: readonly string[]): Record<string, string> {
  const [values, setValues] = useState<Record<string, string>>({});
  useEffect(() => {
    const read = () => {
      const style = getComputedStyle(document.documentElement);
      setValues(Object.fromEntries(names.map((name) => [name, style.getPropertyValue(name).trim()])));
    };
    read();
    const dark = window.matchMedia?.("(prefers-color-scheme: dark)");
    dark?.addEventListener("change", read);
    return () => dark?.removeEventListener("change", read);
  }, [names]);
  return values;
}

const TOKEN_NAMES = [...COLOUR_TOKENS.map(([name]) => name), ...SPACING];

function Section({ id, title, intro, children }: { id: string; title: string; intro: string; children: ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-heading`} className="flex scroll-mt-6 flex-col gap-6">
      <div className="flex flex-col gap-2">
        <RoughShape
          shape="line"
          seedKey={`section:${id}`}
          width={600}
          height={6}
          tone="border"
          className="h-1.5 w-40"
        />
        <h2 id={`${id}-heading`} className="m-0 text-h2">
          {title}
        </h2>
        <p className="m-0 max-w-[70ch] text-body text-graphite">{intro}</p>
      </div>
      {children}
    </section>
  );
}

function State({ title, children, className }: { title: string; children: ReactNode; className?: string }) {
  return (
    <div className={`flex flex-col gap-3 ${className ?? ""}`}>
      <h3 className="m-0 font-record text-label font-bold text-graphite uppercase">{title}</h3>
      {children}
    </div>
  );
}

function PasteBoxDemo({ initial, maxChars }: { initial: string; maxChars: number }) {
  const [value, setValue] = useState(initial);
  const [sent, setSent] = useState<number | null>(null);
  return (
    <div className="flex flex-col gap-2">
      <PasteBox value={value} onChange={setValue} maxChars={maxChars} onSubmit={(text) => setSent([...text].length)} />
      {sent !== null && (
        <p role="status" className="m-0 font-hand text-note text-graphite">{`would submit ${sent} characters`}</p>
      )}
    </div>
  );
}

const LONG_TEXT = `${SAMPLE_BODY.slice(0, 260)}…`;

/** A fixed local time for the retry wait demo, so the page reads the same on every load. */
const RETRY_AT = new Date(2026, 11, 23, 15, 4);

/** Votes with the detail a real response carries (spec 0015, AC-20), for the vote list demo. */
function detailed(c: ClaimView, id: string): ClaimView {
  return {
    ...c,
    id,
    votes: (c.votes ?? []).map((vote) => ({
      ...vote,
      selfConfidence: vote.status === "ok" ? 0.9 - vote.sampleIdx * 0.1 : null,
      reasoning: vote.status === "ok" ? "Board records and the census table agree with the article." : null,
      errorType: vote.status === "failed" ? "LLMTimeout" : null,
      model: "gpt-5.5-mini",
      promptId: "verify@v3",
    })),
  };
}

const FIRST_PARAGRAPH = SAMPLE_BODY.split("\n\n")[0] ?? "";
const FIRST_CLAIMS = SAMPLE_CLAIMS.filter((c) => c.spanEnd !== null && c.spanEnd <= FIRST_PARAGRAPH.length);
const LIVE_IDS: ReadonlySet<string> = new Set([claim(0).id]);

export function DesignPage() {
  const tokens = useTokenValues(TOKEN_NAMES);
  const [replay, setReplay] = useState(0);
  const segments = segmentArticle(SAMPLE_BODY, SAMPLE_CLAIMS);
  const placed = new Set(segments.paragraphs.flatMap((p) => p.claimIds));

  return (
    <div className="flex flex-col gap-16">
      <header className="flex flex-col gap-4">
        <p className="m-0 font-record text-label font-bold text-graphite uppercase">Spec 0013 · design.md</p>
        <h1 className="m-0 text-h2 wide:text-h1">The editor's proof</h1>
        <p className="m-0 max-w-[62ch] text-article">
          The article stays in clean print. The fact checker's marks are drawn over it by hand: a green highlighter, a
          red strike, a wavy pencil line, notes in the margin, tally strokes, and a stamp when the proof is done.
        </p>
        <p className="m-0 max-w-[62ch] font-hand text-note text-graphite">
          Print for what came from the article, hand for what the checker said, typewriter for what the system recorded.
        </p>
        <nav aria-label="Components on this page">
          <ul className="m-0 flex list-none flex-wrap gap-x-5 gap-y-1 p-0">
            {SECTIONS.map(([id, title]) => (
              <li key={id}>
                <a
                  href={`#${id}`}
                  className="inline-flex min-h-11 items-center font-record text-label text-stamp-ink underline underline-offset-4"
                >
                  {title}
                </a>
              </li>
            ))}
          </ul>
        </nav>
      </header>

      <Section
        id="tokens"
        title="Tokens"
        intro="Every value lives once, in web/src/styles/tokens.css. The values below are read live from the page, so switch your system to dark mode to see the chalkboard theme."
      >
        <State title="Colour">
          <ul className="m-0 grid list-none grid-cols-1 gap-3 p-0 wide:grid-cols-2">
            {COLOUR_TOKENS.map(([name, use]) => (
              <li key={name} className="flex items-center gap-4">
                <span
                  aria-hidden="true"
                  className="size-11 shrink-0 rounded-md border border-border"
                  style={{ background: `var(${name})` }}
                />
                <span className="flex flex-col">
                  <code className="font-record text-label font-bold text-ink">
                    {name} <span className="font-normal text-graphite">{tokens[name] ?? ""}</span>
                  </code>{" "}
                  <span className="text-body text-graphite">{use}</span>
                </span>
              </li>
            ))}
          </ul>
        </State>
        <State title="Type: three voices">
          <div className="flex flex-col gap-4">
            <p className="m-0 text-h2">Print · Newsreader for the article</p>
            <p className="m-0 text-article">
              Article text sets at 20px with a 1.7 line height, so marks have room above and below the line.
            </p>
            <p className="m-0 font-hand text-note">Hand · Kalam for the checker's notes. Two sentences at most.</p>
            <p className="m-0 font-record text-label font-bold uppercase">
              Record · Courier Prime for what the system recorded
            </p>
          </div>
        </State>
        <State title="Spacing">
          <ul className="m-0 flex list-none flex-col gap-2 p-0">
            {SPACING.map((name) => (
              <li key={name} className="flex items-center gap-4">
                <code className="w-28 font-record text-label text-ink">{name}</code>{" "}
                <span aria-hidden="true" className="h-3 bg-graphite" style={{ width: `var(${name})` }} />
                <span className="font-record text-label text-graphite">{tokens[name] ?? ""}</span>
              </li>
            ))}
          </ul>
        </State>
      </Section>

      <Section
        id="verdict-mark"
        title="VerdictMark"
        intro="Marks are CSS on the real text: it stays selectable and wraps, and each mark carries a hidden label so the verdict never rests on colour."
      >
        <div className="grid gap-6 wide:grid-cols-2">
          {CLAIM_STATES.map((state, i) => (
            <State key={state} title={state}>
              <p className="m-0 text-article">
                The harbour was{" "}
                <VerdictMark state={state} claimNumber={i + 1}>
                  first dredged in 1891
                </VerdictMark>
                , the year the quay opened.
              </p>
            </State>
          ))}
          <State title="As a link to its claim">
            <p className="m-0 text-article">
              Officials say{" "}
              <VerdictMark state="unverifiable" claimNumber={4} href={`#${claimAnchor(claim(3).id)}`}>
                the wall will last a century
              </VerdictMark>
              .
            </p>
          </State>
        </div>
        <State title="Wrapping across lines">
          <div data-testid="wrapping-mark" className="max-w-[18ch]">
            <p className="m-0 text-article">
              <VerdictMark state="supported" claimNumber={1}>
                its lighthouse, first lit in 1874, still guides boats in
              </VerdictMark>
            </p>
          </div>
        </State>
        <State title="Drawing in (animateIn)">
          <div className="flex flex-col items-start gap-4">
            <p key={replay} className="m-0 text-article">
              <VerdictMark state="supported" claimNumber={1} animateIn>
                first lit in 1874
              </VerdictMark>
              , then{" "}
              <VerdictMark state="refuted" claimNumber={3} animateIn>
                £18 million
              </VerdictMark>
              , and{" "}
              <VerdictMark state="unverifiable" claimNumber={4} animateIn>
                a hundred years
              </VerdictMark>
              .
            </p>
            <Button variant="secondary" seedKey="replay" onClick={() => setReplay((n) => n + 1)}>
              Replay the marks
            </Button>
          </div>
        </State>
      </Section>

      <Section
        id="rough-shape"
        title="RoughShape"
        intro="Every other hand drawn line comes from Rough.js with a seed from a stable key: the same key draws the same shape on every render. Shapes are decorative; the words beside them carry the meaning."
      >
        <div className="grid grid-cols-2 gap-6 wide:grid-cols-6">
          {SHAPES.map((shape) => (
            <State key={shape} title={shape}>
              <RoughShape shape={shape} seedKey="design" width={64} height={64} stroke="ink" tone="ink" />
              <RoughShape shape={shape} seedKey="design-2" width={64} height={64} tone="graphite" />
            </State>
          ))}
        </div>
      </Section>

      <Section
        id="vote-tally"
        title="VoteTally"
        intro="One stroke per vote in sample order. Bold ink when every vote agreed, pencil otherwise; a failed vote is dashed. Its name always says the count in words."
      >
        <div className="grid gap-6 wide:grid-cols-3">
          <State title="Unanimous">
            <VoteTally
              votes={v("supported", "supported", "supported")}
              verdict="supported"
              agreement={1}
              seedKey="t1"
            />
            <p className="m-0 font-record text-label text-graphite">3 of 3 votes say supported</p>
          </State>
          <State title="One vote failed">
            <VoteTally
              votes={v("supported", "supported", "failed")}
              verdict="supported"
              agreement={2 / 3}
              seedKey="t2"
            />
            <p className="m-0 font-record text-label text-graphite">2 of 3 votes say supported, 1 failed</p>
          </State>
          <State title="Split, no majority">
            <VoteTally
              votes={v("supported", "unverifiable", "refuted")}
              verdict="unverifiable"
              agreement={1 / 3}
              seedKey="t3"
            />
            <p className="m-0 font-record text-label text-graphite">1 of 3 votes say unverifiable, no majority</p>
          </State>
          <State title="Refuted, one dissent">
            <VoteTally votes={v("refuted", "supported", "refuted")} verdict="refuted" agreement={2 / 3} seedKey="t4" />
            <p className="m-0 font-record text-label text-graphite">2 of 3 votes say refuted</p>
          </State>
          <State title="Every vote failed">
            <VoteTally votes={v("failed", "failed", "failed")} verdict={null} agreement={null} seedKey="t5" />
            <p className="m-0 font-record text-label text-graphite">all 3 votes failed</p>
          </State>
          <State title="Pending">
            <VoteTally votes={null} verdict={null} agreement={null} seedKey="t6" />
            <p className="m-0 font-record text-label text-graphite">votes not in yet</p>
          </State>
        </div>
      </Section>

      <Section
        id="verdict-label"
        title="VerdictLabel"
        intro="The record voice: the state and the claim number. Labels never sit on a fill."
      >
        <ul className="m-0 flex list-none flex-wrap gap-6 p-0">
          {CLAIM_STATES.map((state, i) => (
            <li key={state}>
              <VerdictLabel state={state} claimNumber={i + 1} />
            </li>
          ))}
        </ul>
      </Section>

      <Section
        id="margin-note"
        title="MarginNote"
        intro="The checker's note beside a paragraph: sign, label, tally, the confidence word when set, and a short handwritten note. In the proof each note folds to one line, and a run of supported notes folds into one group."
      >
        <div className="grid gap-8 wide:grid-cols-3">
          {[0, 2, 3, 4, 6].map((idx) => (
            <State key={idx} title={`claim ${idx + 1}`}>
              <MarginNote claim={claim(idx)} />
            </State>
          ))}
          <State title="Folded (in the proof)">
            <div className="flex flex-col gap-1">
              <MarginNote claim={claim(0)} foldable />
              <MarginNote claim={claim(2)} foldable />
            </div>
          </State>
          <State title="A run of supported notes, grouped">
            <MarginNoteGroup claims={[claim(0), claim(1)]} />
          </State>
        </div>
      </Section>

      <Section
        id="button"
        title="Button"
        intro="A native button with a hand drawn border, at least 44px tall. Primary is stamp blue at ink weight; secondary is pencil."
      >
        <div className="flex flex-wrap items-start gap-8">
          <State title="Primary">
            <Button seedKey="demo-primary">Check this article</Button>
          </State>
          <State title="Secondary">
            <Button variant="secondary" seedKey="demo-secondary">
              Try the sample
            </Button>
          </State>
          <State title="Disabled">
            <Button disabled seedKey="demo-disabled">
              Check this article
            </Button>
          </State>
          <State title="Focused">
            <Button seedKey="demo-focused" data-demo-focus="">
              Check this article
            </Button>
          </State>
        </div>
      </Section>

      <Section
        id="paste-box"
        title="PasteBox"
        intro="A labelled textarea with a live character count. Over the limit, the count turns red, says by how much, and submit is disabled."
      >
        <div className="grid gap-8 wide:grid-cols-2">
          <State title="Empty">
            <PasteBoxDemo initial="" maxChars={MAX_CHARS} />
          </State>
          <State title="With text">
            <PasteBoxDemo initial={LONG_TEXT} maxChars={MAX_CHARS} />
          </State>
          <State title="Over the limit (a 200 character limit for this sample)">
            <PasteBoxDemo initial={LONG_TEXT} maxChars={200} />
          </State>
          <State title="Sending (submitting)">
            <PasteBox
              value={LONG_TEXT}
              onChange={() => undefined}
              maxChars={MAX_CHARS}
              onSubmit={() => undefined}
              label="Article text, sending"
              submitting
            />
          </State>
        </div>
      </Section>

      <Section
        id="status-line"
        title="StatusLine"
        intro="Where the article is. While it is being checked, the hand says so and a pencil line draws on a loop; the claim count shows only when both numbers are known."
      >
        <div className="grid gap-6 wide:grid-cols-3">
          {ARTICLE_STATUSES.map((status) => (
            <State key={status} title={status}>
              <StatusLine status={status} />
            </State>
          ))}
          <State title="verifying, with counts">
            <StatusLine status="verifying" claimsDone={3} claimsTotal={8} />
          </State>
          <State title="queued, hit a snag, trying again at a time (retry)">
            <StatusLine status="queued" retry={{ attempt: 2, at: RETRY_AT }} />
          </State>
          <State title="queued, hit a snag, trying again now (retry)">
            <StatusLine status="queued" retry={{ attempt: 3, at: null }} />
          </State>
          <State title="Not a live region (announce={false})">
            <StatusLine status="extracting" announce={false} />
          </State>
        </div>
      </Section>

      <Section
        id="stamp"
        title="Stamp"
        intro="The stamp on a finished proof. Nothing shows while the article is still being checked."
      >
        <div className="flex flex-wrap items-center gap-10">
          <State title="done">
            <Stamp status="done" />
          </State>
          <State title="done, 1 claim failed">
            <Stamp status="done" failedClaims={1} />
          </State>
          <State title="done, 2 claims failed">
            <Stamp status="done" failedClaims={2} />
          </State>
          <State title="failed">
            <Stamp status="failed" />
          </State>
          <State title="verifying (no stamp)">
            <Stamp status="verifying" />
            <p className="m-0 font-hand text-note text-graphite">nothing to stamp yet</p>
          </State>
        </div>
      </Section>

      <Section id="summary-box" title="SummaryBox" intro="The report's summary, in print, in a hand drawn box.">
        <SummaryBox summary={SAMPLE_SUMMARY} headingLevel={3} />
      </Section>

      <Section
        id="proof-layout"
        title="ProofLayout"
        intro="The Harbour Point sample: eight claims, seven marked in the text and one with no span. From 1024px the notes sit beside their paragraph; narrower, they stack under it. Tab order is reading order."
      >
        <ProofLayout body={SAMPLE_BODY} claims={SAMPLE_CLAIMS} />
        <State title="Drawing in only the verdicts that arrived live (animateIds)">
          <div className="flex flex-col items-start gap-4">
            <ProofLayout
              key={replay}
              body={FIRST_PARAGRAPH}
              claims={FIRST_CLAIMS}
              animateIds={LIVE_IDS}
              linkMarks={false}
            />
            <Button variant="secondary" seedKey="replay-live" onClick={() => setReplay((n) => n + 1)}>
              Replay the live mark
            </Button>
          </div>
        </State>
      </Section>

      <Section
        id="claim-card"
        title="ClaimCard"
        intro="The claim list: each card has the claim's text, label, tally, confidence, note, and a link back to its mark. The marks above link here."
      >
        <div className="grid gap-6 wide:grid-cols-2">
          {SAMPLE_CLAIMS.map((c) => (
            <ClaimCard key={c.id} claim={c} placed={placed.has(c.id)} />
          ))}
        </div>
        <div className="grid gap-6 wide:grid-cols-2">
          <State title="Selected (the URL hash names it)">
            <ClaimCard claim={{ ...claim(2), id: "selected-demo" }} placed={false} selected headingLevel={4} />
          </State>
          <State title="With each vote's detail (open the list)">
            <ClaimCard claim={detailed(claim(1), "votes-demo")} placed={false} headingLevel={4} />
          </State>
          <State title="Without the vote list (showVotes={false})">
            <ClaimCard claim={{ ...claim(0), id: "no-votes-demo" }} placed={false} showVotes={false} headingLevel={4} />
          </State>
        </div>
      </Section>

      <Section
        id="unplaced-claim-note"
        title="UnplacedClaimNote"
        intro="A claim with no mark in the text: its words were not found, or every word of it belongs to a shorter claim."
      >
        <div className="grid gap-6 wide:grid-cols-2">
          <State title="No span">
            <UnplacedClaimNote claim={claim(7)} reason="no-span" />
          </State>
          <State title="Pushed out by an overlap">
            <UnplacedClaimNote
              claim={{ ...claim(1), id: "overlap-demo", idx: 8, text: "The town has about 4,200 residents." }}
              reason="overlap"
            />
          </State>
        </div>
      </Section>
    </div>
  );
}
