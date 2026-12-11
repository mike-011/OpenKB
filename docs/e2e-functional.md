# E2E functional suite (UI map) — #96

Playwright functional coverage of every page and flow of the Knowledge
Workbench UI, in English. Source: `frontend/e2e/functional.spec.ts` over the
shared harness `frontend/e2e/helpers.ts`; runs in CI job `web-e2e`
(`npx playwright test` against the packaged app + built SPA bundle).

## What it asserts (15 tests)

- **Home (recent sessions)** — greeting, real merged counts across KBs
  (`166 docs · 4 KBs`), recency-sorted session cards across all KBs (long
  titles wrap, long KB ids truncate), the composer is present; a session card
  IS a button and opens that chat.
- **ChatSession (open, send, stream)**
  - *open*: deep link restores user/assistant turns plus the interleaved
    trace (narration text + a settled, clickable `Read …` tool step with ✅).
  - *send + stream*: Home composer → `/chat/new` handoff; the reply streams
    progressively (first delta visible while the stream is still open), the
    `Thinking…` affordance shows before any step, a whitelisted read becomes a
    live button that settles to ✅, `final.session_id` makes the session
    addressable (URL adopts it), `final.answer` never duplicates the streamed
    steps, and the step opens the real wiki page in the source sheet.
- **KbList (cards, create dialog)** — card carries name/docs/raw state/compile
  time and navigates on click; the create dialog shows the live
  `<root>/<name>` target preview, an opt-in custom path, creates and navigates
  (POST body asserted), and a backend error (409) surfaces inline with the
  dialog staying open.
- **KbDetail (overview, pages list, settings sheet)** — six overview cards
  carry live counts and act as the tab bar; the pages list opens pages in the
  reader with the `wiki/<type>/<name>.md` breadcrumb and Edit/Delete buttons
  (Edit swaps in the Markdown editor + the page-links panel); the settings
  sheet shows Config / Credentials / Maintenance / Danger zone with inherited
  badges, the write-only API-key hint, a working file-watcher toggle
  (`watch/start` asserted) and the type-the-name delete confirmation.
- **Settings tabs** — Model (fields, inline threshold validation, minimal
  RFC-7386 save patch asserted exactly), General (language combobox, entity
  vocabulary chips, KB root), Data sources (honest "connect from a KB" note +
  three connector cards that are real links/buttons), About (version train,
  `build: <stamp> · <channel>` on its own line, fork credit, thanks list).
- **English UI sweep** — every page renders English copy only (no Cyrillic)
  with the shared nav chrome present.

## Harness notes (why the mocks)

- A fresh app has no data → no cards → nothing to measure or click. All
  `/api/v1/*` traffic is mocked with LONG fake-id fixtures (production widget
  shapes: truncation, wrapping, flex pressure). Fixture values come from the
  approved fake pools only (data hygiene — the repo is public).
- `POST /api/v1/chat` (SSE) is intercepted at the fetch level and fed through
  a real `ReadableStream`, because `route.fulfill` cannot deliver a response
  progressively; the app still parses the stream with its own SSE reader, so
  mid-stream states are real. Helper: `installChatStream` / `feedSse`.
- The UI language is pinned to English via the `openkb_lang` storage key
  (browser language would otherwise decide).
- Locator pitfalls baked in: the sidebar duplicates KB names and a second
  "New knowledge base" trigger (scope page queries to `main`); `[[wikilink]]`
  renders as a button containing the page stem (match page-list entries by
  EXACT accessible name); several labels are siblings of their inputs, not
  associations (locate those inputs by placeholder).

## Running

```sh
cd frontend
npm ci && npm run build          # the webServer serves the BUILT bundle
npx playwright install chromium
PATH=/path/to/venv/bin:$PATH npx playwright test e2e/functional.spec.ts
```

The Playwright `webServer` boots the packaged REST app
(`python3 -m uvicorn openkb.api:create_app --factory`), so `python3` must see
the installed `openkb[web,api]`.

## Proof the suite bites (sabotage runs)

Each break of app code below turns the listed tests RED (run against a
rebuilt bundle), and restoring the code turns them green again:

| Sabotage | Red |
| --- | --- |
| drop SSE `delta` folding in `src/api/chat.ts` | 1 (send/stream) |
| drop the recent-session list in `src/pages/Home.tsx` | 2 (both Home tests) |
| Cyrillic string in `src/locales/en/home.json` | 2 (Home greeting + EN sweep) |

Current state: 15 tests, all green (full `npx playwright test` run: 33
passed, including the pre-existing suites).
