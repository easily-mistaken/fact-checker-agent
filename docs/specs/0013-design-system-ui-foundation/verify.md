# Verify: Design system and UI foundation · spec 0013 · updated 2026-12-22
_Steps derived from spec 0013 acceptance criteria and its Value sourcing table. `/check verify` runs these; `/test` locks the durable ones._

Setup: `docker compose up -d`, `pnpm --dir web install`, `pnpm --dir web build`, then `uv run factcheck serve` (needs `FACTCHECK_DATABASE_URL`).

## UI / manual
- [x] Open `http://127.0.0.1:8000/design` directly (not via `/`) → the page loads, title "The editor's proof", every component has its own heading → AC-12, AC-14
- [x] Switch the OS to dark mode and reload `/design` → chalkboard theme; the Tokens section shows the dark values (for example `--paper` `#22262d`); there is no theme toggle → AC-3
- [x] Read `design.md` → it records both themes' colour tokens with contrast ratios, the three type voices and the type scale, spacing, radii and strokes, motion, the mark grammar, the component inventory with every state, and the accessibility rules → AC-1
- [x] In the VerdictMark section, look at the five states → supported highlighter band, refuted red strike, unverifiable wavy pencil underline, pending dotted underline, failed dashed box → AC-4
- [x] Select and copy a marked phrase in the ProofLayout article → the text is real and selectable, and the hidden "supported claim N" label is not in the copied text → AC-4
- [x] Check the "Wrapping across lines" sample → the highlight follows each line it wraps onto → AC-4
- [x] Reload `/design` several times → every hand drawn border, sign, and tally stroke looks exactly the same each time → AC-5
- [x] Resize the window → card and button borders stretch with their box and are never redrawn with new wobbles → AC-5
- [ ] With a screen reader (VoiceOver: VO+Shift+Down on a tally) → claim 2's tally reads "2 of 3 votes say supported, 1 failed"; claim 4's reads "1 of 3 votes say unverifiable, no majority"; claim 5's reads "votes not in yet"; claim 7's reads "all 3 votes failed" → AC-6
- [x] Look at the tallies → claim 1 (unanimous) has bold ink strokes; claim 2 has lighter pencil strokes with one dashed graphite stroke → AC-6
- [x] In PasteBox "Empty", type text → the count updates live ("N / 50,000 characters"); in "Over the limit" the count is red, says how many over, and the submit button is disabled → AC-7
- [x] StatusLine section → queued, extracting, verifying, synthesising say "checking…" with a looping pencil line; "verifying, with counts" says "checking… 3 of 8 claims done"; done says "checked"; failed says "could not finish" → AC-7, AC-10
- [x] Stamp section → CHECKED, PARTLY CHECKED · 1 CLAIM FAILED, PARTLY CHECKED · 2 CLAIMS FAILED, COULD NOT FINISH; nothing under "verifying" → AC-7
- [x] Press Tab from the top of `/design` → the skip link appears first; focus moves through controls in reading order, in ProofLayout a paragraph's marks before the next paragraph's; every focused element shows a solid stamp blue ring with a gap → AC-8
- [x] Press Enter on a mark in ProofLayout → the page jumps to that claim's card; press Enter on "Show in the article" → it jumps back to the mark → AC-4, AC-7
- [x] Turn on "Reduce motion" in the OS and reload → nothing draws in or loops; every mark and line shows finished → AC-10
- [x] With motion on, press "Replay the marks" → the highlight grows left to right, the strike and underline draw across, in about 400ms → AC-10
- [x] At 1280px wide, ProofLayout notes sit in a column beside their paragraph; at 800px they stack under it; at 360px nothing scrolls sideways → AC-11
- [x] In the browser's network panel on `/design` → every request goes to `127.0.0.1:8000`; fonts come from `/assets/` → AC-13

## Commands
- [x] `curl -sI http://127.0.0.1:8000/design` → 200, `content-type: text/html`, `cache-control: no-cache`, the `content-security-policy` from AC-14 → AC-14
- [x] `curl -sI http://127.0.0.1:8000/assets/<a file in web/dist/assets>` → 200 with its content type and `cache-control: public, max-age=31536000, immutable`; `/assets/missing.js` → 404 JSON → AC-14
- [x] `curl -s http://127.0.0.1:8000/articles/abc/extra` and `curl -s -H 'Accept: application/json' http://127.0.0.1:8000/design` → `{"detail":"Not Found"}` with 404 → AC-14
- [x] `curl -s -X POST -D - -o /dev/null http://127.0.0.1:8000/design` → 405 with `allow: GET, HEAD` → AC-14
- [x] `curl -s --path-as-is http://127.0.0.1:8000/assets/%2e%2e/%2e%2e/pyproject.toml` → 404, never the file → AC-14
- [x] `curl -sI http://127.0.0.1:8000/docs` → 200 with no `content-security-policy`; `/health`, `/articles/<id>`, `/openapi.json` answer as in spec 0010 → AC-14
- [x] Watch the `serve` log while requesting an asset and `/design` → `api.request` lines with `route=static` and `route=spa` → AC-14
- [x] `FACTCHECK_API__WEB_DIR=/nowhere uv run factcheck serve` → it starts, logs one `api.web_missing` warning with the path, `/health` works, `GET /` → 404 `{"detail": "frontend not built: run pnpm --dir web build"}` → AC-14
- [x] `pnpm --dir web dev` with `factcheck serve` running, then open `http://localhost:5173/health` → the API's JSON, through the proxy, with no CORS error → AC-17
- [x] `pnpm --dir web test` → token parity, contrast (both themes), colour literal, segments, component, and `/design` axe and keyboard tests pass → AC-1, AC-2, AC-3, AC-6, AC-8, AC-9, AC-19
- [x] Change one value in `web/src/styles/tokens.css` only, run `pnpm --dir web test` → the parity test fails; revert → AC-1
- [x] Lighten `--graphite` in both `tokens.css` and `design.md` to `#9a9fa8`, run the tests → the contrast test fails; revert → AC-2
- [x] Add `color: "#fff"` to any file in `web/src/components/`, run the tests → the colour literal test fails; revert → AC-3
- [x] `pnpm --dir web build && pnpm --dir web check:dist` → the build runs `tsc -b` first, and the check passes; add `<link href="https://fonts.googleapis.com/x">` to `web/index.html`, rebuild → the check fails; revert → AC-13, AC-15
- [x] `pnpm --dir web test:e2e` → 7 passed: axe clean in light and dark with different `--paper`, no animations under reduced motion, no sideways scroll at 360px, a solid 3px focus outline, a wrapping mark with 2 or more client rects → AC-9, AC-10, AC-11, AC-18
- [x] Move `web/node_modules` aside, commit a change under `web/` → the hook fails with "run pnpm --dir web install"; a Python only commit runs no web hook → AC-15
- [x] `uv run pytest` with no `web/dist` → green; no Node needed → AC-15
- [x] `docker build -t factcheck .` → succeeds; `docker run --rm --entrypoint sh factcheck -c 'command -v node; ls -l /app/web'` → no node, `dist` owned by `app`; the image's CMD is `factcheck serve` and it exposes 8000 → AC-16
- [x] `docker run --env-file .env -p 127.0.0.1:8000:8000 factcheck` → `/design` loads on your machine only → AC-16

