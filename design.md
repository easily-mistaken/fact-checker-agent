---
name: The editor's proof
source: spec 0013 (docs/specs/0013-design-system-ui-foundation/index.md)
tokens: web/src/styles/tokens.css
marks: web/src/styles/marks.css
---

# The editor's proof

The design system for the factcheck demo UI. The article stays in clean print, and the fact checker's marks are drawn over it by hand: a green highlighter, a red strike, a wavy pencil line, notes in the margin, tally strokes, and a stamp when the proof is done.

You can see every token and component, in every state, at `/design` (run `pnpm --dir web dev`, or build and run `factcheck serve`).

## Character

- **A proof on a desk, not a dashboard.** Warm paper, dark ink, a few marks in the margin. Calm by default; colour shows up only where a verdict lands.
- **Three voices, never mixed up.** Print for what came from the article, hand for what the checker said, typewriter for what the system recorded.
- **The text is sacred.** Marks are CSS on the real text. The article is never redrawn, moved, or covered.
- **Hand drawn, but steady.** Lines come from Rough.js with a seed from a stable key, so a shape looks the same every time you load the page.

## Build mandate

These are the rules a new page follows. They are recommendations in tone, but the tests enforce the ones marked (test).

1. Read colours only through tokens. No hex, `rgb(`, or `hsl(` literal in `web/src/components/` (test).
2. A verdict is always told three ways: mark shape, colour, and words (a sign and a label, or the hidden label in the mark). Colour alone never carries meaning.
3. Kalam (the hand) never sets a paragraph: notes are two sentences at most.
4. Labels and signs never sit on a fill. Text goes on `--paper` or `--paper-raised`.
5. `--rule` is for decorative hairlines only. Control borders and meaningful shapes use `--border` or stronger.
6. Every hand drawn shape is a `RoughShape` with a stable `seedKey` (the claim ID, or a fixed name for page furniture), and is `aria-hidden`.
7. Components take props and never fetch data.
8. Frontend routes never reuse an API path (`/articles`, `/health`) or `/assets`.

## Colour tokens

Token values are defined once, in `web/src/styles/tokens.css`. This table must match it exactly (test). The theme follows your operating system (paper by default, chalkboard when you ask for dark) until you use the theme toggle in the masthead. Your choice is saved in the browser and set as `data-theme` on `<html>`, where a second chalkboard block in `tokens.css` reads it (a test keeps the two chalkboard blocks equal).

| Token | Paper (light) | Chalkboard (dark) | Use |
|---|---|---|---|
| `--paper` | `#f6f1e6` | `#22262d` | page background |
| `--paper-raised` | `#fbf8f1` | `#2a2f37` | cards, paste box |
| `--ink` | `#1d2230` | `#ece8df` | text |
| `--stamp-ink` | `#24315e` | `#afc0f0` | stamps, focus ring, links, primary button |
| `--graphite` | `#5e6470` | `#b7bcc6` | unverifiable, pending, failed, secondary text |
| `--rule` | `#cfc7b6` | `#4a505a` | decorative hairlines only (under 3:1) |
| `--border` | `#7a7466` | `#8e95a1` | control borders and hand drawn shapes |
| `--supported` | `#2a7048` | `#9bd58a` | ✓ sign, supported label and tally |
| `--supported-fill` | `#cfe8b0` | `#3e5a33` | the highlighter band |
| `--refuted` | `#b8372a` | `#f08a7a` | ✗ sign, the strike, refuted label and tally |
| `--refuted-fill` | `#f6d3ca` | `#5a2e2a` | reserved for the sketchy strength; unused at the balanced strength |
| `--desk` | `#ddd2bd` | `#16181d` | the desk the page sheet lies on; no text ever sits on it |
| `--sheet-shadow` | `#3b2e1a38` | `#000000a6` | the sheet's and cards' shadows (with alpha); never a text colour |

## Contrast

Each ratio is computed from the token values (WCAG 2 relative luminance) and floored to one decimal, so the table never overstates a pair. A test recomputes every row and fails below the limit (test). The table holds exactly these pairs.

