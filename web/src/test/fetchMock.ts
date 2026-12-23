/**
 * A routed `fetch` for page tests (spec 0015, AC-25). Each route answers a method and path with a JSON
 * response, a thrown network error, or a function of the call count. Unmatched calls fail the test.
 */

import { vi } from "vitest";

export type Answer = { status: number; body?: unknown } | "network" | Promise<never>;
type Route = Answer | ((call: number) => Answer);

export interface FetchMock {
  calls: { method: string; path: string; body: string | null }[];
  /** Calls made to one route so far. */
  count: (method: string, path: string) => number;
}

export function json(status: number, body?: unknown): Answer {
  return { status, body };
}

/** Never answers: a request left in flight. */
export function pending(): Answer {
  return new Promise<never>(() => undefined);
}

export function mockFetch(routes: Record<string, Route>): FetchMock {
  const mock: FetchMock = {
    calls: [],
    count: (method, path) => mock.calls.filter((c) => c.method === method && c.path === path).length,
  };
  const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const key = `${method} ${url.pathname}`;
    mock.calls.push({ method, path: url.pathname, body: typeof init?.body === "string" ? init.body : null });
    const route = routes[key];
    if (route === undefined) {
      throw new Error(`unexpected fetch: ${key}`);
    }
    const answer = typeof route === "function" ? route(mock.count(method, url.pathname)) : route;
    if (answer === "network") {
      throw new TypeError("Failed to fetch");
    }
    if (answer instanceof Promise) {
      return answer;
    }
    return new Response(answer.body === undefined ? null : JSON.stringify(answer.body), {
      status: answer.status,
      headers: { "content-type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetch);
  return mock;
}
