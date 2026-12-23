/**
 * The API's shapes and calls (spec 0015, AC-4). Every type comes from `api.gen.ts`, which `pnpm gen:api`
 * generates from `web/openapi.json` (itself `uv run factcheck openapi`); never type an API shape by hand.
 */

import type { components } from "./api.gen";
import type { ClaimView, Vote } from "./verdict";

type Schemas = components["schemas"];

export type ArticleResource = Schemas["ArticleResource"];
export type SubmittedArticle = Schemas["SubmittedArticle"];
export type ClaimOut = Schemas["ClaimOut"];
export type VoteOut = Schemas["VoteOut"];
export type ReportOut = Schemas["ReportOut"];
export type StatusEvent = Schemas["StatusEvent"];
export type ExtractionEvent = Schemas["ExtractionEvent"];
export type EndEvent = Schemas["EndEvent"];
export type Health = Schemas["Health"];

function toVote(vote: VoteOut): Vote {
  return {
    sampleIdx: vote.sample_idx,
    status: vote.status,
    verdict: vote.verdict,
    selfConfidence: vote.self_confidence,
    reasoning: vote.reasoning,
    errorType: vote.error_type,
    model: vote.model,
    promptId: vote.prompt_id,
  };
}

/** A claim as the components take it. Pure: the page never computes a verdict, a span, or an ID. */
export function toClaimView(claim: ClaimOut): ClaimView {
  return {
    id: claim.id,
    idx: claim.idx,
    text: claim.text,
    status: claim.status,
    verdict: claim.verdict,
    agreement: claim.agreement,
    confidence: claim.confidence,
    justification: claim.justification,
    votes: claim.votes === null ? null : claim.votes.map(toVote),
    spanStart: claim.span_start,
    spanEnd: claim.span_end,
  };
}

/**
 * What a call came back with: the body on a 2xx, the status and `detail` on any other answer, or
 * `network` when no answer came (the server is down, or the connection dropped).
 */
export type ApiResult<T> =
  | { ok: true; status: number; data: T }
  | { ok: false; kind: "http"; status: number; detail: unknown }
  | { ok: false; kind: "network" };

async function call<T>(path: string, init: RequestInit = {}): Promise<ApiResult<T>> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers: { accept: "application/json", ...init.headers } });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    return { ok: false, kind: "network" };
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    if (response.ok) {
      return { ok: false, kind: "network" }; // a 2xx we cannot read is as good as no answer
    }
  }
  if (response.ok) {
    return { ok: true, status: response.status, data: body as T };
  }
  const detail = typeof body === "object" && body !== null && "detail" in body ? body.detail : null;
  return { ok: false, kind: "http", status: response.status, detail };
}

export function articlePath(id: string): string {
  return `/articles/${id}`;
}

export function eventsPath(id: string): string {
  return `/articles/${id}/events`;
}

export function getHealth(signal?: AbortSignal): Promise<ApiResult<Health>> {
  return call<Health>("/health", { signal: signal ?? null });
}

export function submitArticle(body: string, signal?: AbortSignal): Promise<ApiResult<SubmittedArticle>> {
  return call<SubmittedArticle>("/articles", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ body }),
    signal: signal ?? null,
  });
}

export function getArticle(id: string, signal?: AbortSignal): Promise<ApiResult<ArticleResource>> {
  return call<ArticleResource>(articlePath(id), { signal: signal ?? null });
}

export function retryArticle(id: string, signal?: AbortSignal): Promise<ApiResult<ArticleResource>> {
  return call<ArticleResource>(`${articlePath(id)}/retry`, { method: "POST", signal: signal ?? null });
}

export const COULD_NOT_REACH = "Couldn't reach the server.";
export const DATABASE_DOWN = "The server's database is down.";
export const REFUSED = "The server refused the article.";

/** The words for a failed submit or retry (AC-7, AC-18): the server's `detail` when it is a string. */
export function failureText(result: Exclude<ApiResult<unknown>, { ok: true }>): string {
  if (result.kind === "network") {
    return COULD_NOT_REACH;
  }
  return typeof result.detail === "string" && result.detail !== "" ? result.detail : REFUSED;
}
