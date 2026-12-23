# 0013. Design system and UI foundation: the editor's proof

**Date**: 2026-12-22
**Status**: Accepted

## Summary

This spec sets up the frontend and its visual language. The look is "the editor's proof": the article stays in clean print, and the fact checker's marks (a green highlighter, a red strike, a wavy pencil line, margin notes, tally strokes, stamps) are drawn by hand over it. The frontend is a React app in `web/`, built to static files that `factcheck serve` hands out from the same address as the API, so there is still one command and no CORS (cross origin rules). This feature ships the tokens (colours, type, spacing), `design.md`, the base components the results page needs, and a `/design` page that shows every component in every state; the results page itself is feature 16.

## Requirements

**User stories**:
- As the engineer (not a designer), I want the look written down once, as tokens and rules, so that every page I build later matches without design guesswork.
- As a reader, I want each verdict to show on the article itself by shape, colour, and a margin sign, so that I can scan what holds up without losing the text.
- As a keyboard or screen reader user, I want every control and mark to be reachable and named, so that the demo works without a mouse or sight.

**Acceptance criteria** (the contract):
- **AC-1**: `design.md` at the repo root records the design system: the two themes' colour tokens (paper and chalkboard) with their contrast ratios, the three type voices and the type scale, the spacing scale, radii and stroke weights, motion rules, the mark grammar (AC-4), the component inventory with every state (AC-7), and the accessibility rules (AC-8). Token values are defined once, in `web/src/styles/tokens.css`; a Vitest test parses the token table in `design.md` and `tokens.css` and fails when a token is missing from either or their values differ.
- **AC-2**: Every colour pair in `design.md`'s contrast table meets WCAG in both themes, and a Vitest test computes each ratio from the token values and fails below the limit. The table holds exactly these pairs: `--ink`, `--graphite`, `--supported`, `--refuted`, and `--stamp-ink` on `--paper` and on `--paper-raised` (4.5:1, they set text); `--ink` on `--supported-fill` (4.5:1, the highlighted article text); `--border` on `--paper` and `--paper-raised` (3:1, control borders and hand drawn shapes); `--stamp-ink` on `--paper` (3:1, the focus ring). Labels and signs never sit on a fill, and `--rule` (decorative hairlines only, under 3:1) never draws a control border, a mark, or a shape that carries meaning.
- **AC-3**: The theme follows the operating system (`prefers-color-scheme`): paper by default, chalkboard when dark is asked for, with no toggle. Components read colours only through tokens: a test fails if any file under `web/src/components/` contains a hex, `rgb(`, or `hsl(` colour literal.
- **AC-4**: `VerdictMark` wraps a claim's span text and marks it by state, in plain CSS: `supported` a highlighter band, `refuted` a red strike through, `unverifiable` a wavy graphite underline, `pending` a dotted pencil underline, `failed` a dashed graphite box. The text stays real text (selectable, wraps across lines with the mark following each line), and each mark carries a visually hidden label (for example "supported claim 2") so the verdict never depends on colour. With an `href`, it renders as an in page link (`<a href="#claim-<id>">`) and is focusable; without one it is a `<span>`. A claim whose `status` is `verified` but whose `verdict` is null is shown as `failed`.
- **AC-5**: Hand drawn shapes (card and box borders, margin signs ✓ ✗ ?, tally strokes, connector lines, stamp borders) come from `RoughShape`, which runs the Rough.js generator with a seed from a stable key and turns its output into React `<path>` elements with `generator.toPaths()`. The seed is the FNV-1a 32 bit hash of the key, masked to 31 bits, with 0 mapped to 1 (Rough.js treats 0 as random). Each shape is drawn once at a fixed `viewBox` and stretched with `preserveAspectRatio="none"` and `vector-effect="non-scaling-stroke"`, so resizing never redraws it. Strokes use `currentColor` or `var(--…)`, never a colour literal. The same key and shape give identical path data on every render (a test renders twice and compares). Shapes are decorative: `aria-hidden="true"`, with the meaning carried by text nearby.
- **AC-6**: `VoteTally` takes the claim's votes (each with `sampleIdx`, `status`, `verdict`) and draws one stroke per vote, sorted by `sampleIdx`: an `ok` vote in its verdict's colour, a `failed` vote as a dashed graphite stroke. The strokes are bold ink when `agreement` is 1.0 and lighter pencil otherwise, as an extra cue only. Its accessible name always states the count in words, with N = votes with the claim's verdict, K = all votes, F = failed votes:
  - verdict set: "N of K votes say <verdict>", plus ", F failed" when F > 0, plus ", no majority" when N is not more than half of the ok votes (a split that tallied unverifiable);
  - verdict null and every vote failed: "all K votes failed";
  - votes null (a pending claim): no strokes and the name "votes not in yet".
