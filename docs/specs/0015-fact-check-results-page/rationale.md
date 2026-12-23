# 0015. Fact check results page: rationale

The decision record for [index.md](index.md). `/develop` builds from `index.md` and can skip this file.

## Context

Everything the demo needs exists except the page itself. The API (spec 0010) takes an article and returns its result. The stream (spec 0014) pushes every status change and verdict in order, with a snapshot first and a resume after a drop. The design system (spec 0013) has every component the page needs, tested in every state, on `/design`. Today `/` is a placeholder that tells you to use the CLI. Scope row 16's "Done when" asks for the missing piece: you can submit an article, see verdicts arrive live, click a highlight to see its claim, and the page handles processing, failed, and `span=null` claims.

The forces are mostly about live data in a browser. `EventSource` (the browser's built in stream reader) reconnects by itself after a dropped connection and resends the last id it saw, but it gives up for good after a non 200 answer (spec 0014's 503 cap, or a 404). It hides the status code, and it can't send headers, so a reopen you start yourself always gets a fresh snapshot. An article can loop (a retry delay, a failed run that you retry), so the page sees many status changes, and the same message may arrive twice. A live list that reorders, or a card that remounts, takes keyboard focus and scroll with it. Screen readers hear every change to a `role="status"` region, so a verdict per second becomes noise.

Two loose ends from earlier specs land here. Spec 0013 left the paste box limit (`extract.max_article_chars`) as a prop with no real source, and suggested generating TypeScript types from `/openapi.json`. FastAPI's OpenAPI output does list `ArticleResource` and `ClaimOut`, but not the stream payloads (`StatusEvent`, `ExtractionEvent`, `EndEvent`): the events route documents only a generic `{data, event, id, retry}` item. Handwritten types for those would drift silently from the Pydantic models.

The constraints: one trusted local user, no auth, same origin serving on `127.0.0.1`, the Skateboard build approach, the Beta workflow tier, a design system with enforced rules (tokens only, native controls, the global focus ring, motion opt in), and a frontend with no server of its own. Without this feature the project's Release 5 has a design system and a stream but nothing that uses them.

## Options considered

### Option 1: Routed pages, a snapshot start, and a pure fold over the stream

`/` holds the paste box and navigates to `/check/<id>`. The result page starts from the submit response or a `GET`, opens the event stream unless the article is finished, and applies each message with one pure `foldEvent`. After repeated refusals it reopens with growing delays, then falls back to polling. Types come from the OpenAPI document through `openapi-typescript`, a dev only generator.

**Pros**:
- A result has a URL: reload, a second tab, and a shared link all work.
- The fold is a plain function, tested without a browser, and mirrors the fold spec 0014's server test already uses, so client and server mean the same thing by a stream.
- No new runtime dependency; the generator runs only at build time.
- Every failure path (refused stream, store down, retry race) has a named, tested response.

**Cons**:
- A small state machine for the connection (open, reopening, polling, closed) that has to be tested with fake timers.
- Two generated files to keep current, across a Python step and a Node step.
- More backend work than "just the page": a health field, an OpenAPI change, a CLI command.

### Option 2: Poll `GET /articles/{id}` every second, no stream

The page fetches the whole article on a timer until it is `done` or `failed`, and renders whatever it gets.

**Pros**:
- The least code by far: no connection states, no fold, no dedupe.
- No dependence on `EventSource` behaviour.

**Cons**:
- Wastes spec 0014, which was built for exactly this page, and sends the full article every second.
- Misses changes between ticks (a quick retry, a status it passed through), so the page can't truthfully show progress.
- "See verdicts arrive live" becomes "see them arrive in batches", and live draw in can't tell new from old.

### Option 3: A server state library (TanStack Query) with the stream writing into its cache

Query fetches and caches `GET /articles/{id}`; an effect opens the stream and patches the cached value with `setQueryData`.

**Pros**:
- Well known patterns for loading, errors, retries, and refetching on focus.
- Polling fallback is a setting (`refetchInterval`).

**Cons**:
- Adds about 13 KB and a second state model for one page that has one resource.
- Its retry and refetch behaviours have to be turned off or tamed so they don't fight the stream and resend snapshots.
- The fold still has to exist; the library only stores its result.

### Option 4: One page that swaps from paste to results in place

`/` shows the paste box, then replaces it with the result after submit, with no URL change.

**Pros**:
- One page, no routing, no router state.
- Nothing to clear after navigation.

**Cons**:
- A reload loses the article and its progress; a result can't be linked or reopened.
- Back does not undo a submit, which surprises people.

## Rationale

Option 1 wins because the hard part of this page is live data that must be right, not layout, and Option 1 makes correctness testable. The stream already guarantees order and gaplessness on the server. The client's only job is to apply each message once and in order, and a pure `foldEvent` with an id check does that in a few lines that Vitest can prove case by case, mirroring the fold spec 0014's database test uses. Polling (Option 2) throws that guarantee away, and a cache library (Option 3) adds a second state model and behaviours to suppress, without removing the fold.

The connection handling follows from how `EventSource` really behaves. It recovers from drops by itself, so the page adds nothing there. It gives up after a refusal and hides why, so the page reopens with growing delays and, after three refusals, polls so you never stare at a frozen page. Because a manual reopen can't send `Last-Event-ID`, it gets a snapshot, and the fold treats a snapshot as a whole replacement. That costs a resent body on localhost and keeps the logic simple. Treating a refused 404 as transient is safe only because articles are never deleted, which is recorded as a consequence.

Routes (`/` and `/check/<id>`) beat a page that swaps in place (Option 4) because a link that survives a reload is what makes the page usable for more than one sitting. The submit response travels in router state so the result renders at once, and the page clears it after reading so a reload can't reuse a stale copy.

The smaller calls: the size limit comes from `/health` because the page already depends on it, it adds no new path to `API_PREFIXES` or the dev proxy, and it can't go stale the way a hardcoded 50,000 would (a `/config` endpoint was the runner up, and is cleaner only if more client settings appear). The stream payloads go into the OpenAPI document rather than being handwritten (the runner up), because `/docs` then tells the truth too, and one generator covers every shape. The document is built by one function from `router.routes`, so the CLI export needs no store or database, and `/openapi.json` can't differ from the committed file. Announcements are throttled and status led, because a screen reader user needs to know progress, not every verdict as it lands (announcing each verdict was the runner up). The claim list stays in article order so it never moves under your focus (grouping by verdict was the runner up). Browser tests mock the API with `page.route` (a real server with a fake LLM was the runner up): the web CI job stays offline with no Python or Postgres, the server side of the stream is already proven against Postgres by spec 0014, and live timing is proven in Vitest with fake timers.

Auth stays deferred. The page is same origin on `127.0.0.1` and adds no route the API lacks, but it does make spending money one click away, so the scope's auth item is now more pressing and stays in Follow-up.
