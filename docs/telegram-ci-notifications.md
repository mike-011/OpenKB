# Telegram CI notifications (#101)

Every completed GitHub Actions run posts one message to the owner's dedicated
Telegram **alerts group + topic** (moved there from the work topic on the
owner's request — issue #120) — **for any conclusion**, never silently.
Implemented by
[`.github/workflows/telegram-notify.yml`](../.github/workflows/telegram-notify.yml)
+ [`../.github/scripts/telegram_notify.py`](../.github/scripts/telegram_notify.py);
behaviour is pinned down by `tests/test_telegram_notify.py` (54 tests).

Task events (new issues, board column moves) travel a separate, LLM-free path — see [`task-events-notify.md`](task-events-notify.md) (#122).

## Message format

`parse_mode=HTML` (user-controlled text is escaped — commit titles can contain
`<`, `&`, quotes; an unescaped `<` would make Telegram reject the whole message).

```text
<icon> <original GitHub conclusion>
<title minus trailing GitHub PR-suffix tokens> (<run URL>) (#<run number>)
<empty line>
PR #<n1>
PR #<n2>
<empty line>
<DEV|PROD>: <environment URL from secrets, else the run URL>
[<optional context line>]
```

When **no** pull request is associated with the run's commits, the PR block
and its separating empty line are both omitted — the message keeps the
round-3 shape: title line, empty line, env line (then the optional context
line).

Real shape (example values, `example-org/example-repo`, `prod.example.com`
and `192.168.0.77` are NOT this repo — the real dev address is a secret and
never appears in files, logs or comments):

```text
✅ success
ci: Telegram notifications for every CI run (https://github.com/example-org/example-repo/actions/runs/1234567890) (#100)

PR #101
PR #105

DEV: http://ip.ad.dr.es:port
PROD : https://example.com
```

(Here the URL path holds the run *id* `1234567890` while the token shows the
run *number* `100` — GitHub assigns them independently; what matters is that
both come from the same run payload.)

- Line 1: status icon + the **original GitHub wording** of the conclusion
  (`success`, `timed_out`, …) — not a translation.
- Line 2: run title as an HTML `<a href>` link to the run URL (the Markdown
  link form `[title](url)` adapted to the chosen parse mode), then
  ` (#<run number>)` in GitHub's own style. Rules:
  - the title is **verbatim** exactly as GitHub provides it (commit subject or
    the `title` input) with **one named exception** (round 4): GitHub's
    squash-merge suffix — a trailing ` (#<digits>)` token at the END — is
    removed **repeatedly until none remain** (`fix(test): something (#107)`
    → `fix(test): something`; `foo (#107) (#108)` → `foo`). This is a named
    pattern, not a character count: no other prefix, substring or interior
    token is ever touched (`strip_pr_suffix()`). The only other, length-based
    cut is the 4096-char delivery limit below (#253);
  - the number is the run number **of the very run the URL points to**:
    `html_url` and `run_number` are always read from ONE payload
    (`workflow_run` event fields for trigger runs, the dispatch run's own
    id/number for tests) — `run_source_from_env()` / the fetched run object
    make cross-run mixing impossible. The token is omitted rather than guessed
    if the number is unknown;
  - no ticket token and no run-id suffix: an earlier `(#ticket)` slot in the
    owner's mock was actually the run-number slot showing a mismatched value
    ("link goes to run #100 but the message shows #101") — fixed by the
    same-source rule above.
- Line 3: **empty**.
- **PR block** (round 4): one line per pull request associated with the run's
  commits, formatted exactly `PR #N` (decimal number, no link, no trailing
  punctuation), then a **second empty line** before the env line (mandatory
  while the block exists). Source of the numbers:
  `GET /repos/mike-011/OpenKB/commits/{sha}/pulls`
  (`Accept: application/vnd.github+json`) for **each commit of the run** —
  the `workflow_run` payload's `commits` when present, else the run's
  `head_sha` commit (`HEAD_SHA` env / the fetched run object) — **deduped by
  number and sorted ascending** (`collect_commit_shas()` +
  `fetch_pr_numbers()`). A failed API lookup degrades to *no PR block*; a
  notification is never lost or crashed over it. With no PRs found the whole
  block **including its separating empty line** is omitted.
- Env line: **environment label** + `: ` + the address — the literal `URL`
  label from earlier rounds is gone. Two labels exist:
  - `DEV: <secrets.TELEGRAM_DEV_URL>` — every build (dev builds are the only
    kind that exist today); if that secret is empty, the run URL is used
    instead;
  - `PROD: <secrets.TELEGRAM_PROD_URL>` — release builds **only**, and only
    when BOTH conditions hold: the build ref is a version tag ref
    (`refs/tags/v…`, fully qualified — bare names never count, they cannot
    prove they came from a tag; #251) **and** the prod URL secret exists. The
    prod secret was deliberately deleted (there is no v0.6.0 release yet), so
    the PROD branch is currently impossible to trigger — every run prints
    `DEV`. Gate lives in `resolve_environment()` / `is_release_ref()`.
    **Tag runs (#389):** for a `workflow_run` the workflow can only pass
    `head_branch`, which is the *bare* tag name (`v0.6.0`) even for a run on
    a tag, and the payload does not say whether it was a tag or a branch.
    `resolve_release_ref()` therefore proves a bare `v<digit>…` name against
    the repository before it counts — all three must hold: the tag exists
    (`GET …/git/ref/tags/<name>`, exact match), it points at the run's head
    commit (annotated tags are peeled), and **no branch of that name exists**
    (`GET …/git/ref/heads/<name>` → 404). Only `push`, `workflow_dispatch`
    and `release` runs are considered (a pull-request run's `head_branch` is
    the author's branch name). Anything unproven — no tag, tag elsewhere, a
    same-named branch, any lookup error — stays `DEV` with one
    `release check: …; labelling DEV` log line. The lookups use the job's
    read-only token (`contents: read`) and are skipped entirely for ordinary
    branch names and while no prod URL secret exists;
  The addresses are private: never read into the repo, never printed —
  logs and dry-run output mask them as `<ENV URL masked …>`
  (`test_printed_output_masks_env_url_while_payload_carries_it` asserts that
  the printed output masks the address while the Telegram payload carries it).
- Optional final line: an extra context string (deployment URL etc.),
  appended after the env line. Sources, first match wins:
  1. `context` input on `workflow_dispatch` — always honoured (running a
     dispatch already needs write access);
  2. a `CI-Context:` trailer in the head commit message, e.g.
     `CI-Context: PROD : https://example.com` — honoured **only for push
     events onto protected branches** (#248). The head commit message is
     attacker-controlled on pull-request runs (any PR author, forks
     included), so the trailer would otherwise be a free-text line posted
     under the bot's name. The gate reads the triggering build's event
     (`BUILD_EVENT`) and asks the GitHub API whether the branch is protected
     (`GET /repos/{repo}/branches/{branch}` → `protected`, via
     `commit_trailer_allowed()` / `fetch_branch_protected()`). Fail closed:
     any other event, a tag or non-branch ref, a missing token or a failed
     lookup means no trailer.
- **Delivery limit (#253)**: Telegram rejects messages over 4096 characters,
  so an over-long composed message is shortened to fit — the optional context
  line yields first, then the title, and every cut is marked with `…`
  (`fit_escaped()` cuts the raw text, never an HTML entity in half). The
  status line, run link, run number, PR block and env line always survive
  intact; a message that fits is never touched (`TELEGRAM_MESSAGE_LIMIT`).

## Status mapping (all GitHub Actions conclusions)

| `conclusion`       | Icon  | Octicon it mirrors               |
| ------------------- | ----- | -------------------------------- |
| `success`           | ✅    | check-circle-fill                |
| `failure`           | ❌    | x-circle-fill                    |
| `cancelled`         | ⏹️    | stop-fill / circle-slash         |
| `skipped`           | ⏭️    | skip-fill (grey slashed circle)  |
| `neutral`           | ⚪    | grey dot-fill                    |
| `timed_out`         | ⏰    | clock                            |
| `action_required`   | ⚠️    | yellow attention                 |
| `stale`             | ♻️    | refresh (stale)                  |
| `startup_failure`   | 💥    | x-circle / boom                  |
| *(anything else)*   | ❓    | fallback — raw text kept, no crash |

The owner approved this exact glyph set as FINAL: line 1 is always
`<icon> <original GitHub conclusion text>` (e.g. `✅ success`), never a
translated phrase.

The mapping lives in `STATUS_MAP` in `.github/scripts/telegram_notify.py`; the
table above and the PR body document the same list. Unknown conclusions fall
back to ❓ with their original text, so a future GitHub addition can never break
or suppress a notification.

## Triggers

- `workflow_run` → `types: [completed]` for the repo's product workflows
  (`CI`, `Publish to PyPI`). Any conclusion fires it.
- `workflow_run` → `types: [completed]` for `Board watch` too (#389), with
  **one exception to "every run notifies"**: the watcher ticks every 15
  minutes, so it is reported **per transition** — see
  [Board watcher failures](#board-watcher-failures-389) below.
- `workflow_dispatch` for smoke tests and mapping checks:
  - `fake_conclusion` — send with a faked conclusion (failure path);
  - `title` — override line 2 text;
  - `context` — extra context line;
  - `dry_run` — print the payload instead of sending (no Telegram traffic).

The notify workflow does **not** list itself as a `workflow_run` source —
otherwise each notification would trigger the next one forever.

## Board watcher failures (#389)

A failing board watcher used to be invisible: only `CI` and `Publish to PyPI`
were reported, so nobody was told when every tick ended red. A per-run alert
is not an option for a workflow that ticks every 15 minutes (~96 success
messages a day on the same rate-limited bot). So for the workflows named in
`TRANSITION_ONLY_WORKFLOWS` — `Board watch` and nothing else — the script
sends an alert **only when the state changes**:

| This run | Previous run with a verdict | Sent |
| --- | --- | --- |
| failed | succeeded | `❌ failure` — "The board watcher started failing…" |
| failed | failed | nothing (the outage was already announced) |
| succeeded | failed | `✅ success` — "The board watcher recovered…" |
| succeeded | succeeded | nothing (this is the per-tick success) |
| failed | unknown (no history, lookup failed) | `❌ failure` — never lose a failure |
| succeeded | unknown | nothing |

"Failed" = `failure`, `timed_out`, `startup_failure`, `action_required`.
`cancelled` / `skipped` / `neutral` / `stale` carry no verdict (a pending
tick replaced by a newer one is `cancelled`): such a run sends nothing and
is skipped when looking for the previous verdict.

Message (title = the workflow name; no PR block and no `DEV:` line — nothing
was built):

```text
❌ failure
<a href="<run URL>">Board watch</a> (#<run number>)

The board watcher started failing: status-change alerts are delayed until it recovers.
One alert per outage; the next message is the recovery.
```

How it works: the event payload gives the finished run's conclusion, number
and workflow id; **one read-only call**
(`GET /repos/{repo}/actions/workflows/{id}/runs?status=completed&per_page=30`)
with the job's own token gives the previous runs. No new permission
(`actions: read` was already there) and no new secret. The decision is two
pure functions, `previous_decisive_conclusion()` and `watch_alert_kind()`.

Costs and limits, stated plainly:

- every watcher tick now starts one short `Telegram notify` run (checkout +
  one API call). Almost all of them send nothing and end green;
- the de-duplication keeps no state of its own. If the transition alert
  itself cannot be delivered after its retries, that notify run ends red and
  the following ticks see "failed after failed" and stay silent — the next
  message is then the recovery. Periodic reminders during a long outage
  would close that gap; they are not implemented (owner decision);
- when the history lookup fails, a failing tick is reported each time (a
  duplicate rather than a lost alert);
- **strictly additive**: no CI or Publish alert changes — each completed run
  still gets its own message, success included.

## Delivery retries (#389)

The alert is sent through the same bounded-retry sender as the board alerts
(`scripts/telegram_send.py`, see
[`task-events-notify.md`](task-events-notify.md#send-retries-204)) — the
notify job checks out the whole repository, so the helper is always present
at the same revision as the script:

- HTTP **429** waits exactly Telegram's `retry_after` (capped at 120 s);
  HTTP 5xx, network errors and read timeouts wait 2 s;
- **3 attempts** in all, so the worst case is about four minutes of waiting
  — the job cannot hang;
- other 4xx (bad chat id, parse error) fail immediately;
- every retried attempt logs one line
  (`sendMessage attempt 1/3 failed: HTTP 429; retrying in 35s`); when the
  attempts run out the run ends **red** with the HTTP status and Telegram's
  own error text. The bot token and the message text never appear in those
  lines;
- a retry after a timeout can deliver the alert twice (the first answer was
  lost, not the message). Accepted on purpose: a duplicate is harmless, a
  lost alert is not.

Before this, a CI alert got one attempt — a merge-result alert answered with
429 while the bot was rate limited was simply lost.

## Configuration

- Bot: `@sysadminodua_bot`. Token is **only** in the repository secret
  `TELEGRAM_BOT_TOKEN` (`gh secret set TELEGRAM_BOT_TOKEN`); it is never
  committed, logged, echoed or placed in the payload body.
- Env-line target: repository secrets `TELEGRAM_DEV_URL` (dev address, set) and
  `TELEGRAM_PROD_URL` (release address — **not set**, deliberately deleted
  until a release exists). The workflow references only `secrets.<NAME>`;
  empty dev secret ⇒ run URL fallback, empty prod secret ⇒ PROD unreachable.
- Where the environment address may live — each surface, explicitly:
  1. **Repository secret value** — write-only via the API; the only stored
     copy.
  2. **Telegram message text** — sent to the private group/topic only.
  3. Nowhere else: **not** in repo files, **not** in issue/PR bodies or
     comments, **not** in commit messages, **not** in CI logs. Logs are
     public, so every printed byte (preview, dry-run JSON, warnings) passes
     through `redact()`, which masks the dev and prod values — both raw and
     HTML-escaped forms (#253) — as `<ENV URL masked …>`; the unit test
     `test_printed_output_masks_env_url_while_payload_carries_it` pins the
     split (payload carries it, stdout masks it).
- Target `chat_id` / `message_thread_id` come from repository secrets
  (`TELEGRAM_CHAT_ID`, `TELEGRAM_THREAD_ALERTS` — the alerts group/topic)
  wired into the workflow's `env` block; the IDs live only in those secrets
  and are never committed (example placeholders elsewhere in this doc:
  `-1001234567890`, thread `111`).
- The job runs with `permissions: contents: read, actions: read` — it only
  checks out the repo and reads run metadata.

## Verifying

```bash
# real send (message_id in the run log = proof of arrival)
gh workflow run "Telegram notify" --ref main \
  -f fake_conclusion=success -f title="Telegram notify smoke test (#101)"

# failure path / payload only, no Telegram traffic (env URL masked in log)
gh workflow run "Telegram notify" --ref main \
  -f fake_conclusion=timed_out -f dry_run=true

# unit-style: label gates, masking guarantee, every conclusion builds a
# message without crashing
uv run --no-sync pytest tests/test_telegram_notify.py
```

Log check for the masking guarantee: in any run's log the preview line must
show `DEV: <ENV URL masked …>` — the address itself never appears in the log
text, while the delivered Telegram message shows `DEV: <address>`.
