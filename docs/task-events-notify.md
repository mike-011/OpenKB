# Task-event notifications (#122)

LLM-free Telegram notifications for task events in this repository — **fully
deterministic** (no model calls, no tokens), delivered as Telegram **HTML**
(`parse_mode=HTML`) to the owner's dedicated **alerts group + TASKS topic**
(split from the CI alerts topic per owner decision 2026-12-10; the topic
number lives in the workflows' `env` blocks, see
[`telegram-ci-notifications.md`](telegram-ci-notifications.md)).
Two paths, one script: [`scripts/task_events.py`](../scripts/task_events.py),
pinned down by `tests/test_task_events.py`.

## What fires

| Event | Trigger | Latency | Message |
| --- | --- | --- | --- |
| New issue (any assignee) | `.github/workflows/telegram-task-notify.yml`, native `issues: [opened]` | near-instant | `🆕 New issue:` |
|| Board column move | `.github/workflows/board-watch.yml`, schedule `4,19,34,49 * * * *` (every 15 min, offset off the hourly boundary) + `workflow_dispatch` | ~15 min (offset ticks at :04/:19/:34/:49 UTC — GitHub drops schedule events at hourly boundaries), best effort (see below) | `🔀 Status change:` |
| Repo idle 45+ days | same watcher job | daily (max 1 per 24 h) | `⚠️ Repo idle 45+ days` |

## Message formats (letter-exact, Telegram HTML — `parse_mode=HTML`)

New issue (4 lines — header and title link with no empty line between them,
then exactly **one** empty line before the status line):

```text
🆕 New issue:
<a href="<html_url>">#<N> <title></a>

<emoji> <board column>
```

The status line shows `⚪ no status` when the issue has no board column yet
(details in the [status-line section](#new-issue-message-the-single-status-line-owner-request) below).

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

One JSON file (`board-state/state.json`, `STATE_PATH`) carries the previous
snapshot and the last idle-warning timestamp. In CI it is persisted in a
**private state repository** (`STATE_REPOSITORY`, default
`mike-011/openkb-board-state`; the file lives at the same relative path on
that repo's default branch) through `scripts/state_repo.py` (unit-tested by
`tests/test_state_repo.py`):

- **restore** (every run, dry runs included): `GET …/contents/…` of the state
  file. No file there = a **baseline** run (silent state initialization);
- **save** (only on success, never on dry runs): `PUT …/contents/…` — create
  or update (the blob `sha` of the current file rides along on updates), one
  timestamped commit per tick as a free audit trail. A failed run keeps the
  old state, so the next tick re-delivers its batch (at-least-once; a
  duplicate message after a partial failure is preferred over a silently
  dropped move). Dry runs (`workflow_dispatch` input `dry_run`) print
  messages and never touch Telegram or state.

Why not `actions/cache`: cache entries created on `main` are **restorable by
pull request workflows**, and the snapshot carries every board item's title
and URL — the full board walked out through any pull request (review #162,
part 2, finding #250). The state repository is **private**, so the snapshot
is readable only with `OPENKB_COMMON_PAT`, which never leaves the watcher
job — and as a commit it is never evicted the way cache entries are.

**Owner setup (one command — before the release that ships this change):**

```bash
gh repo create mike-011/openkb-board-state --private
```

Without it, every watcher tick fails **loudly** (the run error names this
exact command) instead of silently re-baselining and dropping moves. If the
token is ever narrowed (review #162, part 2, wants a single-purpose board
token), the replacement needs read/write `contents` access to this state
repository as well.

**First run without state = silent baseline initialization** — no
notifications of any kind (including the idle warning); the run just records
the current board.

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
  header for GitHub GraphQL/REST inside the watcher job — the board/activity
  queries and the state-repository contents API (`scripts/state_repo.py`).
  It is never printed
  or written anywhere; `GITHUB_TOKEN` alone cannot read Projects v2 (no
  `project` scope). **Rotation note: the token expires 2027-12-09** — rotate
  it before expiry and update the `OPENKB_COMMON_PAT` repository secret.
- Destination `chat_id` / `message_thread_id` come from repository secrets
  (`TELEGRAM_CHAT_ID`, `TELEGRAM_THREAD_TASKS` — the alerts group / TASKS
  topic) wired into both workflows' `env` blocks; the IDs live only in those
  secrets and are never committed (example placeholders in this doc:
  `-1001234567890`, thread `111`).
- Both workflows run with top-level `permissions: contents: read` (checkout
  only) — one carve-out: the board-watch `chain` job elevates to
  `actions: write` (+ `contents: read`) so it can dispatch the next tick
  (see the chain section below).

## Verifying

```bash
# unit: formats (letter-exact), diff logic, inactivity logic
uv run --no-sync pytest tests/test_task_events.py

# unit: state transport (baseline semantics, create/update, workflow shape)
uv run --no-sync pytest tests/test_state_repo.py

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
