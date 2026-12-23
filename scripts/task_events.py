"""Deterministic Telegram task-event notifications (#122) -- zero LLM.

Two notification paths, both delivered as Telegram HTML
(``parse_mode=HTML``) to the owner's alerts group/topic:

1. ``new-issue`` -- called by ``.github/workflows/telegram-task-notify.yml``
   on the native ``issues: [opened]`` trigger (ANY issue, regardless of
   assignee). Message (letter-exact, 4 lines: the title anchor, one empty
   line, then ONE status line -- no transition; the board column at send
   time, or ``\u26aa no status`` when unset/absent):

       \U0001f195 New issue:
       <a href="<html_url>">#<N> <title></a>

2. ``watch`` -- called by ``.github/workflows/board-watch.yml`` on a 15-minute
   schedule (plus ``workflow_dispatch``): GraphQL snapshot of the owner's
   Projects v2 board (user mike-011, project #6), diffed against the previous
   snapshot; ONE message per moved item (letter-exact, 4 lines, one empty
   line before the status line):

       \U0001f500 Status change:
       <a href="<html_url>">#<N> <title></a>

       <old emoji> <old column> -> <new emoji> <new column>

   The title IS the hyperlink (no bare URL line anywhere); user-controlled
   titles are HTML-escaped (&, <, >) before landing inside the anchor. Each
   column gets one owner-approved circle emoji keyed on the Status option
   ``color`` READ from the board at runtime (never hardcoded):
   GREEN \U0001f7e2, BLUE \U0001f535, YELLOW \U0001f7e1, PURPLE \U0001f7e3,
   ORANGE \U0001f7e0, RED \U0001f534, GRAY \u26aa, PINK \U0001fa77,
   BROWN \U0001f7e4, anything else \u26aa.

   plus the inactivity guard (letter-exact, 3 lines):

       \u26a0\ufe0f Repo idle 45+ days
       Scheduled workflows auto-disable at 60 days of inactivity!
       Notifications will stop on <date>

Diff rules (tight scope, owner spec):
- Watched field = the Status single-select ONLY (column names like
  Backlog/Ready/In progress/In review/Done). Every other field change (title
  edits etc.) is ignored -- the title is read FRESH from the new snapshot for
  the message text.
- A "move" = a Status change between two REAL columns: both values non-empty
  and different. Unset<->column transitions are silent (an unset value is not
  a board column).
- Items added to / removed from the board between snapshots update state
  silently, no messages.
- First run without state = silent baseline initialization (no notifications
  of any kind, including the idle warning).
- Items without issue/PR content (board drafts) are tracked in state but
  cannot fill "#<N> <title> <html_url>", so their moves are silent.

Inactivity guard rules:
- Repo activity age = today (UTC) minus the most recent of ``pushedAt`` /
  ``updatedAt`` (repository GraphQL). Idle >= 45 days -> warn.
- The stop date is the auto-disable day: last activity + 60 days,
  computed from the LAST ACTIVITY, never from the warning day (#205). The
  owner's formula "idle_day + 15 days from today" holds when the guard
  fires at idle day 45; later warnings shrink the window honestly (idle
  day 59 -> one day left).
- At most one warning per 24h, deduped through the SAME state file
  (``idle_warning_at``). Under 45 days: silent.

State file (JSON; ``STATE_PATH``, in CI restored/saved through
``scripts/state_repo.py`` from the PRIVATE state repository, never
actions/cache):
    {"version": 1, "items": {<project item node id>: {number, title, url,
    "status"}}, "idle_warning_at": <ISO-8601 UTC or null>}

Delivery is per-message (#204): ``watch`` persists the state right after
EACH delivered message (that move's item advanced in ``items``), so a
failure on message k never re-sends 1..k-1 -- the next run resumes at k.
Sends are retried on transient failures (HTTP 429 honours Telegram's
``retry_after``); a permanent failure still exits non-zero with the
already-delivered messages recorded.

Dry runs (``--dry-run`` / ``DRY_RUN=1``) print the messages and NEVER touch
Telegram or the state file.

Secrets (never printed, never committed, never logged):
- ``TELEGRAM_BOT_TOKEN`` -- Bot API auth (same bot as the CI alerts).
- ``OPENKB_COMMON_PAT`` -- single-purpose board token, used ONLY as the
  Authorization header. This script only reads with it (board snapshot and
  repo activity); the same token also writes the private state repository
  through ``scripts/state_repo.py``. Injected by the watcher workflow only
  (#249).

Message formats, cadence and storage details: ``docs/task-events-notify.md``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TELEGRAM_API = "https://api.telegram.org"
GITHUB_GRAPHQL = "https://api.github.com/graphql"

# Owner-mandated targets (#122): the watched Projects v2 board and repository.
DEFAULT_PROJECT_OWNER = "mike-011"
DEFAULT_PROJECT_NUMBER = 6
DEFAULT_REPOSITORY = "mike-011/OpenKB"

# The ONE watched field (column) of the board.
STATUS_FIELD = "Status"

# Message first lines -- letter-exact (colon included), locked by tests.
NEW_ISSUE_LINE = "\U0001f195 New issue:"
STATUS_CHANGE_LINE = "\U0001f500 Status change:"

# Status option color -> circle emoji (owner-approved map). The KEY is the
# Projects v2 single-select option ``color`` as GraphQL reports it -- the
# board's palette itself is READ at runtime, never hardcoded.
COLOR_EMOJI = {
    "GREEN": "\U0001f7e2",
    "BLUE": "\U0001f535",
    "YELLOW": "\U0001f7e1",
    "PURPLE": "\U0001f7e3",
    "ORANGE": "\U0001f7e0",
    "RED": "\U0001f534",
    "GRAY": "\u26aa",
    "PINK": "\U0001fa77",
    "BROWN": "\U0001f7e4",
}
DEFAULT_COLOR_EMOJI = "\u26aa"
IDLE_WARNING_LINE = "\u26a0\ufe0f Repo idle 45+ days"
IDLE_WARNING_AUTO_DISABLE = "Scheduled workflows auto-disable at 60 days of inactivity!"
IDLE_WARNING_STOP_PREFIX = "Notifications will stop on "

# Inactivity guard thresholds (#122 owner additions): warn from idle day 45,
# GitHub auto-disables scheduled workflows at idle day 60 -- the owner's
# "idle_day + 15 days from today" warning window at the threshold. The stop
# date is the auto-disable day itself, computed from the last activity
# (#205), so later warnings promise only the days that remain.
IDLE_THRESHOLD_DAYS = 45
IDLE_STOP_OFFSET_DAYS = 15
IDLE_DISABLE_DAYS = IDLE_THRESHOLD_DAYS + IDLE_STOP_OFFSET_DAYS
IDLE_WARNING_COOLDOWN = timedelta(hours=24)

STATE_VERSION = 1

BOARD_ITEMS_QUERY = """
query($owner: String!, $number: Int!, $cursor: String) {
  user(login: $owner) {
    projectV2(number: $number) {
      items(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          content {
            ... on Issue { number title url }
            ... on PullRequest { number title url }
          }
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2SingleSelectField { name options { name color } } }
              }
            }
          }
        }
      }
    }
  }
}
"""

REPO_ACTIVITY_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { pushedAt updatedAt }
}
"""


