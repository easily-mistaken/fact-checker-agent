import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

// covers: AC-13. The dist host check runs as its own script in CI, so drive it as a process on a fake dist.

const SCRIPT = resolve(import.meta.dirname, "../scripts/check-dist.mjs");
const HTTPS = ["https", "://"].join("");
const HTTP = ["http", "://"].join("");

let dist: string;

beforeEach(() => {
  dist = mkdtempSync(join(tmpdir(), "check-dist-"));
  write("index.html", '<!doctype html><script type="module" src="/assets/index.js"></script>');
  write("assets/index.js", "export {};");
});

afterEach(() => {
  rmSync(dist, { recursive: true, force: true });
});

function write(path: string, text: string): void {
  const full = join(dist, path);
  mkdirSync(dirname(full), { recursive: true });
  writeFileSync(full, text);
}

function check(dir = dist) {
  const run = spawnSync(process.execPath, [SCRIPT, dir], { encoding: "utf8" });
  return { code: run.status, out: run.stdout + run.stderr };
}

describe("check-dist", () => {
  it("passes a build that loads only from its own host", () => {
    const { code, out } = check();
    expect(code).toBe(0);
    expect(out).toContain("none load from another host");
  });

  it.each([
    ["a Google Fonts stylesheet", "index.html", `<link href="${HTTPS}fonts.googleapis.com/css2?family=Kalam">`],
    ["a Google Fonts file host", "assets/index.css", "/* fonts.gstatic.com */"],
    ["a script from another host", "index.html", `<script src="${HTTPS}cdn.example.com/x.js"></script>`],
    ["a link to another host, unquoted", "index.html", `<link href=${HTTP}cdn.example.com/x.css>`],
    ["a CSS url() to another host", "assets/index.css", `body { background: url("${HTTPS}cdn.example.com/a.png"); }`],
    ["a CSS @import from another host", "assets/index.css", `@import "${HTTPS}cdn.example.com/a.css";`],
    ["a fetch to another host", "assets/index.js", `fetch('${HTTPS}api.example.com/x')`],
    ["a reference inside an SVG", "assets/logo.svg", `<svg><image href="${HTTPS}cdn.example.com/a.png"/></svg>`],
  ])("fails on %s", (_name, path, text) => {
    write(path, text);
    const { code, out } = check();
    expect(code).toBe(1);
    expect(out).toContain(path);
  });

  it.each([
    ["an SVG namespace", "assets/logo.svg", `<svg xmlns="${HTTP}www.w3.org/2000/svg"></svg>`],
    ["the JavaScript URL constructor", "assets/index.js", `new URL("${HTTPS}example.com/docs")`],
    ["a plain string naming a URL", "assets/index.js", `const docs = "${HTTPS}example.com";`],
    ["a binary file, which is never scanned", "assets/font.woff2", `href="${HTTPS}cdn.example.com"`],
  ])("passes %s", (_name, path, text) => {
    write(path, text);
    expect(check().code).toBe(0);
  });

  it("reports every offending reference, not just the first", () => {
    write("assets/a.css", `@import "${HTTPS}a.example.com/x.css";`);
    write("assets/b.js", `fetch("${HTTPS}b.example.com/y")`);
    const { code, out } = check();
    expect(code).toBe(1);
    expect(out).toContain("2 reference(s)");
  });

  it("exits 2 when there is no dist to check", () => {
    const { code, out } = check(join(dist, "missing"));
    expect(code).toBe(2);
    expect(out).toContain("run pnpm build first");
  });
});
