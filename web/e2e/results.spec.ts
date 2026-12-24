/**
 * The results page's "Done when" in a real browser (spec 0015, AC-26), on the built page: paste, watch it
 * live, click a mark to its claim, retry a failed check, and an unknown ID. The API is answered from
 * `fixtures.ts` with `page.route`, so no server or LLM runs.
 *
 * Each claim shows twice (its margin note and its card), so a claim is always looked for inside the
 * claim list or the article, never page wide.
 */

import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";
import {
  ARTICLE_ID,
  BODY,
  DONE,
  DONE_CLAIMS,
  FAILED,
  FAILED_ID,
  happyStream,
  MAX_ARTICLE_CHARS,
  REPORT,
  resource,
  sseBody,
  submitted,
  UNKNOWN_ID,
} from "./fixtures.ts";

function fulfilJson(route: Route, status: number, body: unknown) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

function fulfilStream(route: Route, body: string) {
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: { "cache-control": "no-cache" },
    body,
  });
}

/** The happy path's API: health, submit, the stream, and the settling read once it ends. */
async function answerHappyPath(page: Page) {
  await page.route("**/health", (route) =>
    fulfilJson(route, 200, { status: "ok", max_article_chars: MAX_ARTICLE_CHARS }),
  );
  await page.route("**/articles", (route) =>
    route.request().method() === "POST"
      ? fulfilJson(route, 202, submitted(resource("queued"), true))
      : route.fallback(),
  );
  // Before the stream runs the article is queued, so a direct visit streams too and its verdicts arrive
  // live; after it, the settling read finds it done.
  let streamed = false;
  await page.route(`**/articles/${ARTICLE_ID}/events`, (route) => {
    streamed = true;
    return fulfilStream(route, sseBody(happyStream()));
  });
  await page.route(`**/articles/${ARTICLE_ID}`, (route) =>
    fulfilJson(route, 200, streamed ? DONE : resource("queued")),
  );
}

