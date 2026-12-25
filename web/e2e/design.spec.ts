/**
 * The browser smoke test (spec 0013, AC-18; also AC-9, AC-10, AC-11): what jsdom cannot prove.
 */

import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

async function paper(page: Page): Promise<string> {
  return page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--paper").trim());
}

test("axe finds nothing in either theme, and the theme follows the system", async ({ browser }) => {
  const values: string[] = [];
  for (const colorScheme of ["light", "dark"] as const) {
    const context = await browser.newContext({ colorScheme }); // axe needs a page from its own context
    const page = await context.newPage();
    await page.goto("/design");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    const summary = results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
    expect(summary, colorScheme).toEqual([]);
    values.push(await paper(page));
    await context.close();
  }
  expect(values[0]).not.toBe(values[1]);
});

test("the theme toggle overrides the system both ways and survives a reload", async ({ browser }) => {
  for (const [colorScheme, other] of [
    ["light", "dark"],
    ["dark", "light"],
  ] as const) {
    const context = await browser.newContext({ colorScheme });
    const page = await context.newPage();
    await page.goto("/design");
    const system = await paper(page);
    await page.getByRole("button", { name: `Switch to ${other} theme` }).click();
    const chosen = await paper(page);
    expect(chosen, colorScheme).not.toBe(system);
    await page.reload();
    await expect(page.getByRole("button", { name: `Switch to ${colorScheme} theme` })).toBeVisible();
    expect(await paper(page), `${colorScheme} after reload`).toBe(chosen);
    const results = await new AxeBuilder({ page }).analyze();
    expect(
      results.violations.map((v) => v.id),
      `${other} chosen`,
    ).toEqual([]);
    await context.close();
  }
});

test("nothing animates with reduced motion", async ({ browser }) => {
  const page = await browser.newPage({ reducedMotion: "reduce" });
  await page.goto("/design");
  await expect(page.locator(".pencil-loop").first()).toBeAttached();
  await expect(page.locator(".mark[data-animate-in]").first()).toBeAttached();
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  await page.close();
});

test("marks draw in and the status line loops when motion is allowed", async ({ browser }) => {
  const page = await browser.newPage({ reducedMotion: "no-preference" });
  await page.goto("/design");
  expect(await page.evaluate(() => document.getAnimations().length)).toBeGreaterThan(0);
  await page.close();
});

test("nothing scrolls sideways at 360px wide", async ({ browser }) => {
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  await page.goto("/design");
  const [scrollWidth, clientWidth] = await page.evaluate(() => [
    document.documentElement.scrollWidth,
    document.documentElement.clientWidth,
  ]);
  expect(scrollWidth).toBeLessThanOrEqual(clientWidth);
  await page.close();
});

test("margin notes sit beside their paragraph from 1024px and under it below", async ({ browser }) => {
  for (const [width, beside] of [
    [1280, true],
    [800, false],
  ] as const) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    await page.goto("/design");
    const text = await page.locator("#proof-layout .proof-text").first().boundingBox();
    const notes = await page.locator("#proof-layout .proof-notes").first().boundingBox();
    expect(text).not.toBeNull();
    expect(notes).not.toBeNull();
    if (text !== null && notes !== null) {
      expect(notes.x > text.x + text.width, `${width}px`).toBe(beside);
      expect(notes.y >= text.y + text.height, `${width}px`).toBe(!beside);
    }
    await page.close();
  }
});

test("a focused button shows a solid outline at least 3px wide", async ({ page }) => {
  await page.goto("/design");
  const button = page.getByRole("button", { name: "Replay the marks" });
  await button.scrollIntoViewIfNeeded();
  await button.focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  await expect(button).toBeFocused();
  const outline = await button.evaluate((el) => {
    const style = getComputedStyle(el);
    return { style: style.outlineStyle, width: Number.parseFloat(style.outlineWidth), offset: style.outlineOffset };
  });
  expect(outline.style).toBe("solid");
  expect(outline.width).toBeGreaterThanOrEqual(3);
  expect(outline.offset).toBe("4px");
});

test("a button's ring is stamp blue the moment it takes focus, and nothing on it animates under reduced motion", async ({
  browser,
}) => {
  // AC-8 (the ring is --stamp-ink) and AC-10 (nothing animates with reduced motion). The secondary button
  // is the one that matters: its text is --ink, so a ring colour transition would start from ink.
  for (const reducedMotion of ["no-preference", "reduce"] as const) {
    const page = await browser.newPage({ reducedMotion });
    await page.goto("/design");
    const button = page.getByRole("button", { name: "Try the sample" });
    await button.scrollIntoViewIfNeeded();
    await page.getByRole("button", { name: "Check this article" }).first().focus();
    await page.keyboard.press("Tab");
    await expect(button).toBeFocused();
    const focused = await button.evaluate((el) => {
      const probe = document.createElement("span");
      probe.style.color = "var(--stamp-ink)";
      document.body.append(probe);
      const stampInk = getComputedStyle(probe).color;
      probe.remove();
      return { ring: getComputedStyle(el).outlineColor, stampInk, running: el.getAnimations().length };
    });
    expect(focused.ring, reducedMotion).toBe(focused.stampInk);
    expect(focused.running, reducedMotion).toBe(0);
    if (reducedMotion === "reduce") {
      await button.hover();
      expect(await button.evaluate((el) => el.getAnimations().length), "hover under reduced motion").toBe(0);
    }
    await page.close();
  }
});

test("every focusable element shows the same 3px ring, 4px out, textareas included", async ({ page }) => {
  // AC-8 says every focusable element; this walks the whole tab order, so no element type can opt out.
  await page.goto("/design");
  const offenders: string[] = [];
  let visited = 0;
  for (let i = 0; i < 200; i++) {
    await page.keyboard.press("Tab");
    const ring = await page.evaluate(() => {
      const el = document.activeElement;
      if (el === null || el === document.body) {
        return null;
      }
      const s = getComputedStyle(el);
      return {
        what: `${el.tagName.toLowerCase()} "${(el.textContent ?? "").trim().slice(0, 30)}"`,
        style: s.outlineStyle,
        width: Number.parseFloat(s.outlineWidth),
        offset: s.outlineOffset,
      };
    });
    if (ring === null) {
      break;
    }
    visited++;
    if (ring.style !== "solid" || ring.width < 3 || ring.offset !== "4px") {
      offenders.push(`${ring.what}: ${ring.style} ${ring.width}px offset ${ring.offset}`);
    }
  }
  expect(visited).toBeGreaterThan(30);
  expect(offenders).toEqual([]);
});

test("a mark set to wrap follows both lines", async ({ page }) => {
  await page.goto("/design");
  const rects = await page.locator("[data-testid=wrapping-mark] .mark").evaluate((el) => el.getClientRects().length);
  expect(rects).toBeGreaterThanOrEqual(2);
});
