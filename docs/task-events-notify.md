# Task-event notifications (#122)

LLM-free Telegram notifications for task events in this repository — **fully
deterministic** (no model calls, no tokens), delivered as Telegram **HTML**
(`parse_mode=HTML`) to the owner's dedicated **alerts group + TASKS topic**
(thread 23 — split from the CI alerts topic (thread 3) per owner decision
2026-12-10, see [`telegram-ci-notifications.md`](telegram-ci-notifications.md)).
Two paths, one script: [`scripts/task_events.py`](../scripts/task_events.py),
pinned down by `tests/test_task_events.py` (61 tests).

## What fires

| Event | Trigger | Latency | Message |
| --- | --- | --- | --- |
| New issue (any assignee) | `.github/workflows/telegram-task-notify.yml`, native `issues: [opened]` | near-instant | `🆕 New issue:` |
|| Board column move | `.github/workflows/board-watch.yml`, schedule `*/15 * * * *` + `workflow_dispatch` | ~15 min (offset ticks at :04/:19/:34/:49 UTC — GitHub drops schedule events at hourly boundaries), best effort (see below) | `🔀 Status change:` |
| Repo idle 45+ days | same watcher job | daily (max 1 per 24 h) | `⚠️ Repo idle 45+ days` |

## Message formats (letter-exact, Telegram HTML — `parse_mode=HTML`)

New issue (2 lines):

```text
🆕 New issue:
<a href="<html_url>">#<N> <title></a>
```

Board column move (one message per moved item; 4 lines — line 1 ends with a
colon and has **no** empty line after it, then exactly **one** empty line
before the status line):

```text
🔀 Status change:
<a href="<html_url>">#<N> <title></a>

<old emoji> <old column> -> <new emoji> <new column>
```

Inactivity guard (letter-exact, unchanged; the text carries no markup, so it
rides the same HTML mode harmlessly):

```text
⚠️ Repo idle 45+ days
Scheduled workflows auto-disable at 60 days of inactivity!
Notifications will stop on <date>
```

HTML rules (owner-final):

- the **title is the hyperlink itself** — the URL appears only inside
  `<a href="…">`, never in parens or on a line of its own;
- the title is **user-controlled** and gets HTML-escaped (`&` first, then
  `<` and `>`) before landing inside the `<a>` element;
- all messages are sent with Telegram `parse_mode=HTML`.

