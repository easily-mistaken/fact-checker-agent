# web/

The frontend: React 19, Vite 8, TypeScript (strict, `noUncheckedIndexedAccess`), Tailwind v4, React Router in declarative mode. Today it holds the design system ("the editor's proof"), a placeholder home page, and `/design`, which shows every component in every state on the Harbour Point sample. `factcheck serve` hands out the built `web/dist`; the frontend has no server of its own. Spec: [docs/specs/0013-design-system-ui-foundation/index.md](../docs/specs/0013-design-system-ui-foundation/index.md). Design record: [design.md](../design.md).

## Files

- [src/styles/tokens.css](src/styles/tokens.css): every token value, defined once, for both themes (paper, and chalkboard under `prefers-color-scheme: dark`; there is no toggle). Tailwind maps them in `@theme inline`.
- [src/styles/marks.css](src/styles/marks.css): the verdict marks, as CSS background layers on the real text (`box-decoration-break: clone`), with the draw in animation on the registered `--mark-cover` property. [src/styles/base.css](src/styles/base.css): fonts, the global focus ring, and motion rules.
- [src/lib/](src/lib/): pure logic. `verdict.ts` (claim state, tally words, notes, anchors), `segments.ts` (`segmentArticle`: place claim spans in paragraphs, overlaps to unplaced), `seed.ts` (FNV-1a 32 bit seed for shapes), `cn.ts`.
- [src/components/](src/components/): one file per component. `RoughShape` draws every hand drawn line with Rough.js. [src/components/ui/button.tsx](src/components/ui/button.tsx) is the shadcn/ui part, copied in and restyled; use `Button.tsx` in pages. Updates from upstream are manual.
- [src/pages/](src/pages/): `PageShell` (skip link, masthead, main, footer), `HomePage`, `DesignPage`, `NotFoundPage`, and `sample.ts` (the committed sample; span offsets come from `indexOf`, never typed by hand). Routes are in [src/App.tsx](src/App.tsx).
- [scripts/check-dist.mjs](scripts/check-dist.mjs): fails if `dist` loads anything from another host. [scripts/pre-commit.sh](scripts/pre-commit.sh): the Biome and `tsc` hooks.

## Commands

Run from the repo root with `pnpm --dir web <script>` (Node 24, pinned in `web/.nvmrc` and `engines`): `install`, `dev`, `build`, `test`, `test:e2e`, `check:dist`, `lint`, `format`, `typecheck`. `test:e2e` runs Playwright on `vite preview` at `127.0.0.1`, so build first.

## Conventions

- Token values live only in `tokens.css`, and `design.md` records the same names and values. Change both together: `src/styles/tokens.test.ts` fails when they drift, and checks every contrast pair in both themes.
- No colour literal (hex, `rgb()`, `hsl()`) in `src/components/`; use a token. `src/components/colourLiterals.test.ts` enforces it.
- Every interactive element is a native `<button>`, `<a href>`, or `<textarea>` with a name. Tab order is DOM order. The focus ring comes only from the global `:focus-visible` rule (3px `--stamp-ink`, 4px out): never override `outline` or `outline-offset` per element, and never transition `outline-color` (use `transition-[background-color]`, not `transition-colors`).
- Motion is opt in: put it behind `motion-safe:` or the reduced motion media query, so nothing animates under reduced motion.
- Side by side inline elements need a real space between them (`{" "}`). A flex `gap` spaces words only on screen, and a screen reader reads them as one word. `src/App.test.tsx` walks every page for this.
- Shapes are seeded from a stable key (`seedFor`), so a reload or resize never redraws a wobble; SVGs stretch with `preserveAspectRatio="none"` and `vector-effect: non-scaling-stroke`.
- Frontend routes never reuse an API path (`/articles`, `/health`) or `/assets`: `factcheck serve` answers those with JSON. A new API prefix also goes in `api/web.py` `API_PREFIXES` and in the dev proxy in `vite.config.ts`.
- Nothing loads from another host: fonts are Fontsource packages, the favicon is a data URI, and `publicDir` is off (only `dist/index.html` and `dist/assets` are served).
- Biome formats and lints (`lint`, `format`). Pre-commit runs Biome and `tsc` only when a file under `web/` changes.

## Tests

- Vitest with jsdom: tests sit beside their source (`*.test.ts`, `*.test.tsx`), set up in `src/test/setup.ts`. axe runs with the colour contrast rule off (jsdom cannot compute it; the token tests and the browser test cover contrast).
- Playwright: `e2e/design.spec.ts`, Chromium only: axe in both themes, reduced motion, narrow widths, focus rings across the whole tab order, wrapping marks.

_Drafted by /sync from the introducing change, worth a quick human pass._
