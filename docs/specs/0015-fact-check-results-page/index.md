# 0015. Fact check results page: paste, watch it live, read the proof

**Date**: 2026-12-23
**Status**: Accepted

## Summary

This spec builds the page people actually use. You paste an article on `/`, the page sends it, and you land on `/check/<id>`, where you watch it get checked live: the status moves along, highlights appear on the article as each verdict lands, and the summary shows at the end. Clicking a highlight jumps to its claim card, which shows the votes and their reasoning. The page is made from the parts spec 0013 already built, reads the stream from spec 0014, and keeps its state in one pure function that folds each message into the article, so it is easy to test. Two small backend changes support it: `/health` reports the article size limit, and the OpenAPI document lists the stream's event shapes so the frontend's types are generated, not typed by hand.

## Requirements

**User stories**:
- As a reader, I want to paste an article and get a link to its fact check, so that I can watch it, reload it, or come back to it later.
- As a reader, I want verdicts to appear on the article as they land, so that I see progress instead of a spinner.
- As a reader, I want to click a highlighted claim and see why it got its verdict, so that I can judge the evidence myself.
- As a reader, I want a failed check to tell me what went wrong and let me try again, so that one bad run is not a dead end.
- As a keyboard or screen reader user, I want the page's progress announced calmly and every control reachable, so that the live page works without a mouse or sight.

**Acceptance criteria** (the contract):

*Backend contract*

- **AC-1**: `GET /health` returns `{"status": "ok", "max_article_chars": <int>}`. `Health` in `api/schemas.py` gains `max_article_chars: PositiveInt`, filled from `settings.extract.max_article_chars` (the route takes `SettingsDep`). Every other health behaviour is unchanged (503 with `Retry-After` when the store is down). A unit test sets `FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS` to 1234 and reads 1234 back.
- **AC-2**: The OpenAPI document lists the stream's payloads. A function `openapi_document() -> dict[str, Any]` in `api/app.py` builds the document from `router.routes` with FastAPI's `get_openapi`, passing the same `title` and `summary` `create_app` uses and FastAPI's default `version` (`"0.1.0"`), so nothing else in today's document changes, then adds `StatusEvent`, `ExtractionEvent`, and `EndEvent` to `components.schemas` (through `pydantic.json_schema.models_json_schema` in serialization mode, with `ref_template="#/components/schemas/{model}"`, so `ExtractionEvent` points at the existing `ClaimOut` and `ExtractionInfo`). The events route's `description` names which `event:` carries which schema (`snapshot` `ArticleResource`, `status` `StatusEvent`, `extraction` `ExtractionEvent`, `claim` `ClaimOut`, `report` `ReportOut`, `end` `EndEvent`). `create_app` sets `app.openapi` to return that document (built once, cached), so `/openapi.json` and the function always agree. A unit test asserts the three names are present, that every `$ref` in the document resolves, and that `ClaimOut` and `ArticleResource` keep those exact names (no `-Output` suffix).
- **AC-3**: `uv run factcheck openapi` prints `openapi_document()` as JSON (2 space indent, a trailing newline) to stdout, needs no database URL and no API key, and exits 0. Its output is committed as `web/openapi.json`. A Python unit test parses `web/openapi.json` and fails when it differs from `openapi_document()` (a parsed comparison, so key order never matters), with the message `web/openapi.json is stale: run uv run factcheck openapi > web/openapi.json`.
- **AC-4**: `openapi-typescript` is a `web/` dev dependency (pinned in `pnpm-lock.yaml`), with a script `gen:api` that runs `openapi-typescript openapi.json -o src/lib/api.gen.ts`. The generated file is committed. Both `web/openapi.json` and `src/lib/api.gen.ts` are excluded from Biome (`files.includes` in `biome.json` gains `!openapi.json` and `!src/lib/api.gen.ts`), since neither is written in Biome's format. After a FastAPI or Pydantic upgrade, regenerate both, because the document can change even when no model did. The web CI job runs `pnpm gen:api` and then `git diff --exit-code src/lib/api.gen.ts`. `web/src/lib/api.ts` exports named aliases for the generated schemas it uses (`ArticleResource`, `SubmittedArticle`, `ClaimOut`, `ReportOut`, `StatusEvent`, `ExtractionEvent`, `EndEvent`, `Health`) and a pure `toClaimView(claim: ClaimOut): ClaimView`. `Vote` in `lib/verdict.ts` gains optional `selfConfidence: number | null`, `reasoning: string | null`, `errorType: string | null`, `model: string`, and `promptId: string` (optional, so `/design` and the sample keep working), and `toClaimView` fills them from `VoteOut`. A Vitest type test (`expectTypeOf`) fails when `Verdict`, `ClaimStatus` (the generated `ClaimState`), `ArticleStatus`, `Confidence` (the generated `ConfidenceLabel`), or `VoteStatus` in `lib/verdict.ts` differ from the generated unions.

