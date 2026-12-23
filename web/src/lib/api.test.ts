import { afterEach, describe, expect, expectTypeOf, it, vi } from "vitest";
import { DONE_CLAIMS, MIXED_CLAIMS } from "../../e2e/fixtures";
import { json, mockFetch } from "../test/fetchMock";
import {
  type ApiResult,
  articlePath,
  eventsPath,
  failureText,
  getArticle,
  getHealth,
  retryArticle,
  submitArticle,
  toClaimView,
} from "./api";
import type { components } from "./api.gen";
import type { ArticleStatus, ClaimStatus, Confidence, Verdict, VoteStatus } from "./verdict";

type Schemas = components["schemas"];

describe("generated types (AC-4)", () => {
  it("match the hand written unions in lib/verdict.ts", () => {
    expectTypeOf<Verdict>().toEqualTypeOf<Schemas["Verdict"]>();
    expectTypeOf<ClaimStatus>().toEqualTypeOf<Schemas["ClaimState"]>();
    expectTypeOf<ArticleStatus>().toEqualTypeOf<Schemas["ArticleStatus"]>();
    expectTypeOf<Confidence>().toEqualTypeOf<Schemas["ConfidenceLabel"]>();
    expectTypeOf<VoteStatus>().toEqualTypeOf<Schemas["VoteStatus"]>();
  });
});

describe("toClaimView (AC-4)", () => {
  it("maps a verified claim, its span, and every vote detail", () => {
    const claim = DONE_CLAIMS[0];
    if (claim === undefined) throw new Error("fixture");
    const view = toClaimView(claim);
    expect(view).toMatchObject({
      id: claim.id,
      idx: 0,
      text: claim.text,
      status: "verified",
      verdict: "supported",
      agreement: 1,
      confidence: "high",
      justification: claim.justification,
      spanStart: claim.span_start,
      spanEnd: claim.span_end,
    });
    expect(view.votes?.[1]).toEqual({
      sampleIdx: 1,
      status: "ok",
      verdict: "supported",
      selfConfidence: 0.85,
      reasoning: "Vote 2 weighed the record for claim 1.",
      errorType: null,
      model: "gpt-5.5-mini",
      promptId: "verify@v3",
    });
  });

  it("keeps a pending claim's votes null and a failed vote's error type", () => {
    const pending = MIXED_CLAIMS.find((c) => c.status === "pending");
    const failed = MIXED_CLAIMS.find((c) => c.status === "failed");
    if (pending === undefined || failed === undefined) throw new Error("fixture");
    expect(toClaimView(pending).votes).toBeNull();
    expect(toClaimView(failed).votes?.map((v) => [v.status, v.errorType])).toEqual([
      ["failed", "LLMTimeout"],
      ["failed", "LLMTimeout"],
      ["failed", "LLMTimeout"],
    ]);
  });

  it("keeps a claim with no span unplaced", () => {
    const unplaced = DONE_CLAIMS.find((c) => c.span_start === null);
    if (unplaced === undefined) throw new Error("fixture");
    expect(toClaimView(unplaced)).toMatchObject({ spanStart: null, spanEnd: null });
  });
});

describe("failureText (AC-7)", () => {
  const http = (detail: unknown): Exclude<ApiResult<unknown>, { ok: true }> => ({
    ok: false,
    kind: "http",
    status: 422,
    detail,
  });

  it("shows a string detail, else the fixed words", () => {
    expect(failureText(http("the article is empty"))).toBe("the article is empty");
    expect(failureText(http([{ loc: ["body"], msg: "x" }]))).toBe("The server refused the article.");
    expect(failureText(http(null))).toBe("The server refused the article.");
    expect(failureText(http(""))).toBe("The server refused the article.");
    expect(failureText({ ok: false, kind: "network" })).toBe("Couldn't reach the server.");
  });
});

describe("the API calls (spec 0015 AC-5 to AC-8, AC-18)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("builds the article paths", () => {
    expect(articlePath("abc")).toBe("/articles/abc");
    expect(eventsPath("abc")).toBe("/articles/abc/events");
  });

  it("posts the body as JSON and returns the parsed answer with its status", async () => {
    const fetch = mockFetch({ "POST /articles": json(200, { id: "x", created: false }) });
    const result = await submitArticle("  text as typed  ");
    expect(result).toEqual({ ok: true, status: 200, data: { id: "x", created: false } });
    expect(fetch.calls[0]?.body).toBe(JSON.stringify({ body: "  text as typed  " }));
  });

  it("returns the status and detail of an error answer", async () => {
    mockFetch({ "GET /articles/abc": json(404, { detail: "no article with id abc" }) });
    expect(await getArticle("abc")).toEqual({ ok: false, kind: "http", status: 404, detail: "no article with id abc" });
  });

  it("gives a null detail for an error answer with no JSON body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html>bad gateway</html>", { status: 502 })),
    );
    expect(await getHealth()).toEqual({ ok: false, kind: "http", status: 502, detail: null });
  });

  it("treats a 2xx it cannot read as no answer at all", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("not json", { status: 200 })),
    );
    expect(await getHealth()).toEqual({ ok: false, kind: "network" });
  });

  it("treats a thrown fetch as a network failure", async () => {
    mockFetch({ "POST /articles/abc/retry": "network" });
    expect(await retryArticle("abc")).toEqual({ ok: false, kind: "network" });
  });

  it("lets an abort through instead of calling it a network failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new DOMException("aborted", "AbortError");
      }),
    );
    await expect(getArticle("abc", new AbortController().signal)).rejects.toThrow("aborted");
  });
});
