import { act, cleanup, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ARTICLE_ID,
  BODY,
  DONE,
  DONE_CLAIMS,
  FAILED,
  FAILED_ID,
  MIXED_CLAIMS,
  PENDING_CLAIMS,
  REPORT,
  resource,
  submitted,
} from "../../e2e/fixtures";
import type { ArticleResource } from "../lib/api";
import { articleTitle } from "../lib/title";
import { FakeEventSource } from "../test/fakeEventSource";
import { json, mockFetch, pending } from "../test/fetchMock";
import { axeViolations, renderAt } from "../test/pages";
import { pageTitle } from "./ResultPage";
import { SAMPLE_BODY } from "./sample";

/** The heading a check of the sample shows: its name, read from its text. */
const SAMPLE_NAME = articleTitle(SAMPLE_BODY) ?? "";

const PATH = `/check/${ARTICLE_ID}`;
const GET = `GET /articles/${ARTICLE_ID}`;

beforeEach(() => {
  FakeEventSource.reset();
  vi.stubGlobal("EventSource", FakeEventSource);
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function claimList() {
  return screen.getByRole("region", { name: /^(Supported |Refuted |Unverifiable )?claims \(/i });
}

function cardIds(): string[] {
  return [...claimList().querySelectorAll("article")].map((c) => c.id);
}

function categoryButton(name: string): HTMLElement {
  const group = screen.getByRole("group", { name: "Show claims by verdict" });
  return within(group).getByRole("button", { name: new RegExp(`^${name} \\d+$`) });
}

function proof() {
  return screen.getByRole("region", { name: "The article" });
}

async function showing(article: ArticleResource, path = PATH) {
  mockFetch({ [`GET /articles/${article.id}`]: json(200, article) });
  const view = renderAt(path === PATH && article.id !== ARTICLE_ID ? `/check/${article.id}` : path);
  await screen.findByRole("heading", { level: 1 });
  await screen.findByRole("region", { name: "The article" });
  return view;
}

function emit(event: string, data: unknown, id?: number) {
  act(() => FakeEventSource.latest().emit(event, data, id));
}

describe("loading (AC-8)", () => {
  it.each(["/check/abc", `/check/${ARTICLE_ID.toUpperCase()}`, `/check/${ARTICLE_ID}0`])(
    "shows the not found view for a malformed id %s, with no request",
    async (path) => {
      const fetch = mockFetch({});
      renderAt(path);
      expect(screen.getByRole("heading", { level: 1, name: "No fact check with that ID." })).toBeInTheDocument();
      expect(within(screen.getByRole("main")).getByRole("link", { name: "Check an article" })).toHaveAttribute(
        "href",
        "/",
      );
      expect(fetch.calls).toHaveLength(0);
      expect(document.title).toBe("Not found · factcheck");
    },
  );

  it("shows the not found view for an unknown id", async () => {
    mockFetch({ [GET]: json(404, { detail: "no article" }) });
    renderAt(PATH);
    expect(await screen.findByRole("heading", { level: 1, name: "No fact check with that ID." })).toBeInTheDocument();
  });

  it("says it is loading while the GET is in flight", () => {
    mockFetch({ [GET]: pending() });
    renderAt(PATH);
    expect(screen.getByText("Loading the fact check…")).toBeInTheDocument();
    expect(document.title).toBe("Checking… · factcheck");
  });

  it.each([
    [json(503, { detail: "database unavailable" }), "The server's database is down."],
    ["network" as const, "Couldn't reach the server."],
  ])("says what went wrong and tries again on request", async (answer, words) => {
    const fetch = mockFetch({ [GET]: (n) => (n === 1 ? answer : json(200, DONE)) });
    renderAt(PATH);
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("checked", { selector: "div[data-status] span" })).toBeInTheDocument();
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(2);
  });

  it("starts from router state with no GET, shows the duplicate note, then clears the state", async () => {
    const fetch = mockFetch({});
    renderAt(PATH, { submitted: submitted(DONE, false) }, true);
    expect(await screen.findByText("Already checked, showing the stored result.")).toBeInTheDocument();
    expect(fetch.calls).toHaveLength(0);
    expect(window.history.state?.usr ?? null).toBeNull();
  });

  it("shows no duplicate note for a new article or on a direct visit", async () => {
    mockFetch({ [GET]: json(200, DONE) });
    renderAt(PATH, { submitted: submitted(resource("queued"), true) });
    await screen.findByRole("heading", { level: 1, name: SAMPLE_NAME });
    expect(screen.queryByText(/Already checked/)).not.toBeInTheDocument();
  });

  it("ignores router state for another article", async () => {
    const fetch = mockFetch({ [GET]: json(200, DONE) });
    renderAt(PATH, { submitted: submitted(resource("queued", { id: FAILED_ID }), false) });
    await screen.findByText(SAMPLE_NAME, { selector: "h1" });
    await screen.findByRole("region", { name: /^Claims \(/ });
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(1);
    expect(screen.queryByText(/Already checked/)).not.toBeInTheDocument();
  });

  it("keeps one stream open under StrictMode", async () => {
    mockFetch({});
    renderAt(PATH, { submitted: submitted(resource("queued"), true) }, true);
    await screen.findByRole("heading", { level: 1, name: SAMPLE_NAME });
    expect(FakeEventSource.open()).toHaveLength(1);
  });
});

describe("composition (AC-10)", () => {
  it("shows the header, the summary, the proof, and the claim list in order when done", async () => {
    const { container } = await showing(DONE);
    const order = [...container.querySelectorAll("main h1, main [data-status], main section")].map(
      (el) => el.getAttribute("aria-label") ?? el.getAttribute("aria-labelledby") ?? el.tagName,
    );
    expect(order.filter((x) => ["H1", "Summary", "The article", "result-claims"].includes(x))).toEqual([
      "H1",
      "Summary",
      "The article",
      "result-claims",
    ]);
    expect(screen.getByText("checked", { selector: "div[data-status] span" })).toBeInTheDocument();
    const refuted = DONE_CLAIMS.filter((c) => c.verdict === "refuted").length;
    // The stamp names the errors it found.
    expect(screen.getByText(`${refuted} errors found`, { selector: "p[data-status] span" })).toBeInTheDocument();
    expect(screen.getByText(REPORT.summary)).toBeInTheDocument();
    expect(document.title).toBe("Checked · factcheck");
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it("shows the plain article with no marks before the claims are known", async () => {
    const { container } = await showing(resource("queued"));
    expect(proof()).toHaveTextContent(BODY.slice(0, 60));
    expect(container.querySelectorAll(".mark")).toHaveLength(0);
    expect(screen.queryByRole("region", { name: /^Claims \(/ })).not.toBeInTheDocument();
  });

  it("never shows an old report on an article that is not done", async () => {
    await showing(resource("queued", { claims: DONE_CLAIMS, report: REPORT, attempts: 0 }));
    expect(screen.queryByText(REPORT.summary)).not.toBeInTheDocument();
  });

  it("lists claims in idx order with their count", async () => {
    await showing(resource("verifying", { claims: [...MIXED_CLAIMS].reverse() }));
    const list = claimList();
    expect(within(list).getByRole("heading", { level: 2 })).toHaveTextContent("Claims (8)");
    const cards = list.querySelectorAll("article");
    expect([...cards].map((c) => c.id)).toEqual(MIXED_CLAIMS.map((c) => `claim-${c.id}`));
  });
});

describe("summary counts filter the claim list", () => {
  function countsReport(): ArticleResource {
    const of = (verdict: string) => DONE_CLAIMS.filter((c) => c.verdict === verdict).length;
    const summary = `Checked ${DONE_CLAIMS.length} claims: ${of("supported")} supported, ${of("refuted")} refuted, ${of("unverifiable")} unverifiable. Two figures do not hold up.`;
    return { ...DONE, report: { ...REPORT, summary } };
  }

  it("picks the count's category, focuses the list, and shows all when pressed again", async () => {
    await showing(countsReport());
    const supported = DONE_CLAIMS.filter((c) => c.verdict === "supported");
    const count = screen.getByRole("button", { name: `${supported.length} supported` });
    await userEvent.click(count);
    expect(within(claimList()).getByRole("heading", { level: 2 })).toHaveFocus();
    expect(cardIds()).toEqual(supported.map((c) => `claim-${c.id}`));
    expect(count).toHaveAttribute("aria-pressed", "true");
    expect(categoryButton("Supported")).toHaveAttribute("aria-pressed", "true");

    await userEvent.click(count);
    expect(count).toHaveAttribute("aria-pressed", "false");
    expect(categoryButton("All")).toHaveAttribute("aria-pressed", "true");
    expect(cardIds()).toHaveLength(DONE_CLAIMS.length);
    expect(await axeViolations(document.body)).toEqual([]);
  });
});

describe("the claim list by category", () => {
  it("opens a finished check on its refuted claims, with a count on every category", async () => {
    await showing(DONE);
    const of = (verdict: string) => DONE_CLAIMS.filter((c) => c.verdict === verdict);
    expect(categoryButton("Refuted")).toHaveAttribute("aria-pressed", "true");
    expect(categoryButton("Refuted")).toHaveTextContent(`Refuted ${of("refuted").length}`);
    expect(categoryButton("Supported")).toHaveTextContent(`Supported ${of("supported").length}`);
    expect(categoryButton("Unverifiable")).toHaveTextContent(`Unverifiable ${of("unverifiable").length}`);
    expect(categoryButton("All")).toHaveTextContent(`All ${DONE_CLAIMS.length}`);
    expect(screen.queryByRole("button", { name: /^Checking/ })).toBeNull();
    expect(cardIds()).toEqual(of("refuted").map((c) => `claim-${c.id}`));
    await userEvent.click(categoryButton("Unverifiable"));
    expect(cardIds()).toEqual(of("unverifiable").map((c) => `claim-${c.id}`));
  });

  it("shows every claim while the check runs, with a checking category while some are", async () => {
    await showing(resource("verifying", { claims: MIXED_CLAIMS }));
    expect(categoryButton("All")).toHaveAttribute("aria-pressed", "true");
    expect(cardIds()).toHaveLength(MIXED_CLAIMS.length);
    expect(categoryButton("Checking")).toBeInTheDocument();
  });

  it("opens the category of the card a mark links to, then focuses the card", async () => {
    await showing(DONE);
    const supported = DONE_CLAIMS.find((c) => c.verdict === "supported" && c.span_start !== null);
    await userEvent.click(document.getElementById(`mark-${supported?.id}`) as HTMLElement);
    await vi.waitFor(() => expect(document.activeElement?.id).toBe(`claim-${supported?.id}`));
    expect(categoryButton("Supported")).toHaveAttribute("aria-pressed", "true");
  });
});

describe("live data (AC-11, AC-12, AC-15)", () => {
  it("folds the stream into the page, draws in live marks only, and settles with a GET on end", async () => {
    const fetch = mockFetch({ [GET]: json(200, DONE) });
    renderAt(PATH, { submitted: submitted(resource("queued"), true) });
    await screen.findByRole("heading", { level: 1, name: SAMPLE_NAME });
    emit("snapshot", resource("verifying", { claims: PENDING_CLAIMS }), 4);
    const card = document.getElementById(`claim-${DONE_CLAIMS[0]?.id}`);
    expect(screen.getByText("checking… 0 of 8 claims done")).toBeInTheDocument();
    emit("claim", DONE_CLAIMS[0], 5);
    expect(screen.getByText("checking… 1 of 8 claims done")).toBeInTheDocument();
    expect(document.getElementById(`claim-${DONE_CLAIMS[0]?.id}`)).toBe(card); // same DOM node
    const live = document.getElementById(`mark-${DONE_CLAIMS[0]?.id}`);
    const other = document.getElementById(`mark-${DONE_CLAIMS[1]?.id}`);
    expect(live).toHaveAttribute("data-animate-in");
    expect(other).not.toHaveAttribute("data-animate-in");
    emit("end", { status: "done" });
    expect(await screen.findByText(REPORT.summary)).toBeInTheDocument();
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(1);
    expect(document.getElementById(`mark-${DONE_CLAIMS[0]?.id}`)).toHaveAttribute("data-animate-in");
    expect(document.getElementById(`mark-${DONE_CLAIMS[1]?.id}`)).not.toHaveAttribute("data-animate-in");
  });

  it("shows the paused note while polling", async () => {
    vi.useFakeTimers();
    mockFetch({ [GET]: json(200, resource("verifying", { claims: PENDING_CLAIMS })) });
    renderAt(PATH, { submitted: submitted(resource("queued"), true) });
    for (const wait of [5_000, 10_000, 0]) {
      act(() => FakeEventSource.latest().refuse());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(wait);
      });
    }
    expect(screen.getByText("Live updates paused, checking every few seconds.")).toBeInTheDocument();
    const { container } = { container: document.body };
    vi.useRealTimers();
    expect(await axeViolations(container)).toEqual([]);
  });
});

describe("every state (AC-16 to AC-19)", () => {
  it("says when a retried article tries again, then switches to now", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-23T10:00:00Z") });
    mockFetch({});
    const at = "2026-12-23T10:00:30Z";
    renderAt(PATH, { submitted: submitted(resource("queued", { attempts: 2, nextAttemptAt: at }), true) });
    const time = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date(at));
    expect(screen.getByText(`Hit a snag, trying again at ${time} (attempt 3)`)).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(screen.getByText("Hit a snag, trying again now (attempt 3)")).toBeInTheDocument();
  });

  it("says checking… on a first queue", async () => {
    await showing(resource("queued"));
    expect(screen.getByText("checking…")).toBeInTheDocument();
  });

  it("shows the no claims note, the article unmarked, and no claim list", async () => {
    const { container } = await showing(resource("done", { claims: [], flags: ["no_claims"] }));
    expect(screen.getByText("No checkable factual claims found in this article.")).toBeInTheDocument();
    expect(container.querySelectorAll(".mark")).toHaveLength(0);
    expect(screen.queryByRole("region", { name: /^Claims \(/ })).not.toBeInTheDocument();
  });

  it("shows the many claims note", async () => {
    await showing(resource("verifying", { claims: PENDING_CLAIMS, flags: ["many_claims"] }));
    expect(screen.getByText("This article has a lot of claims, so checking takes a while.")).toBeInTheDocument();
  });

  it("lists an unplaced claim after the article and gives its card no link back", async () => {
    await showing(DONE);
    await userEvent.click(categoryButton("All"));
    const unplaced = DONE_CLAIMS.find((c) => c.span_start === null);
    const card = document.getElementById(`claim-${unplaced?.id}`);
    expect(screen.getByRole("region", { name: "Claims not marked in the text" })).toHaveTextContent(
      unplaced?.text ?? "",
    );
    expect(card).not.toBeNull();
    expect(within(card as HTMLElement).queryByRole("link", { name: /Show in the article/ })).not.toBeInTheDocument();
    const placed = document.getElementById(`claim-${DONE_CLAIMS[0]?.id}`) as HTMLElement;
    expect(within(placed).getByRole("link", { name: /Show in the article/ })).toBeInTheDocument();
  });

  it("titles a done article with failed claims Partly checked", async () => {
    await showing(
      resource("done", { claims: MIXED_CLAIMS.map((c) => (c.status === "pending" ? (DONE_CLAIMS[c.idx] ?? c) : c)) }),
    );
    expect(document.title).toBe("Partly checked · factcheck");
    expect(screen.getByText(/^\d+ errors? found · 1 claim failed$/)).toBeInTheDocument();
  });
});

describe("a failed article (AC-18)", () => {
  const FAILED_PATH = `/check/${FAILED_ID}`;
  const RETRY = `POST /articles/${FAILED_ID}/retry`;
  const GET_FAILED = `GET /articles/${FAILED_ID}`;
  const REQUEUED = resource("queued", { id: FAILED_ID });

  it("shows the stamp, the error, and its partial marks", async () => {
    const { container } = await showing(FAILED, FAILED_PATH);
    expect(screen.getByText("could not finish", { selector: "p[data-status] span" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "LLMTimeout" })).toBeInTheDocument();
    expect(screen.getByText("the verify call timed out after 60s")).toBeInTheDocument();
    expect(container.querySelectorAll(".mark-supported").length).toBeGreaterThan(0);
    expect(document.title).toBe("Could not finish · factcheck");
  });

  it("retries: a 202 restarts it live", async () => {
    mockFetch({ [GET_FAILED]: json(200, FAILED), [RETRY]: json(202, REQUEUED) });
    renderAt(FAILED_PATH);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("checking…")).toBeInTheDocument();
    expect(FakeEventSource.open()).toHaveLength(1);
    expect(FakeEventSource.latest().url).toBe(`/articles/${FAILED_ID}/events`);
  });

  it("retries: a 409 reads the article again and restarts from it", async () => {
    const fetch = mockFetch({
      [GET_FAILED]: (n) =>
        json(200, n === 1 ? FAILED : resource("verifying", { id: FAILED_ID, claims: PENDING_CLAIMS })),
      [RETRY]: json(409, { detail: "article is verifying, not failed" }),
    });
    renderAt(FAILED_PATH);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("checking… 0 of 8 claims done")).toBeInTheDocument();
    expect(fetch.count("GET", `/articles/${FAILED_ID}`)).toBe(2);
    expect(FakeEventSource.open()).toHaveLength(1);
  });

  it.each([
    [json(503, { detail: "database unavailable" }), "database unavailable"],
    ["network" as const, "Couldn't reach the server."],
  ])("retries: an error says why and enables the button again", async (answer, words) => {
    mockFetch({ [GET_FAILED]: json(200, FAILED), [RETRY]: answer });
    const { container } = renderAt(FAILED_PATH);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(await axeViolations(container)).toEqual([]);
  });

  it("disables the button while the retry is in flight", async () => {
    mockFetch({ [GET_FAILED]: json(200, FAILED), [RETRY]: pending() });
    renderAt(FAILED_PATH);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(screen.getByRole("button", { name: "Trying again…" })).toBeDisabled();
  });
});

describe("claim cards and click to claim (AC-20, AC-21)", () => {
  it("lists each vote in a details element that stays open across updates", async () => {
    mockFetch({});
    renderAt(PATH, { submitted: submitted(resource("verifying", { claims: MIXED_CLAIMS }), true) });
    await screen.findByRole("region", { name: /^Claims \(/ });
    const card = document.getElementById(`claim-${MIXED_CLAIMS[1]?.id}`) as HTMLElement;
    // A supported claim is a compact row: open it, then its votes.
    const row = card.querySelector("details") as HTMLDetailsElement;
    expect(row.open).toBe(false);
    await userEvent.click(within(card).getByText(MIXED_CLAIMS[1]?.text ?? ""));
    expect(row.open).toBe(true);
    const summary = within(card).getByText("Show the 3 votes");
    await userEvent.click(summary);
    const details = summary.closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(true);
    expect(within(card).getByText("Vote 1: supported, self confidence 0.80")).toBeInTheDocument();
    expect(within(card).getByText("Vote 1 weighed the record for claim 2.")).toBeInTheDocument();
    expect(within(card).getAllByText("gpt-5.5-mini · verify@v3")).toHaveLength(2);
    expect(within(card).getByText("Vote 3: failed (LLMTimeout)")).toBeInTheDocument();
    emit("snapshot", resource("verifying", { claims: MIXED_CLAIMS }), 3);
    emit("claim", DONE_CLAIMS[4], 4);
    const after = document.getElementById(`claim-${MIXED_CLAIMS[1]?.id}`) as HTMLElement;
    expect([...after.querySelectorAll("details")].map((d) => d.open)).toEqual([true, true]);
  });

  it("focuses and selects a claim's card when its mark is clicked, and goes back from the card", async () => {
    await showing(DONE);
    const id = DONE_CLAIMS[2]?.id ?? "";
    const mark = document.getElementById(`mark-${id}`) as HTMLElement;
    await userEvent.click(mark);
    await vi.waitFor(() => expect(document.activeElement?.id).toBe(`claim-${id}`));
    const card = document.getElementById(`claim-${id}`) as HTMLElement;
    expect(card).toHaveAttribute("data-selected");
    expect(document.querySelectorAll("[data-selected]")).toHaveLength(1);
    await userEvent.click(within(card).getByRole("link", { name: /Show in the article/ }));
    await vi.waitFor(() => expect(document.activeElement).toBe(mark));
    // The claim now stands out in the proof: its mark, and its margin note opened.
    expect(mark).toHaveAttribute("data-selected");
    expect(card).not.toHaveAttribute("data-selected");
    const note = document.querySelector("details[data-selected]") as HTMLDetailsElement;
    expect(note.open).toBe(true);
    expect(note).toHaveTextContent(`claim ${(DONE_CLAIMS[2]?.idx ?? 0) + 1}`);
    expect(document.querySelectorAll("[data-selected]")).toHaveLength(2);
  });

  it("selects, scrolls to, and focuses the card a direct visit's hash names, once it renders", async () => {
    const id = DONE_CLAIMS[3]?.id ?? "";
    mockFetch({ [GET]: json(200, DONE) });
    renderAt(`${PATH}#claim-${id}`);
    await screen.findByRole("region", { name: /^Claims \(/ });
    await vi.waitFor(() => expect(document.activeElement?.id).toBe(`claim-${id}`));
    const card = document.getElementById(`claim-${id}`) as HTMLElement;
    expect(card).toHaveAttribute("data-selected");
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);
  });

  it("changes nothing for a hash that names no element", async () => {
    mockFetch({ [GET]: json(200, DONE) });
    renderAt(`${PATH}#claim-nothing`);
    await screen.findByRole("region", { name: /^Claims \(/ });
    expect(document.querySelectorAll("[data-selected]")).toHaveLength(0);
    expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();
  });
});

describe("announcements (AC-22)", () => {
  function region() {
    const regions = screen.getAllByRole("status");
    expect(regions).toHaveLength(1); // the StatusLine is not a live region here
    return regions[0] as HTMLElement;
  }

  async function tick(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }

  it("starts empty, says the status after 500 ms, and throttles progress to once every 5 s", async () => {
    vi.useFakeTimers();
    mockFetch({ [GET]: pending() });
    renderAt(PATH, { submitted: submitted(resource("queued"), true) });
    expect(region()).toHaveTextContent("");
    await tick(499);
    expect(region()).toHaveTextContent("");
    await tick(1);
    expect(region()).toHaveTextContent("Queued for checking");

    emit("snapshot", resource("verifying", { claims: PENDING_CLAIMS }), 4);
    expect(region()).toHaveTextContent("Checking 8 claims");
    emit("claim", DONE_CLAIMS[0], 5);
    expect(region()).toHaveTextContent("1 of 8 claims checked");
    emit("claim", DONE_CLAIMS[1], 6);
    emit("claim", DONE_CLAIMS[2], 7);
    await tick(4_999);
    expect(region()).toHaveTextContent("1 of 8 claims checked");
    await tick(1);
    expect(region()).toHaveTextContent("3 of 8 claims checked");
    await tick(10_000);
    expect(region()).toHaveTextContent("3 of 8 claims checked"); // nothing changed, nothing said

    emit("snapshot", resource("done", { claims: DONE_CLAIMS }), 20);
    expect(region()).toHaveTextContent("Checked: 3 supported, 2 refuted, 3 unverifiable");
    await tick(10_000);
    expect(region()).toHaveTextContent("Checked: 3 supported, 2 refuted, 3 unverifiable");
  });

  it("names the failed count when done with failed claims, and the error when failed", async () => {
    vi.useFakeTimers();
    mockFetch({ [GET]: pending() });
    renderAt(PATH, { submitted: submitted(resource("queued"), true) });
    await tick(500);
    emit(
      "snapshot",
      resource("done", {
        claims: MIXED_CLAIMS.map((c) => DONE_CLAIMS[c.idx] ?? c).map((c, i) => (i === 6 ? (MIXED_CLAIMS[6] ?? c) : c)),
      }),
      3,
    );
    expect(region()).toHaveTextContent("Checked: 3 supported, 2 refuted, 2 unverifiable, 1 failed");
    emit(
      "status",
      { status: "failed", attempts: 3, next_attempt_at: null, error: { type: "LLMTimeout", message: null } },
      4,
    );
    expect(region()).toHaveTextContent("Could not finish: LLMTimeout");
  });
});

describe("axe on every result state (AC-24)", () => {
  const states: [string, ArticleResource][] = [
    ["queued", resource("queued")],
    ["retrying", resource("queued", { attempts: 1, nextAttemptAt: "2099-01-01T00:00:00Z" })],
    ["extracting", resource("extracting")],
    ["verifying with mixed claims", resource("verifying", { claims: MIXED_CLAIMS })],
    ["done", DONE],
    ["done with failed claims", resource("done", { claims: MIXED_CLAIMS, report: REPORT })],
    ["done with no claims", resource("done", { claims: [], flags: ["no_claims"] })],
    ["failed with partial claims", FAILED],
  ];

  it.each(states)("finds nothing when %s", async (_, article) => {
    const { container } = await showing(article);
    expect(await axeViolations(container)).toEqual([]);
  });

  it("finds nothing while loading or when not found", async () => {
    mockFetch({ [GET]: pending() });
    const loading = renderAt(PATH);
    expect(await axeViolations(loading.container)).toEqual([]);
    loading.unmount();
    mockFetch({});
    const missing = renderAt("/check/nope");
    expect(await axeViolations(missing.container)).toEqual([]);
  });
});

describe("edges (spec 0015 AC-10, AC-16, AC-18, AC-21, AC-24)", () => {
  it.each([
    ["no time", null],
    ["a time already past", "2000-01-01T00:00:00Z"],
  ])("says trying again now for a retried article with %s", async (_, at) => {
    await showing(resource("queued", { attempts: 1, nextAttemptAt: at }));
    expect(screen.getByText("Hit a snag, trying again now (attempt 2)")).toBeInTheDocument();
  });

  it("shows no summary for a done article with no report", async () => {
    await showing(resource("done", { claims: DONE_CLAIMS, report: null }));
    expect(screen.queryByRole("region", { name: "Summary" })).not.toBeInTheDocument();
  });

  it("says why when a 409 retry's fresh read fails too, and enables the button again", async () => {
    mockFetch({
      [`GET /articles/${FAILED_ID}`]: (n) =>
        n === 1 ? json(200, FAILED) : json(503, { detail: "database unavailable" }),
      [`POST /articles/${FAILED_ID}/retry`]: json(409, { detail: "not failed" }),
    });
    renderAt(`/check/${FAILED_ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("database unavailable");
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it("leaves focus and the hash alone when the selected card leaves the page", async () => {
    const id = DONE_CLAIMS[1]?.id ?? "";
    mockFetch({ [GET]: pending() });
    renderAt(`${PATH}#claim-${id}`, { submitted: submitted(resource("verifying", { claims: DONE_CLAIMS }), true) });
    const card = document.getElementById(`claim-${id}`) as HTMLElement;
    await vi.waitFor(() => expect(document.activeElement).toBe(card));
    emit("snapshot", resource("done", { claims: [], flags: ["no_claims"] }), 9);
    expect(document.getElementById(`claim-${id}`)).toBeNull();
    expect(window.location.hash).toBe(`#claim-${id}`);
    expect(document.querySelectorAll("[data-selected]")).toHaveLength(0);
  });

  it("titles the page by status and failed count", () => {
    const totals = { supported: 1, refuted: 0, unverifiable: 0, failed: 0, pending: 0, done: 1, total: 1 };
    expect(pageTitle("queued", null)).toBe("Checking… · factcheck");
    expect(pageTitle("synthesising", totals)).toBe("Checking… · factcheck");
    expect(pageTitle("done", totals)).toBe("Checked · factcheck");
    expect(pageTitle("done", null)).toBe("Checked · factcheck");
    expect(pageTitle("done", { ...totals, failed: 1 })).toBe("Partly checked · factcheck");
    expect(pageTitle("failed", totals)).toBe("Could not finish · factcheck");
  });
});

describe("review fixes (spec 0015 AC-18, AC-21)", () => {
  it("keeps waiting for a hash target while the claims are unknown, then focuses it", async () => {
    // covers: AC-21 (a direct visit selects the card once it renders, after the snapshot)
    const id = DONE_CLAIMS[2]?.id ?? "";
    mockFetch({ [GET]: pending() });
    renderAt(`${PATH}#claim-${id}`, { submitted: submitted(resource("queued"), true) });
    await screen.findByRole("region", { name: "The article" });
    emit("snapshot", resource("verifying", { claims: DONE_CLAIMS }), 2);
    const card = document.getElementById(`claim-${id}`) as HTMLElement;
    await vi.waitFor(() => expect(document.activeElement).toBe(card));
  });

  it("stops waiting once the claims are known, so a stale hash never pulls focus later", async () => {
    // covers: AC-21 (a hash that names no element changes nothing)
    const late = DONE_CLAIMS[4]?.id ?? "";
    mockFetch({ [GET]: pending() });
    renderAt(`${PATH}#claim-${late}`, {
      submitted: submitted(resource("verifying", { claims: DONE_CLAIMS.slice(0, 4) }), true),
    });
    await screen.findByRole("region", { name: /^Claims \(/ });
    const before = document.activeElement;
    emit("snapshot", resource("verifying", { claims: DONE_CLAIMS }), 2);
    expect(document.getElementById(`claim-${late}`)).not.toBeNull();
    expect(document.activeElement).toBe(before);
    expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();
  });

  it("aborts an unanswered retry when you leave the page, without an error", async () => {
    // covers: AC-18 (the retry request), and the page's abort on unmount
    const signals: AbortSignal[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        if ((init?.method ?? "GET") === "GET") {
          return new Response(JSON.stringify(FAILED), { status: 200 });
        }
        const signal = init?.signal as AbortSignal;
        signals.push(signal);
        return new Promise<Response>((_, reject) => {
          signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        });
      }),
    );
    renderAt(`/check/${FAILED_ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(signals).toHaveLength(1);
    cleanup();
    expect(signals[0]?.aborted).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 0)); // let the rejection settle; an unhandled one fails the run
  });
});
