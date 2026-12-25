import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router";
import { Button } from "../components/Button";
import { ClaimCard } from "../components/ClaimCard";
import { ProofLayout } from "../components/ProofLayout";
import { Scorecard } from "../components/Scorecard";
import { Stamp } from "../components/Stamp";
import { type RetryWait, StatusLine } from "../components/StatusLine";
import { SummaryBox } from "../components/SummaryBox";
import { useAnnouncer } from "../lib/announce";
import {
  type ArticleResource,
  COULD_NOT_REACH,
  DATABASE_DOWN,
  failureText,
  getArticle,
  retryArticle,
  toClaimView,
} from "../lib/api";
import { type ClaimTotals, deriveTotals } from "../lib/fold";
import { segmentArticle } from "../lib/segments";
import { articleTitle } from "../lib/title";
import { useArticleStream } from "../lib/useArticleStream";
import { useHashTarget } from "../lib/useHashTarget";
import { type ClaimState, type ClaimView, claimAnchor, claimState, markAnchor, type Verdict } from "../lib/verdict";
import type { CheckRouteState } from "./HomePage";
import { NotFoundPage } from "./NotFoundPage";
import { AlertLine, PageNote } from "./PageNote";

/**
 * `/check/:id` (spec 0015, AC-8 to AC-24): one fact check, live. It starts from the submit response in
 * router state (read once) or `GET /articles/{id}`, then `useArticleStream` keeps it current. The article
 * body shows in every status; the page never computes a verdict, a span, or an ID, only counts. Its heading
 * is the article's name, read from its text (`articleTitle`), under a small "Fact check" label.
 */

const ARTICLE_ID = /^[0-9a-f]{64}$/;

export function ResultPage() {
  const { id = "" } = useParams();
  if (!ARTICLE_ID.test(id)) {
    return <CheckNotFound />;
  }
  return <ResultLoader key={id} id={id} />;
}

function CheckNotFound() {
  return <NotFoundPage heading="No fact check with that ID." link="Check an article" />;
}

type Load =
  | { kind: "loading" }
  | { kind: "not-found" }
  | { kind: "error"; message: string }
  | { kind: "ready"; resource: ArticleResource; duplicate: boolean };

function fromRouterState(state: unknown, id: string): Load | null {
  const submitted = (state as Partial<CheckRouteState> | null)?.submitted;
  if (submitted === undefined || submitted.id !== id) {
    return null;
  }
  return { kind: "ready", resource: submitted, duplicate: !submitted.created };
}

