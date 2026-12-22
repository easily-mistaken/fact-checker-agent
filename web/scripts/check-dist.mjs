// The built page loads nothing from another host (spec 0013, AC-13).
// Fails if any file in dist names the Google Fonts hosts, or if any src=, href=, url(, @import, or fetch(
// reference points at an http:// or https:// URL. A namespace or documentation string such as
// http://www.w3.org/2000/svg is not a reference, so it passes.
// Usage: node scripts/check-dist.mjs [dist directory]

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

const root = process.argv[2] ?? "dist";
const TEXT = /\.(html|js|mjs|css|json|svg|txt|map|webmanifest)$/i;
const FONT_HOSTS = /fonts\.(googleapis|gstatic)\.com/i;
// A reference construct followed directly (after optional quotes and spaces) by an absolute http(s) URL.
const REFERENCES = [
  /\bsrc\s*=\s*["'`]?\s*https?:\/\//gi,
  /\bhref\s*=\s*["'`]?\s*https?:\/\//gi,
  /\burl\(\s*["'`]?\s*https?:\/\//g, // lowercase only: CSS url(), not the JavaScript URL constructor
  /@import\s+(?:url\(\s*)?["'`]?\s*https?:\/\//gi,
  /\bfetch\(\s*["'`]\s*https?:\/\//gi,
];

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

let all;
try {
  all = files(root);
} catch {
  console.error(`check-dist: no ${root} directory; run pnpm build first`);
  process.exit(2);
}

const problems = [];
for (const path of all) {
  if (!TEXT.test(path)) {
    continue;
  }
  const text = readFileSync(path, "utf8");
  const where = relative(process.cwd(), path);
  if (FONT_HOSTS.test(text)) {
    problems.push(`${where}: names a Google Fonts host`);
  }
  for (const pattern of REFERENCES) {
    for (const match of text.matchAll(pattern)) {
      const at = match.index ?? 0;
      problems.push(`${where}: ${text.slice(at, at + 80).replace(/\s+/g, " ")}`);
    }
  }
}

if (problems.length > 0) {
  console.error(`check-dist: ${problems.length} reference(s) to another host:\n  ${problems.join("\n  ")}`);
  process.exit(1);
}
console.log(`check-dist: ${all.length} files in ${root}, none load from another host`);