# --- message formats (letter-exact, Telegram HTML) --------------------------


def escape_html(text: str) -> str:
    """HTML-escape user-controlled text (&, <, >) for Telegram HTML mode.

    & goes first so the later escapes are not re-escaped; titles and board
    column names land in message content (never in an attribute), so exactly
    those three suffice (#253: column names need escaping too).
    """
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def color_emoji(color: str | None) -> str:
    """Owner-approved circle for a Status option ``color``; anything else gray."""
    return COLOR_EMOJI.get(str(color).strip().upper(), DEFAULT_COLOR_EMOJI)


def format_new_issue(
    number: int,
    title: str,
    url: str,
    status: str | None = None,
    status_color: str | None = None,
) -> str:
    """Letter-exact new-issue message (4 lines): ``header:`` / title-as-hyperlink /
    empty / ONE status line (owner: "no transition, just one status"):

    ``{emoji} {status}`` when the item already has a column on the board,
    ``\u26aa no status`` otherwise (unset/absent -- the owner: useful info too).
    """
    status_line = (
        f"{color_emoji(status_color or '')} {escape_html(status)}" if status else "\u26aa no status"
    )
    return f'{NEW_ISSUE_LINE}\n<a href="{url}">#{number} {escape_html(title)}</a>\n\n{status_line}'


