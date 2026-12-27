# E2E functional suite (UI map) — #96

Playwright functional coverage of the Knowledge Workbench UI, scoped to what
the tests actually drive (#213): every page of the UI map renders and carries
its real English copy (Home, ChatSession, KbList, KbDetail, Settings), and
every interaction listed under "What it asserts" is driven end-to-end by a
click, submit or navigation — never a presence check alone. Flows that no
test drives yet are named under "Not covered". Source:
`frontend/e2e/functional.spec.ts` over the shared harness
`frontend/e2e/helpers.ts`; runs in CI job `web-e2e`
(`npx playwright test` against the packaged app + built SPA bundle).

## What it asserts (15 tests)

- **Home (recent sessions)** — greeting, real merged counts across KBs
  (`166 docs · 4 KBs`), recency-sorted session cards across all KBs (long
  titles wrap, long KB ids truncate), the composer is present; a session card
  IS a button and opens that chat.
- **ChatSession (open, send, stream)**
  - *open*: deep link restores user/assistant turns plus the interleaved
    trace (narration text + a settled `Read …` tool step rendered as a button
    with ✅).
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
  badges, the write-only API-key hint, a file-watcher toggle whose start
  half is driven (`watch/start` asserted) and the delete-arming prompt (the
  type-the-name confirmation appears; deletion itself is never executed —
  see Not covered).
- **Small findings (#586)** — `frontend/e2e/web-small-findings.spec.ts`: the
  chat (scrolling, line breaks, typing and focus during an answer, the session
  of stopped and failed turns (also after a reload), the source panel, a result made again),
  errors of the knowledge base pages, the page in the address, a typed API key
  and the local time of a session.
- **Settings tabs** — Model (fields, inline threshold validation, minimal
  RFC-7386 save patch asserted exactly), General (language combobox, entity
  vocabulary chips, KB root), Data sources (honest "connect from a KB" note +
  three connector cards that are real links/buttons), About (version train,
  `build: <stamp> · <channel>` on its own line, fork credit, thanks list).
- **Uploading a file** — in its own file, `frontend/e2e/upload-conflict.spec.ts`:
  a file named like a document asks "Replace" or "Keep both" first and sends
  the answer, Cancel sends nothing, a new name is sent without a question.
  `mockApi` parses `request.postDataJSON()` unconditionally and cannot read a
  multipart body, so the spec mocks `POST /api/v1/add` itself.
  `frontend/e2e/upload-fail-reason.spec.ts` (#665): a file that was not added
  shows why next to its name, in English and in Russian.
  `frontend/e2e/upload-empty-files.spec.ts` (#680): empty files are named as
  not processed after an upload and after a cloud sync.
  `frontend/e2e/upload-too-long.spec.ts` (#708): a document over
  `context_length` is named with its size and the limit, in English and Russian.
- **English UI sweep** — every page renders English copy only (no Cyrillic)
  with the shared nav chrome present.

## Long work (`long-work.spec.ts`, #585)

A second spec drives upload (`POST /api/v1/add`) and "Recompile all"
(`POST /api/v1/recompile`) of OpenKB CE, with streams that the test feeds by
hand: the confirmation and its document count, closing the settings panel,
leaving the page and coming back (also for an upload started by the
"Replace" / "Keep both" answer), the reload of the document list after the
run, and the browser's question before a reload.

## No outside requests (`outside-requests.spec.ts`, #766)

Diagrams, Markdown, formulas and the frames of graphs and decks are shown with
addresses of a second local server, which must receive nothing. The rule is the
Content-Security-Policy in `frontend/index.html`. The browser reports a request
also when it was blocked, so the test counts what arrives at the server. Decks,
pages of `output/` and the graph have a policy of their own
(`served-html-policy.spec.ts`, #804), checked with a real knowledge base.

## Not covered (#213)

No test drives these flows yet — all of them are mockable through this
harness; they are simply never clicked or submitted. Grep signature in
parentheses against `frontend/e2e/`:

- **document delete** (`POST /api/v1/remove`) and **page delete**
  (`POST /api/v1/page/delete`) — the Delete buttons are only counted.
- **KB delete execution** (`POST /api/v1/kb/delete`) — "Delete this knowledge
  base" arms the prompt; "Delete permanently" only gets `toHaveCount(1)`.
- **lint / Structure check** (`POST /api/v1/lint`) — "Structure check" is only
  counted.
- **connector remove** (`POST /api/v1/connectors/remove`) — the Remove button is
  never used. Saving a source is in `frontend/e2e/connector-save-message.spec.ts` (#793).
- **credential save** (`PATCH /api/v1/kb/config`) — the write-only hint and a
  "Clear" count only; no key is entered or saved.
- **page save** (`PUT /api/v1/page`) — the editor opens and is only cancelled.
- **document source** (`POST /api/v1/document/source`) — not in this suite;
  `frontend/e2e/pictures.spec.ts` opens the reader to check its pictures.
- **watch stop** (`POST /api/v1/watch/stop`) — the Stop button is only counted.
- **chat slash-command artifacts** (`POST /api/v1/deck`, `POST /api/v1/skill`,
  `POST /api/v1/query`, `POST /api/v1/graph`) — `/deck` and `/visualize` are
  sent only to check that the open panel is loaded again (#586); `/skill` never.

Harness gaps to close before these can be added: `mockApi` has no route for
`POST /api/v1/kb/delete` or the `/api/v1/connectors*` endpoints — those fall
through to the JSON 404. The other endpoints above are modeled already and
need only new tests.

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

## Connection (`connection.spec.ts`, #765)

The dialog with the API address and the access token tries both before it saves
them and names the problem. A stored connection that does not work is asked for
again on load. The dialog also opens from the settings, and from the message
that replaces a page that could not be drawn.

## Incomplete documents (`partial-documents.spec.ts`, #768)

The server adds a document also when some of its wiki pages could not be
written. The upload message, the file row, the recompile summary and the
document list say so, and an unknown status gets a neutral text.

## Small findings (`review-part-10.spec.ts`, #772)

Streams that break off, errors 422, the language of the page, dialogs in a low
window, the numbers in the side bar, long lists and long lines, and the state
that is reset while drawing. `messages-theme.spec.ts` (#769) and
`section-animation.spec.ts` (#751) check the messages and the section change.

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

The server of the tests uses port 8123. `E2E_PORT` picks another one, so that
two runs on one machine do not collide: `E2E_PORT=8124 npx playwright test`.

CI also runs `npm run lint` (job `web`).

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
