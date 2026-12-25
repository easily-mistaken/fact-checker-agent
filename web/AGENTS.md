# web/

The frontend: React 19, Vite 8, TypeScript (strict, `noUncheckedIndexedAccess`), Tailwind v4, React Router in declarative mode. It holds the design system ("the editor's proof"), the home page where you paste an article, the live results page `/check/:id`, and `/design`, which shows every component in every state on the Harbour Point sample. `factcheck serve` hands out the built `web/dist`; the frontend has no server of its own. Specs: [0013](../docs/specs/0013-design-system-ui-foundation/index.md) (design system), [0015](../docs/specs/0015-fact-check-results-page/index.md) (paste and results pages). Design record: [design.md](../design.md).

## Files

- [src/styles/tokens.css](src/styles/tokens.css): every token value, defined once, for both themes (paper, and chalkboard under `prefers-color-scheme: dark` or a saved `data-theme="dark"`; the two chalkboard blocks must match, a test checks). Tailwind maps them in `@theme inline`.
- [src/styles/marks.css](src/styles/marks.css): the verdict marks, as CSS background layers on the real text (`box-decoration-break: clone`), with the draw in animation on the registered `--mark-cover` property. [src/styles/base.css](src/styles/base.css): fonts, the global focus ring, and motion rules.
- [src/lib/](src/lib/): pure logic. `verdict.ts` (claim state, tally words, notes, anchors), `title.ts` (`articleTitle`: the article's name from its own text, for the results page heading), `segments.ts` (`segmentArticle`: place claim spans in paragraphs; the shortest covering span owns each character, so nested claims split the wider one), `seed.ts` (FNV-1a 32 bit seed for shapes), `theme.ts` (the theme toggle: the saved choice in localStorage, `data-theme` on `<html>`, applied in `main.tsx` before the first render because the CSP forbids an inline script), `cn.ts`.
- [src/lib/](src/lib/), live data (spec 0015): `api.gen.ts` (generated from [openapi.json](openapi.json), never edit), `api.ts` (the typed calls, `ApiResult`, `failureText`), `fold.ts` (`foldEvent`, the pure reducer for stream messages, plus `deriveTotals`), `useArticleStream.ts` (the `EventSource`, reopen delays, polling fallback), `useHashTarget.ts` (click to claim focus), `announce.ts` (the throttled screen reader announcements).
- [src/components/](src/components/): one file per component. `RoughShape` draws every hand drawn line with Rough.js. [src/components/ui/button.tsx](src/components/ui/button.tsx) is the shadcn/ui part, copied in and restyled; use `Button.tsx` in pages. Updates from upstream are manual.
- [src/pages/](src/pages/): `PageShell` (skip link, masthead, main, footer), `HomePage` (health, then the paste box and submit), `ResultPage` (`/check/:id`), `DesignPage`, `NotFoundPage`, `PageNote` (notes and alert lines), `sample.ts` (the committed sample; span offsets come from `indexOf`, never typed by hand), and `examples.ts` (the home page's ready to use articles: seeded eval articles copied word for word, so a checked example keeps its article ID; a test compares them with `evals/datasets/seeded/`). Routes are in [src/App.tsx](src/App.tsx).
- [.pnpmfile.cjs](.pnpmfile.cjs): gives `openapi-typescript` its own TypeScript 5.9.3, since it needs the compiler API that TypeScript 7 dropped. Remove it once `openapi-typescript` supports TypeScript 7.
- [scripts/check-dist.mjs](scripts/check-dist.mjs): fails if `dist` loads anything from another host. [scripts/pre-commit.sh](scripts/pre-commit.sh): the Biome and `tsc` hooks.

## Commands

Run from the repo root with `pnpm --dir web <script>` (Node 24, pinned in `web/.nvmrc` and `engines`): `install`, `dev`, `build`, `test`, `test:e2e`, `check:dist`, `lint`, `format`, `typecheck`, `gen:api`. `test:e2e` runs Playwright on `vite preview` at `127.0.0.1`, so build first.

## Conventions

- Token values live only in `tokens.css`, and `design.md` records the same names and values. Change both together: `src/styles/tokens.test.ts` fails when they drift, and checks every contrast pair in both themes.
- No colour literal (hex, `rgb()`, `hsl()`) in `src/components/`; use a token. `src/components/colourLiterals.test.ts` enforces it.
- Every interactive element is a native `<button>`, `<a href>`, or `<textarea>` with a name. Tab order is DOM order. The focus ring comes only from the global rule in `base.css` (`:focus-visible`, plus `[tabindex="-1"]:focus` so an element focused by script after a click still shows it; 3px `--stamp-ink`, 4px out): never override `outline` or `outline-offset` per element, and never transition `outline-color` (use `transition-[background-color]`, not `transition-colors`).
- Motion is opt in: put it behind `motion-safe:` or the reduced motion media query, so nothing animates under reduced motion.
- Side by side inline elements need a real space between them (`{" "}`). A flex `gap` spaces words only on screen, and a screen reader reads them as one word. `src/App.test.tsx` walks every page for this.
- Shapes are seeded from a stable key (`seedFor`), so a reload or resize never redraws a wobble; SVGs stretch with `preserveAspectRatio="none"` and `vector-effect: non-scaling-stroke`.
- Frontend routes never reuse an API path (`/articles`, `/health`) or `/assets`: `factcheck serve` answers those with JSON. A new API prefix also goes in `api/web.py` `API_PREFIXES` and in the dev proxy in `vite.config.ts`.
- Nothing loads from another host: fonts are Fontsource packages, the favicon is a data URI, and `publicDir` is off (only `dist/index.html` and `dist/assets` are served).
- API types come only from `api.gen.ts`. After an API change, run `uv run factcheck openapi > web/openapi.json` from the root, then `pnpm --dir web gen:api`, and commit both (CI fails when either is stale). Biome skips both generated files.
- Every change to a result goes through `foldEvent` or a whole resource replacement (start, snapshot, poll, retry); the stream hook owns every timer, the `EventSource`, and request aborts, and closes them all on unmount.
- Each page sets its own title with React 19's `<title>` element. A page has one live region for announcements; set `announce={false}` on a `StatusLine` inside a page that already has one.
- Biome formats and lints (`lint`, `format`). Pre-commit runs Biome and `tsc` only when a file under `web/` changes.

## Tests

- Vitest with jsdom: tests sit beside their source (`*.test.ts`, `*.test.tsx`), set up in `src/test/setup.ts`. axe runs with the colour contrast rule off (jsdom cannot compute it; the token tests and the browser test cover contrast).
- Page and hook tests use the helpers in `src/test/`: `fakeEventSource.ts` (`FakeEventSource`, stubbed as the global), `fetchMock.ts` (`mockFetch` routes by method and path; an unmatched call fails the test), and `pages.tsx` (`renderAt(path, routerState?, strict?)`, `axeViolations`). Timers in the stream hook tests are Vitest fake timers.
- Playwright: `e2e/design.spec.ts`, Chromium only: axe in both themes, reduced motion, narrow widths, focus rings across the whole tab order, wrapping marks. `e2e/results.spec.ts` drives the results page against routed API answers and a scripted stream, built in `e2e/fixtures.ts` (which Vitest page tests import too).

_Drafted by /sync from the introducing change, worth a quick human pass._