Status line emoji: one owner-approved circle per column, keyed on the Status
option **`color` read from the board at runtime** (the GraphQL snapshot
fetches each option's color — the palette is never hardcoded): GREEN 🟢,
BLUE 🔵, YELLOW 🟡, PURPLE 🟣, ORANGE 🟠, RED 🔴, GRAY ⚪, PINK 🩷,
BROWN 🟤, anything else ⚪.

Real shape with example values (`example-org/example-repo` and the names are
NOT this repo — approved fake pools only, see `docs/golden-principles.md`;
emoji show whatever colors the board reports at runtime):

```text
🔀 Status change:
<a href="https://github.com/example-org/example-repo/issues/7">#7 Hermione: fix Polyjuice retry backoff</a>

🟢 Backlog -> 🟡 In progress
```

The `#<N> <title>` line is read **fresh** from the current board snapshot at
message time — title edits never trigger a message but always show up in the
next one (HTML-escaped).

## Cadence and delay

- New-issue notifications are event-driven (Actions `issues: [opened]`) and
  arrive near-instantly — only runner startup (seconds to ~a minute) in
  between.
- The board watcher runs **every 15 minutes** (owner decision). Scheduled
  runs are **best effort on GitHub's side**: when the platform is busy,
  a scheduled tick can be delayed by minutes (occasionally much longer), so
  a board move may reach the topic up to ~15 min + queueing after it happens.
  `workflow_dispatch` runs on demand for live checks and manual catch-up.
- Watcher runs never overlap and never pile up: a single `concurrency` group
  (`board-watch`) serializes them and GitHub keeps at most one pending tick.
  An in-progress run is never cancelled (a cancelled run would skip a diff
  window and every move inside it).

## Delivery resilience (#419)

- each send is paced `SEND_PACE_SECONDS` (3 s) apart, staying under
  Telegram's per-chat flood limit (~20 messages/min);
- transient send failures are retried up to 5 times instead of aborting the
  run: HTTP 429 honors Telegram's `retry_after` (+1 s), HTTP 5xx and
  connection resets/timeouts back off linearly (5 s × attempt);
- only persistent failures (e.g. an invalid payload) abort the batch — and
  even then the delivered prefix is already persisted (see
  [State storage](#state-storage));
- history: 2026-12-23 — a flood-limited batch aborted every tick before the
  state save, so the same ~29-message batch was re-sent for 15 h (~1100
  duplicates in the topic, #419).

## Board scope (what counts as a move)

Watched board: user `mike-011`, Projects v2 project **#6**, and inside it only
the **Status** single-select field (columns `Backlog` / `Ready` /
`In progress` / `In review` / `Done`). Everything else is deliberately
invisible:

- any other field change (Priority, Size, title edits, …) — silent;
- a move needs a real old column **and** a real new column — `unset ↔ column`
  transitions are silent (an unset value is not a board column);
- items added to / removed from the board between two snapshots — state is
  updated silently, no messages (tight scope);
- board drafts (items without issue/PR content) — tracked in state, but their
  moves stay silent (no `#<N> <title> <html_url>` to show).

## State storage

One JSON file (`board-state/state.json` inside the workspace) carries the
previous snapshot and the last idle-warning timestamp. In CI it is persisted
with **actions/cache**:

- restore: exact key `board-state-<run_id>-<run_attempt>` (never matches an
  older run) + `restore-keys: board-state-` → the **most recent** entry wins;
- save: a fresh entry under the same unique key on any completion except a
  cancelled run, never on dry runs. Since #419 the script advances the state
  **incrementally after every delivered message** (and after the idle
  warning), so the saved file always reflects exactly what was delivered: a
  run that dies mid-batch makes the next tick resume with only the
  undelivered remainder — at-least-once **per message**, never a
  re-delivered batch (the #419 endless-loop failure mode). Dry runs
  (`workflow_dispatch` input `dry_run`) print messages and never touch
  Telegram or state.

**First run without state = silent baseline initialization** — no
notifications of any kind (including the idle warning); the run just records
the current board. If GitHub ever evicts the cache entries (no access in 7
days, or repo cache eviction), the watcher degrades to one silent re-baseline
and moves made during the gap are lost — acceptable for a board watcher;
the fix is simply to keep the schedule alive.

## Inactivity guard

GitHub automatically disables **scheduled** workflows when a public repo sees
no activity for **60 days** — which would silently kill the board watcher.
So each watcher tick also checks repository activity age via GraphQL (the
more recent of `pushedAt` / `updatedAt`):

- idle **>= 45 days** → post the warning above, **at most once per 24 h**
  (deduped through the same state file); it repeats daily until activity
  resumes;
- the stop date is **today + 15 days** (the owner's formula
  "idle_day + 15 days from today": the guard fires at idle day 45 and the
  auto-disable lands at idle day 60, i.e. a 15-day warning window);
- under 45 days → silent.

## Configuration and secrets

- Bot: same `@sysadminodua_bot` as the CI alerts. `TELEGRAM_BOT_TOKEN` is
  referenced only through the `secrets` context — never committed, printed
  or logged.
- Board auth: `OPENKB_COMMON_PAT` — classic PAT (scopes `repo`, `project`,
  `write:packages`, `delete:packages`), used **only** as the Authorization
  header for GitHub GraphQL/REST inside the watcher job. It is never printed
  or written anywhere; `GITHUB_TOKEN` alone cannot read Projects v2 (no
  `project` scope). **Rotation note: the token expires 2027-12-09** — rotate
  it before expiry and update the `OPENKB_COMMON_PAT` repository secret.
- Destination `chat_id` / `message_thread_id` are set in both workflows' `env`
  blocks (the alerts group/topic; example placeholders in this doc:
  `-1001234567890`, thread `111`).
- Both workflows run with `permissions: contents: read` (checkout only).

## Verifying

```bash
# unit: formats (letter-exact), diff logic, inactivity logic
uv run --no-sync pytest tests/test_task_events.py

# manual watcher run, no Telegram traffic, state untouched
gh workflow run "Board watch" --ref main -f dry_run=true

# manual watcher run against the live board (real messages)
gh workflow run "Board watch" --ref main
```

A real run logs the message text and `message_id=… chat=… thread=…` per
delivery — `message_id` is the arrival evidence. Live verification evidence
(new issue + one real column move) is recorded on #122.

## Tick reliability: the self-perpetuating chain (Plan A)

GitHub's `schedule` trigger chronically drops ticks (documented: "some queued
jobs may be dropped" at high-load windows; community threads 213757/211258).
Mitigation (owner-approved): every board-watch run ends with a `chain` job
that waits 14 minutes and then dispatches the NEXT run via `workflow_dispatch`
(the documented GITHUB_TOKEN exception that still creates runs) — one manual
kick (`gh workflow run board-watch.yml`) and the chain rolls forever, cadence
~15 minutes. `scripts/chain_next.py` (unit-tested) skips the dispatch when
another board-watch run is already queued/running — no doubling when the
backup `schedule` also fires. A missed tick still costs only DELAY: the diff
runs against the last snapshot, so moves are delivered on the first tick that
runs. If the chain ever dies, any lucky `schedule` tick revives it; the manual re-kick is `gh workflow run board-watch.yml -R mike-011/OpenKB --ref main`.

## New-issue message: the single status line (owner request)

The New issue message carries ONE status line (never a transition): the item's
board column at send time with its color circle, or `⚪ no status` when the
issue is not on the board yet or has no column yet (the owner: useful info
too). The lookup is read-only (OPENKB_COMMON_PAT) and never blocks the
notification: any lookup failure falls back to `⚪ no status`.