def pick_issue_status(
    items: dict[str, dict], colors: dict[str, str], number: int
) -> tuple[str | None, str | None]:
    """The board Status of issue ``number`` as ``(name, option color)``.

    ``(None, None)`` when the issue is not on the board yet or has no column
    yet -- the new-issue message then honestly shows ``\u26aa no status``.
    """
    for item in items.values():
        content = item.get("content") or {}
        if content.get("number") == number and item.get("status"):
            status = item["status"]
            return status, colors.get(status, "")
    return None, None


def format_status_change(
    number: int,
    title: str,
    old_status: str,
    old_color: str,
    new_status: str,
    new_color: str,
    url: str,
) -> str:
    """Letter-exact move message (4 lines, ONE empty line before the status line):

    ``header:`` / title-as-hyperlink / empty /
    ``<old emoji> <old column> -> <new emoji> <new column>``.
    """
    return (
        f'{STATUS_CHANGE_LINE}\n<a href="{url}">#{number} {escape_html(title)}</a>\n'
        f"\n"
        f"{color_emoji(old_color)} {escape_html(old_status)} -> "
        f"{color_emoji(new_color)} {escape_html(new_status)}"
    )


def warning_stop_date(last_activity: date) -> date:
    """The "Notifications will stop on" date: the auto-disable day.

    ``last_activity + 60 days`` -- the day GitHub disables scheduled
    workflows for inactivity. A property of the LAST ACTIVITY, never of the
    warning day (#205): the owner's "idle_day + 15 days from today" holds
    when the guard fires at idle day 45, and the window shrinks honestly
    for later warnings (idle day 59 -> one day left).
    """
    return last_activity + timedelta(days=IDLE_DISABLE_DAYS)


def format_idle_warning(last_activity: date) -> str:
    """Letter-exact idle warning: header / auto-disable line / stop-date line.

    ``last_activity`` (not the warning day) drives the stop date.
    """
    stop = warning_stop_date(last_activity).isoformat()
    return f"{IDLE_WARNING_LINE}\n{IDLE_WARNING_AUTO_DISABLE}\n{IDLE_WARNING_STOP_PREFIX}{stop}"


def build_payload(chat_id: str, thread_id: str, text: str) -> dict:
    """Telegram HTML sendMessage payload (``parse_mode=HTML``, owner spec).

    Every message rides HTML mode; the idle-warning text carries no markup,
    so its delivered rendering is unchanged.
    """
    payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if thread_id:
        payload["message_thread_id"] = int(thread_id)
    return payload


# --- pure decision core -----------------------------------------------------


def diff_status_moves(old_items: Mapping, new_items: Mapping) -> list[dict]:
    """Status-to-status moves present in BOTH snapshots, deterministic order.

    A move needs a real old column AND a real new column (both non-empty,
    different). Items missing from either snapshot, unset<->column transitions
    and non-Status field changes never appear here. Titles/urls are read
    FRESH from ``new_items``. Order: issue number, then item key.
    """
    moves: list[dict] = []
    for key, new in new_items.items():
        old = old_items.get(key)
        if not isinstance(old, Mapping) or not isinstance(new, Mapping):
            continue
        old_status = str(old.get("status") or "")
        new_status = str(new.get("status") or "")
        if not old_status or not new_status or old_status == new_status:
            continue
        moves.append(
            {
                "key": key,
                "number": new.get("number"),
                "title": str(new.get("title") or ""),
                "url": str(new.get("url") or ""),
                "old_status": old_status,
                "new_status": new_status,
            }
        )
    moves.sort(key=lambda move: (move["number"] or 0, str(move["key"])))
    return moves


def idle_days_between(last_activity: date, today: date) -> int:
    """Whole days since ``last_activity`` (never negative)."""
    return max((today - last_activity).days, 0)


def idle_warning_due(idle_days: int, last_warning_at: datetime | None, now: datetime) -> bool:
    """True when the idle warning must fire: >= 45 idle days AND 24h+ since the last one."""
    if idle_days < IDLE_THRESHOLD_DAYS:
        return False
    if last_warning_at is None:
        return True
    return (now - last_warning_at) >= IDLE_WARNING_COOLDOWN