| Foreground | Background | Needs | Paper | Chalkboard | Why |
|---|---|---|---|---|---|
| `--ink` | `--paper` | 4.5 | 14.0 | 12.4 | text |
| `--ink` | `--paper-raised` | 4.5 | 14.9 | 11.0 | text on cards |
| `--graphite` | `--paper` | 4.5 | 5.2 | 7.9 | secondary text, unverifiable label |
| `--graphite` | `--paper-raised` | 4.5 | 5.6 | 7.0 | secondary text on cards |
| `--supported` | `--paper` | 4.5 | 5.3 | 8.8 | supported label |
| `--supported` | `--paper-raised` | 4.5 | 5.6 | 7.8 | supported label on cards |
| `--refuted` | `--paper` | 4.5 | 5.1 | 6.2 | refuted label |
| `--refuted` | `--paper-raised` | 4.5 | 5.4 | 5.5 | refuted label on cards |
| `--stamp-ink` | `--paper` | 4.5 | 11.1 | 8.4 | links, stamps |
| `--stamp-ink` | `--paper-raised` | 4.5 | 11.8 | 7.4 | links and buttons on cards |
| `--ink` | `--supported-fill` | 4.5 | 11.9 | 6.3 | highlighted article text |
| `--border` | `--paper` | 3 | 4.1 | 5.0 | control borders, hand drawn shapes |
| `--border` | `--paper-raised` | 3 | 4.3 | 4.4 | borders on cards |
| `--stamp-ink` | `--paper` | 3 | 11.1 | 8.4 | the focus ring |

## Type

Three voices, self hosted through Fontsource (nothing loads from another host).

| Voice | Face | Sets |
|---|---|---|
| Print | Newsreader | the article, headings, the summary, claim text |
| Hand | Kalam | the checker's notes, status words: two sentences at most, never a paragraph |
| Record | Courier Prime | labels, counts, stamps, buttons: bold, uppercase, tracked |

| Token | Value | Use |
|---|---|---|
| `--face-print` | `"Newsreader", Georgia, "Times New Roman", serif` | print voice |
| `--face-hand` | `"Kalam", "Segoe Print", "Bradley Hand", cursive` | hand voice |
| `--face-record` | `"Courier Prime", "Courier New", monospace` | record voice |
| `--size-h1` | `54px` | page title |
| `--size-h2` | `36px` | section title |
| `--size-article` | `20px` | article text |
| `--size-note` | `18px` | handwritten notes |
| `--size-body` | `17px` | everything else |
| `--size-label` | `13px` | record labels |
| `--leading-article` | `1.7` | article line height: room for marks above and below |
| `--leading-note` | `1.35` | note line height |
| `--leading-tight` | `1.15` | headings |
| `--weight-heading` | `600` | headings |
| `--weight-label` | `700` | labels |
| `--tracking-label` | `0.08em` | label letter spacing |

## Spacing, radii, and strokes

The spacing scale lines up with Tailwind's 4px steps: `--space-1` to `--space-8` are the utilities `1, 2, 3, 4, 6, 8, 12, 16` (for example `gap-4` is 16px, `p-6` is 24px).

| Token | Value | Use |
|---|---|---|
| `--space-1` | `4px` | hairline gaps |
| `--space-2` | `8px` | inside a label row |
| `--space-3` | `12px` | between a control and its label |
| `--space-4` | `16px` | inside a card |
| `--space-5` | `24px` | between cards |
| `--space-6` | `32px` | between blocks |
| `--space-7` | `48px` | the gutter beside the margin column |
| `--space-8` | `64px` | between page sections |
| `--corner-sm` | `2px` | marks |
| `--corner-md` | `6px` | cards, buttons, the paste box |
| `--stroke-pencil` | `1.5px` | pencil lines: light tallies, borders, the underline |
| `--stroke-ink` | `2.5px` | ink lines: signs, unanimous tallies, stamps, the strike |
| `--focus-width` | `3px` | the focus ring |
| `--focus-offset` | `4px` | the gap outside the focus ring |
| `--target-min` | `44px` | the smallest touch target |
| `--measure` | `68ch` | the article column |
| `--margin-column` | `360px` | the margin note column (wide enough for a folded note on one line) |

