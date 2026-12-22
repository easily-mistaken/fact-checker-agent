# Review, feat/design-system-ui-foundation, 2026-12-23

**Reviewed by**: Sonnet 5.5 (author on Opus)
**Scope**: about 75 files, branch vs main
**Verdict**: Approve with nits

## Summary
This branch adds a React 19 and Vite frontend with a design system and a /design page, and makes `factcheck serve` hand out the built files. The Python side is small, careful and well tested: path escape is blocked, API paths stay JSON, and the import boundary holds. I found no blockers and no majors. The issues are a focus ring fade that ignores reduced motion, a status line whose words run together in its text, stale API notes in `api/AGENTS.md`, and a content security policy that no browser test exercises.

## Minor
### 🟡 Button focus ring fades even under reduced motion, `web/src/components/ui/button.tsx:16`
**Problem**: `transition-colors` in Tailwind v4 includes `outline-color`. A secondary button's ring starts as the text colour (`--ink`) and fades to `--stamp-ink` over about 150ms on focus. The reduced motion block in `marks.css:115` only turns off `animation`, not transitions.
**Why it matters**: You told readers that nothing moves under `prefers-reduced-motion` (AC-10). The browser test checks `document.getAnimations()` on load, so it cannot see a transition that only starts on focus. The ring also briefly shows the wrong colour. The primary button hides this because its text is already stamp ink.
**Suggested fix**: Limit the transition to `background-color` and `color` (not `outline-color`), and add `motion-reduce:transition-none`. Set the outline colour explicitly so it never starts from `currentColor`. Add a browser check that focuses a secondary button with reduced motion on and reads its computed outline colour at once.

### 🟡 Status word and hand text run together, `web/src/components/StatusLine.tsx:48`
**Problem**: The two spans have no text between them, only a CSS `gap`. The text content is "queuedchecking…". A copy, a text only reader or a tool that joins inline text will read one word. Flex children are usually read as separate items by screen readers, so this is a risk, not a certain failure.
**Why it matters**: The element is a `role="status"` live region, so its text is spoken on change. A joined word is hard to understand.
**Suggested fix**: Put a real space or a visually hidden separator between the spans (the `.visually-hidden` class already exists). The test at `components.test.tsx:294` uses `toHaveTextContent("verifying")`, which would still pass, so add one that checks the full string.

### 🟡 `api/AGENTS.md` is now out of date, `src/factcheck/api/AGENTS.md:7`
**Problem**: It lists four routes and no `web.py`, says "No thread pool" while `web.py` uses `run_in_threadpool` for file stats, and describes the `unmatched` log label without `static` and `spa`.
**Why it matters**: This file is the rule source for later agents. A later change may "fix" `web.py` to match it, or add a route that the catch all shadows.
**Suggested fix**: Add `web.py` to the file list, note that the two frontend routes are added last and must stay last, say the thread pool is allowed only for file system checks there, and list the two new log labels. The root `AGENTS.md` layout line could also mention the frontend.

### 🟡 The CSP is only checked as a header string, `tests/unit/test_api_web.py:113`
**Problem**: The Playwright smoke test runs against `vite preview`, which sends no CSP. No test loads the page from `factcheck serve` in a browser with the policy applied.
**Why it matters**: `default-src 'self'` blocks inline `<style>`, `data:` fonts and any inline script. Today the build looks clean (I found no `url(data:` in the built CSS and no inline style in `index.html`), but a future dependency or a Vite asset inline limit change could break the page only when served by FastAPI, and CI would stay green.
**Suggested fix**: Add one check that serves `web/dist` through the Python app (or adds the same CSP header in the preview config) and fails on any console CSP violation.

## Nits
- ⚪ `src/factcheck/api/logs.py:25`, `/docs` and `/openapi.json` still log as `unmatched` because FastAPI's docs are plain Starlette routes that set no `scope["route"]`. This was already true before the branch, so it is not a regression. A fallback to the endpoint name would fix it.
- ⚪ `src/factcheck/api/web.py:57`, a `q` value of `inf` or above 1 is accepted as is. Harmless here, but clamping to 0 through 1 matches the header's definition.
- ⚪ `Dockerfile:42`, the default `CMD` changed from `factcheck --help` to `factcheck serve`. A bare `docker run` now fails on a missing database URL instead of printing help. This is intended by AC-16, but worth one line in the README.
- ⚪ `.pre-commit-config.yaml:27`, the biome hook runs with `--write`, so it changes files during a commit. This is common, but note that the commit then needs a re stage.

## Strengths
- `web.py` is small and defensive: `StaticFiles.lookup_path` blocks path escape, directories and symlink tricks are 404 JSON, and API prefixes and JSON clients never get the page.
- The tests go past the happy path: path traversal with raw bytes, a build removed after start, HEAD requests, Accept header ranking, and the log labels.
- Architecture rules hold: `api/` imports only allowed modules, `cli.py` stays the composition root, and the import boundary test was updated.
- The frontend has real guards: a hash locked token table checked against `design.md`, a colour literal test, a dist host check, and axe in both themes.

## Test coverage
Python: the new routes, headers, caching, error mapping, config default and `serve` flag handling all have tests, and the DB test was updated for the new log label. Web: Vitest covers the pure libraries (seed, segments, verdict), every component state and the pages, and Playwright covers axe, wrapping marks and the focus ring. The gaps are the ones above: transitions under reduced motion, the full status line text, and the CSP in a real browser.

## Known items from runtime verification
- Secondary button ring colour animation: confirmed in code, ranked Minor (first finding).
- StatusLine text with no space: confirmed in code, ranked Minor (second finding).
- `/docs` and `/openapi.json` logging as unmatched: confirmed as old behaviour, ranked Nit.
