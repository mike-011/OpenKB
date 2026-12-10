# Task-event notifications (#122)

LLM-free Telegram notifications for task events in this repository — **fully
deterministic** (no model calls, no tokens), plain text, delivered to the
owner's dedicated **alerts group + TASKS topic** (thread 23 — split from the
CI alerts topic (thread 3) per owner decision 2026-12-10, see
[`telegram-ci-notifications.md`](telegram-ci-notifications.md)). Two
paths, one script: [`scripts/task_events.py`](../scripts/task_events.py),
pinned down by `tests/test_task_events.py` (40 tests).

## What fires

| Event | Trigger | Latency | Message |
| --- | --- | --- | --- |
| New issue (any assignee) | `.github/workflows/telegram-task-notify.yml`, native `issues: [opened]` | near-instant | `🆕 New issue` |
| Board column move | `.github/workflows/board-watch.yml`, schedule `*/15 * * * *` + `workflow_dispatch` | ~15 min, best effort (see below) | `🔀 Status change` |
| Repo idle 45+ days | same watcher job | daily (max 1 per 24 h) | `⚠️ Repo idle 45+ days` |

## Message formats (letter-exact, plain text — no `parse_mode`)

New issue:

```text
🆕 New issue
#<N> <title>
<html_url>
```

Board column move (one message per moved item):

```text
🔀 Status change
#<N> <title>
<old column> -> <new column>
<html_url>
```

Inactivity guard:

```text
⚠️ Repo idle 45+ days
Scheduled workflows auto-disable at 60 days of inactivity!
Notifications will stop on <date>
```

Real shape with example values (`example-org/example-repo` and the names are
NOT this repo — approved fake pools only, see `docs/golden-principles.md`):

```text
🔀 Status change
#7 Hermione: fix Polyjuice retry backoff
Backlog -> In progress
https://github.com/example-org/example-repo/issues/7
```

The `#<N> <title>` line is read **fresh** from the current board snapshot at
message time — title edits never trigger a message but always show up in the
next one.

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

One JSON file (`board-state/state.json` inside the workspace) carries the
previous snapshot and the last idle-warning timestamp. In CI it is persisted
with **actions/cache**:

- restore: exact key `board-state-<run_id>-<run_attempt>` (never matches an
  older run) + `restore-keys: board-state-` → the **most recent** entry wins;
- save: a fresh entry under the same unique key, **only on success** and
  never on dry runs — a failed run keeps the old state, so the next tick
  re-delivers its batch (at-least-once; a duplicate message after a partial
  failure is preferred over a silently dropped move). Dry runs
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