Rough.js runs at the balanced strength: roughness `1.2`, bowing `1` (constants in `RoughShape.tsx`).

## Motion

| Token | Value | Use |
|---|---|---|
| `--motion-draw` | `400ms` | a mark drawing in |
| `--motion-loop` | `1600ms` | the status line's pencil loop |
| `--ease-draw` | `cubic-bezier(0.2, 0.7, 0.3, 1)` | drawing in |

- A mark with `animateIn` draws in, left to right: the highlight grows, the strike and the underline draw across (about 400ms).
- `StatusLine` draws its pencil line on a loop while the article is being checked.
- Under `prefers-reduced-motion: reduce`, nothing animates and every element shows its finished state.

## Mark grammar

Marks wrap a claim's span text in plain CSS (`web/src/styles/marks.css`). The text stays real text: selectable, wrapping across lines, with the mark following each line (`box-decoration-break: clone`). Each line mark is a background layer, so it never covers a glyph.

| State | Mark | Colour | Margin sign |
|---|---|---|---|
| `supported` | a highlighter band | `--supported-fill` | ✓ in `--supported` |
| `refuted` | a red strike through | `--refuted` | ✗ in `--refuted` |
| `unverifiable` | a wavy pencil underline | `--graphite` | ? in `--graphite` |
| `pending` | a dotted pencil underline | `--graphite` | a pencil dash |
| `failed` | a dashed box | `--graphite` | a pencil dash |