- **AC-7**: The base components exist, each with every listed state, typed props, and no data fetching:
  - `Button` (primary, secondary, disabled, focused);
  - `PasteBox` (label, textarea, live character count against a `maxChars` prop, over the limit state that disables submit);
  - `StatusLine` (the six article statuses; "checking…" while `queued`, `extracting`, `verifying`, or `synthesising`; "claims done of total" only when both numbers are given, else "checking…" alone);
  - `VerdictLabel` (verdict word, claim number, `pending` and `failed` too);
  - `MarginNote` (sign, label, tally, the confidence word, handwritten note);
  - `ClaimCard` (the claim's `text`, label, tally, confidence word, note, a "show in the article" link);
  - `UnplacedClaimNote` (a claim with no span, or one whose every word belongs to a shorter claim);
  - `SummaryBox`;
  - `Stamp` (`CHECKED`, `PARTLY CHECKED · N CLAIMS FAILED`, `COULD NOT FINISH`; `failedClaims` defaults to 0, and nothing shows before `done` or `failed`);
  - `ProofLayout` (article paragraphs, each followed in the DOM by its margin notes, placed side by side with CSS grid).
- **AC-8**: Keyboard and focus: every interactive element is a native `<button>`, `<a href>`, or `<textarea>` with a `<label>` or accessible name; tab order is DOM order, which follows reading order (a paragraph's marks, then its margin notes, then the next paragraph); every focusable element shows a visible solid 3px `--stamp-ink` outline with a 4px offset, which meets 3:1; touch targets are at least 44px tall, inline marks excepted.
- **AC-9**: Every component state on the `/design` page has zero axe violations in the paper theme under Vitest and jsdom (the colour contrast rule is off there, since jsdom cannot compute it; AC-2 covers contrast), and zero violations in both themes in the browser smoke test (AC-18).
- **AC-10**: Motion: a mark with `animateIn` draws in (the highlight grows left to right, the strike and underline draw across, about 400ms), and `StatusLine` draws its pencil line on a loop while checking. Under `prefers-reduced-motion: reduce` nothing animates and every element shows its finished state (proven in the browser, AC-18).
- **AC-11**: `ProofLayout` puts margin notes in a column beside their paragraph at 1024px wide and above; below that, each paragraph's notes stack under it. Nothing scrolls sideways at 360px wide (proven in the browser, AC-18).
- **AC-12**: `/design` shows every component in every state from AC-7, with its own heading per component, using the Harbour Point sample article committed in `web/src/pages/sample.ts` (the body text, and claims whose span offsets are computed in code with `indexOf`, never typed by hand). The sample has eight claims: two supported, two refuted, one unverifiable, one pending, and one failed, all placed in the text, plus one claim with no span.
- **AC-13**: Fonts are self hosted through Fontsource packages (Newsreader for print, Kalam for the hand, Courier Prime for the record). The built `web/dist` loads nothing from another host: a build check fails if any file in `dist` names `fonts.googleapis.com` or `fonts.gstatic.com`, or if any `src=`, `href=`, `url(`, `@import`, or `fetch(` reference points at an `http://` or `https://` URL. Namespace and documentation strings (such as `http://www.w3.org/2000/svg`) are not references and are allowed.
- **AC-14**: `factcheck serve` serves the built frontend from `settings.api.web_dir` (`FACTCHECK_API__WEB_DIR`, default `web/dist`, resolved against the working directory once at startup), through `api/web.py`, which `create_app` wires from its `settings`:
  - a file under `web_dir/assets/` is served with its content type and `Cache-Control: public, max-age=31536000, immutable`; a missing file there is 404 JSON, never the page;
  - any other `GET` or `HEAD` (the fallback route declares both methods) whose path matches no API route returns `index.html` with `Cache-Control: no-cache` and `Content-Security-Policy: default-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'`; so `/design` loads directly;
  - the fallback returns 404 JSON instead of the page for any path under `/articles`, `/health`, or `/assets`, and for any request whose `Accept` header prefers `application/json`; so an unknown API path keeps spec 0010's JSON errors;
  - a non `GET` method on a frontend path returns 405 with `Allow: GET, HEAD`;
  - every API route (`/articles…`, `/health`, `/docs`, `/redoc`, `/openapi.json`) behaves exactly as in spec 0010; the CSP is sent with `index.html` only, never with `/docs`;
  - a path that tries to leave `web_dir` (tested with a raw `%2e%2e` path, since `httpx` cleans up a plain `../`) returns 404 and never a file outside it;
  - when the directory or its `index.html` is missing at startup, the API still starts and works, one `api.web_missing` warning is logged with the path, and `GET /` returns 404 `{"detail": "frontend not built: run pnpm --dir web build"}`;
  - the request log labels these requests `route="static"` (an asset) or `route="spa"` (the page): `route_of` in `api/logs.py` learns the two labels, and spec 0010's log test gains both cases.
- **AC-15**: Tooling: Node 24 LTS pinned (`web/.nvmrc` and `engines`), pnpm pinned through `packageManager`, TypeScript `strict` with `noUncheckedIndexedAccess`, Biome for lint and format, Vitest for tests, Playwright (Chromium only) for the smoke test; `pnpm build` runs `tsc -b` before `vite build`. Pre-commit runs Biome and `tsc --noEmit` only when a file under `web/` changes (`files: ^web/`), so a Python only commit never needs Node; when `web/node_modules` is missing the hook fails with "run pnpm --dir web install". CI gets a separate web job (it does not need Postgres and the Python job does not need it) that runs `pnpm install --frozen-lockfile`, `biome ci`, `tsc --noEmit`, `vitest run`, `pnpm build`, the AC-13 check, and the AC-18 smoke test. The Python suite (`uv run pytest`) needs no Node and stays green without a build.
- **AC-16**: The Docker image builds the frontend in a Node 24 stage (pnpm through Corepack, the lockfile installed with `--frozen-lockfile`) and copies only `web/dist` into the Python image at `/app/web/dist`, owned by the `app` user; there is no Node at runtime. `.dockerignore` excludes `web/node_modules` and `web/dist`. The image sets `FACTCHECK_API__HOST=0.0.0.0` (needed inside a container), `EXPOSE 8000`, and `CMD ["factcheck", "serve"]`, and the docs say to run it with `-p 127.0.0.1:8000:8000`, so only your machine can reach it.
- **AC-17**: In development, `pnpm --dir web dev` runs Vite with a proxy for `/articles` and `/health` to `http://127.0.0.1:8000`, so the frontend talks to a running `factcheck serve` with no CORS.
- **AC-18**: One Playwright smoke test opens the built `/design` page in headless Chromium and checks: axe finds nothing with `colorScheme` set to light and to dark, and the computed `--paper` differs between them; with `reducedMotion: "reduce"`, `document.getAnimations()` is empty; at a 360px wide viewport the page does not scroll sideways (`scrollWidth <= clientWidth`); a focused button shows a solid outline at least 3px wide; and a mark set to wrap has two or more client rectangles (it follows both lines).
- **AC-19**: `segmentArticle(body, claims)`, a pure function in `web/src/lib/segments.ts`, cuts the article into paragraphs (split on blank lines) and each paragraph into plain and marked pieces from each claim's `[span_start, span_end)`. A claim belongs to the paragraph where its span starts, and a span that runs past its paragraph is marked only to the paragraph's end. When spans overlap, each character goes to the shortest span that covers it (then the lower `idx`), so a claim nested in a wider one keeps its own words and the wider claim marks the rest, in one or more pieces: "born in Warsaw" (supported) inside "born in Warsaw in 1869" (refuted) leaves "in 1869" marked refuted. A claim's first piece carries its `mark-<id>` anchor and full label; later pieces read "continued". Whitespace at a piece's edges stays plain. A claim left with no characters of its own (the same span as a lower `idx` claim) goes to the unplaced list with the claims that have no span. Joining the pieces gives the body back exactly (a test checks this, overlaps included). (Amended 2026-12-23: the first rule, "the span that starts first keeps its mark", sent a refuted claim nested in a supported one to the unplaced list, so a wrong year or name showed no mark in the text.)

## Decision

**Chosen option**: Option 2: React, Vite, and TypeScript, with Tailwind v4 tokens, shadcn/ui parts, CSS marks, and seeded Rough.js shapes.

Build the frontend as a React and TypeScript single page app in `web/`, styled from CSS variable tokens through Tailwind v4, with accessible behaviour from copied in shadcn/ui (Radix) parts, span marks in plain CSS, and every other hand drawn shape from Rough.js seeded by a stable key; `factcheck serve` serves the build from the same origin.

**Implementation skills**: `shadcn` (`shadcn-ui/ui`, `.agents/skills/shadcn/`) · `vercel-react-best-practices` (`vercel-labs/agent-skills`, `.agents/skills/vercel-react-best-practices/`) · `react-router-declarative-mode` (`remix-run/agent-skills`, `.agents/skills/react-router-declarative-mode/`) · `vite` (`antfu/skills`, `.agents/skills/vite/`) · `vitest` (`antfu/skills`, `.agents/skills/vitest/`) · `pnpm` (`antfu/skills`, `.agents/skills/pnpm/`) · `fastapi` (`fastapi/fastapi`, `.agents/skills/fastapi/`, for the static serving and fallback in `api/`)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**: no schema change and no new stored data. The components take props shaped like the API's `ClaimOut` and `ArticleResource` (spec 0010); feature 16 maps real responses onto them.

**State transitions**: none new. `StatusLine` and `Stamp` display spec 0009's article lifecycle (`queued → extracting → verifying → synthesising → done | failed`), and `VerdictMark` displays a claim's state (`pending → verified | failed`).

**Layout and files**:

| Path | Holds |
|---|---|
| `design.md` | The written design system (AC-1) |
| `web/package.json`, `pnpm-lock.yaml`, `.nvmrc`, `biome.json`, `tsconfig.json`, `vite.config.ts`, `vitest.config.ts` | Tooling (AC-15, AC-17) |
| `web/src/styles/tokens.css` | Every token value, light and chalkboard (AC-1 to AC-3) |
| `web/src/styles/marks.css` | The mark grammar classes and their motion (AC-4, AC-10) |
| `web/src/lib/seed.ts`, `web/src/lib/verdict.ts`, `web/src/lib/segments.ts` | The seed hash; the `Verdict`, `ClaimState`, `ArticleStatus` types, labels, and tally names; `segmentArticle` (AC-19) |
| `web/e2e/design.spec.ts`, `web/playwright.config.ts` | The browser smoke test (AC-18) |
| `web/src/components/` | One file per component in AC-7, plus `RoughShape`; shadcn parts under `components/ui/` |
| `web/src/pages/DesignPage.tsx`, `web/src/pages/sample.ts` | `/design` and the Harbour Point sample (AC-12) |
| `web/src/main.tsx` | React Router (library mode): `/` (a placeholder until feature 16) and `/design` |
| `src/factcheck/config.py`, `src/factcheck/api/web.py`, `api/app.py`, `cli.py` | `ApiConfig.web_dir`, static files and fallback, wiring (AC-14) |
| `Dockerfile`, `.dockerignore`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `.env.example` | AC-15, AC-16, the new setting |

**Tokens** (the values `tokens.css` and `design.md` must hold; contrast against the theme's paper):

| Token | Paper (light) | Chalkboard (dark) | Use |
|---|---|---|---|
| `--paper` | `#F6F1E6` | `#22262D` | page background |
| `--paper-raised` | `#FBF8F1` | `#2A2F37` | cards, paste box |
| `--ink` | `#1D2230` (14:1) | `#ECE8DF` (12:1) | text |
| `--stamp-ink` | `#24315E` (11:1) | `#AFC0F0` | stamps, focus ring, links |
| `--graphite` | `#5E6470` (5.3:1) | `#B7BCC6` (7.8:1) | unverifiable, secondary text |
| `--rule` | `#CFC7B6` | `#4A505A` | decorative hairlines only (under 3:1, never a control border or a meaningful shape) |
| `--border` | `#7A7466` | `#8E95A1` | control borders and hand drawn shapes (3:1 or better) |
| `--supported` | `#2A7048` (5.3:1) | `#9BD58A` (8.8:1) | ✓ sign, supported label and tally |
| `--supported-fill` | `#CFE8B0` (ink on it 12:1) | `#3E5A33` (chalk on it 6.3:1) | highlighter band |
| `--refuted` | `#B8372A` (5.2:1) | `#F08A7A` (6.2:1) | ✗ sign, strike, refuted label and tally |
| `--refuted-fill` | `#F6D3CA` | `#5A2E2A` | reserved (the sketchy strength only) |

The dark `--stamp-ink`, `--refuted-fill`, `--paper-raised`, and `--rule` values and both `--border` values are new here; AC-2's test confirms each pair before they ship, and any that fails is darkened or lightened until it passes.

Type: print `Newsreader` (article 20px / 1.7, headings 600, h1 54px, h2 36px, body 17px); hand `Kalam` (notes 18px / 1.35, never more than two sentences, never paragraphs); record `Courier Prime` (labels 13px bold, letter spacing 0.08em, uppercase). Spacing: 4, 8, 12, 16, 24, 32, 48, 64px. Strokes: pencil 1.5px, ink 2.5px. Rough.js: roughness 1.2, bowing 1 (the balanced strength). The CSS sets `color-scheme: light dark` so form controls and scroll bars follow the theme. `tokens.css` defines the raw variables on `:root` and again inside `@media (prefers-color-scheme: dark)`, and maps them into Tailwind with `@theme inline`.

**Interfaces**:

| Interface | Kind | Key inputs | Key outputs | Key errors |
|---|---|---|---|---|
| `GET /`, `GET /design`, `GET /<any frontend path>` | HTTP | path | `index.html`, CSP header, `no-cache` | 404 JSON when the build is missing |
| `GET /assets/<file>` | HTTP | path | the file, immutable cache | 404 JSON for a missing file |
| `GET /articles/<unknown path>`, any JSON `Accept` | HTTP | path | spec 0010's 404 JSON | never the page |
| `POST /design` (any non GET on a frontend path) | HTTP | none | 405, `Allow: GET, HEAD` | none |
| `VerdictMark` | React | `state: Verdict \| "pending" \| "failed"`, `claimNumber: number`, `href?: string`, `animateIn?: boolean`, children | marked span or link | none |
| `RoughShape` | React | `shape: "box" \| "check" \| "cross" \| "question" \| "tally" \| "line"`, `seedKey: string`, `width`, `height`, `stroke: "pencil" \| "ink"`, `tone` (a token name) | an `aria-hidden` `<svg>` of paths | none |
| `VoteTally` | React | `votes: {sampleIdx, status, verdict \| null}[] \| null`, `verdict: Verdict \| null`, `agreement: number \| null` | strokes plus an accessible name | none |
| `segmentArticle` | function | `body: string`, `claims: {id, idx, spanStart \| null, spanEnd \| null}[]` | `{paragraphs: {pieces: (string \| {claimId, text})[], claimIds}[], unplaced: claimId[]}` | none (bad offsets go to `unplaced`) |
| `PasteBox` | React | `value`, `onChange`, `maxChars: number`, `onSubmit` | labelled textarea, count, submit button | over limit disables submit |
| `StatusLine` | React | `status: ArticleStatus`, `claimsDone?: number \| null`, `claimsTotal?: number \| null` | status text and pencil line | none |
| `Stamp` | React | `status: ArticleStatus`, `failedClaims?: number \| null` (default 0) | the right stamp, or nothing before `done` | none |
| `pnpm --dir web dev` / `build` / `test` | CLI | none | dev server with proxy / `web/dist` / test run | non zero on failure |

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| Mark a span | its state | `ClaimOut.verdict` when `status == "verified"` and the verdict is set; `failed` when `verified` with a null verdict; else `ClaimOut.status` (`pending` or `failed`) |
| Place marks | paragraphs and pieces | `segmentArticle(ArticleResource.body, claims)` over `span_start`, `span_end` (AC-19) |
| Mark a span | the claim number | `ClaimOut.idx + 1` |
| Mark a span | its link target | `#claim-<ClaimOut.id>` |
| Tally | one stroke per vote, colour, dashed | `ClaimOut.votes[]` (null while pending), sorted by `sample_idx`: `status`, `verdict` |
| Tally | bold or light | `ClaimOut.agreement == 1.0` |
| Tally and label | its words | the AC-6 rules: N = votes whose `verdict` is the claim's, K = `votes.length`, F = votes with `status == "failed"`, majority from the ok votes |
| Margin note, claim card | the confidence word | `ClaimOut.confidence` (`high`, `medium`, `low`), shown only when set |
| Claim card | the claim | `ClaimOut.text` (not `quote`) |
| Margin note | the note text | `ClaimOut.justification`; `pending` shows "checking…"; `failed` shows "couldn't check this one" |
| Unplaced claim | when to use it | `ClaimOut.span_start` is null, or `segmentArticle` left it no characters (every word belongs to a shorter claim) |
| Status line | the status and claims done | `ArticleResource.status`; when `ArticleResource.totals` is set, done = `supported + refuted + unverifiable + failed` and total = done + `pending`; when it is null, neither is passed |
| Stamp | which stamp | `status == "failed"` → COULD NOT FINISH; `done` and `failedClaims > 0` → PARTLY CHECKED · N CLAIMS FAILED; `done` otherwise → CHECKED; `failedClaims` = `ArticleResource.totals.failed`, 0 when `totals` is null |
| Summary box | the summary | `ArticleResource.report.summary` |
| Paste box | the limit | the `maxChars` prop; `/design` passes 50,000 (the `extract.max_article_chars` default); feature 16 decides the real source |
| Shapes | their seed | FNV-1a 32 bit of `seedKey`, masked to 31 bits, 0 mapped to 1; `seedKey` is the claim ID, or a fixed name for page furniture |
| Theme | paper or chalkboard | the browser's `prefers-color-scheme` |
| Motion | on or off | the browser's `prefers-reduced-motion` and the `animateIn` prop |
| Serving | where the build is | `settings.api.web_dir` (`FACTCHECK_API__WEB_DIR`, default `web/dist`, resolved against the working directory once at startup; the image sets `/app/web/dist`) |
| Serving | page or JSON for a miss | path prefix (`/articles`, `/health`, `/assets`) and the request's `Accept` header |

**Key invariants**:
- Print for what came from the article, hand for what the checker said, typewriter for what the system recorded. Kalam never sets a paragraph.
- A verdict is always told three ways: mark shape, colour, and words (a sign and label, or the hidden label in the mark). Colour alone never carries meaning.
- The article text is never redrawn, moved, or covered by a mark; marks are CSS on real text.
- A shape with the same seed key looks the same every time.
- Components never fetch data and never hold colours outside tokens.
- Frontend routes never reuse an API path or `/assets`.

**Security model**: no new data, no users, no auth; the API stays on `127.0.0.1` as spec 0010 sets. Same origin serving adds no CORS headers. `index.html` gets the CSP in AC-14 (no `'unsafe-inline'`: React's `style` prop sets styles through the DOM, which CSP allows), fonts are local, and no third party request is made (AC-13). Article text is shown with React's default escaping, never as raw HTML. Static files are served only from inside `web_dir` (Starlette's `StaticFiles` refuses paths that escape it). In Docker the server binds `0.0.0.0` inside the container, and the documented run command publishes the port on `127.0.0.1` only, so the no auth rule still holds. Auth and rate limiting for any exposure beyond localhost stay deferred, as the scope records.

**Configuration required**:
- `FACTCHECK_API__WEB_DIR`: where `factcheck serve` finds the built frontend (default `web/dist`; the Docker image sets `/app/web/dist`). Add it to `.env.example`.

**Critical test scenarios**:
- Happy path: `pnpm --dir web build`, then `factcheck serve`; `/design` loads directly, shows every component in both themes, and `/articles/<id>` still answers JSON, verifies **AC-12**, **AC-14**
- Marks: each of the five states renders its class and hidden label, wraps across two lines, and stays selectable, verifies **AC-4**
- Stable shapes: two renders of `RoughShape` with the same key give identical paths, different keys give different paths, verifies **AC-5**
- Tally: votes `[ok supported, ok supported, failed]` render two green strokes and one dashed, light weight, named "2 of 3 votes say supported, 1 failed"; a split named "1 of 3 votes say unverifiable, no majority"; null votes named "votes not in yet", verifies **AC-6**
- Contrast: every pair in both themes passes; lowering `--graphite` makes the test fail, verifies **AC-2**
- Token drift: changing a value in `tokens.css` only makes the parity test fail, verifies **AC-1**
- Missing build: `factcheck serve` with no `web/dist` starts, warns once, the API works, and `/` returns the 404 JSON, verifies **AC-14**, **AC-15**
- Keyboard: tabbing through `/design` reaches every control in reading order with a visible ring, and axe finds nothing in either theme, verifies **AC-8**, **AC-9**
- Browser smoke: both themes clean under axe, no animations with reduced motion, no sideways scroll at 360px, a solid focus ring, a mark across two lines, verifies **AC-9**, **AC-10**, **AC-11**, **AC-18**
- Segments: a nested claim keeps its own words and splits the wider claim around it, crossing spans give the overlap to the shorter one, a claim with the same span as a lower `idx` claim goes to unplaced, and the pieces join back to the body, verifies **AC-19**
- API misses: `GET /articles/abc/extra` and `GET /design` with `Accept: application/json` return 404 JSON, `POST /design` returns 405, verifies **AC-14**
- Auth/permission: not applicable (no users); a raw `/assets/%2e%2e/pyproject.toml` returns 404, never the file, verifies **AC-14**

## Build plan

Skateboard: the first slice is already a usable whole (a served page with real tokens and one real mark), and each slice adds components while everything keeps building and passing.

1. Scaffold `web/` with pnpm, Node 24, Vite, React, TypeScript strict, Biome, and Vitest; Fontsource fonts; `tokens.css` (both themes) and `marks.css`; React Router with `/` and a first `/design` showing `VerdictMark` in five states; the dev proxy, satisfies **AC-4**, **AC-13**, **AC-15**, **AC-17**
2. Serve it: `ApiConfig.web_dir`, `api/web.py` (static files, cache headers, CSP, the fallback, the missing build path, log labels), wiring in `create_app` and `serve`, Python tests on a temp directory with a fake `index.html`, satisfies **AC-14**, **AC-15**
3. Write `design.md`; add the token parity test, the contrast test, and the colour literal check, satisfies **AC-1**, **AC-2**, **AC-3**
4. Hand drawn pieces and placement: `seed.ts`, `RoughShape`, `VoteTally`, `VerdictLabel`, `MarginNote`, `segmentArticle`, and mark motion with reduced motion, satisfies **AC-5**, **AC-6**, **AC-7**, **AC-10**, **AC-19**
5. The rest of the inventory: shadcn `Button`, `PasteBox`, `StatusLine`, `ClaimCard`, `UnplacedClaimNote`, `SummaryBox`, `Stamp`, `ProofLayout` with its narrow screen stacking, satisfies **AC-7**, **AC-8**, **AC-11**
6. Complete `/design` with the committed Harbour Point sample and every state; axe tests under jsdom; keyboard order tests; the Playwright smoke test, satisfies **AC-8**, **AC-9**, **AC-10**, **AC-11**, **AC-12**, **AC-18**
7. Pre-commit hooks scoped to `web/`, the separate CI web job with the dist host check and the smoke test, the multi stage Dockerfile with `.dockerignore`, and `.env.example`, satisfies **AC-13**, **AC-15**, **AC-16**

## Consequences

**Positive**:
- Feature 16 assembles a page from tested parts instead of inventing a look while wiring live data.
- One written system (`design.md` plus tokens) keeps later pages consistent, and tests stop it from drifting.
- Same origin serving keeps the demo to one command and one container, with no CORS.
- The look is distinctive but never costs the reader the article text.

**Negative / tradeoffs**:
- The repo gains a second toolchain (Node, pnpm, Biome, Vitest, TypeScript) and a second CI job, and `uv.lock` plus `pnpm-lock.yaml` both need upkeep.
- `factcheck serve` gains a static files path and a fallback route inside `api/`, a little more than "JSON only".
- Playwright and a Chromium download join the web job now, which adds a minute or two to CI.
- The fallback route carries real rules (prefixes, `Accept`, methods, log labels), which the API tests must keep covering.
- The Docker image now runs the server by default and binds `0.0.0.0` inside the container; publishing it on anything but `127.0.0.1` would expose an API with no auth.
- shadcn parts are copied in, so their updates are manual.

**Neutral**:
- The handwriting font is Kalam, chosen on the mood board; swapping it later is one token and one package.
- The sketchy strength's red wash token exists but is unused at the balanced strength.

## Follow-up

- [ ] Feature 16: decide how the page learns `extract.max_article_chars` for `PasteBox` (a field on an existing endpoint, or a small config endpoint), and choose its routes without reusing an API path (for example `/check/<id>`).
- [ ] Feature 16: generate TypeScript types from `/openapi.json` (for example with `openapi-typescript`) so the props in this spec track `ClaimOut` automatically, and extend the Playwright tests to click to claim and live updates.
- [ ] Optional MCP server: shadcn documents an official one (`npx shadcn@latest mcp`) that browses and adds registry components; not verified here. Connect it in your MCP settings if you want it.
- [ ] `/sync`: add the six new skills to the `## Agent skills` section of `AGENTS.md` (shadcn, vercel-react-best-practices, react-router-declarative-mode, vite, vitest, pnpm; frontend only, so they fit a nested `web/AGENTS.md`).
- [ ] `/sync`: record the `web/` commands (`pnpm --dir web dev`, `build`, `test`), the frontend rules (tokens only, Kalam never for paragraphs, no API paths as routes), and a nested `web/AGENTS.md`.
- [ ] The mood board that chose this direction: https://claude.ai/artifact/WBun9zCs5usS2GifVUFXwv (private to you).
