import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { EXAMPLES } from "./examples";

describe("example articles", () => {
  it("copy their seeded eval articles word for word, so a checked example keeps its article ID", () => {
    for (const example of EXAMPLES) {
      const file = join(__dirname, "../../../evals/datasets/seeded", example.id, "article.md");
      expect(example.body).toBe(readFileSync(file, "utf8").trim());
    }
  });

  it("have unique ids and titles", () => {
    expect(new Set(EXAMPLES.map((e) => e.id)).size).toBe(EXAMPLES.length);
    expect(new Set(EXAMPLES.map((e) => e.title)).size).toBe(EXAMPLES.length);
  });
});