function ResultLoader({ id }: { id: string }) {
  const location = useLocation();
  const navigate = useNavigate();
  // Read in the initialiser, never an effect, so StrictMode's double effect run cannot lose it (AC-8).
  const [load, setLoad] = useState<Load>(() => fromRouterState(location.state, id) ?? { kind: "loading" });
  const [attempt, setAttempt] = useState(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: once, on mount: a reload must not reuse the state
  useEffect(() => {
    if (location.state !== null && location.state !== undefined) {
      navigate({ pathname: location.pathname, hash: location.hash }, { replace: true, state: null });
    }
  }, []);

  const loading = load.kind === "loading";
  // biome-ignore lint/correctness/useExhaustiveDependencies: `attempt` is the trigger for "Try again"
  useEffect(() => {
    if (!loading) {
      return;
    }
    const abort = new AbortController();
    getArticle(id, abort.signal).then(
      (result) => {
        if (result.ok) {
          setLoad({ kind: "ready", resource: result.data, duplicate: false });
        } else if (result.kind === "http" && result.status === 404) {
          setLoad({ kind: "not-found" });
        } else {
          const database = result.kind === "http" && result.status === 503;
          setLoad({ kind: "error", message: database ? DATABASE_DOWN : COULD_NOT_REACH });
        }
      },
      () => undefined, // aborted: the page went away
    );
    return () => abort.abort();
  }, [id, loading, attempt]);

  switch (load.kind) {
    case "not-found":
      return <CheckNotFound />;
    case "loading":
      return (
        <section className="flex flex-col gap-4">
          <title>Checking… · factcheck</title>
          <h1 className="m-0 text-h2">Fact check</h1>
          <p className="m-0 font-record text-label text-graphite">Loading the fact check…</p>
        </section>
      );
    case "error":
      return (
        <section className="flex flex-col items-start gap-4">
          <title>Checking… · factcheck</title>
          <h1 className="m-0 text-h2">Fact check</h1>
          <AlertLine>{load.message}</AlertLine>
          <Button
            variant="secondary"
            seedKey="result-load-retry"
            onClick={() => {
              setLoad({ kind: "loading" });
              setAttempt((n) => n + 1);
            }}
          >
            Try again
          </Button>
        </section>
      );
    case "ready":
      return <ResultView id={id} start={load.resource} duplicate={load.duplicate} />;
  }
}

/** A category of the claim list: one claim state, or every claim. */
type Category = ClaimState | "all";

const CATEGORIES: readonly Category[] = ["supported", "refuted", "unverifiable", "pending", "failed", "all"];
/** Shown even at 0, so the three verdicts always read the same; the others appear only when present. */
const ALWAYS_SHOWN = new Set<Category>(["supported", "refuted", "unverifiable"]);
const CATEGORY_NAME: Record<Category, string> = {
  supported: "Supported",
  refuted: "Refuted",
  unverifiable: "Unverifiable",
  pending: "Checking",
  failed: "Couldn't check",
  all: "All",
};
const COUNT_TONE: Record<Category, string> = {
  supported: "text-supported",
  refuted: "text-refuted",
  unverifiable: "text-graphite",
  pending: "text-graphite",
  failed: "text-graphite",
  all: "text-graphite",
};

function countStates(claims: readonly ClaimView[]): Record<ClaimState, number> {
  const counts: Record<ClaimState, number> = { supported: 0, refuted: 0, unverifiable: 0, pending: 0, failed: 0 };
  for (const claim of claims) {
    counts[claimState(claim.status, claim.verdict)] += 1;
  }
  return counts;
}

/** The category the list opens on before you pick one. */
export function autoCategory(status: ArticleResource["status"], counts: Record<ClaimState, number>): Category {
  if (status !== "done") {
    return "all";
  }
  if (counts.refuted > 0) {
    return "refuted";
  }
  return counts.unverifiable > 0 ? "unverifiable" : "all";
}

/** The wait before a retried article runs again (AC-16), switching to "now" when the time passes. */
function useRetryWait(resource: ArticleResource): RetryWait | null {
  const { status, attempts, next_attempt_at } = resource;
  const retrying = status === "queued" && attempts > 0;
  const at = retrying && next_attempt_at !== null ? new Date(next_attempt_at).getTime() : null;
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (at === null) {
      return;
    }
    const wait = at - Date.now();
    setNow(Date.now());
    if (wait <= 0) {
      return;
    }
    const timer = setTimeout(() => setNow(Date.now()), wait);
    return () => clearTimeout(timer);
  }, [at]);

  if (!retrying) {
    return null;
  }
  return { attempt: attempts + 1, at: at !== null && at > now ? new Date(at) : null };
}

export function pageTitle(status: ArticleResource["status"], totals: ClaimTotals | null): string {
  if (status === "failed") {
    return "Could not finish · factcheck";
  }
  if (status === "done") {
    return (totals?.failed ?? 0) > 0 ? "Partly checked · factcheck" : "Checked · factcheck";
  }
  return "Checking… · factcheck";
}

