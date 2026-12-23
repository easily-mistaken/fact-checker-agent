import { act, renderHook } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ARTICLE_ID, DONE, DONE_CLAIMS, PENDING_CLAIMS, resource } from "../../e2e/fixtures";
import { FakeEventSource } from "../test/fakeEventSource";
import { type FetchMock, json, mockFetch } from "../test/fetchMock";
import type { ArticleResource } from "./api";
import { reopenDelay, useArticleStream } from "./useArticleStream";

const GET = `GET /articles/${ARTICLE_ID}`;
const QUEUED = resource("queued");
const VERIFYING = resource("verifying", { claims: PENDING_CLAIMS });

beforeEach(() => {
  vi.useFakeTimers();
  FakeEventSource.reset();
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function render(start: ArticleResource = QUEUED, strict = false) {
  return renderHook(() => useArticleStream(ARTICLE_ID, start), strict ? { wrapper: StrictMode } : undefined);
}

async function advance(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function refuse(): void {
  act(() => FakeEventSource.latest().refuse());
}

function emit(event: string, data: unknown, id?: number): void {
  act(() => FakeEventSource.latest().emit(event, data, id));
}

describe("opening and folding (AC-12)", () => {
  it("opens the article's event stream and folds each message", () => {
    mockFetch({});
    const { result } = render();
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.latest().url).toBe(`/articles/${ARTICLE_ID}/events`);
    expect(result.current.state.connection).toBe("open");
    emit("snapshot", VERIFYING, 4);
    const claim = DONE_CLAIMS[0];
    emit("claim", claim, 5);
    expect(result.current.state.lastSeq).toBe(5);
    expect(result.current.state.resource.claims?.[0]).toEqual(claim);
    expect(result.current.state.liveIds.has(claim?.id ?? "")).toBe(true);
  });

  it.each(["done", "failed"] as const)("opens nothing for a %s article", (status) => {
    mockFetch({});
    const { result } = render(resource(status, { claims: DONE_CLAIMS }));
    expect(FakeEventSource.instances).toHaveLength(0);
    expect(result.current.state.connection).toBe("closed");
  });

  it("closes on end, opens nothing more, and settles with one GET that keeps the live ids", async () => {
    const fetch = mockFetch({ [GET]: json(200, DONE) });
    const { result } = render();
    emit("snapshot", VERIFYING, 4);
    emit("claim", DONE_CLAIMS[1], 5);
    emit("end", { status: "done" });
    expect(FakeEventSource.latest().readyState).toBe(FakeEventSource.CLOSED);
    await advance(0);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(1);
    expect(result.current.state.resource.status).toBe("done");
    expect(result.current.state.liveIds.has(DONE_CLAIMS[1]?.id ?? "")).toBe(true);
    expect(result.current.state.connection).toBe("closed");
    await advance(120_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("keeps the folded state when the settling GET fails", async () => {
    mockFetch({ [GET]: "network" });
    const { result } = render();
    emit("snapshot", VERIFYING, 4);
    emit("end", { status: "done" });
    await advance(0);
    expect(result.current.state.resource.status).toBe("verifying");
  });

  it("closes the stream and clears every timer on unmount", () => {
    mockFetch({});
    const { unmount } = render();
    refuse(); // sets a reopen timer
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    unmount();
    expect(FakeEventSource.open()).toHaveLength(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps at most one stream open under StrictMode", () => {
    mockFetch({});
    render(QUEUED, true);
    expect(FakeEventSource.open()).toHaveLength(1);
  });

  it("restart closes the stream, resets the state, and opens a new one", () => {
    mockFetch({});
    const { result } = render();
    emit("snapshot", VERIFYING, 9);
    emit("claim", DONE_CLAIMS[0], 10);
    const first = FakeEventSource.latest();
    act(() => result.current.restart(QUEUED));
    expect(first.readyState).toBe(FakeEventSource.CLOSED);
    expect(FakeEventSource.open()).toHaveLength(1);
    expect(result.current.state.lastSeq).toBe(0);
    expect(result.current.state.liveIds.size).toBe(0);
    expect(result.current.state.resource).toBe(QUEUED);
  });

  it("restart to a finished article opens nothing", () => {
    mockFetch({});
    const { result } = render();
    act(() => result.current.restart(DONE));
    expect(FakeEventSource.open()).toHaveLength(0);
    expect(result.current.state.connection).toBe("closed");
  });
});

describe("a refused stream (AC-13, AC-14)", () => {
  it("never waits less than 5 s, even before any failure is counted", () => {
    expect(reopenDelay(0, false)).toBe(5_000);
  });

  it("waits 5, 10, 20, then 30 s between reopens", () => {
    expect([1, 2, 3, 4, 5, 9].map((n) => reopenDelay(n, n >= 3))).toEqual([
      5_000, 10_000, 20_000, 30_000, 30_000, 30_000,
    ]);
  });

  it("reopens after 5 s, then 10 s, then falls back to polling on the third refusal", async () => {
    const fetch = mockFetch({ [GET]: json(200, VERIFYING) });
    const { result } = render();
    refuse();
    expect(result.current.state.connection).toBe("reopening");
    await advance(4_999);
    expect(FakeEventSource.instances).toHaveLength(1);
    await advance(1);
    expect(FakeEventSource.instances).toHaveLength(2);

    refuse();
    await advance(9_999);
    expect(FakeEventSource.instances).toHaveLength(2);
    await advance(1);
    expect(FakeEventSource.instances).toHaveLength(3);

    refuse();
    expect(result.current.state.connection).toBe("polling");
    await advance(0);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(1);
    await advance(5_000);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(2);
    expect(result.current.state.resource.status).toBe("verifying");

    await advance(14_999); // the third reopen waits 20 s
    expect(FakeEventSource.instances).toHaveLength(3);
    await advance(1);
    expect(FakeEventSource.instances).toHaveLength(4);
    refuse(); // then every 30 s
    await advance(29_999);
    expect(FakeEventSource.instances).toHaveLength(4);
    await advance(1);
    expect(FakeEventSource.instances).toHaveLength(5);
  });

  it("resets the count when a message arrives; an open alone does not", async () => {
    mockFetch({});
    render();
    refuse();
    await advance(5_000);
    act(() => FakeEventSource.latest().onopen?.(new Event("open")));
    refuse();
    await advance(9_999); // still counting: the second wait is 10 s
    expect(FakeEventSource.instances).toHaveLength(2);
    await advance(1);
    emit("snapshot", QUEUED, 1);
    refuse();
    await advance(5_000); // reset: back to 5 s
    expect(FakeEventSource.instances).toHaveLength(4);
  });

  it("does nothing while the browser is already reconnecting", async () => {
    mockFetch({});
    const { result } = render();
    act(() => FakeEventSource.latest().drop());
    await advance(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(result.current.state.connection).toBe("open");
  });

  async function toPolling(fetch: FetchMock): Promise<void> {
    refuse();
    await advance(5_000);
    refuse();
    await advance(10_000);
    refuse();
    await advance(0);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(1);
  }

  it("stops polling for good when a poll returns done", async () => {
    const fetch = mockFetch({ [GET]: (n) => json(200, n >= 2 ? DONE : VERIFYING) });
    const { result } = render();
    await toPolling(fetch);
    await advance(5_000);
    expect(result.current.state.resource.status).toBe("done");
    expect(result.current.state.connection).toBe("closed");
    await advance(120_000);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(2);
    expect(FakeEventSource.open()).toHaveLength(0);
  });

  it("skips a failed poll and runs the next on time", async () => {
    const fetch = mockFetch({ [GET]: (n) => (n === 2 ? "network" : json(n === 3 ? 200 : 503, VERIFYING)) });
    const { result } = render();
    await toPolling(fetch);
    await advance(5_000);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(2);
    expect(result.current.state.connection).toBe("polling");
    await advance(5_000);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(3);
    expect(result.current.state.resource.status).toBe("verifying");
  });

  it("stops polling and hides the note when the reopened stream sends a message", async () => {
    const fetch = mockFetch({ [GET]: json(200, VERIFYING) });
    const { result } = render();
    await toPolling(fetch);
    await advance(20_000); // the stream is tried again
    const polls = fetch.count("GET", `/articles/${ARTICLE_ID}`);
    emit("snapshot", VERIFYING, 12);
    expect(result.current.state.connection).toBe("open");
    await advance(30_000);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(polls);
  });
});
