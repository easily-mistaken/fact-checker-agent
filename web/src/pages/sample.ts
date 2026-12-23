/**
 * The Harbour Point sample for `/design` (spec 0013, AC-12): a made up article and eight claims, two
 * supported, two refuted, one unverifiable, one pending, one failed (all placed in the text), and one with
 * no span. Span offsets are computed here with `indexOf`, never typed by hand.
 */

import type { ClaimView, Confidence, Verdict, Vote } from "../lib/verdict.ts"; // with the extension, so e2e/fixtures.ts (nodenext) can import this file

export const SAMPLE_BODY = [
  "Harbour Point sits at the mouth of the Kell estuary, and its lighthouse, first lit in 1874, still guides boats into the harbour every night. The town has grown slowly: the last census counted 4,212 residents, up from just under 4,000 a decade earlier.",
  "The new sea wall, finished last spring, cost the council £18 million, twice the original estimate. Council minutes show the overrun came from a second phase of piling after winter storms damaged the first. Officials say the wall will protect the old quay for a hundred years, though the engineers who reviewed the design call that figure optimistic.",
  "Fishing still employs more people here than any other industry, according to the harbour board. The mackerel catch landed at the quay last year was the largest since records began in 1950. A ferry to the islands, cut in 2019, is due to return next summer.",
  "Visitors mostly come for the cliff path, a twelve mile walk that the town's tourist office describes in glowing terms.",
].join("\n\n");

export const SAMPLE_SUMMARY =
  "Checked 8 claims: 2 supported, 2 refuted, 2 unverifiable, 1 still being checked, and 1 that could not be checked. The lighthouse date and the census figure hold up; the sea wall's cost and the record mackerel catch do not.";

function votes(...verdicts: (Verdict | "failed")[]): Vote[] {
  return verdicts.map((v, sampleIdx) =>
    v === "failed" ? { sampleIdx, status: "failed", verdict: null } : { sampleIdx, status: "ok", verdict: v },
  );
}

/** Where a quote sits in the body; a quote not found is a bug in this file, so it throws. */
function span(quote: string): { spanStart: number; spanEnd: number } {
  const start = SAMPLE_BODY.indexOf(quote);
  if (start < 0) {
    throw new Error(`sample quote not in the body: ${quote}`);
  }
  return { spanStart: start, spanEnd: start + quote.length };
}

interface Seed {
  text: string;
  quote: string | null;
  status: ClaimView["status"];
  verdict: Verdict | null;
  agreement: number | null;
  confidence: Confidence | null;
  justification: string | null;
  votes: Vote[] | null;
}

const SEEDS: Seed[] = [
  {
    text: "Harbour Point's lighthouse was first lit in 1874 and still operates every night.",
    quote: "its lighthouse, first lit in 1874, still guides boats into the harbour every night",
    status: "verified",
    verdict: "supported",
    agreement: 1,
    confidence: "high",
    justification: "Lighthouse board records give 1874; it's still on the nightly list.",
    votes: votes("supported", "supported", "supported"),
  },
  {
    text: "The last census counted 4,212 residents in Harbour Point.",
    quote: "the last census counted 4,212 residents",
    status: "verified",
    verdict: "supported",
    agreement: 2 / 3,
    confidence: "medium",
    justification: "Matches the census table for the parish.",
    votes: votes("supported", "supported", "failed"),
  },
  {
    text: "The new sea wall cost the council £18 million, twice the original estimate.",
    quote: "cost the council £18 million, twice the original estimate",
    status: "verified",
    verdict: "refuted",
    agreement: 1,
    confidence: "high",
    justification: "Minutes put the final cost at £14 million, about 1.4 times the estimate.",
    votes: votes("refuted", "refuted", "refuted"),
  },
  {
    text: "The sea wall will protect the old quay for a hundred years.",
    quote: "the wall will protect the old quay for a hundred years",
    status: "verified",
    verdict: "unverifiable",
    agreement: 1 / 3,
    confidence: "low",
    justification: "A forecast, not a fact yet. The votes split three ways.",
    votes: votes("supported", "unverifiable", "refuted"),
  },
  {
    text: "Fishing employs more people in Harbour Point than any other industry.",
    quote: "Fishing still employs more people here than any other industry",
    status: "pending",
    verdict: null,
    agreement: null,
    confidence: null,
    justification: null,
    votes: null,
  },
  {
    text: "Last year's mackerel catch at the quay was the largest since records began in 1950.",
    quote: "The mackerel catch landed at the quay last year was the largest since records began in 1950",
    status: "verified",
    verdict: "refuted",
    agreement: 2 / 3,
    confidence: "medium",
    justification: "The 1988 landing was bigger, by the harbour board's own figures.",
    votes: votes("refuted", "supported", "refuted"),
  },
  {
    text: "The ferry to the islands, cut in 2019, is due to return next summer.",
    quote: "A ferry to the islands, cut in 2019, is due to return next summer",
    status: "failed",
    verdict: null,
    agreement: null,
    confidence: null,
    justification: null,
    votes: votes("failed", "failed", "failed"),
  },
  {
    text: "Harbour Point's cliff path is the longest unbroken coastal walk in the country.",
    quote: null,
    status: "verified",
    verdict: "unverifiable",
    agreement: 1,
    confidence: "low",
    justification: "No national list of coastal walks to check this against.",
    votes: votes("unverifiable", "unverifiable", "unverifiable"),
  },
];

export const SAMPLE_CLAIMS: ClaimView[] = SEEDS.map((seed, idx) => {
  const { quote, ...rest } = seed;
  const placement = quote === null ? { spanStart: null, spanEnd: null } : span(quote);
  return { id: `hp-${String(idx + 1).padStart(2, "0")}`, idx, ...rest, ...placement };
});
