# 0013. Design system and UI foundation: rationale

## Context

The project has no frontend yet. Release 5 adds a demo UI: you paste an article, watch it get checked, and read the verdicts on the article itself (features 15 and 16). Spec 0001 deliberately left the frontend stack to the specs for features 14 and 16, and fixed only that the UI talks to the HTTP and SSE API. Spec 0010 serves that API on `127.0.0.1` with no auth and no CORS headers, and promised to revisit auth and CORS before the UI.

The product's core output is visual: each claim's verdict, its text span in the article, its three votes, and a short justification. The brief asks for spans highlighted by verdict colour. A fact checker has to look trustworthy, and the reader has to be able to read the article itself, so the look cannot get in the way of the text. The engineer is not a designer and wants a distinctive, hand drawn feel. On a mood board they chose the "editor's proof" direction (the article stays in print, the checker's marks go on by hand), at the balanced strength, with Kalam as the handwriting.

Forces: one developer, a Python first codebase with strict typing and tooling everywhere (Pyright strict, Ruff, pre-commit, CI); a demo that must run from one command and one container; accessibility as a real requirement (verdicts must not depend on colour alone, and keyboard and focus must work); and a look that stays stable, because marks that jump around undermine trust. Without a decision here, feature 16 would have to invent the stack, the tokens, and the marks while also wiring live data, and every later page would drift.

## Options considered

### Option 1: Server rendered pages with Jinja and HTMX

FastAPI renders HTML with Jinja (already a dependency for prompts), HTMX swaps fragments, and its SSE extension feeds live updates. Marks are CSS; shapes are hand made SVG.

**Pros**:
- One language and no Node toolchain; nothing new to install or pin.
- Very little JavaScript; the server stays the source of truth.

**Cons**:
- Clicking a highlight to open its claim, live marks drawing in, and theme aware hand drawn shapes all need hand written JavaScript anyway, without a component model to test them.
- Accessible popovers and focus handling would be written from scratch.
- Puts HTML templates inside `api/`, which today only serves JSON.

### Option 2: React, Vite, and TypeScript, with Tailwind v4 tokens, shadcn/ui parts, CSS marks, and seeded Rough.js shapes (chosen)

A single page app in `web/`, built to static files and served by `factcheck serve` from the same origin. Tokens are CSS variables read by Tailwind v4; the few interactive parts come from shadcn/ui (Radix primitives, copied in); span marks are plain CSS; borders, margin signs, tallies, and connectors are drawn by Rough.js with a seed taken from the claim ID.

**Pros**:
- The largest ecosystem for live, interactive UI; Radix gives tested keyboard and focus behaviour.
- CSS marks reflow with the text, stay selectable, wrap across lines, and never move between renders.
- Seeded Rough.js keeps the hand drawn feel while drawing the same shape every time.
- Same origin serving means no CORS and still one command and one container.

**Cons**:
- Adds Node, pnpm, and a second lint, type, and test toolchain to the repo and CI.
- Two build steps to keep in sync (Python and web).

### Option 3: Svelte and Vite

The same shape as Option 2 with Svelte as the component framework.

**Pros**:
- Less boilerplate and a smaller bundle.

**Cons**:
- Fewer ready accessible parts; shadcn and Radix are React first.
- A smaller ecosystem to lean on for a first frontend.

### Option 4: React with Rough Notation for the marks

Option 2, but the span marks are Rough Notation annotations (SVG drawn over the text).

**Pros**:
- A truer hand drawn line, with draw in animation built in.

**Cons**:
- The SVG sits on top of the text, so every resize, font load, and reflow must redraw it; inside tables or wrapped lines it needs extra wrappers.
- Shapes vary on every redraw, which reads as unstable for a verdict.

## Rationale

The deciding forces are the interactive core of the product (live verdicts, clickable highlights, a claim popover) and the need for accessible behaviour that one developer does not have to hand build. React with Radix primitives covers both with the most proven tooling, and serving the built files from FastAPI keeps the demo one command, one origin, and one container, so spec 0010's "no CORS" stays true. Option 1 is the simplest stack, but the parts that make this product good are exactly the parts it leaves to hand written scripts. Option 3 is a fine framework with a thinner accessible parts story.

For the marks, the mood board the engineer chose was drawn with CSS, and CSS keeps the article readable and stable: the text never moves and a mark never redraws. The hand drawn quality goes where it costs nothing to readability: borders, margin signs, tally strokes, connector lines, and stamps, drawn by Rough.js with a fixed seed so the same claim always gets the same shape. Option 4's truer line was not worth the reflow work and the unstable shapes.

The tooling choices mirror the Python side on purpose: pnpm is strict about undeclared dependencies like uv, Biome is one fast lint and format tool like Ruff, TypeScript strict matches Pyright strict, and Vitest with Testing Library and axe gives fast offline tests. A `/design` page in the app shows every component in every state, which is enough to review and to drive `/check verify` without adding Storybook as a second app. Fonts are self hosted so the demo works offline and never calls a third party.

**Decisions made while writing** (picks with the runner up):
- Span marks for `pending` claims are a dotted pencil underline, and `failed` claims get a dashed graphite box with "couldn't check". Runner up: no mark (the reader would not see the claim exists).
- A mark that opens its claim renders as an in page link (`<a href="#claim-…">`), because a link wraps inline across lines and is keyboard native; a `<button>` is inline block and breaks the line wrap. Runner up: a button with `display: inline` (wrapping is unreliable across browsers).
- The Rough.js seed is the FNV-1a 32 bit hash of a stable key (the claim ID, else a named key), masked to a positive 31 bit integer. Runner up: a random seed per mount (shapes would change between renders).
- Rough.js runs as a generator that returns path data, rendered by React as `<path>` elements, never by drawing into the DOM itself. Runner up: `rough.svg(el)` (mutates the DOM outside React, hard to test).
- The paste box takes the character limit as a prop; the `/design` page passes 50,000 (the `extract.max_article_chars` default) and feature 16 decides how the page learns the real value. Runner up: hard code the number in the component (drifts from the setting).
- Built assets under `/assets/` are cached for a year as immutable (their names carry a content hash); `index.html` is `no-cache`. Runner up: default caching (a stale page after a rebuild).
- HTML responses carry a strict `Content-Security-Policy` (same origin only). Fonts are self hosted and Vite emits no inline scripts, so it costs nothing now and limits damage from any injected markup. Runner up: no CSP (left for later, when it is harder to add).
- Frontend routes never reuse an API path (`/articles`, `/health`, `/docs`, `/redoc`, `/openapi.json`) or `/assets`, so the SPA fallback never shadows the API. Runner up: prefix every API route with `/api` (a breaking change to spec 0010).
- `design.md` lives at the repo root, where every skill looks for it; `web/src/styles/tokens.css` is the single place token values are defined, and a test checks the two agree.
- Node 24 LTS is pinned with `.nvmrc` and `engines`, and pnpm through the `packageManager` field (Corepack). Runner up: no pin (CI and laptops drift).
- Clean paths with a FastAPI fallback route, not a hash router. The URLs read well in a demo and later share well (`/check/<id>`); the cost is the fallback's rules (API prefixes, `Accept`, methods, log labels), which AC-14 pins down. Runner up: a hash router (`/#/design`), which needs no fallback at all but gives dated URLs.
- One Playwright smoke test now, because jsdom cannot evaluate media queries, motion, layout width, or line wrapping, and those carry AC-9 to AC-11. Runner up: manual steps in `/check verify` (no install, but nothing repeats them).
- The Docker image binds `0.0.0.0` inside the container and the docs publish it on `127.0.0.1` only. Runner up: keep `CMD --help` (the demo then needs a hand written run command).
- `segmentArticle` is a pure function with an overlap rule (the first span wins), because the API gives only character offsets and the layout needs paragraphs; a pure function is cheap to test exhaustively. Runner up: let `ProofLayout` cut the text itself (harder to test, easy to lose characters).
- `--border` (3:1) is separate from `--rule`, so decorative hairlines can stay faint while controls and shapes meet WCAG 1.4.11. Runner up: darken `--rule` (every hairline gets heavy).

**Cross check** (2026-12-22, sonnet): confirmed every stated contrast ratio, and found the gaps now closed above and in AC-2, AC-5 to AC-9, AC-12 to AC-16, AC-18, and AC-19: a too faint `--rule`, unlisted contrast pairs, null `totals`, `votes`, and verdicts, no rule for placing marks, the fallback shadowing unknown API paths, HEAD and method handling, the CSP breaking `/docs`, an unneeded `'unsafe-inline'`, seed 0 meaning random, resize redraws, pre-commit needing Node, and a Docker image unreachable on `127.0.0.1`.