def _step_state(old_items: Mapping, advanced: Mapping, warning_at: datetime | None) -> dict:
    """The state valid after one more delivered message (#204): the previous
    items plus every so-far-delivered move advanced to the new snapshot."""
    return {
        "version": STATE_VERSION,
        "items": {**old_items, **advanced},
        "idle_warning_at": format_datetime(warning_at),
    }


def plan_delivery(
    state: Mapping | None,
    new_items: Mapping,
    idle_days: int,
    now: datetime,
    status_colors: Mapping[str, str] | None = None,
) -> tuple[list[dict], dict]:
    """Delivery-robust decision core: ``(steps, final_state)`` (fixes #204).

    Each step is ``{"key", "text", "state"}``: the message to send and the
    state to persist the moment THAT message is delivered -- per-message
    progress, so a failure on message k never re-sends 1..k-1 on the next
    run. ``final_state`` is what a fully delivered batch leaves behind.

    ``state`` is the previous state mapping, or ``None`` for a baseline run --
    which is silent by definition: it produces no steps and only initializes
    the final state. Steps run in the message order: one per formattable move
    (board drafts skipped), then at most one idle warning.

    ``status_colors`` maps Status option name -> option color (read from the
    board snapshot); unknown/missing colors render the gray circle.
    """
    baseline = state is None
    old_state = state or {}
    old_items = old_state.get("items") or {}
    colors = dict(status_colors or {})
    last_warning_at = parse_datetime(old_state.get("idle_warning_at"))
    steps: list[dict] = []
    advanced: dict = {}
    next_warning_at = last_warning_at
    if not baseline:
        for move in diff_status_moves(old_items, new_items):
            number = move.get("number")
            if not isinstance(number, int) or not move["title"] or not move["url"]:
                continue  # board draft: tracked silently, no message shape fits
            key = str(move["key"])
            advanced[key] = dict(new_items[key])
            steps.append(
                {
                    "key": key,
                    "text": format_status_change(
                        number,
                        move["title"],
                        move["old_status"],
                        str(colors.get(move["old_status"]) or ""),
                        move["new_status"],
                        str(colors.get(move["new_status"]) or ""),
                        move["url"],
                    ),
                    "state": _step_state(old_items, advanced, last_warning_at),
                }
            )
        if idle_warning_due(idle_days, last_warning_at, now):
            # Stop date from the last activity (#205): today minus idle
            # days -- the exact inverse of idle_days_between.
            last_activity = now.date() - timedelta(days=idle_days)
            next_warning_at = now
            steps.append(
                {
                    "key": "idle-warning",
                    "text": format_idle_warning(last_activity),
                    "state": _step_state(old_items, advanced, next_warning_at),
                }
            )
    final_state = {
        "version": STATE_VERSION,
        "items": dict(new_items),
        "idle_warning_at": format_datetime(next_warning_at),
    }
    return steps, final_state


def plan_run(
    state: Mapping | None,
    new_items: Mapping,
    idle_days: int,
    now: datetime,
    status_colors: Mapping[str, str] | None = None,
) -> tuple[list[str], dict]:
    """Pure decision core: ``(messages to send, new state to persist)``.

    Thin wrapper over :func:`plan_delivery` (#204) that keeps the original
    all-or-nothing contract (message texts and the final state only) for
    callers that plan without delivering. See ``plan_delivery`` for the
    semantics of baseline runs, message order and ``status_colors``.
    """
    steps, final_state = plan_delivery(state, new_items, idle_days, now, status_colors)
    return [step["text"] for step in steps], final_state


# --- GraphQL payload parsing ------------------------------------------------


def parse_board_snapshot(data: Mapping) -> dict[str, dict]:
    """One GraphQL page -> ``{item node id: {number, title, url, status}}``.

    ``status`` is the value of the Status single-select (``""`` when unset);
    every other field is ignored. Raises ``ValueError`` when the response
    carries no project (wrong owner/number -- fail loudly, never guess).
    """
    project = ((data.get("data") or {}).get("user") or {}).get("projectV2")
    if not isinstance(project, Mapping):
        raise ValueError("board query returned no projectV2 node")
    items: dict[str, dict] = {}
    for node in (project.get("items") or {}).get("nodes") or []:
        parsed = _parse_board_item(node)
        if parsed is not None:
            key, item = parsed
            items[key] = item
    return items


