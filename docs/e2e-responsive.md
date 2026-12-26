# E2E responsive pass (1920/1280/820/390) — #97, #771

For every page — and both dialogs (`CreateKbDialog`, `KbSettingsSheet`) — the
layout measurement runs at 1920, 1280, 820 and 390 px via Playwright viewport
emulation. Source: `frontend/e2e/responsive.spec.ts` (fixtures/mocks from
`frontend/e2e/helpers.ts`); runs in CI job `web-e2e`.

## The measurement (four metrics per width)

1. **Leaf fit** — no leaf text node wider than its box. A leaf element with a
   layout box and `overflow-x: visible` must contain its own text
   (`scrollWidth ≤ clientWidth + 2`). Boxes that clip on purpose (truncate /
   line-clamp / scroll containers) are designed to hold more text than they
   show and are exempt — the bug class is text that VISUALLY escapes its box.
   Inline leaves have no own box (their rect IS the text rect) and are covered
   by the card check where it matters.
2. **Card rect** — text must not visually escape its card. The known bug is a
   flex item that grows its own box and spills over the NEIGHBOUR card — which
   leaf metrics ALWAYS pass. Every text leaf inside a card (button / article /
   rounded container) must lie within the card's own rectangle (±2px).
3. **Document scroll** — no horizontal document scroll: `scrollWidth` of the
   document must never exceed the visible client width.
4. **Controls reachable** — no button, field or link is cut off at the side of
   the window. The app root hides what is too wide, so the document check cannot
   see it.

Surfaces (11 tests × 4 widths): Home, ChatSession (restored session), KbList,
KbDetail (index + pages-list section), the four Settings tabs, CreateKbDialog
(name + revealed custom path) and KbSettingsSheet.

Below 768 px the side bar is closed and opens with a button. `narrow.spec.ts`
uses the interface at 390 px: the side bar, creating a knowledge base, the graph
panel over the chat and a long list of pages.

## Harness notes

- Mocked APIs with LONG fake-id fixtures — a fresh empty app renders no cards,
  so the measurement would pass vacuously (the known e2e pitfall). Fixture
  values come from the approved fake pools only (data hygiene).
- Every width iteration starts from a RELOADED page (hash-route `goto` can be
  a same-document navigation — stale open dialogs would otherwise toggle).
- Entrances springs are given 600 ms to settle before measuring.

## Proof the metrics bite (sabotage runs, rebuilt bundle)

| Sabotage | Red | Metric that caught it |
| --- | --- | --- |
| session title `line-clamp-2` -> `whitespace-nowrap` (Home) | 1 | leaf fit — 4 titles "wider than its box" |
| KB card name `truncate` -> grown `min-w-[900px]` flex item (KbList) | 2 (KbList + CreateKbDialog) | card rect — names "crosses its card at x=… vs …"; leaf fit stayed GREEN (the box contains its text) — exactly why card-rect geometry is load-bearing |
| app root `w-screen` -> `w-[2600px]` (App.tsx) | 11 (every surface) | document scroll — "680px overflow" |
| restore all | 11/11 green | — |

Note: a `min-w` deep inside a page (About tab experiment) creates only an
INTERNAL scroll area under the app root's `overflow-hidden` and is correctly
NOT a document-scroll violation — the metric is document-scoped, as the
contract says.

## Running

```sh
cd frontend
npm ci && npm run build          # the webServer serves the BUILT bundle
npx playwright install chromium
PATH=/path/to/venv/bin:$PATH npx playwright test e2e/responsive.spec.ts
```

Current state: 11 tests, all green (full `npx playwright test` run: 44
passed — 18 pre-existing + 15 functional (#96) + 11 responsive).
