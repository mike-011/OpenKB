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
- The stop date is "today + 15 days" (the owner's formula "idle_day + 15 days
  from today": the guard fires at idle day 45 and scheduled workflows
  auto-disable at idle day 60, so the warning window is 15 days).
- At most one warning per 24h, deduped through the SAME state file
  (``idle_warning_at``). Under 45 days: silent.

State file (JSON, actions/cache ``board-state-*`` in CI):
    {"version": 1, "items": {<project item node id>: {number, title, url,
    "status"}}, "idle_warning_at": <ISO-8601 UTC or null>}

Dry runs (``--dry-run`` / ``DRY_RUN=1``) print the messages and NEVER touch
Telegram or the state file.

Delivery semantics (#419): messages are paced ``SEND_PACE_SECONDS`` apart and
each send retries transient failures (HTTP 429 honoring ``retry_after``, 5xx,
connection resets) up to ``SEND_MAX_ATTEMPTS`` times. State advances
INCREMENTALLY after every delivered message (``advance_state``), so a run
that dies mid-batch persists exactly what it delivered and the next tick
resumes with only the undelivered remainder -- at-least-once per message,
never a re-delivered batch.

Secrets (never printed, never committed, never logged):
- ``TELEGRAM_BOT_TOKEN`` -- Bot API auth (same bot as the CI alerts).
- ``OPENKB_COMMON_PAT`` -- classic PAT, used ONLY as the Authorization header
  for GitHub GraphQL in ``watch`` (Projects v2 needs the ``project`` scope).

Message formats, cadence and storage details: ``docs/task-events-notify.md``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import sleep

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
# "idle_day + 15 days from today" window between the two.
IDLE_THRESHOLD_DAYS = 45
IDLE_STOP_OFFSET_DAYS = 15
IDLE_WARNING_COOLDOWN = timedelta(hours=24)

STATE_VERSION = 1

# Delivery resilience (#419): sends are paced below Telegram's per-chat flood
# limit and transient failures are retried instead of aborting the batch.
SEND_MAX_ATTEMPTS = 5
RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})
RETRY_BACKOFF_SECONDS = 5.0
SEND_PACE_SECONDS = 3.0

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
    """HTML-escape a user-controlled title (&, <, >) for Telegram HTML mode.

    & goes first so the later escapes are not re-escaped; the title lands in
    anchor content (never in an attribute), so exactly those three suffice.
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
    status_line = f"{color_emoji(status_color or '')} {status}" if status else "\u26aa no status"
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
        f"{color_emoji(old_color)} {old_status} -> {color_emoji(new_color)} {new_status}"
    )


def warning_stop_date(today: date) -> date:
    """The "Notifications will stop on" date: ``today + 15 days``.

    The owner's formula "idle_day + 15 days from today" (#122): the guard
    fires at idle day 45 and the schedule auto-disables at idle day 60, so the
    promised stop point is 15 days out from the warning day.
    """
    return today + timedelta(days=IDLE_STOP_OFFSET_DAYS)


def format_idle_warning(today: date) -> str:
    """Letter-exact idle warning: header / auto-disable line / stop-date line."""
    stop = warning_stop_date(today).isoformat()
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


def plan_run(
    state: Mapping | None,
    new_items: Mapping,
    idle_days: int,
    now: datetime,
    status_colors: Mapping[str, str] | None = None,
) -> tuple[list[str], dict]:
    """Pure decision core: ``(messages to send, new state to persist)``.

    ``state`` is the previous state mapping, or ``None`` for a baseline run --
    which is silent by definition: it only initializes the state, no
    notifications of any kind. Messages = one per formattable move (board
    drafts skipped), then at most one idle warning.

    ``status_colors`` maps Status option name -> option color (read from the
    board snapshot); unknown/missing colors render the gray circle.
    """
    messages, new_state, _ = _plan_run(state, new_items, idle_days, now, status_colors)
    return messages, new_state


def _plan_run(
    state: Mapping | None,
    new_items: Mapping,
    idle_days: int,
    now: datetime,
    status_colors: Mapping[str, str] | None = None,
) -> tuple[list[str], dict, list[str | None]]:
    """Like ``plan_run`` but also returns the board item key each message
    advances (``None`` for the idle warning) -- the delivery loop needs it for
    the incremental state saves (#419).
    """
    baseline = state is None
    old_state = state or {}
    old_items = old_state.get("items") or {}
    colors = dict(status_colors or {})
    last_warning_at = parse_datetime(old_state.get("idle_warning_at"))
    messages: list[str] = []
    message_keys: list[str | None] = []
    next_warning_at = last_warning_at
    if not baseline:
        for move in diff_status_moves(old_items, new_items):
            number = move.get("number")
            if not isinstance(number, int) or not move["title"] or not move["url"]:
                continue  # board draft: tracked silently, no message shape fits
            messages.append(
                format_status_change(
                    number,
                    move["title"],
                    move["old_status"],
                    str(colors.get(move["old_status"]) or ""),
                    move["new_status"],
                    str(colors.get(move["new_status"]) or ""),
                    move["url"],
                )
            )
            message_keys.append(str(move["key"]))
        if idle_warning_due(idle_days, last_warning_at, now):
            messages.append(format_idle_warning(now.date()))
            message_keys.append(None)
            next_warning_at = now
    new_state = {
        "version": STATE_VERSION,
        "items": dict(new_items),
        "idle_warning_at": format_datetime(next_warning_at),
    }
    return messages, new_state, message_keys


def advance_state(state: Mapping, new_state: Mapping, key: str | None) -> dict:
    """Copy of ``state`` with exactly one delivered message's outcome applied.

    ``key`` is the board item that message announced (its fresh record is
    copied from ``new_state``), or ``None`` for the idle warning (which
    advances ``idle_warning_at`` instead). Everything else in ``state`` stays
    untouched, so undelivered moves still diff on the next tick (#419).
    """
    updated = dict(state)
    if key is not None:
        items = dict(state.get("items") or {})
        items[key] = (new_state.get("items") or {})[key]
        updated["items"] = items
    else:
        updated["idle_warning_at"] = new_state.get("idle_warning_at")
    return updated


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


# --- network (never called by the unit tests) -------------------------------


def _retry_after_seconds(detail: str) -> float | None:
    """Telegram's ``retry_after`` (plus one second) from a 429 body, else None."""
    try:
        body = json.loads(detail)
    except (TypeError, ValueError):
        return None
    params = body.get("parameters") if isinstance(body, Mapping) else None
    value = params.get("retry_after") if isinstance(params, Mapping) else None
    return float(value) + 1 if isinstance(value, (int, float)) else None


def send_message(token: str, payload: Mapping, dry_run: bool = False) -> dict | None:
    """POST to Telegram sendMessage; return the response JSON (has message_id).

    Dry run: print the payload, send nothing, return ``None``. The request URL
    carries the bot token -- never echo it on failure.

    Transient failures (HTTP 429/5xx, connection resets, timeouts) are retried
    up to ``SEND_MAX_ATTEMPTS`` times: 429 honors Telegram's ``retry_after``,
    everything else backs off linearly (#419). Only persistent failures abort
    the run.
    """
    if dry_run:
        print("dry-run payload:")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return None
    request = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    body: dict | None = None
    for attempt in range(1, SEND_MAX_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            if exc.code in RETRYABLE_HTTP and attempt < SEND_MAX_ATTEMPTS:
                sleep(_retry_after_seconds(detail) or RETRY_BACKOFF_SECONDS * attempt)
                continue
            raise SystemExit(f"sendMessage failed: HTTP {exc.code} {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt < SEND_MAX_ATTEMPTS:
                sleep(RETRY_BACKOFF_SECONDS * attempt)
                continue
            raise SystemExit(f"sendMessage failed: {exc}") from None
    if not body or not body.get("ok"):
        raise SystemExit(f"sendMessage rejected: {str(body)[:300]}")
    return body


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


def _report(text: str, body: Mapping | None, chat_id: str, thread_id: str) -> None:
    print("message:")
    print(text)
    result = body.get("result") if isinstance(body, Mapping) else None
    if isinstance(result, Mapping):
        print(f"message_id={result.get('message_id')} chat={chat_id} thread={thread_id or '-'}")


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
        _report(text, body, chat_id, thread_id)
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
    messages, new_state, message_keys = _plan_run(state, new_items, idle_days, now, status_colors)

    prev = "baseline" if state is None else str(len(state.get("items") or {}))
    print(
        f"board items: {len(new_items)} (previous: {prev}); "
        f"idle days: {idle_days}; messages: {len(messages)}"
    )
    for index, text in enumerate(messages):
        if index:
            sleep(SEND_PACE_SECONDS)  # stay under Telegram's per-chat flood limit
        body = send_message(token, build_payload(chat_id, thread_id, text), dry_run)
        _report(text, body, chat_id, thread_id)
        if not dry_run and state is not None:
            state = advance_state(state, new_state, message_keys[index])
            save_state(state_path, state)  # at-least-once per delivered message
    if dry_run:
        print("dry-run: nothing sent, state untouched")
        return 0
    save_state(state_path, new_state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