def _parse_board_item(node: object) -> tuple[str, dict] | None:
    if not isinstance(node, Mapping):
        return None
    key = str(node.get("id") or "")
    if not key:
        return None
    content = node.get("content") or {}
    if not isinstance(content, Mapping):
        content = {}
    number = content.get("number")
    status = ""
    for value in (node.get("fieldValues") or {}).get("nodes") or []:
        if not isinstance(value, Mapping):
            continue
        field = value.get("field") or {}
        if isinstance(field, Mapping) and str(field.get("name") or "") == STATUS_FIELD:
            status = str(value.get("name") or "")
    return key, {
        "number": number if isinstance(number, int) else None,
        "title": str(content.get("title") or ""),
        "url": str(content.get("url") or ""),
        "status": status,
    }


def parse_status_colors(data: Mapping) -> dict[str, str]:
    """``{Status option name: color}`` from the field definition on the page.

    The option list rides along every Status field value node (identical on
    each item/page, merged idempotently). Empty map when no Status value or
    no options are present -- the caller then renders gray circles.
    """
    project = ((data.get("data") or {}).get("user") or {}).get("projectV2")
    if not isinstance(project, Mapping):
        return {}
    colors: dict[str, str] = {}
    for node in (project.get("items") or {}).get("nodes") or []:
        if not isinstance(node, Mapping):
            continue
        for value in (node.get("fieldValues") or {}).get("nodes") or []:
            if not isinstance(value, Mapping):
                continue
            field = value.get("field") or {}
            if not isinstance(field, Mapping) or str(field.get("name") or "") != STATUS_FIELD:
                continue
            for option in field.get("options") or []:
                if not isinstance(option, Mapping):
                    continue
                name = str(option.get("name") or "")
                if name:
                    colors[name] = str(option.get("color") or "")
    return colors


def parse_activity(data: Mapping) -> date | None:
    """Repo activity date = the MORE RECENT of ``pushedAt`` / ``updatedAt``.

    ``None`` when neither parses -- the caller then treats activity age as
    unknown and stays silent rather than warning on guessed data.
    """
    repo = (data.get("data") or {}).get("repository") or {}
    if not isinstance(repo, Mapping):
        return None
    days: list[date] = []
    for field in ("pushedAt", "updatedAt"):
        raw = repo.get(field)
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        days.append(parsed.astimezone(timezone.utc).date())
    return max(days) if days else None