## Value sourcing
- [x] Mark state: a claim `verified` + `supported` shows the band; `verified` + null verdict shows the dashed failed box; `pending` shows the dotted line (claims 1, 5, and a `claimState("verified", null)` test) → Value sourcing: mark state
- [x] Mark placement: claims 1 to 7 sit in the paragraph where their quote starts; overlapping spans keep the first and push the other to unplaced (`segments.test.ts`) → Value sourcing: place marks
- [x] Claim number: claim `idx` 0 reads "claim 1" in its mark label, margin note, and card → Value sourcing: the claim number
- [x] Link target: claim `hp-03`'s mark links to `#claim-hp-03`, and that card exists → Value sourcing: link target
- [x] Tally: votes out of `sample_idx` order are drawn sorted; `ok` strokes take the verdict colour, `failed` strokes are dashed graphite → Value sourcing: one stroke per vote
- [x] Tally weight: bold only when `agreement == 1.0`; `2/3` is pencil → Value sourcing: bold or light
- [x] Tally words: N, K, F, and "no majority" follow AC-6 (vary failed votes and splits in `verdict.test.ts`) → Value sourcing: its words
- [x] Confidence word: shown when `confidence` is set, absent for pending claim 5 → Value sourcing: the confidence word
- [x] Claim card: shows `text`, not the article quote (claim 1's card reads "…still operates every night.") → Value sourcing: the claim
- [x] Margin note: `justification` for a verdict; "checking…" for pending; "couldn't check this one" for failed → Value sourcing: the note text
- [x] Unplaced: claim 8 (no span) is unplaced with "couldn't find these words"; an overlap says "overlap a claim marked in the text" → Value sourcing: when to use it
- [x] Status line: with both counts it shows "N of M claims done"; with either null it shows "checking…" alone → Value sourcing: the status and claims done
- [x] Stamp: `failed` → COULD NOT FINISH even with failed claims; `done` with `failedClaims` 0 or null → CHECKED; `done` with 2 → PARTLY CHECKED · 2 CLAIMS FAILED → Value sourcing: which stamp
- [x] Summary box: shows the `summary` string it is given → Value sourcing: the summary
- [x] Paste box limit: `/design` passes 50,000; the over limit sample passes 200; an emoji counts as one character → Value sourcing: the limit
- [x] Shapes: the seed is FNV-1a 32 bit of the key, masked to 31 bits, 0 mapped to 1 (`seed.test.ts` reference vectors) → Value sourcing: their seed
- [x] Theme: follows `prefers-color-scheme` only → Value sourcing: paper or chalkboard
- [x] Motion: on only with `animateIn` and no reduced motion preference → Value sourcing: on or off
- [x] Serving: a relative `FACTCHECK_API__WEB_DIR` resolves against the directory you start `serve` in; the image uses `/app/web/dist` → Value sourcing: where the build is
- [x] Serving: page or JSON depends only on the path prefix and the `Accept` header (`application/json, */*` gets JSON; a browser's `text/html,…,*/*;q=0.8` gets the page) → Value sourcing: page or JSON for a miss

## Acceptance-criteria coverage
- AC-1: design.md read, parity test, token drift step · AC-2: contrast test, graphite step · AC-3: dark mode step, colour literal step
- AC-4: VerdictMark states, copy, wrapping, mark links · AC-5: reload and resize steps · AC-6: screen reader and tally steps
- AC-7: PasteBox, StatusLine, Stamp, mark and card links · AC-8: Tab step, keyboard tests · AC-9: Vitest axe, Playwright axe
- AC-10: reduced motion, replay · AC-11: widths step, e2e · AC-12: `/design` direct load · AC-13: network panel, check:dist
- AC-14: every curl step, log labels, missing build · AC-15: build, hooks, pytest without Node · AC-16: docker steps
- AC-17: dev proxy step · AC-18: test:e2e · AC-19: segments tests, placement step