- A claim whose status is `verified` but whose verdict is null shows as `failed`.
- Each mark carries a visually hidden label, such as "supported claim 2", that is read aloud but never copied with the text.
- With an `href` a mark is an in page link to its claim card (`#claim-<id>`) and is focusable; without one it is a plain span.
- The claim list shows one category at a time, picked from buttons with counts (Supported, Refuted, Unverifiable always; Checking and Couldn't check while they have claims; All). A finished check opens on Refuted, else Unverifiable, else All; a running check shows All. Cards sit two to a row from the `wide` breakpoint. A supported claim's card is `compact`: one line (label, the claim cut short, tally) that opens in place to the full card, and opens itself when a mark links to it. A summary count picks its category, and a mark's link opens the category holding its card.
- "Show in the article" selects its claim: every piece of its mark gets a stamp ink box (`data-selected`, a box shadow so the focus ring stays the global rule's), and its margin note opens with the same box, opening a supported group around it if needed.
- When spans overlap, each word goes to the shortest claim that covers it, so a claim nested in a wider one keeps its words and the wider claim marks the rest (in one or more pieces; only the first carries its anchor, the rest read "continued"). A claim left with no words of its own (the same span as a lower numbered claim) becomes an unplaced claim.

## Components

All in `web/src/components/`, one file each, typed props, no data fetching. The shadcn/ui button part lives in `components/ui/`.

| Component | States |
|---|---|
| `VerdictMark` | supported, refuted, unverifiable, pending, failed; span or link; drawing in; wrapping |
| `RoughShape` | box, check, cross, question, tally, line; pencil or ink; dashed; any tone token |
| `VoteTally` | unanimous (ink), split (pencil), with failed votes (dashed), every vote failed, pending (no strokes) |
| `VerdictLabel` | supported, refuted, unverifiable, pending, failed; with the claim number |
| `MarginNote` | sign, label, tally, confidence word (when set), handwritten note; pending says "checking…", failed says "couldn't check this one". In the proof it is folded (`foldable`): a one line `<details>` summary (sign, label, tally) that starts open only for refuted, unverifiable, and failed |
| `MarginNoteGroup` | in the proof, a run of two or more supported notes side by side folds into one line, "4 supported · claims 1, 3, 5, 6", that opens to their folded notes (`foldRuns` picks the runs) |
| `Button` | primary, secondary, disabled, focused |
| `PasteBox` | empty, with text, over the limit (red count, by how much, submit disabled), sending (`submitting`: submit disabled, reads "Sending…") |
| `StatusLine` | queued, extracting, verifying, synthesising ("checking…", with "N of M claims done" when both are known), done ("checked"), failed ("could not finish"); queued after a snag (`retry`: "Hit a snag, trying again at <time> (attempt N)", or "… trying again now …"); not a live region (`announce={false}`, for a page that announces progress itself) |
| `ClaimCard` | each claim state; with a "show in the article" link, or without when the claim has no mark; once its votes are in, a native `<details>` "Show the K votes" listing each vote (verdict, self confidence, reasoning, model · prompt; a failed vote with its error type), left out with `showVotes={false}`; selected (`selected`: the box in `--stamp-ink` at ink weight, for the card the URL hash names); focusable by script (`tabIndex={-1}`) |
| `UnplacedClaimNote` | no span; every word covered by a shorter claim |
| `SummaryBox` | the report summary, with an optional slot above the text (the results page puts the `Scorecard` there) |
| `Scorecard` | one large count per verdict with its sign and word, then a hand bordered bar split in proportion (unverifiable as a pencil hatch, `aria-hidden`); with `onFilter`, each count above zero is a toggle that picks its verdict in the claim list |
| `Stamp` | N ERRORS FOUND in refuted red when claims were refuted (· N CLAIMS FAILED if some failed); else CHECKED or PARTLY CHECKED · N CLAIMS FAILED; COULD NOT FINISH; nothing before `done` or `failed`. It lands with a short press (`stamp-thump`, motion allowed only) |
| `ThemeToggle` | a masthead button with a sun or moon that names the theme a click gives ("Switch to light theme" or "Switch to dark theme"); the choice is saved and applied before the first render, and until then the page follows the system |
| `ProofLayout` | paragraphs with their margin notes beside them from 1024px, stacked under them below; unplaced claims after the text; drawing in every mark (`animateIn`) or only the marks of the claim ids in `animateIds` (the verdicts that arrived live) |

The tally's accessible name always states the count in words (N = votes with the claim's verdict, K = all votes, F = failed votes): "N of K votes say <verdict>", plus ", F failed" when F > 0, plus ", no majority" when N is not more than half of the ok votes; "all K votes failed"; "votes not in yet" for a pending claim.

## Layout

- `ProofLayout` is a CSS grid. From 1024px wide: the article column (`--measure`) and the margin column (`--margin-column`) side by side, with a `--rule` hairline between. Below 1024px: one column, each paragraph's notes stacked under it.
- The page is a sheet of paper on a desk (`.sheet` in `base.css`): masthead, page, and footer sit on one `--paper` sheet with a faint grain, and from 1024px wide it floats on `--desk` with a `--sheet-shadow` and a second sheet peeking out beneath. Below 1024px the sheet fills the screen. No text ever sits on the desk.
- Nothing scrolls sideways at 360px wide.
- In the DOM, each paragraph is followed by its notes, so reading order and tab order match.

## Accessibility

- Every interactive element is a native `<button>`, `<a href>`, `<textarea>`, or `<details>` `<summary>`, with a `<label>` or an accessible name.
- Tab order is DOM order, which follows reading order: a paragraph's marks, then its margin notes, then the next paragraph.
- Every focusable element shows a solid 3px `--stamp-ink` outline with a 4px offset (it meets 3:1).
- Touch targets are at least 44px tall; inline marks are the one exception.
- Hand drawn shapes are `aria-hidden`; the words beside them carry the meaning.
- The status line is a polite live region (`role="status"`). The result page (`/check/:id`) turns that off and owns one hidden polite region instead: each status change at once, progress at most once every 5 s, never single verdicts.
- Following a mark's link moves focus to its claim card, and the card's link moves it back to the mark.
- Article text is shown with React's default escaping, never as raw HTML.
- Every component state on `/design` has zero axe violations, in jsdom (paper theme) and in Chromium (both themes).
