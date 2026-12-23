# Review, feat/fact-check-results-page, 2026-12-23

**Reviewed by**: Sonnet 5.5 (author on Opus)
**Scope**: 47 files (excluding lock files), branch vs main
**Verdict**: Approve with nits

## Summary
Adds the live results page. It has a typed API layer generated from OpenAPI, a pure `foldEvent` reducer, a `StreamController` that owns the EventSource, reopen timers and the polling fallback, a throttled screen reader announcer, and the `/openapi.json` merge plus `factcheck openapi` command. I traced the stream lifecycle (StrictMode double mount, stream and poll hand-off, retry restart, abort on unmount) and found no blocker or major. The remaining issues are small resilience gaps.

## Minor
### 🟡 Settling read after `end` can fail silently, `web/src/lib/useArticleStream.ts:192`
**Problem**: `end()` closes the stream and sets the connection to `closed`, then does one `getArticle`. If that read fails, nothing retries it.
**Why it matters**: If the final `status` message was missed, the page stays on "checking" with a closed stream and no recovery until reload. This is unlikely, since the server orders `status` before `end`.
**Suggested fix**: On a failed settling read, fall back to the poll loop, or retry once.

### 🟡 Poll failures are invisible, `web/src/lib/useArticleStream.ts:226`
**Problem**: While polling, a failed poll (network, 5xx, 404) is skipped without a trace. The page keeps saying "Live updates paused, checking every few seconds".
**Why it matters**: If the API is down for good, the user is told checks are happening when they are not. The page never shows an error.
**Suggested fix**: Count consecutive poll failures and show the "couldn't reach the server" line once the count passes a threshold.

### 🟡 Hash focus stays pending for a target that never renders, `web/src/lib/useHashTarget.ts:23`
**Problem**: `pending` stays true if the hash names a claim that never appears. A later render that adds a matching element would then scroll and focus it.
**Why it matters**: This steals focus late and unexpectedly. It is rare, and only happens with a stale or odd hash.
**Suggested fix**: Clear `pending` once the claims are known (extraction folded, or status final) and the target is still missing.

### 🟡 Retry 409 path has no abort or unmount guard, `web/src/pages/ResultPage.tsx:201`
**Problem**: `getArticle(id)` after a 409 takes no signal, and `retryArticle` takes none either.
**Why it matters**: This is harmless today, because `restart` is a no-op once the controller is gone and React 19 tolerates setState after unmount. It is still inconsistent with the rest of the page's abort discipline.
**Suggested fix**: Keep an AbortController in a ref and abort it on unmount.

## Nits
- ⚪ `src/factcheck/api/app.py:391`, `get_openapi` reads `router.routes`, not `app.routes`. A route added directly to the app (not through `router`) would be missing from both the document and `web/openapi.json`. Fine today, but worth a comment.
- ⚪ `web/src/lib/useArticleStream.ts:36`, the `polling && failures > 3` branch means the first poll-mode reopen waits 20 s, not the 30 s `STREAM_RETRY_WHILE_POLLING_MS`. This matches AC-13's ladder, but the constant's name suggests otherwise.
- ⚪ `web/src/lib/fold.ts:81`, `replaceResource` leaves `lastSeq` alone. This is correct today because the stream is closed whenever it runs, but the invariant is implicit. Add a comment.

## Strengths
- `foldEvent` is pure and dedupes by seq. `StreamController` closes the source, timers and fetches in one place. Every callback checks `source === this.source`, `disposed` or `signal.aborted`, so StrictMode and the stream and poll hand-off are safe.
- The router-state handoff is read in the `useState` initialiser (StrictMode safe) and cleared on mount. The announcer throttle correctly handles the status and progress effects running in the same tick.
- The OpenAPI document has one source (`openapi_document`), shared by the CLI and the served endpoint. It is cached, and CI checks that the generated types are current.
- `.pnpmfile.cjs` is narrow, explained and removable. The `api.ts` error mapping separates network, http and abort cleanly.

## Test coverage
Strong. The suite has unit tests for fold, api, announce and the stream hook (with a fake EventSource), page tests covering retry 202/409, and Playwright smoke tests. The untested paths are the minor gaps above: a failed settling read, a persistently failing poll, and an unrendered hash target.