def parse_datetime(value: object) -> datetime | None:
    """ISO-8601 -> aware UTC datetime; ``None`` for empty/unparseable values."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def format_datetime(value: datetime | None) -> str | None:
    """Aware datetime -> ISO-8601 UTC string (``None`` passthrough)."""
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat()


# --- state file -------------------------------------------------------------


def load_state(path: str | Path) -> dict | None:
    """Previous state mapping, or ``None`` when absent (= baseline run)."""
    state_path = Path(path)
    if not state_path.exists():
        return None
    data = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"corrupt state file: {state_path}")
    return data


def save_state(path: str | Path, state: Mapping) -> None:
    """Atomic JSON write (tmp file + rename). Never called on dry runs."""
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_name(state_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
    )
    tmp_path.replace(state_path)


# --- network (Telegram send retries are unit-tested through injected
# seams -- no real traffic; the GraphQL helpers are exercised in CI only) ----

# Delivery reliability (#204): bounded retries for transient send failures.
SEND_ATTEMPTS = 3
SEND_BACKOFF_SECONDS = 2.0
RETRY_AFTER_CAP = 120.0


def _parse_retry_after(raw: str) -> float | None:
    """Telegram's ``parameters.retry_after`` (seconds) from a 429 body.

    ``None`` when the body carries no usable value -- the caller then falls
    back to the flat backoff.
    """
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    params = body.get("parameters") if isinstance(body, Mapping) else None
    value = params.get("retry_after") if isinstance(params, Mapping) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)
    return None


def retry_delay(error_code: int, error_body: str) -> float | None:
    """Seconds to wait before retrying sendMessage (``None`` = permanent).

    HTTP 429 honours the server's ``retry_after`` exactly (capped at
    ``RETRY_AFTER_CAP`` so one flood wait cannot pin the CI job for hours);
    5xx are transient with a flat backoff; every other code is permanent
    (bad chat id, parse error -- retrying cannot help).
    """
    if error_code == 429:
        return min(_parse_retry_after(error_body) or SEND_BACKOFF_SECONDS, RETRY_AFTER_CAP)
    if 500 <= error_code < 600:
        return SEND_BACKOFF_SECONDS
    return None


def send_message(token: str, payload: Mapping, dry_run: bool = False, *, opener=None, sleep=None):
    """POST to Telegram sendMessage; return the response JSON (has message_id).

    Transient failures retry up to ``SEND_ATTEMPTS`` attempts, each wait
    chosen by :func:`retry_delay` (#204) -- a 429 sleeps the server's
    ``retry_after`` before the next attempt. Exhausted retries and permanent
    failures raise SystemExit; the caller keeps the per-message delivery
    state around that boundary (:func:`deliver_messages`). ``opener`` /
    ``sleep`` are test seams (production: urllib, time.sleep).

    Dry run: print the payload, send nothing, return ``None``. The request URL
    carries the bot token -- never echo it on failure.
    """
    if dry_run:
        print("dry-run payload:")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return None
    open_url = opener or urllib.request.urlopen
    wait = sleep or time.sleep
    request = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(1, SEND_ATTEMPTS + 1):
        try:
            with open_url(request, timeout=30) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            delay = retry_delay(exc.code, raw)
            if delay is None or attempt == SEND_ATTEMPTS:
                raise SystemExit(f"sendMessage failed: HTTP {exc.code} {raw[:300]}") from None
            wait(delay)
        except urllib.error.URLError as exc:
            if attempt == SEND_ATTEMPTS:
                raise SystemExit(f"sendMessage failed: {exc.reason}") from None
            wait(SEND_BACKOFF_SECONDS)
        else:
            if not body.get("ok"):
                raise SystemExit(f"sendMessage rejected: {str(body)[:300]}")
            return body
    raise SystemExit("sendMessage failed")  # unreachable: exits above


def graphql(token: str, query: str, variables: Mapping | None = None) -> dict:
    """POST a GraphQL query with the PAT in the Authorization header.

    The token travels ONLY in the header and is never printed; error output
    shows the status code and response body (which carry no secrets).
    """
    request = urllib.request.Request(
        GITHUB_GRAPHQL,
        data=json.dumps({"query": query, "variables": dict(variables or {})}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise SystemExit(f"GraphQL failed: HTTP {exc.code} {detail}") from None
    except urllib.error.URLError as exc:
        raise SystemExit(f"GraphQL failed: {exc.reason}") from None
    if body.get("errors"):
        raise SystemExit(f"GraphQL errors: {str(body['errors'])[:300]}")
    return body


def fetch_board_items(
    token: str, owner: str, project_number: int
) -> tuple[dict[str, dict], dict[str, str]]:
    """All board items (every page) as ``{node id: {number,title,url,status}}``,
    plus the ``{Status option name: color}`` palette read from the board.
    """
    items: dict[str, dict] = {}
    colors: dict[str, str] = {}
    cursor: str | None = None
    while True:
        variables = {"owner": owner, "number": project_number, "cursor": cursor}
        data = graphql(token, BOARD_ITEMS_QUERY, variables)
        items.update(parse_board_snapshot(data))
        colors.update(parse_status_colors(data))
        page = ((data.get("data") or {}).get("user") or {}).get("projectV2", {}).get("items", {})
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return items, colors
        cursor = info.get("endCursor")


def fetch_repo_activity(token: str, repository: str) -> date | None:
    """Last repo activity date (commit/push or updatedAt, whichever is newer)."""
    owner, _, name = repository.partition("/")
    return parse_activity(graphql(token, REPO_ACTIVITY_QUERY, {"owner": owner, "name": name}))


# --- entry points -----------------------------------------------------------


def _report(body: Mapping | None, chat_id: str, thread_id: str) -> None:
    """Log delivery evidence only -- the message text is NEVER logged.

    The Actions log is public and the board is private planning tooling, so
    the body (title, URL, columns) reaches Telegram and nowhere else (review
    #162 part 2, #250). ``message_id`` is the arrival evidence
    (docs/task-events-notify.md).
    """
    result = body.get("result") if isinstance(body, Mapping) else None
    if isinstance(result, Mapping):
        print(f"message_id={result.get('message_id')} chat={chat_id} thread={thread_id or '-'}")


def deliver_messages(steps: list[dict], send, save) -> None:
    """Deliver every planned step, persisting per-message progress (fixes #204).

    ``send(text)`` delivers one message (reporting included) and ``save(state)``
    persists that step's state -- called immediately after each success. A
    failure inside ``send`` (after send_message's bounded retries) propagates
    with every earlier message already recorded, so the next run resumes at
    the first undelivered message instead of re-sending 1..k-1.
    """
    for step in steps:
        send(step["text"])
        save(step["state"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic Telegram task-event notifications (#122)"
    )
    parser.add_argument("mode", choices=["new-issue", "watch"])
    parser.add_argument(
        "--dry-run", action="store_true", help="print messages instead of sending; state untouched"
    )
    args = parser.parse_args(argv)

    env = os.environ
    dry_run = args.dry_run or env.get("DRY_RUN", "").strip().lower() in {"1", "true", "yes"}
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = env.get("TELEGRAM_CHAT_ID", "").strip()
    thread_id = env.get("TELEGRAM_THREAD_ID", "").strip()
    if not chat_id:
        raise SystemExit("TELEGRAM_CHAT_ID is not set")
    if not token and not dry_run:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set (repository secret)")

    if args.mode == "new-issue":
        number = env.get("ISSUE_NUMBER", "").strip()
        title = env.get("ISSUE_TITLE", "")
        url = env.get("ISSUE_URL", "").strip()
        if not number.isdigit() or not url:
            raise SystemExit("ISSUE_NUMBER / ISSUE_URL missing from the event payload")
        status, status_color = None, None
        pat = env.get("OPENKB_COMMON_PAT", "").strip()
        if pat:
            try:
                items, colors = fetch_board_items(
                    pat,
                    env.get("PROJECT_OWNER", "").strip() or DEFAULT_PROJECT_OWNER,
                    int(env.get("PROJECT_NUMBER", "").strip() or DEFAULT_PROJECT_NUMBER),
                )
                status, status_color = pick_issue_status(items, colors, int(number))
            except Exception as exc:  # lookup must never block the notification
                print(f"board status lookup skipped: {type(exc).__name__}")
        text = format_new_issue(int(number), title, url, status=status, status_color=status_color)
        body = send_message(token, build_payload(chat_id, thread_id, text), dry_run)
        _report(body, chat_id, thread_id)
        return 0

    pat = env.get("OPENKB_COMMON_PAT", "").strip()
    if not pat:
        raise SystemExit("OPENKB_COMMON_PAT is not set (repository secret)")
    owner = env.get("PROJECT_OWNER", "").strip() or DEFAULT_PROJECT_OWNER
    project_number = int(env.get("PROJECT_NUMBER", "").strip() or DEFAULT_PROJECT_NUMBER)
    repository = env.get("GITHUB_REPOSITORY", "").strip() or DEFAULT_REPOSITORY
    state_path = env.get("STATE_PATH", "").strip() or "board-state/state.json"
    now = datetime.now(timezone.utc)

    state = load_state(state_path)
    new_items, status_colors = fetch_board_items(pat, owner, project_number)
    last_activity = fetch_repo_activity(pat, repository)
    idle_days = idle_days_between(last_activity, now.date()) if last_activity else 0
    steps, final_state = plan_delivery(state, new_items, idle_days, now, status_colors)

    prev = "baseline" if state is None else str(len(state.get("items") or {}))
    print(
        f"board items: {len(new_items)} (previous: {prev}); "
        f"idle days: {idle_days}; messages: {len(steps)}"
    )

    def send_one(text: str) -> None:
        body = send_message(token, build_payload(chat_id, thread_id, text), dry_run)
        _report(body, chat_id, thread_id)

    def persist_step(step_state: Mapping) -> None:
        if not dry_run:  # dry runs leave state untouched, by design
            save_state(state_path, step_state)

    deliver_messages(steps, send_one, persist_step)
    if dry_run:
        print("dry-run: nothing sent, state untouched")
        return 0
    save_state(state_path, final_state)  # only reached when ALL messages landed
    return 0


if __name__ == "__main__":
    sys.exit(main())