*Home page (`/`)*

- **AC-5**: `/` shows, in order: the headline and the intro paragraph (kept from today's home page), the paste box, then the "A proof, marked up" sample section (kept). The "Run it today" CLI card and its copy about "the next release" are removed (the masthead already links to `/design`). On mount the page calls `GET /health` once. While that is in flight the paste box area shows "Getting ready…" in the record voice. On success, `PasteBox` renders with `maxChars` set to `max_article_chars`. On a 503 it shows, in a `role="alert"` line, "The server's database is down." and a secondary `Button` "Try again" that calls `/health` again; on a network error or any other status, "Couldn't reach the server." with the same button. No paste box renders until `/health` succeeds.
- **AC-6**: Submitting sends `POST /articles` with `{"body": <text>}`. While the request is in flight, `PasteBox` gets `submitting` (AC-23): the submit button is disabled and reads "Sending…", so a double click cannot send twice. On 202 or 200 the page navigates to `/check/<id>` with router state `{ submitted: SubmittedArticle }`. The text is sent as typed; the server canonicalises it.
- **AC-7**: A submit error never loses the text. On 413, 422, or 503 the page shows the response's `detail` when it is a string, else "The server refused the article.", in a `role="alert"` line under the paste box. On a network error it shows "Couldn't reach the server." The pasted text stays, and the submit button is enabled again.

*Result page (`/check/:id`): loading*

- **AC-8**: The route is `/check/:id` (it reuses no API path or `/assets`). When `id` does not match `^[0-9a-f]{64}$`, the page shows the not found view with no request. Otherwise the start state comes from router state `submitted` when it is there and its `id` matches; the page reads it in a `useState` initialiser (never in an effect, so React StrictMode's double effect run in dev cannot lose it) and then clears it in an effect with `navigate(pathname + hash, { replace: true, state: null })`, so a reload neither reuses a stale resource nor shows the duplicate note again. With no router state, the page calls `GET /articles/{id}`: 404 shows the not found view; 503 shows "The server's database is down." and a "Try again" button; a network error shows "Couldn't reach the server." with the same button; while waiting it shows "Loading the fact check…". The not found view reuses `NotFoundPage`'s look with the heading "No fact check with that ID." and the link "Check an article" to `/`.
- **AC-9**: When the start state came from router state and `submitted.created` is false, a handwritten note above the proof says "Already checked, showing the stored result." It never shows after a reload or on a direct visit.

*Result page: composition*

- **AC-10**: `/check/:id` shows, top to bottom:
  1. a header: an `h1` "Fact check", the `StatusLine`, and the `Stamp` (which renders nothing before `done` or `failed`);
  2. the notes that apply, in this order: the duplicate note (AC-9), "Live updates paused, checking every few seconds." while polling (AC-14), the extraction notes (AC-17);
  3. for a `failed` article, the error block with the retry button (AC-18);
  4. the `SummaryBox` only when `status` is `done` and `report` is set (its `summary`); the API returns a stored report whatever the status, so a retried article that is `queued` again may still carry its old report, and the page must not show it;
  5. the proof: `ProofLayout` over `body` and the claims (no marks while `claims` is null, so the plain article shows from the first paint);
  6. the claim list (AC-20), when `claims` is a non empty list.
  The article body is always visible, in every status.

*Result page: live data*

- **AC-11**: A pure `foldEvent(state: ResultState, message: StreamMessage): ResultState` in `web/src/lib/fold.ts` applies one stream message, matching spec 0014's test fold:
  - `snapshot` replaces `resource` whole and sets `lastSeq` to the message id;
  - any other message whose id is not above `lastSeq` is ignored (returns the same state object), so a repeated delivery changes nothing;
  - `status` replaces `status`, `attempts`, `next_attempt_at`, and `error`;
  - `extraction` sets `extraction` and `claims` (every claim `pending`);
  - `claim` replaces the claim with the same `id` (a claim id not in the list is ignored) and adds its id to `liveIds`;
  - `report` sets `report`;
  - each applied message sets `lastSeq` to its id.
  `end` carries no id (spec 0014 AC-14) and never goes through `foldEvent`: `StreamMessage` covers only `snapshot`, `status`, `extraction`, `claim`, and `report`, and the hook handles `end` itself (AC-12).
  `totals` is never read from deltas: a pure `deriveTotals(claims)` counts each claim by `claimState` (spec 0013: `verified` with a null verdict counts as `failed`), and the page uses it for `StatusLine` and `Stamp` in every state.
- **AC-12**: A hook `useArticleStream(id, start)` in `web/src/lib/useArticleStream.ts` owns the connection. It opens no stream when the start state's `status` is `done` or `failed`. Otherwise it opens `new EventSource("/articles/<id>/events")`, parses each message's `data` as JSON, and dispatches it to `foldEvent`. On `end` it calls `close()`, opens nothing more, and makes one `GET /articles/{id}` that replaces `resource` (keeping `liveIds`), so the final state is right even if the last `status` message was missed; if that `GET` fails, the folded state stays. On unmount it closes the stream and clears every timer; under React StrictMode the first mount's stream is closed by that cleanup, so at most one stays open. The hook returns `{ state, restart }`: `restart(resource)` closes any open stream and clears timers, replaces `resource`, clears `liveIds`, resets `lastSeq` to 0, the failure count, and the delay, then opens a new stream unless the status is `done` or `failed`. A Vitest case renders the page inside `<StrictMode>`. The browser's own reconnect after a dropped connection (it resends `Last-Event-ID`) needs no code.
- **AC-13**: When the stream reports an error with `readyState === EventSource.CLOSED` (a 503 or 404, which `EventSource` never retries), the hook opens a new `EventSource` after 5 s, then 10 s, then 20 s, then every 30 s. A new `EventSource` always starts with a snapshot (no `Last-Event-ID` is sent), which replaces the state. Any message received resets the failure count and the delay; `onopen` alone does not, so a stream that opens and then is refused still counts. An error while `readyState` is `CONNECTING` does nothing (the browser is already retrying, with `Last-Event-ID`). Timers are plain `setTimeout`, with no special handling for a hidden tab.
- **AC-14**: After 3 such failures in a row, the hook falls back to polling: `GET /articles/{id}` every 5 s, each answer replacing `resource` (keeping `liveIds`), and the page shows the "Live updates paused" note. While polling, it tries to open the stream again every 30 s; the first message it receives stops polling and hides the note. Polling stops for good when a poll returns `done` or `failed`. A failed poll (503 or network) is skipped and the next one runs on time.
- **AC-15**: A claim whose tally arrived by a live `claim` message (its id is in `liveIds`) draws its mark in (`animateIn`, about 400 ms, spec 0013 AC-10); claims that came in a snapshot or a poll render finished. Under `prefers-reduced-motion: reduce` nothing animates.

*Result page: every state*

- **AC-16**: Status wording. `StatusLine` gets `claimsDone` and `claimsTotal` from `deriveTotals` once `claims` is set (done = supported + refuted + unverifiable + failed, total = done + pending), and neither before. When `status` is `queued` and `attempts > 0`, it shows "Hit a snag, trying again at <time> (attempt <attempts + 1>)", where `<time>` is `next_attempt_at` in the browser's time zone and locale (`Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" })`), or "Hit a snag, trying again now (attempt <attempts + 1>)" when that time has passed or is null. A first queue (`attempts == 0`) shows the usual "checking…". The page sets one timer for `next_attempt_at` (cleared on change and unmount), so the wording switches to "trying again now" when that time passes without waiting for another message.
- **AC-17**: Extraction flags. With `no_claims` in `extraction.flags`, the article shows unmarked, a handwritten note says "No checkable factual claims found in this article.", and the claim list is left out. With `many_claims`, a handwritten note says "This article has a lot of claims, so checking takes a while." Both notes are the same component (a `MarginNote` style handwritten line, not a new look).
- **AC-18**: A `failed` article shows the "COULD NOT FINISH" stamp, an error block with `error.type` in the record voice and `error.message` (when set) in print, and a primary `Button` "Try again". Clicking it disables the button ("Trying again…") and calls `POST /articles/{id}/retry`:
  - 202: the page calls `restart(response)`, which opens a new stream (it starts with a snapshot);
  - 409 (the article is no longer `failed`, for example retried elsewhere): the page calls `GET /articles/{id}` and then `restart(thatResource)`;
  - 503 or a network error: an inline `role="alert"` line with the same wording as AC-7, and the button enabled again.
  Partial results stay visible under the error: a claim that got a verdict before the failure keeps its mark.
- **AC-19**: A claim with `span_start` null, or one that `segmentArticle` left no characters (every word belongs to a shorter claim, spec 0013 AC-19 as amended 2026-12-23), shows as an `UnplacedClaimNote` after the article (spec 0013, as `ProofLayout` already does), still has its card in the claim list, and its card has no "show in the article" link (`placed={false}`).

*Claim list and click to claim*

- **AC-20**: The claim list is a section with the `h2` "Claims (<count>)" and one `ClaimCard` per claim, in `idx` order. It never reorders while verdicts arrive, and a card keeps its DOM node across updates (keyed by claim `id`), so focus and scroll stay put. Each card shows what spec 0013 gives it (label, tally, confidence word, note), plus, once `votes` is set, a native `<details>` whose `<summary>` reads "Show the <K> votes" (at least 44px tall). Opened, it lists each vote in `sample_idx` order in the record voice: "Vote <sample_idx + 1>: <verdict>, self confidence <self_confidence to 2 decimals>" (the confidence part left out when null), then its `reasoning` when set, then `<model> · <prompt_id>`; a failed vote reads "Vote <n>: failed (<error_type>)". The open or closed state survives updates to the card.
- **AC-21**: Clicking a mark (its link is `#claim-<id>`, spec 0013) scrolls to that claim's card, moves focus to it (the card has `tabIndex={-1}`), and draws the card as selected: its `RoughShape` box in `--stamp-ink` with the `ink` stroke, through a new `selected` prop. The card's "show in the article" link (`#mark-<id>`) goes back and focuses the mark. A hook `useHashTarget()` listens to `hashchange` and reads the hash on mount, so a direct visit to `/check/<id>#claim-<cid>` selects that card once it renders (after the snapshot or the extraction), then calls `scrollIntoView()` and `focus({ preventScroll: true })` on it once, because the browser's own scroll ran before the card existed. When the target leaves the page (a snapshot without it, or `no_claims` hiding the list), focus is left where it is and the hash stays. Only one card is selected at a time; a hash that names no element changes nothing.

*Accessibility*

- **AC-22**: Announcements. On this page `StatusLine` renders with `announce={false}` (AC-23), and the page owns one visually hidden `role="status"` (polite) region that announces:
  - each status change at once: `queued` "Queued for checking", `extracting` "Finding the claims", `verifying` "Checking <total> claims", `synthesising` "Writing the summary", `done` "Checked: <S> supported, <R> refuted, <U> unverifiable" plus ", <F> failed" when F > 0, `failed` "Could not finish: <error.type>";
  - progress "<done> of <total> claims checked" at most once every 5 s (constant `ANNOUNCE_EVERY_MS`), only when the count changed since the last announcement, never after `done` or `failed`.
  The region renders empty and receives the first status 500 ms after mount, so a screen reader does not swallow an announcement already in the region when it appears. Single verdicts are not announced. A test with fake timers checks the throttle.
- **AC-23**: Component changes, each shown in its new state on `/design` (with its own heading, per spec 0013 AC-12) and recorded in `design.md`'s component inventory:
  - `PasteBox` gains `submitting?: boolean` (disables submit, the button reads "Sending…");
  - `StatusLine` gains `retry?: { attempt: number; at: Date | null } | null` (the AC-16 wording) and `announce?: boolean` (default true; false drops `role="status"`);
  - `ClaimCard` gains `selected?: boolean` (AC-21), `showVotes?: boolean` (default true: the `<details>` of AC-20), and `tabIndex={-1}` on its `<article>`;
  - `Vote` in `lib/verdict.ts` gains the optional detail fields of AC-4, which `ClaimCard`'s vote list reads;
  - `ProofLayout` gains `animateIds?: ReadonlySet<string>` (marks whose claim id is in it draw in; the existing `animateIn` still animates all).
  Nothing else in `web/src/components/` changes. Every rule in `web/AGENTS.md` still holds (tokens only, native controls, the global focus ring, motion behind `motion-safe:`, real spaces between inline elements).
- **AC-24**: Every page state has zero axe violations under Vitest (paper theme, the contrast rule off as in spec 0013): home loading, home ready, home over the limit, home submit error, home health error, result loading, not found, `queued`, retrying, `extracting` (no claims yet), `verifying` with mixed claims, `done`, `done` with failed claims, `done` with `no_claims`, `failed` with partial claims, retry error, and polling. Each page sets its title with React 19's `<title>`: "factcheck" on `/`, and on `/check/:id` "Checking… · factcheck", "Checked · factcheck", "Partly checked · factcheck", "Could not finish · factcheck", or "Not found · factcheck".

*Proof*

- **AC-25**: Vitest tests beside their sources cover: `foldEvent` (each kind, dedupe by id, a snapshot after deltas, unknown claim id), `deriveTotals`, `toClaimView`; the hook with a fake `EventSource` and fake timers (open, fold, `end` closes, unmount closes, the 5/10/20/30 s reopen delays, the switch to polling after 3 failures, polling stops at `done`, a message stops polling); the home page with a mocked `fetch` (AC-5 to AC-7); the result page states of AC-24; the retry flows of AC-18; click to claim and the hash on load (AC-21); and the announcer throttle (AC-22).
- **AC-26**: The scope's "Done when" as a Playwright test, `e2e/results.spec.ts`, on the built page (`vite preview`), with `page.route` answering `/health`, `POST /articles`, `GET /articles/{id}`, `POST /articles/{id}/retry`, and `/articles/{id}/events` from fixtures in `e2e/fixtures.ts`. The fixtures are typed with the generated types and built from the committed sample article, with span offsets from `indexOf`. The test:
  - pastes the sample, submits, and lands on `/check/<id>`;
  - gets an events body of a snapshot (`queued`), then `status`, `extraction`, one `claim` per claim (including one with `span_start` null), `report`, and `end`, and sees every mark, the unplaced note, the summary, and the CHECKED stamp;
  - clicks a mark, sees its card focused with a solid outline at least 3px wide, and opens its votes;
  - loads a `failed` fixture, sees the error and partial marks, clicks "Try again", and sees the new stream run to `done`;
  - loads an unknown ID (404) and sees the not found view;
  - runs axe in light and dark on the finished page, checks it does not scroll sideways at 360px, and checks `document.getAnimations()` is empty under reduced motion.
  Each claim shows twice (its margin note and its card), so assertions about a claim find it inside the claim list section (`getByRole("region", { name: /Claims/ })`) or the proof, never page wide.
  `pnpm check:dist` still passes.

## Decision

**Chosen option**: Option 1: A routed paste page and result page, started from a snapshot and kept live by folding stream messages through one pure function.

`/` submits and navigates to `/check/<id>`. The result page starts from the submit response or `GET /articles/{id}`, folds `GET /articles/{id}/events` messages into its state with `foldEvent`, falls back to polling when the stream keeps failing, and renders spec 0013's components, with types generated from the OpenAPI document.

**Implementation skills**: `react-router-declarative-mode` (`remix-run/agent-skills`, `.agents/skills/react-router-declarative-mode/`, the `/check/:id` route, `useParams`, router state) · `vercel-react-best-practices` (`vercel-labs/agent-skills`, `.agents/skills/vercel-react-best-practices/`, stable keys and memoised derived state during live updates) · `vitest` (`antfu/skills`, `.agents/skills/vitest/`, fake timers and type tests) · `playwright-best-practices` (`currents-dev/playwright-best-practices-skill`, `.agents/skills/playwright-best-practices/`, `page.route` mocking and axe) · `accessibility` (`addyosmani/web-quality-skills`, `.agents/skills/accessibility/`, live regions and focus management) · `fastapi` (`fastapi/fastapi`, `.agents/skills/fastapi/`, the OpenAPI customisation and the health field) · `pnpm` (`antfu/skills`, `.agents/skills/pnpm/`, adding the dev dependency)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**: no schema change and no new stored data. The page holds one client state value per open result:

| Field | Type | Source |
|---|---|---|
| `resource` | `ArticleResource` (generated) | the submit response, `GET /articles/{id}`, a `snapshot`, a retry response, or a poll; then patched by `foldEvent` |
| `lastSeq` | number | 0 until the first `snapshot`; then the id of the last applied message |
| `liveIds` | `ReadonlySet<string>` | claim ids whose tally arrived by a live `claim` message (AC-15) |
| `connection` | `"idle" \| "open" \| "reopening" \| "polling" \| "closed"` | the hook (AC-12 to AC-14); `polling` shows the note |

`totals`, the status counts, and the stamp are derived from `resource.claims` on render, never stored.

**State transitions**: the article's status machine is unchanged (specs 0007, 0008). The connection moves `idle → open` (stream opened) `→ closed` (on `end`, or at start when the article is already finished); `open → reopening` (error with `CLOSED`) `→ open` (a message arrives) or `→ polling` (the third failure in a row); `polling → open` (a stream message arrives) or `→ closed` (a poll returns `done` or `failed`). Unmount closes from any state.

**API surface** (what the page calls, and the two backend changes):

| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `/health` (changed) | GET | none | `{status, max_article_chars}` | none (localhost) | 503 store down |
| `/articles` | POST | `body: string` (req) | `SubmittedArticle` (202 new, 200 stored) | none | 413 too large · 422 empty or invalid · 503 |
| `/articles/{id}` | GET | `id` (path) | `ArticleResource` | none | 404 · 503 |
| `/articles/{id}/events` | GET (SSE) | `id`; `Last-Event-ID` (the browser sets it) | `snapshot`, `status`, `extraction`, `claim`, `report`, `end` (spec 0014) | none | 404 · 503 (both seen only as `CLOSED`) |
| `/articles/{id}/retry` | POST | `id` | `ArticleResource` (202) | none | 404 · 409 not failed · 503 |
| `/openapi.json` (changed) | GET | none | gains `StatusEvent`, `ExtractionEvent`, `EndEvent` | none | none |
| `factcheck openapi` (new) | CLI | none | the OpenAPI JSON on stdout | none | none (exit 0) |
| `/` and `/check/:id` | frontend routes | `id` (path), `#claim-<id>` (hash), router state `submitted` | the pages | none | not found view for a malformed or unknown id |

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| Paste box | the limit | `GET /health` `max_article_chars` ← `settings.extract.max_article_chars` (AC-1) |
| Submit | where to go | `SubmittedArticle.id` |
| Submit | the duplicate note | `SubmittedArticle.created == false`, from router state, read once (AC-8, AC-9) |
| Submit or retry error | the message | the response's `detail` when it is a string; else the fixed wording in AC-7 |
| Result start | the first state | router state `submitted` (when its `id` matches), else `GET /articles/{id}` |
| Whether to stream | open or not | the start state's `status` not `done` or `failed` |
| Stream dedupe | `lastSeq` | the `snapshot` message's `id` (its `event_seq`), then each applied message's `id` |
| Live updates | status, claims, report | `foldEvent` over the messages of spec 0014 |
| Header | status words, claims done of total | `resource.status`; `deriveTotals(resource.claims)` |
| Retry wait | attempt number, time | `resource.attempts + 1`; `resource.next_attempt_at` in the browser's time zone and locale |
| Stamp | which stamp, failed count | `resource.status`; `deriveTotals(...).failed` |
| Error block | type, message | `resource.error.type`, `resource.error.message` |
| Notes | flags | `resource.extraction.flags` |
| Summary | the text | `resource.report.summary` |
| Proof | marks, placement | `ProofLayout` over `resource.body` and `toClaimView(...)` of each claim; unplaced from `segmentArticle` (spec 0013) |
| Proof | which marks draw in | `liveIds` |
| Claim card | number, label, tally, confidence, note | spec 0013's value sourcing over `ClaimView` |
| Claim card | each vote line | `ClaimOut.votes[]`: `sample_idx`, `verdict`, `self_confidence`, `reasoning`, `error_type`, `model`, `prompt_id` |
| Claim card | selected | the URL hash `#claim-<id>` (`useHashTarget`) |
| Reopen delays, polling | 5, 10, 20, 30 s; 3 failures; 5 s poll; 30 s stream retry while polling | constants `REOPEN_DELAYS_MS`, `FAILURES_BEFORE_POLL`, `POLL_MS`, `STREAM_RETRY_WHILE_POLLING_MS` in `useArticleStream.ts` |
| Announcements | the words, the 5 s throttle | AC-22's wording; `ANNOUNCE_EVERY_MS` |
| Page title | the words | AC-24, from `resource.status` and `deriveTotals(...).failed` |
| Types | every API shape | `web/src/lib/api.gen.ts`, generated from `web/openapi.json` ← `openapi_document()` |

**Key invariants**:
- The page never computes a verdict, a span, or an ID. It shows what the API sent, and derives only counts.
- One state, one way in: every change to the result goes through `foldEvent` or a whole `resource` replacement (start, snapshot, poll, retry).
- A message is applied at most once (the id check), and a `snapshot` always wins over what came before it.
- The claim list order is `idx` and never changes. Cards are keyed by claim `id`.
- The article body shows in every status. A mark never covers or moves the text (spec 0013).
- At most one `EventSource` is open per page, and none after `end`, after unmount, or for a finished article.
- Generated types are never edited by hand. `web/openapi.json` and `api.gen.ts` change only through `factcheck openapi` and `pnpm gen:api`, and both CI jobs check it.
- Frontend routes reuse no API path (`/articles`, `/health`) or `/assets`.

**Security model**: unchanged from specs 0010, 0013, and 0014. One trusted local user, no auth, no CORS: the page is same origin, served by `factcheck serve` on `127.0.0.1`, and the CSP's `connect-src 'self'` allows its `fetch` and `EventSource` calls. The new thing is that submitting, which spends LLM money, is now one click away in a browser. That stays acceptable only while the server binds to localhost; the scope's deferred "API auth, CORS, and rate limiting" item must land before any wider exposure. Article text, claims, and model reasoning are shown with React's default escaping, never as raw HTML. `max_article_chars` is not a secret. No new request leaves the machine (`check:dist`).

**Configuration required**: none. `max_article_chars` reads the existing `FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS`.

**Critical test scenarios**:
- Happy path: paste, submit, land on `/check/<id>`, watch the stream fill in the marks, summary, and CHECKED stamp, verifies **AC-6**, **AC-10**, **AC-11**, **AC-12**, **AC-26**.
- Failure case: the stream is refused three times; the page reopens at 5, 10, and 20 s, switches to polling with the note, and recovers when a stream opens, verifies **AC-13**, **AC-14**.
- Failure case: a `failed` article with partial verdicts shows the error and keeps its marks; "Try again" restarts it live; a 409 refetches, verifies **AC-18**.
- Edge case: a duplicate delivery of a `claim` message changes nothing, and a snapshot after deltas replaces the state, verifies **AC-11**.
- Edge case: a claim with no span is listed and noted but never marked; `no_claims` hides the list, verifies **AC-17**, **AC-19**.
- Edge case: a malformed ID makes no request; an unknown one shows the not found view, verifies **AC-8**.
- Auth/permission: none by design (localhost only). The page adds no route the API does not already expose, verifies **AC-8** (routes) and the security model.

## Build plan

Skateboard: the first milestone is the usable whole (paste, watch it live, read the result) on the happy path. Then it learns every state, then it survives a bad connection, then it gets its full proof.

**Milestone 1: Paste and watch it live** (the skateboard rolls)
1. `Health.max_article_chars` and the health route reading settings, with its unit test, satisfies **AC-1**.
2. `openapi_document()` with the three event schemas, `app.openapi` wired to it, the `factcheck openapi` command, the committed `web/openapi.json`, and the two Python tests, satisfies **AC-2**, **AC-3**.
3. `openapi-typescript`, the `gen:api` script, the generated `api.gen.ts`, the Biome ignore, `lib/api.ts` with `toClaimView`, and the type equality test, satisfies **AC-4**.
4. `lib/fold.ts` (`foldEvent`, `deriveTotals`) with unit tests, and the `Vote` detail fields in `toClaimView`, satisfies **AC-4**, **AC-11**.
5. `useArticleStream` with open, fold, `end` (and its settling `GET`), unmount, `restart`, and the StrictMode test (no reopen yet), satisfies **AC-12**.
6. The home page: health load and errors, `PasteBox` with `submitting`, submit and navigate, satisfies **AC-5**, **AC-6**, part of **AC-23**.
7. The `/check/:id` route and result page: start state from router state or `GET`, the composition of AC-10, the claim list in `idx` order, satisfies **AC-8**, **AC-10**, **AC-20** (cards without votes yet).

**Milestone 2: Every state**
8. Submit errors and the duplicate note, satisfies **AC-7**, **AC-9**.
9. Not found, store down, and loading views, satisfies **AC-8**.
10. `StatusLine` `retry`, the retry wait wording with its timer, and the counts from `deriveTotals`, satisfies **AC-16**, part of **AC-23**.
11. Extraction flag notes, satisfies **AC-17**.
12. The failed view, the error block, and the retry flows, satisfies **AC-18**.
13. Unplaced claims with `placed={false}`, satisfies **AC-19**.
14. `ClaimCard` `showVotes` with the `<details>` vote list, satisfies **AC-20**, part of **AC-23**.
15. `ClaimCard` `selected` and `tabIndex`, `useHashTarget`, focus on hash, satisfies **AC-21**, part of **AC-23**.
16. `ProofLayout` `animateIds` and `liveIds`, satisfies **AC-15**, part of **AC-23**.

**Milestone 3: A bad connection**
17. Reopen with 5/10/20/30 s delays and the polling fallback with its note, satisfies **AC-13**, **AC-14**.

**Milestone 4: Accessible and proven**
18. `StatusLine` `announce`, the page's announcer with the throttle, and the page titles, satisfies **AC-22**, **AC-24**.
19. Every new component state on `/design` and in `design.md`'s inventory, satisfies **AC-23**.
20. The Vitest suite of AC-25, including axe over every state of AC-24, satisfies **AC-24**, **AC-25**.
21. `e2e/fixtures.ts` and `e2e/results.spec.ts`, and the `gen:api` diff check in the web CI job, satisfies **AC-4**, **AC-26**.

## Consequences

**Positive**:
- The demo is finally usable end to end in a browser: paste, watch, read, retry.
- One pure fold keeps the live page testable without a browser, and matches the fold spec 0014's server test already proves, so client and server agree on what a stream means.
- Generated types and two drift checks mean a change to a Pydantic model breaks the frontend build, not the demo.
- A result has a real URL, so a reload, a second tab, or a shared link all work, started from a snapshot.

**Negative / tradeoffs**:
- Two committed generated files (`web/openapi.json`, `api.gen.ts`) and a two step regenerate (Python, then Node) whenever the API's shapes change. CI catches a forgotten step, but you have to run both.
- `EventSource` cannot set headers, so every manual reopen starts from a full snapshot rather than resuming. A big article resends its body each time; fine on localhost.
- `EventSource` hides the status code of a refused stream, so a 404 and a 503 look the same after the start. The page treats both as transient, which is right only because articles are never deleted.
- Polling sends the whole article every 5 s while the stream is down. It only runs after three refusals.
- Submitting spends money in one click, with no auth. Acceptable only on localhost (see the security model).
- Five components gain props, so `/design` and `design.md` grow; the spec 0013 tests must keep passing.

**Neutral**:
- No new runtime dependency; `openapi-typescript` is dev only.
- No schema change and no migration.
- The CLI gains one command (`factcheck openapi`), which `/sync` adds to the commands list.

## Follow-up

- [ ] Record via `/sync`: in `web/AGENTS.md`, the `/check/:id` route, `lib/fold.ts`, `lib/useArticleStream.ts`, `lib/api.ts` and the generated `api.gen.ts` (never edited by hand, regenerate with `uv run factcheck openapi > web/openapi.json` then `pnpm --dir web gen:api`), and `e2e/results.spec.ts`; in root `AGENTS.md`, the `factcheck openapi` command and `gen:api`.
- [ ] Close spec 0013's two feature 16 follow ups (the paste box limit, generated types) and spec 0014's results page contract follow up once this ships.
- [ ] "API auth, CORS, and rate limiting" (scope, from spec 0010) is still needed before any exposure beyond localhost; this page makes submitting easier, so it matters more now · needs a decision.
- [ ] A list of recent checks (there is no list endpoint today) · needs a decision if wanted.
- [ ] Per vote live updates (a tally filling one stroke at a time) stay out, as spec 0014 left them.