function claimList(page: Page) {
  return page.getByRole("region", { name: /^Claims \(/ });
}

/** The rubber stamp: its words are lower case in the DOM, upper case on screen. */
function stamp(page: Page) {
  return page.locator("main header p[data-status]");
}

function proof(page: Page) {
  return page.getByRole("region", { name: "The article" });
}

const placed = DONE_CLAIMS.filter((c) => c.span_start !== null);
const unplaced = DONE_CLAIMS.find((c) => c.span_start === null);
/** The finished fixture has refuted claims, so its stamp names the errors found. */
const DONE_STAMP = `${DONE_CLAIMS.filter((c) => c.verdict === "refuted").length} errors found`;

test("paste an article, watch it get checked live, and read the result", async ({ page }) => {
  await answerHappyPath(page);
  await page.goto("/");
  await page.getByLabel("Article text").fill(BODY);
  await page.getByRole("button", { name: "Check this article" }).click();
  await expect(page).toHaveURL(`/check/${ARTICLE_ID}`);

  await expect(stamp(page)).toHaveText(DONE_STAMP);
  await expect(stamp(page)).toHaveCSS("text-transform", "uppercase");
  await expect(page.getByRole("region", { name: "Summary" })).toContainText(REPORT.summary);
  await expect(proof(page).locator(".mark")).toHaveCount(placed.length);
  for (const claim of placed) {
    await expect(proof(page).locator(`#mark-${claim.id}`)).toHaveAttribute("data-state", claim.verdict ?? "");
  }
  await expect(page.getByRole("region", { name: "Claims not marked in the text" })).toContainText(unplaced?.text ?? "");
  // A finished check opens its claim list on the refuted claims; All lists every one.
  const refuted = DONE_CLAIMS.filter((c) => c.verdict === "refuted");
  await expect(claimList(page).locator("article")).toHaveCount(refuted.length);
  await page.getByRole("button", { name: `All ${DONE_CLAIMS.length}` }).click();
  await expect(claimList(page).locator("article")).toHaveCount(DONE_CLAIMS.length);
  await expect(page).toHaveTitle("Checked · factcheck");
});

test("click a mark to focus its claim card, then open its votes", async ({ page }) => {
  await answerHappyPath(page);
  await page.goto(`/check/${ARTICLE_ID}`);
  const claim = placed[2];
  if (claim === undefined) throw new Error("fixture");
  await expect(stamp(page)).toHaveText(DONE_STAMP);
  await proof(page).locator(`#mark-${claim.id}`).click();

  const card = claimList(page).locator(`#claim-${claim.id}`);
  await expect(card).toBeFocused();
  await expect(card).toHaveAttribute("data-selected", "true");
  const outline = await card.evaluate((el) => {
    const style = getComputedStyle(el);
    return { style: style.outlineStyle, width: Number.parseFloat(style.outlineWidth) };
  });
  expect(outline.style).toBe("solid");
  expect(outline.width).toBeGreaterThanOrEqual(3);

  await card.getByText("Show the 3 votes").click();
  await expect(card.getByText("Vote 1: refuted, self confidence 0.80")).toBeVisible();
  await expect(card.getByText("gpt-5.5-mini · verify@v3").first()).toBeVisible();
});

test("a failed check shows its error and partial marks, and Try again runs it to done", async ({ page }) => {
  let reads = 0;
  await page.route(`**/articles/${FAILED_ID}`, (route) => {
    reads += 1;
    return fulfilJson(route, 200, reads === 1 ? FAILED : { ...DONE, id: FAILED_ID });
  });
  await page.route(`**/articles/${FAILED_ID}/retry`, (route) =>
    fulfilJson(route, 202, resource("queued", { id: FAILED_ID })),
  );
  await page.route(`**/articles/${FAILED_ID}/events`, (route) => fulfilStream(route, sseBody(happyStream(FAILED_ID))));

  await page.goto(`/check/${FAILED_ID}`);
  await expect(stamp(page)).toHaveText("could not finish");
  await expect(page.getByRole("heading", { name: "LLMTimeout" })).toBeVisible();
  await expect(proof(page).locator(".mark-supported")).toHaveCount(2);

  await page.getByRole("button", { name: "Try again" }).click();
  await expect(stamp(page)).toHaveText(DONE_STAMP);
  await expect(page.getByRole("heading", { name: "LLMTimeout" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Summary" })).toBeVisible();
});

test("an unknown ID shows the not found view", async ({ page }) => {
  await page.route(`**/articles/${UNKNOWN_ID}`, (route) => fulfilJson(route, 404, { detail: "no article" }));
  await page.goto(`/check/${UNKNOWN_ID}`);
  await expect(page.getByRole("heading", { level: 1, name: "No fact check with that ID." })).toBeVisible();
  await expect(page.getByRole("main").getByRole("link", { name: "Check an article" })).toHaveAttribute("href", "/");
  await expect(page).toHaveTitle("Not found · factcheck");
});

test("the finished page passes axe in both themes and never scrolls sideways at 360px", async ({ browser }) => {
  for (const colorScheme of ["light", "dark"] as const) {
    const context = await browser.newContext({ colorScheme });
    const page = await context.newPage();
    await answerHappyPath(page);
    await page.goto(`/check/${ARTICLE_ID}`);
    await expect(stamp(page)).toHaveText(DONE_STAMP);
    const results = await new AxeBuilder({ page }).analyze();
    const summary = results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
    expect(summary, colorScheme).toEqual([]);
    await context.close();
  }

  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  await answerHappyPath(page);
  await page.goto(`/check/${ARTICLE_ID}`);
  await expect(stamp(page)).toHaveText(DONE_STAMP);
  const [scrollWidth, clientWidth] = await page.evaluate(() => [
    document.documentElement.scrollWidth,
    document.documentElement.clientWidth,
  ]);
  expect(scrollWidth).toBeLessThanOrEqual(clientWidth);
  await page.close();
});

test("nothing animates on the finished page under reduced motion", async ({ browser }) => {
  const page = await browser.newPage({ reducedMotion: "reduce" });
  await answerHappyPath(page);
  await page.goto(`/check/${ARTICLE_ID}`);
  await expect(stamp(page)).toHaveText(DONE_STAMP);
  await expect(proof(page).locator(".mark[data-animate-in]").first()).toBeAttached(); // the live marks
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  await page.close();
});