function ResultView({ id, start, duplicate }: { id: string; start: ArticleResource; duplicate: boolean }) {
  const { state, restart } = useArticleStream(id, start);
  const resource = state.resource;
  const { status, claims, body, extraction, report, error } = resource;

  const totals = useMemo(() => deriveTotals(claims), [claims]);
  const name = useMemo(() => articleTitle(body), [body]);
  const views = useMemo(() => (claims ?? []).map(toClaimView).sort((a, b) => a.idx - b.idx), [claims]);
  const flags = extraction?.flags ?? [];
  const noClaims = flags.includes("no_claims");
  const manyClaims = flags.includes("many_claims");
  const shown = noClaims ? [] : views;
  const unplaced = useMemo(() => new Set(segmentArticle(body, shown).unplaced), [body, shown]);
  const showList = shown.length > 0;

  // The claim list shows one category at a time. Until you pick one, a finished check opens on what an
  // editor acts on (refuted, else unverifiable); a check still running shows them all as they land.
  const counts = useMemo(() => countStates(shown), [shown]);
  const [picked, setPicked] = useState<Category | null>(null);
  const category: Category = picked ?? autoCategory(status, counts);
  const listed = category === "all" ? shown : shown.filter((c) => claimState(c.status, c.verdict) === category);
  const [jump, setJump] = useState(0);
  const claimsHeading = useRef<HTMLHeadingElement>(null);
  // A count in the summary picks its category (pressed again, all of them) and moves you to the list.
  const pickVerdict = useCallback(
    (verdict: Verdict) => {
      setPicked(category === verdict ? "all" : verdict);
      setJump((n) => n + 1);
    },
    [category],
  );
  useEffect(() => {
    if (jump > 0) {
      claimsHeading.current?.focus();
      claimsHeading.current?.scrollIntoView?.({ block: "start" });
    }
  }, [jump]);

  // The claims are known once extraction has listed them, or the article has ended without them.
  const target = useHashTarget(shown, claims !== null || status === "done" || status === "failed");
  // "Show in the article" points the hash at a claim's mark: that claim stands out in the proof.
  const selectedId = shown.find((c) => target === markAnchor(c.id))?.id ?? null;

  // A mark's link names a card in another category: open that category, then move to the card.
  const followed = useRef("");
  const [reveal, setReveal] = useState<string | null>(null);
  useEffect(() => {
    if (target === followed.current) {
      return;
    }
    const claim = shown.find((c) => target === claimAnchor(c.id));
    if (claim === undefined) {
      return; // not a card, or its claim is not known yet: look again when the claims change
    }
    followed.current = target;
    const state = claimState(claim.status, claim.verdict);
    if (category !== "all" && category !== state) {
      setPicked(state);
      setReveal(claim.id);
    }
  }, [target, shown, category]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: `listed` is the trigger: the card has rendered
  useEffect(() => {
    if (reveal === null) {
      return;
    }
    const card = document.getElementById(claimAnchor(reveal));
    if (card !== null) {
      setReveal(null);
      card.scrollIntoView?.();
      card.focus({ preventScroll: true });
    }
  }, [reveal, listed]);
  const retryWait = useRetryWait(resource);
  const announcement = useAnnouncer(status, totals, error?.type ?? null);

  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const retryAbort = useRef<AbortController | null>(null);
  useEffect(() => () => retryAbort.current?.abort(), []);

  const tryAgain = useCallback(async () => {
    retryAbort.current?.abort();
    const abort = new AbortController();
    retryAbort.current = abort;
    const { signal } = abort;
    setRetrying(true);
    setRetryError(null);
    try {
      const result = await retryArticle(id, signal);
      if (result.ok) {
        setRetrying(false);
        restart(result.data);
        return;
      }
      if (result.kind === "http" && result.status === 409) {
        // No longer failed (retried elsewhere, say): start again from what is stored now.
        const current = await getArticle(id, signal);
        setRetrying(false);
        if (current.ok) {
          restart(current.data);
        } else {
          setRetryError(failureText(current));
        }
        return;
      }
      setRetrying(false);
      setRetryError(failureText(result));
    } catch (error) {
      if (!signal.aborted) {
        throw error;
      }
      // The page went away mid retry (the only abort): nothing is left to update.
    }
  }, [id, restart]);

  return (
    <div className="flex flex-col gap-8">
      <title>{pageTitle(status, totals)}</title>
      <div role="status" className="sr-only">
        {announcement}
      </div>

      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex min-w-0 grow basis-72 flex-col gap-3">
          <p className="m-0 font-record text-label font-bold text-graphite uppercase">Fact check</p>
          <h1 className="m-0 text-balance text-h2 wide:text-h1">{name ?? "Fact check"}</h1>
          <StatusLine
            status={status}
            claimsDone={totals?.done ?? null}
            claimsTotal={totals?.total ?? null}
            retry={retryWait}
            announce={false}
          />
        </div>
        <Stamp status={status} failedClaims={totals?.failed ?? 0} refutedClaims={totals?.refuted ?? 0} />
      </header>

      {(duplicate || state.connection === "polling" || noClaims || manyClaims) && (
        <div className="flex flex-col gap-2">
          {duplicate && <PageNote>Already checked, showing the stored result.</PageNote>}
          {state.connection === "polling" && <PageNote>Live updates paused, checking every few seconds.</PageNote>}
          {noClaims && <PageNote>No checkable factual claims found in this article.</PageNote>}
          {manyClaims && <PageNote>This article has a lot of claims, so checking takes a while.</PageNote>}
        </div>
      )}

      {status === "failed" && (
        <section aria-labelledby="result-error" className="flex flex-col items-start gap-3">
          <h2 id="result-error" className="m-0 font-record text-label font-bold text-refuted uppercase">
            {error?.type ?? "Could not finish"}
          </h2>
          {error?.message ? <p className="m-0 font-print text-body text-ink">{error.message}</p> : null}
          <Button seedKey="result-retry" disabled={retrying} onClick={() => void tryAgain()}>
            {retrying ? "Trying again…" : "Try again"}
          </Button>
          {retryError !== null && <AlertLine>{retryError}</AlertLine>}
        </section>
      )}

      {status === "done" && report !== null && (
        <SummaryBox summary={report.summary}>
          <Scorecard
            counts={counts}
            filter={category === "supported" || category === "refuted" || category === "unverifiable" ? category : null}
            onFilter={showList ? pickVerdict : undefined}
          />
        </SummaryBox>
      )}

      <section aria-label="The article">
        <ProofLayout
          body={body}
          claims={shown}
          linkMarks={showList}
          animateIds={state.liveIds}
          selectedId={selectedId}
        />
      </section>

      {showList && (
        <section aria-labelledby="result-claims" className="flex flex-col gap-5">
          <h2 id="result-claims" ref={claimsHeading} tabIndex={-1} className="m-0 scroll-mt-6 text-h2">
            {`Claims (${shown.length})`}
          </h2>
          <fieldset className="m-0 flex min-w-0 flex-wrap gap-3 border-0 p-0">
            <legend className="visually-hidden">Show claims by verdict</legend>
            {CATEGORIES.filter((c) => c === "all" || ALWAYS_SHOWN.has(c) || counts[c] > 0).map((c) => {
              const count = c === "all" ? shown.length : counts[c];
              return (
                <Button
                  key={c}
                  variant={c === category ? "primary" : "secondary"}
                  seedKey={`claims-${c}`}
                  aria-pressed={c === category}
                  disabled={count === 0}
                  onClick={() => setPicked(c)}
                >
                  {CATEGORY_NAME[c]} <span className={count === 0 ? undefined : COUNT_TONE[c]}>{count}</span>
                </Button>
              );
            })}
          </fieldset>
          <div className="grid items-start gap-4 wide:grid-cols-2">
            {listed.map((claim) => (
              <ClaimCard
                key={claim.id}
                claim={claim}
                placed={!unplaced.has(claim.id)}
                selected={target === claimAnchor(claim.id)}
                compact={claimState(claim.status, claim.verdict) === "supported"}
              />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
