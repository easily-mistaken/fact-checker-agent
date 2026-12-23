# Verify: Fact check results page · spec 0015 · updated 2026-12-23
_Steps derived from spec 0015 acceptance criteria and its value sourcing table. `/check verify` runs these; `/test` locks the durable ones._

You can run the UI steps against a real `factcheck serve` (with `pnpm --dir web build` first, Postgres up, and a `factcheck worker` beside it, which spends LLM money), or against `pnpm --dir web dev` with the API on :8000.

## UI / manual
- [ ] Open `/` → the headline and intro, then "Getting ready…" briefly, then the paste box, then "A proof, marked up"; no "Run it today" card; the tab title is "factcheck" → AC-5
- [ ] Start serve with `FACTCHECK_EXTRACT__MAX_ARTICLE_CHARS=300`, open `/` → the count reads "0 / 300 characters"; paste 320 characters → red count, "20 over the limit", submit disabled → AC-1, AC-5 (value: the limit comes from settings through `/health`)
- [ ] Stop Postgres and open `/` → "The server's database is down." in an alert with "Try again"; stop serve entirely → "Couldn't reach the server."; start it again and click "Try again" → the paste box appears → AC-5
- [ ] Paste an article and click "Check this article" → the button reads "Sending…" and is disabled; you land on `/check/<id>` with no extra `GET /articles/<id>` in the network panel → AC-6, AC-8
- [ ] Watch `/check/<id>` with a worker running → status words move (queued, extracting, verifying with "N of M claims done", synthesising); the article text shows from the first paint; highlights draw in as each verdict lands; the summary and CHECKED stamp show at the end; the network panel shows one `/events` stream, closed after `end`, then one `GET /articles/<id>` → AC-10, AC-11, AC-12, AC-15
- [ ] Reload a finished `/check/<id>` → no `/events` request at all, marks render finished (no draw in), no duplicate note → AC-8, AC-12, AC-15
- [ ] Submit the same text again from `/` → "Already checked, showing the stored result."; reload → the note is gone → AC-9 (value: `created == false` from router state, read once)
- [ ] Open `/check/abc` → "No fact check with that ID." with no network request; open `/check/` plus 64 zeros → the same view after a 404; tab title "Not found · factcheck" → AC-8, AC-24
- [ ] Stop Postgres while a check is open → after three refusals (about 5 s, 10 s, 20 s apart) "Live updates paused, checking every few seconds." shows and `GET /articles/<id>` repeats every 5 s; start Postgres → the note goes away on the next stream message → AC-13, AC-14
- [ ] Force a retry wait (a worker hitting `LLMTimeout` once) → "Hit a snag, trying again at <your local time> (attempt 2)", switching to "trying again now" when that time passes; change the OS time zone and reload → the time follows it → AC-16 (value: `next_attempt_at` in the browser's time zone and locale)
- [ ] Check an article with no factual claims → "No checkable factual claims found in this article.", no marks, no claim list → AC-17
- [ ] Let a check fail (stop the worker's API key) → COULD NOT FINISH, the error type and message, partial marks kept; click "Try again" → "Trying again…", then the page goes live again; retry it from a second tab first → the first tab's click refetches (409) and goes live → AC-18
- [ ] A claim whose quote is not in the text → listed under "Claims not marked in the text" and in the claim list, its card has no "Show in the article" link → AC-19
- [ ] Click a highlight → its card scrolls into view, takes focus with the 3px ring, and its box turns stamp ink; "Show in the article" goes back and focuses the mark; open "Show the 3 votes" → each vote line, its reasoning, and `model · prompt`; let another verdict land → the list stays open and the page does not jump → AC-20, AC-21
- [ ] Open `/check/<id>#claim-<cid>` directly → that card is selected, scrolled to, and focused once it renders → AC-21
- [ ] With VoiceOver or NVDA on → the status is spoken half a second after load, each status change at once, progress "<done> of <total> claims checked" no more than every 5 s, never single verdicts → AC-22
- [ ] Check the tab title through a run → "Checking… · factcheck", then "Checked · factcheck" (or "Partly checked · factcheck" with a failed claim, "Could not finish · factcheck" when failed) → AC-24
- [ ] Open `/design` → the new states each under their own heading: PasteBox sending, StatusLine retry (a time, and now) and announce off, ClaimCard selected, with vote details, and without the vote list, ProofLayout drawing in only live marks → AC-23

## Commands
- [ ] `curl -s 127.0.0.1:8000/health` → `{"status":"ok","max_article_chars":50000}` (the configured limit) → AC-1
- [ ] `uv run factcheck openapi | diff - web/openapi.json` with no `FACTCHECK_DATABASE_URL` or `OPENAI_API_KEY` set → no output, exit 0 → AC-2, AC-3
- [ ] `curl -s 127.0.0.1:8000/openapi.json | jq '.components.schemas | keys'` → includes `StatusEvent`, `ExtractionEvent`, `EndEvent`, `ClaimOut`, `ArticleResource` → AC-2
- [ ] `pnpm --dir web gen:api && git diff --exit-code web/src/lib/api.gen.ts` → no diff → AC-4
- [ ] `uv run pytest tests/unit/test_api_openapi.py` → passes; edit a field in `web/openapi.json` → the stale message names `uv run factcheck openapi > web/openapi.json` → AC-1 to AC-3
- [ ] `pnpm --dir web test` → every Vitest file passes, including `fold`, `api`, `useArticleStream`, `HomePage`, `ResultPage` → AC-4, AC-11 to AC-14, AC-22, AC-24, AC-25
- [ ] `pnpm --dir web build && pnpm --dir web test:e2e && pnpm --dir web check:dist` → `results.spec.ts` and `design.spec.ts` pass, dist loads nothing from another host → AC-26

## Acceptance-criteria coverage
- AC-1 health curl, small limit step · AC-2 openapi diff, schema keys · AC-3 openapi diff, stale test · AC-4 gen:api diff, Vitest type test · AC-5 home steps · AC-6 submit step · AC-7 Vitest submit errors (and the over limit step) · AC-8 router state, malformed and unknown ID steps · AC-9 duplicate step · AC-10 live run step · AC-11 live run, Vitest fold · AC-12 live run, reload step · AC-13 and AC-14 Postgres stop step · AC-15 live run, reload step · AC-16 retry wait step · AC-17 no claims step · AC-18 failed and retry step · AC-19 unplaced step · AC-20 and AC-21 click to claim and direct hash steps · AC-22 screen reader step · AC-23 `/design` step · AC-24 titles step, Vitest axe · AC-25 Vitest command · AC-26 e2e command
