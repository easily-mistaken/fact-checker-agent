import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ARTICLE_ID, BODY, MAX_ARTICLE_CHARS, resource, submitted } from "../../e2e/fixtures";
import { articleTitle } from "../lib/title";
import { FakeEventSource } from "../test/fakeEventSource";
import { json, mockFetch, pending } from "../test/fetchMock";
import { axeViolations, renderAt } from "../test/pages";
import { EXAMPLES } from "./examples";
import { SAMPLE_BODY } from "./sample";

/** The heading a check of the sample shows: its name, read from its text. */
const SAMPLE_NAME = articleTitle(SAMPLE_BODY) ?? "";

const HEALTHY = { "GET /health": json(200, { status: "ok", max_article_chars: MAX_ARTICLE_CHARS }) };

beforeEach(() => {
  FakeEventSource.reset();
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function paste(text: string) {
  const box = await screen.findByLabelText("Article text");
  await userEvent.click(box);
  await userEvent.paste(text);
  return box;
}

describe("example articles", () => {
  it("fills the paste box with an example and moves focus to it, ready to check", async () => {
    const fetch = mockFetch(HEALTHY);
    renderAt("/");
    const examples = await screen.findByRole("region", { name: "Or try an example" });
    expect(
      within(examples)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(EXAMPLES.map((e) => e.title));
    const everest = EXAMPLES[2];
    const button = within(examples).getByRole("button", { name: everest?.title });
    expect(button).toHaveAccessibleDescription(everest?.teaser ?? "");
    await userEvent.click(button);
    const box = screen.getByLabelText("Article text");
    expect(box).toHaveValue(everest?.body);
    expect(box).toHaveFocus();
    expect(fetch.count("POST", "/articles")).toBe(0); // filling never submits: Check this article does
    expect(await axeViolations(document.body)).toEqual([]);
  });
});

describe("the home page sample", () => {
  it("shows a claim the checker caught wrong and one it couldn't settle, beside two that hold up", async () => {
    mockFetch(HEALTHY);
    renderAt("/");
    const sample = await screen.findByRole("region", { name: "A proof, marked up" });
    const states = [...sample.querySelectorAll(".mark")].map((m) => m.getAttribute("data-state"));
    expect(states).toEqual(["supported", "supported", "refuted", "unverifiable"]);
    expect(within(sample).getByText(/Minutes put the final cost at £14 million/)).toBeVisible();
  });
});

describe("the home page (AC-5)", () => {
  it("shows the headline, the intro, the paste box, then the sample, and no CLI card", async () => {
    mockFetch(HEALTHY);
    const { container } = renderAt("/");
    expect(screen.getByRole("heading", { level: 1, name: "Every claim, marked on the page." })).toBeInTheDocument();
    await screen.findByLabelText("Article text");
    const order = [...container.querySelectorAll("h1, textarea, #home-sample")].map((el) => el.tagName);
    expect(order).toEqual(["H1", "TEXTAREA", "H2"]);
    expect(screen.queryByText("Run it today")).not.toBeInTheDocument();
    expect(screen.queryByText(/next release/)).not.toBeInTheDocument();
    expect(document.title).toBe("factcheck");
  });

  it("shows Getting ready… and no paste box until /health answers, then uses its limit", async () => {
    const fetch = mockFetch({ "GET /health": { status: 200, body: { status: "ok", max_article_chars: 1234 } } });
    renderAt("/");
    expect(screen.getByText("Getting ready…")).toBeInTheDocument();
    expect(screen.queryByLabelText("Article text")).not.toBeInTheDocument();
    expect(await screen.findByText("0 / 1,234 characters")).toBeInTheDocument();
    expect(fetch.count("GET", "/health")).toBe(1);
  });

  it.each([
    [json(503, { detail: "database unavailable" }), "The server's database is down."],
    ["network" as const, "Couldn't reach the server."],
    [json(500, { detail: "internal error" }), "Couldn't reach the server."],
  ])("says what went wrong with /health and tries again on request", async (answer, words) => {
    const fetch = mockFetch({ "GET /health": (n) => (n === 1 ? answer : HEALTHY["GET /health"]) });
    renderAt("/");
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(screen.queryByLabelText("Article text")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("Article text")).toBeInTheDocument();
    expect(fetch.count("GET", "/health")).toBe(2);
  });
});

describe("submitting (AC-6, AC-7)", () => {
  it("sends the text as typed, shows Sending…, and lands on /check/<id>", async () => {
    let answer: (value: Response) => void = () => undefined;
    const fetch = mockFetch({
      ...HEALTHY,
      "POST /articles": () =>
        new Promise<never>((resolve) => {
          answer = resolve as unknown as (value: Response) => void;
        }),
      [`GET /articles/${ARTICLE_ID}`]: pending(),
    });
    renderAt("/");
    await paste("  Some article text.  ");
    await userEvent.click(screen.getByRole("button", { name: "Check this article" }));
    const sending = screen.getByRole("button", { name: "Sending…" });
    expect(sending).toBeDisabled();
    await userEvent.click(sending);
    expect(fetch.count("POST", "/articles")).toBe(1);
    expect(fetch.calls.find((c) => c.method === "POST")?.body).toBe(JSON.stringify({ body: "  Some article text.  " }));
    answer(new Response(JSON.stringify(submitted(resource("queued"), true)), { status: 202 }));
    expect(await screen.findByRole("heading", { level: 1, name: SAMPLE_NAME })).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/check/${ARTICLE_ID}`);
    expect(fetch.count("GET", `/articles/${ARTICLE_ID}`)).toBe(0); // started from the submit response
  });

  it.each([
    [json(413, { detail: "request body too large" }), "request body too large"],
    [json(422, { detail: "the article is empty" }), "the article is empty"],
    [json(422, { detail: [{ loc: ["body", "body"], msg: "Field required" }] }), "The server refused the article."],
    [json(503, { detail: "database unavailable" }), "database unavailable"],
    ["network" as const, "Couldn't reach the server."],
  ])("keeps the text and says why when the submit fails", async (answer, words) => {
    mockFetch({ ...HEALTHY, "POST /articles": answer });
    renderAt("/");
    const box = await paste(BODY.slice(0, 80));
    await userEvent.click(screen.getByRole("button", { name: "Check this article" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(box).toHaveValue(BODY.slice(0, 80));
    expect(screen.getByRole("button", { name: "Check this article" })).toBeEnabled();
    expect(window.location.pathname).toBe("/");
  });
});

describe("axe on the home page (AC-24)", () => {
  it("finds nothing while getting ready", async () => {
    mockFetch({ "GET /health": pending() });
    const { container } = renderAt("/");
    expect(await axeViolations(container)).toEqual([]);
  });

  it("finds nothing when ready, over the limit, or after a submit error", async () => {
    mockFetch({
      "GET /health": json(200, { status: "ok", max_article_chars: 20 }),
      "POST /articles": json(422, { detail: "the article is empty" }),
    });
    const { container } = renderAt("/");
    await screen.findByLabelText("Article text");
    expect(await axeViolations(container)).toEqual([]);
    await paste("x".repeat(25));
    expect(screen.getByText(/over the limit/)).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
    await userEvent.clear(screen.getByLabelText("Article text"));
    await paste("short");
    await userEvent.click(screen.getByRole("button", { name: "Check this article" }));
    await screen.findByRole("alert");
    expect(await axeViolations(container)).toEqual([]);
  });

  it("finds nothing when /health fails", async () => {
    mockFetch({ "GET /health": "network" });
    const { container } = renderAt("/");
    const alert = await screen.findByRole("alert");
    expect(within(container).getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(alert).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });
});
