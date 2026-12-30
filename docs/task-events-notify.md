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
| Board column move | `.github/workflows/board-watch.yml`, external 15-min cron `workflow_dispatch` + `schedule` backup | ~15 min (offset ticks at :04/:19/:34/:49 UTC), external trigger primary (see below) | `🔀 Status change:` |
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

Inactivity guard (letter-exact; the text carries no markup, so it rides the
same HTML mode harmlessly). Idle days 45–59, while the auto-disable day is
still ahead:

```text
⚠️ Repo idle 45+ days
Scheduled workflows auto-disable at 60 days of inactivity!
Scheduled ticks stop on <date>
```

From idle day 60 on (the auto-disable day is today or behind us, #389):

```text
⚠️ Repo idle 45+ days
Scheduled workflows auto-disable at 60 days of inactivity!
Scheduled ticks have been disabled since <date>
Only externally dispatched ticks still run. Re-enable: gh workflow enable board-watch.yml
```

HTML rules (owner-final):

- the **title is the hyperlink itself** — the URL appears only inside
  `<a href="…">`, never in parens or on a line of its own;
- the title **and the board column names** are user-controlled and get
  HTML-escaped (`&` first, then `<` and `>`) before landing in the message
  (#253: a column name like `R&D <b>x</b>` must never break or inject HTML);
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
- The board watcher runs **every 15 minutes** (owner decision). The tick is
  driven by an **external trigger** — a 15-minute cron on an owner-side
  machine dispatching the workflow (see "Tick reliability" below), so no
  GitHub runner is held between ticks. The `schedule` trigger stays as a
  **best-effort backup** (GitHub drops some scheduled ticks at high load),
  so a board move may reach the topic up to ~20 min + queueing after it
  happens. `workflow_dispatch` runs on demand for live checks and manual
  catch-up.
- Watcher runs never overlap and never pile up: a single `concurrency` group
  (`board-watch`) serializes them and GitHub keeps at most one pending tick.
  A run lasts one snapshot (seconds to ~2 min — no sleeping steps hold the
  group), so a manual dispatch waits at most one short run. An in-progress
  run is never cancelled (a cancelled run would skip a diff window and every
  move inside it).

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
- **save** (whenever the job produced state and this is not a dry run,
  **including after a failed notify step**): `PUT …/contents/…` — create
  or update (the blob `sha` of the current file rides along on updates), one
  timestamped commit per tick as a free audit trail. The state file advances
  **per delivered message** (#204): the script records each move the moment
  its message lands, so a failure on message *k* leaves 1..*k*−1 recorded and
  the next tick resumes at *k* — no duplicate re-sends, no dropped moves. Once
  the whole batch is delivered the run records the full new snapshot. Dry runs
  (`workflow_dispatch` input `dry_run`) never touch Telegram or state; what
  they print is described under [Dry runs](#dry-runs-250).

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

## Dry runs (#250)

A dry run sends nothing and leaves the state untouched. What it prints depends
on where it runs, because the Actions log is public and the board is private:

| Where | How | Printed |
| --- | --- | --- |
| GitHub Actions (`GITHUB_ACTIONS=true`) | input `dry_run` of "Board watch" | item numbers and counts only |
| Local | `python3 scripts/task_events.py watch --dry-run`, or `DRY_RUN=1` | the same, plus the full message texts |

The log of a dry run in GitHub Actions:

```text
board items: 120 (previous: 120); idle days: 0; messages: 2
dry-run: moved items: #7, #8; idle warnings: 0
dry-run: message text not shown in GitHub Actions
dry-run: message text not shown in GitHub Actions
dry-run: nothing sent, state untouched
```

To read the texts, run it locally with `OPENKB_COMMON_PAT`, `TELEGRAM_CHAT_ID`
and `STATE_PATH` (a copy of the state file) set. Without a state file the run is
a baseline and has no messages. `new-issue --dry-run` follows the same rule.

## Pacing (#419)

Messages of one run are sent **3 seconds apart** (`SEND_PACE_SECONDS` in
`scripts/task_events.py`), below Telegram's per-chat flood limit of about
20 messages a minute in a group. A large batch therefore does not hit
HTTP 429 in the first place; a dry run sends nothing and does not wait.

## Send retries (#204)

One sender, `scripts/telegram_send.py`, serves both the task/board alerts
and the CI alerts (`.github/scripts/telegram_notify.py`, #389). Each
`sendMessage` is attempted up to **3 times** on transient failures:
HTTP 429 waits exactly the server's `retry_after` (capped at 120 s so one
flood wait cannot pin the job), HTTP 5xx and network errors wait 2 s between
attempts. Permanent errors (other 4xx — bad chat id, parse error) fail
immediately without retries. When the attempts run out, the run ends red
with the per-message state already saved — the next tick (≤ 15 min later)
resumes the batch at the first undelivered message.

A **read timeout or a dropped connection** while waiting for Telegram's
answer (`TimeoutError`, `ConnectionError`, `http.client.HTTPException` —
raised raw, not as `URLError`) is transient under the same policy (#389):
2 s, then the next attempt, three attempts in all. After such an error the
message **may already have been delivered** and only the answer was lost, so
the retry — or the next tick — can deliver it a second time. That duplicate
is accepted on purpose: a repeated alert is harmless, a lost one is not. The
reverse never happens — a message is recorded as delivered only after
Telegram answered `ok: true`.

## Failed board lookups (#775)

GitHub requests go through `scripts/github_api.py`: a read timeout, a dropped
connection, HTTP 429 and HTTP 5xx are tried up to 3 times. If the board still
cannot be read, a **new-issue** message is sent with `⚪ no status`. The
**board watcher** has nothing to report without the board: its run ends red, the
state is untouched, and the next tick reports the moves.

## Inactivity guard

GitHub automatically disables **scheduled** workflows when a public repo sees
no activity for **60 days** — which would silently kill the board watcher.
So each watcher tick also checks repository activity age via GraphQL (the
more recent of `pushedAt` / `updatedAt`):

- idle **>= 45 days** → post the warning above, **at most once per 24 h**
  (deduped through the same state file); it repeats daily until activity
  resumes;
- the date in the message is the **auto-disable day: last activity + 60
  days**, computed from the last activity rather than from the warning day
  (#205). The owner's "idle_day + 15 days from today" holds when the
  guard fires at idle day 45; a later warning promises only the days that
  remain (on idle day 59 the date is the next day);
- the 60-day rule stops **only the `schedule` trigger**. The external
  `workflow_dispatch` ticks (see "Tick reliability") keep running, so the
  watcher — and every notification — stays alive past that day and the
  warning **keeps being sent daily**. From idle day 60 on it no longer
  promises a date that is already behind us (#389): it says the scheduled
  ticks have been disabled since that date and that only externally
  dispatched ticks still run. The date is computed, not read back from
  GitHub: it is the day the rule applies to the activity this script sees;
- under 45 days → silent.

**Re-enabling the scheduled backup.** Activity alone does not switch a
disabled workflow back on. After the repository is active again (any push),
run `gh workflow enable board-watch.yml -R mike-011/OpenKB` (or *Actions →
Board watch → Enable workflow*). Until then the cadence depends entirely on
the external trigger.

## Configuration and secrets

- Bot: same `@sysadminodua_bot` as the CI alerts. `TELEGRAM_BOT_TOKEN` is
  referenced only through the `secrets` context — never committed, printed
  or logged.
- Board auth: `OPENKB_COMMON_PAT` — a **single-purpose** token for the watcher
  job only (#249): `read:project` for the board queries, plus read/write
  `contents` on the private state repository (`scripts/state_repo.py`, #228) —
  for a classic PAT that means the `repo` scope. No `project` write and no
  package, workflow or admin scopes. It is **not a read-only token**: the
  "Restore board state" step reads the state file and the "Save board state"
  step writes it (`PUT …/contents/…`) on every tick. A token narrowed to
  `read:project` alone fails both steps, and with them every status-change
  alert (#389). It is used **only** as the Authorization header for GitHub
  GraphQL/REST and is never printed or written anywhere; `GITHUB_TOKEN` alone
  cannot read Projects v2. **Rotation note:** the token deployed before this
  rule had wider, unverified scopes and expires **2027-12-09**; when the owner
  replaces it, record the replacement's expiry date here and update the
  `OPENKB_COMMON_PAT` repository secret.
- Destination `chat_id` / `message_thread_id` come from repository secrets
  (`TELEGRAM_CHAT_ID`, `TELEGRAM_THREAD_TASKS` — the alerts group / TASKS
  topic) wired into both workflows' `env` blocks; the IDs live only in those
  secrets and are never committed (example placeholders in this doc:
  `-1001234567890`, thread `111`). When Telegram refuses a message, the log
  shows only the error code and the description of its answer, never the rest
  (#776): the answer for a group that was upgraded to a supergroup holds the
  **new chat id**, and GitHub masks only the stored, old one. The log then says
  that `TELEGRAM_CHAT_ID` must be updated. Take the new id from a private
  `getUpdates` call, not from the log.
- Both workflows run with top-level `permissions: contents: read` (checkout
  only).

## Verifying

```bash
# unit: formats (letter-exact), diff logic, inactivity logic
uv run --no-sync pytest tests/test_task_events.py

# unit: state transport (baseline semantics, create/update, workflow shape)
uv run --no-sync pytest tests/test_state_repo.py

# unit: workflow shape (no sleeping chain, one job per run, triggers) and the
# secret-surface guard (the board token must stay in board-watch.yml only)
uv run --no-sync pytest tests/test_workflow_lint.py

# manual watcher run, no Telegram traffic, state untouched
# (the log shows item numbers and counts only)
gh workflow run "Board watch" --ref main -f dry_run=true

# manual watcher run against the live board (real messages)
gh workflow run "Board watch" --ref main
```

A real run never logs message text — it logs `message_id=… chat=… thread=…`
per delivery, and `message_id` is the arrival evidence. Bodies reach Telegram
only: the Actions log is public and the board is private planning tooling
(review #162, part 2, #250). A dry run in GitHub Actions does not log it either
(see [Dry runs](#dry-runs-250)). Live verification evidence (new issue + one real column
move) is recorded on #122.

## Tick reliability: the external 15-minute trigger

GitHub's `schedule` trigger drops ticks (documented: "some queued jobs may be
dropped" at high-load windows; community threads 213757/211258), so the
15-minute cadence is driven by an **external trigger**: one cron entry on any
always-on machine with `gh` authenticated and `actions: write` on the repo —
it dispatches the workflow every 15 minutes and holds **no GitHub runner
between ticks** (`crontab -e`):

```cron
6,21,36,51 * * * * gh run list -R mike-011/OpenKB --workflow board-watch.yml --limit 1 --json createdAt --jq 'if .[0] == null then true else (.[0].createdAt | fromdateiso8601) < (now - 600) end' | grep -q true && gh workflow run "Board watch" -R mike-011/OpenKB --ref main
```

The `gh run list` guard (fires two minutes after each schedule slot) skips
the dispatch when any board-watch run happened in the last 10 minutes, so the
external trigger and the backup `schedule` do not normally double a tick — a
manual run counts as its tick, and the worst race (a schedule tick delayed
past the guard's window) costs one extra short run whose diff stays silent.
The `schedule` cron (offset ticks at :04/:19/:34/:49 UTC) stays as the
best-effort backup igniter. A missed tick still costs only DELAY: the diff
runs against the last snapshot, so moves are delivered on the first tick that
runs. Manual re-kick: `gh workflow run "Board watch" -R mike-011/OpenKB --ref main`
(dry run: add `-f dry_run=true`).

Earlier cadence was a self-perpetuating in-repo chain (Plan A, #122): every
run slept 14 minutes on a runner (`sleep 840`) and then dispatched its
successor. Review finding #184 measured what that cost — every run held a
runner ~14 minutes (~48k runner-minutes per month, free only while the repo
is public), the sleeping `chain` job held the shared concurrency group so
manual dispatches waited behind it, and every tick stacked two check runs
(watch + chain) on the head of `main` — while the schedule backup fired only
twice between 2026-12-10 and 2026-12-14. The chain job, `scripts/chain_next.py`
and its tests are removed; the workflow shape is pinned by
`tests/test_workflow_lint.py`.

## New-issue message: the single status line (owner request)

The New issue message carries ONE status line (never a transition): the item's
board column at send time with its color circle, or `⚪ no status` when the
issue is not on the board yet or has no column yet (the owner: useful info
too). The lookup is read-only and never blocks the notification: any lookup
failure falls back to `⚪ no status`.

**Dormant in the issues workflow for now (#249):** the `issues: [opened]` job
is triggerable by anyone, so the board token is deliberately NOT injected
there (least privilege), and the lookup code itself is currently dead — it
always falls back to `⚪ no status` — with its own fix tracked separately
(#203). Every new-issue notification therefore shows `⚪ no status` until
both land. Whether a token goes back into that job is an owner decision: the
token from "Configuration and secrets" can also write the state repository,
so it must not be the one wired into a job anyone can trigger.
