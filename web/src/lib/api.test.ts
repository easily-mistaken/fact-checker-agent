import { describe, expect, expectTypeOf, it } from "vitest";
import { DONE_CLAIMS, MIXED_CLAIMS } from "../../e2e/fixtures";
import { type ApiResult, failureText, toClaimView } from "./api";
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
    expect(failureText({ ok: false, kind: "network" })).toBe("Couldn't reach the server.");
  });
});
