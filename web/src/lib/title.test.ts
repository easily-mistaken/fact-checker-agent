import { describe, expect, it } from "vitest";
import { articleTitle } from "./title";

describe("articleTitle", () => {
  it("uses a Markdown heading on the first line", () => {
    expect(articleTitle("# The Harbour Point census\n\nHarbour Point sits…")).toBe("The Harbour Point census");
    expect(articleTitle("## Closing hashes ##\nBody.")).toBe("Closing hashes");
  });

  it("uses a short first line on its own as a title line", () => {
    expect(articleTitle("Apollo 11 at fifty\n\nApollo 11 was the first crewed mission.")).toBe("Apollo 11 at fifty");
  });

  it("uses a short opening sentence without its full stop", () => {
    expect(articleTitle("Mount Everest is the highest mountain. It lies in Nepal.")).toBe(
      "Mount Everest is the highest mountain",
    );
  });

  it("cuts a long opening sentence at a word, never ending on a joining word", () => {
    const body =
      "Marie Curie was a Polish and naturalised French physicist and chemist who conducted pioneering research on radioactivity. She was born in Warsaw.";
    expect(articleTitle(body)).toBe("Marie Curie was a Polish and naturalised French physicist…");
    expect(articleTitle("Word ".repeat(30))?.endsWith("…")).toBe(true);
  });

  it("does not take a first line that runs on into its paragraph as a title", () => {
    expect(articleTitle("The town has grown\nslowly since 1990. More here.")).toBe(
      "The town has grown slowly since 1990",
    );
  });

  it("has no title for an empty body", () => {
    expect(articleTitle("")).toBeNull();
    expect(articleTitle("  \n\n ")).toBeNull();
  });
});
