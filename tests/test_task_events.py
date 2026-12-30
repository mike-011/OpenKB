"""Tests for the deterministic task-event notification script (#122).

Loaded straight from ``scripts/task_events.py`` (it is tooling, not package
code) so the exact file the workflows run is what gets tested. Pure unit
tests: no network, no Telegram, no GitHub.

Message shapes (letter-exact, Telegram HTML parse_mode):

    🆕 New issue:                         🔀 Status change:
    <a href="<url>">#<N> <title></a>      <a href="<url>">#<N> <title></a>
    (empty line)                          (empty line)
    ⚪ no status (or <emoji> <column>)    <emoji> <old column> -> <emoji> <new column>

    ⚠️ Repo idle 45+ days
    Scheduled workflows auto-disable at 60 days of inactivity!
    Scheduled ticks stop on <date>          (from idle day 60: "Scheduled
                                            ticks have been disabled since
                                            <date>" + a re-enable line, #389)

Format rules pinned here: the TITLE is the hyperlink (no bare URL line),
line 1 ends with a colon and has NO empty line after it, the status line is
separated by exactly one empty line and carries one color emoji per column
(color read from the board's Status options at runtime), titles AND board
column names are HTML-escaped (&, <, >) before landing in the message (#253).

Diff rules pinned here: move detected / no-move silent / baseline silent /
add-remove silent / unset<->column silent / title-only change silent.
Inactivity rules pinned here: 45-day threshold, stop date = last activity
+ 60 days (the auto-disable day -- the window shrinks as idle grows), daily
(24h) dedupe.
Delivery rules pinned here (#204): per-message delivery state (a failure on
message k never re-sends 1..k-1 on the next run), bounded send retries with
HTTP 429 honouring Telegram's retry_after.

Log rules pinned here: a real run logs delivery evidence only
(``message_id=... chat=... thread=...``) -- message bodies (titles, URLs,
columns) must never reach the run log; the Actions log is public and the
board is private planning tooling (review #162 part 2, #250).

Fixture values come from the approved fake pools (docs/golden-principles.md:
Harry Potter + footballer names, ``example-org/example-repo``-style repos,
fictional domains, LAN 192.168.0.x) -- never this repo's real infrastructure.
"""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import socket
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "task_events.py"
_spec = importlib.util.spec_from_file_location("task_events", _SCRIPT)
assert _spec is not None and _spec.loader is not None
te = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(te)

# Approved fake-pool fixtures (never real infra).
TITLE_ONE = "Hermione: fix Polyjuice retry backoff"
TITLE_TWO = "Ronaldo: offside-trap regression in sync"
TITLE_RENAMED = "Dumbledore: Polyjuice retry backoff review"
TITLE_MARKUP = "<b>x</b> & Sons"
URL_ONE = "https://github.com/example-org/example-repo/issues/7"
URL_TWO = "https://github.com/example-org/example-repo/issues/8"
KEY_ONE = "PVTI_FAKE_1"
KEY_TWO = "PVTI_FAKE_2"

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
TODAY = NOW.date()

BOARD = "Backlog"
READY = "Ready"
IN_PROGRESS = "In progress"

# Board option colors as the GraphQL snapshot reports them (fixture map --
# the production script reads the palette from the board at runtime).
STATUS_OPTIONS = [
    {"name": BOARD, "color": "GREEN"},
    {"name": READY, "color": "BLUE"},
    {"name": IN_PROGRESS, "color": "YELLOW"},
]
PALETTE = {BOARD: "GREEN", READY: "BLUE", IN_PROGRESS: "YELLOW"}

ANCHOR_ONE = f'<a href="{URL_ONE}">#{7} {TITLE_ONE}</a>'


def _item(number=7, title=TITLE_ONE, url=URL_ONE, status=BOARD):
    return {"number": number, "title": title, "url": url, "status": status}


def _response(nodes):
    return {
        "data": {
            "user": {
                "projectV2": {
                    "items": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": nodes,
                    }
                }
            }
        }
    }


def _node(key, number=7, title=TITLE_ONE, url=URL_ONE, status=BOARD, other_field=None):
    values = []
    if status is not None:
        values.append({"name": status, "field": {"name": "Status", "options": STATUS_OPTIONS}})
    if other_field is not None:
        values.append(
            {
                "name": other_field,
                "field": {"name": "Priority", "options": [{"name": "P1", "color": "RED"}]},
            }
        )
    return {
        "id": key,
        "content": {"number": number, "title": title, "url": url},
        "fieldValues": {"nodes": values},
    }


# --- message formats (letter-exact, Telegram HTML) --------------------------


def test_new_issue_message_is_letter_exact():
    text = te.format_new_issue(7, TITLE_ONE, URL_ONE, status=BOARD, status_color="GREEN")
    assert text == f"\U0001f195 New issue:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog"


def test_new_issue_without_status_shows_gray_no_status():
    text = te.format_new_issue(7, TITLE_ONE, URL_ONE)
    assert text == f"\U0001f195 New issue:\n{ANCHOR_ONE}\n\n\u26aa no status"


def test_new_issue_status_line_is_a_single_status_not_a_transition():
    text = te.format_new_issue(7, TITLE_ONE, URL_ONE, status="Done", status_color="ORANGE")
    assert text.endswith("\U0001f7e0 Done")
    assert "->" not in text.splitlines()[-1]


def test_new_issue_status_without_known_color_falls_back_to_gray_circle():
    text = te.format_new_issue(7, TITLE_ONE, URL_ONE, status=BOARD, status_color="CHARTREUSE")
    assert text.endswith("\u26aa Backlog")


def test_pick_issue_status_returns_none_when_absent():
    assert te.pick_issue_status({}, {}, 7) == (None, None)


def test_new_issue_message_keeps_clean_title_verbatim():
    text = te.format_new_issue(7, TITLE_ONE, URL_ONE, status=BOARD, status_color="GREEN")
    assert f"#{7} {TITLE_ONE}</a>" in text
    assert TITLE_ONE in text


def test_new_issue_escapes_html_in_title():
    text = te.format_new_issue(9, TITLE_MARKUP, URL_TWO, status=None, status_color=None)
    assert text == (
        f'🆕 New issue:\n<a href="{URL_TWO}">#9 &lt;b&gt;x&lt;/b&gt; &amp; Sons</a>\n\n⚪ no status'
    )
    assert "<b>" not in text


def test_status_change_message_is_letter_exact():
    text = te.format_status_change(7, TITLE_ONE, BOARD, "GREEN", IN_PROGRESS, "YELLOW", URL_ONE)
    assert text == (
        f"\U0001f500 Status change:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog -> \U0001f7e1 In progress"
    )


def test_status_change_escapes_html_in_title():
    text = te.format_status_change(7, TITLE_MARKUP, BOARD, "GREEN", READY, "BLUE", URL_ONE)
    assert text == (
        f'\U0001f500 Status change:\n<a href="{URL_ONE}">'
        f"#7 &lt;b&gt;x&lt;/b&gt; &amp; Sons</a>\n"
        "\n"
        "\U0001f7e2 Backlog -> \U0001f535 Ready"
    )


def test_new_issue_escapes_html_in_the_column_name():
    # #253: the board column name is board-controlled text that lands in the
    # HTML message exactly like the title -- it must be escaped too.
    text = te.format_new_issue(7, TITLE_ONE, URL_ONE, status="R&D <b>x</b>", status_color="GREEN")
    assert text.splitlines()[3] == "\U0001f7e2 R&amp;D &lt;b&gt;x&lt;/b&gt;"
    assert "<b>" not in text


def test_status_change_escapes_html_in_the_column_names():
    # #253: both column names on the status line are board-controlled text --
    # raw markup in either must never reach the HTML message.
    text = te.format_status_change(
        7, TITLE_ONE, "R&D <b>old</b>", "GREEN", "In & Out", "BLUE", URL_ONE
    )
    assert (
        text.splitlines()[3]
        == "\U0001f7e2 R&amp;D &lt;b&gt;old&lt;/b&gt; -> \U0001f535 In &amp; Out"
    )
    assert "<b>" not in text


def test_escape_html_covers_ampersand_lt_gt_in_order():
    assert te.escape_html("<x> & y") == "&lt;x&gt; &amp; y"
    assert te.escape_html("&amp;") == "&amp;amp;"


def test_title_is_the_only_hyperlink_no_bare_url_line():
    text = te.format_status_change(7, TITLE_ONE, BOARD, "GREEN", IN_PROGRESS, "YELLOW", URL_ONE)
    lines = text.split("\n")
    assert lines[1] == ANCHOR_ONE
    assert URL_ONE not in lines[0] and URL_ONE not in lines[2] and URL_ONE not in lines[3]
    assert "(" + URL_ONE not in text


def test_status_change_header_has_colon_and_no_empty_line_after():
    text = te.format_status_change(7, TITLE_ONE, BOARD, "GREEN", IN_PROGRESS, "YELLOW", URL_ONE)
    lines = text.split("\n")
    assert lines[0] == "\U0001f500 Status change:"
    assert lines[1].startswith("<a href=")  # no empty line between header and anchor
    assert lines[2] == ""  # exactly ONE empty line before the status line


def test_status_change_arrow_is_plain_ascii_arrow():
    text = te.format_status_change(8, TITLE_TWO, READY, "BLUE", BOARD, "GREEN", URL_TWO)
    assert text.split("\n")[3] == "\U0001f535 Ready -> \U0001f7e2 Backlog"


def test_idle_warning_message_is_letter_exact():
    # Last activity 2026-10-26 -- 45 idle days before NOW (2026-12-10),
    # the guard's first warning day.
    text = te.format_idle_warning(date(2026, 10, 26), NOW.date())
    assert text == (
        "\u26a0\ufe0f Repo idle 45+ days\n"
        "Scheduled workflows auto-disable at 60 days of inactivity!\n"
        "Scheduled ticks stop on 2026-12-25"
    )


def test_warning_stop_offset_matches_the_owner_formula():
    # "idle_day + 15 days from today": trigger at idle day 45 + 15 = the
    # 60-day auto-disable limit -- the offset must stay 15.
    assert te.IDLE_THRESHOLD_DAYS + te.IDLE_STOP_OFFSET_DAYS == 60


def test_message_first_lines_are_locked_codepoints():
    assert te.NEW_ISSUE_LINE == "\U0001f195 New issue:"
    assert te.STATUS_CHANGE_LINE == "\U0001f500 Status change:"
    assert te.IDLE_WARNING_LINE == "\u26a0\ufe0f Repo idle 45+ days"


def test_payload_uses_telegram_html_parse_mode():
    payload = te.build_payload("-1001234567890", "111", "hello")
    assert payload == {
        "chat_id": "-1001234567890",
        "text": "hello",
        "message_thread_id": 111,
        "parse_mode": "HTML",
    }


def test_payload_omits_thread_when_not_given():
    payload = te.build_payload("-1001234567890", "", "hello")
    assert "message_thread_id" not in payload


# --- status color -> emoji (owner-approved circles) -------------------------


def test_color_emoji_maps_every_owner_color():
    assert te.color_emoji("GREEN") == "\U0001f7e2"
    assert te.color_emoji("BLUE") == "\U0001f535"
    assert te.color_emoji("YELLOW") == "\U0001f7e1"
    assert te.color_emoji("PURPLE") == "\U0001f7e3"
    assert te.color_emoji("ORANGE") == "\U0001f7e0"
    assert te.color_emoji("RED") == "\U0001f534"
    assert te.color_emoji("GRAY") == "\u26aa"
    assert te.color_emoji("PINK") == "\U0001fa77"
    assert te.color_emoji("BROWN") == "\U0001f7e4"


def test_color_emoji_unknown_color_falls_back_to_gray():
    assert te.color_emoji("CORAL") == "\u26aa"
    assert te.color_emoji("") == "\u26aa"
    assert te.color_emoji("mango") == "\u26aa"


def test_color_emoji_is_case_insensitive_on_known_colors():
    assert te.color_emoji("green") == "\U0001f7e2"


# --- diff logic -------------------------------------------------------------


def test_move_detected_produces_exactly_one_message():
    messages, state = te.plan_run(
        {"items": {KEY_ONE: _item(status=BOARD)}, "idle_warning_at": None},
        {KEY_ONE: _item(status=IN_PROGRESS)},
        idle_days=0,
        now=NOW,
        status_colors=PALETTE,
    )
    assert messages == [
        f"\U0001f500 Status change:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog -> \U0001f7e1 In progress"
    ]
    assert state["items"][KEY_ONE]["status"] == IN_PROGRESS


def test_move_message_uses_title_read_fresh_from_new_snapshot():
    old = {KEY_ONE: _item(title=TITLE_ONE, status=BOARD)}
    new = {KEY_ONE: _item(title=TITLE_RENAMED, status=READY)}
    messages, _ = te.plan_run(
        {"items": old, "idle_warning_at": None}, new, 0, NOW, status_colors=PALETTE
    )
    assert messages == [
        f'\U0001f500 Status change:\n<a href="{URL_ONE}">'
        f"#7 {TITLE_RENAMED}</a>\n"
        "\n"
        "\U0001f7e2 Backlog -> \U0001f535 Ready"
    ]


def test_move_message_escapes_title_and_maps_colors():
    old = {KEY_ONE: _item(title=TITLE_ONE, status=BOARD)}
    new = {KEY_ONE: _item(title=TITLE_MARKUP, status=IN_PROGRESS)}
    messages, _ = te.plan_run(
        {"items": old, "idle_warning_at": None}, new, 0, NOW, status_colors=PALETTE
    )
    assert messages == [
        f'\U0001f500 Status change:\n<a href="{URL_ONE}">'
        "#7 &lt;b&gt;x&lt;/b&gt; &amp; Sons</a>\n"
        "\n"
        "\U0001f7e2 Backlog -> \U0001f7e1 In progress"
    ]


def test_move_message_unknown_status_color_falls_back_to_gray():
    old = {KEY_ONE: _item(status=BOARD)}
    new = {KEY_ONE: _item(status=IN_PROGRESS)}
    messages, _ = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == [
        f"\U0001f500 Status change:\n{ANCHOR_ONE}\n\n\u26aa Backlog -> \u26aa In progress"
    ]


def test_no_move_is_silent():
    items = {KEY_ONE: _item(status=BOARD)}
    messages, state = te.plan_run({"items": items, "idle_warning_at": None}, items, 0, NOW)
    assert messages == []
    assert state["items"] == items


def test_baseline_run_is_silent_even_with_moves_and_idle():
    messages, state = te.plan_run(None, {KEY_ONE: _item(status=READY)}, idle_days=99, now=NOW)
    assert messages == []
    assert state["items"][KEY_ONE]["status"] == READY
    assert state["idle_warning_at"] is None


def test_added_item_is_silent_but_recorded():
    old = {KEY_ONE: _item(status=BOARD)}
    new = {KEY_ONE: _item(status=BOARD), KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO)}
    messages, state = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == []
    assert state["items"][KEY_TWO]["number"] == 8


def test_removed_item_is_silent_and_dropped():
    old = {KEY_ONE: _item(status=BOARD), KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO)}
    new = {KEY_ONE: _item(status=BOARD)}
    messages, state = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == []
    assert KEY_TWO not in state["items"]


def test_title_change_only_is_silent():
    old = {KEY_ONE: _item(title=TITLE_ONE, status=BOARD)}
    new = {KEY_ONE: _item(title=TITLE_RENAMED, status=BOARD)}
    messages, state = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == []
    assert state["items"][KEY_ONE]["title"] == TITLE_RENAMED


def test_non_status_field_change_is_silent():
    # Priority/Size edits never move the diff: only the Status column counts.
    old = {KEY_ONE: _item(status=BOARD)}
    new = {KEY_ONE: _item(status=BOARD)}
    moves = te.diff_status_moves(old, new)
    assert moves == []


def test_unset_to_column_transition_is_silent():
    old = {KEY_ONE: _item(status="")}
    new = {KEY_ONE: _item(status=BOARD)}
    messages, _ = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == []


def test_column_to_unset_transition_is_silent():
    old = {KEY_ONE: _item(status=BOARD)}
    new = {KEY_ONE: _item(status="")}
    messages, _ = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == []


def test_multiple_moves_come_out_in_deterministic_order():
    old = {
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=BOARD),
        KEY_ONE: _item(status=READY),
    }
    new = {
        KEY_ONE: _item(status=BOARD),
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=IN_PROGRESS),
    }
    messages, _ = te.plan_run(
        {"items": old, "idle_warning_at": None}, new, 0, NOW, status_colors=PALETTE
    )
    assert messages == [
        f"\U0001f500 Status change:\n{ANCHOR_ONE}\n\n\U0001f535 Ready -> \U0001f7e2 Backlog",
        f'\U0001f500 Status change:\n<a href="{URL_TWO}">'
        f"#8 {TITLE_TWO}</a>\n"
        "\n"
        "\U0001f7e2 Backlog -> \U0001f7e1 In progress",
    ]


def test_board_draft_move_is_silent_but_tracked():
    old = {KEY_ONE: _item(number=None, title="", url="", status=BOARD)}
    new = {KEY_ONE: _item(number=None, title="", url="", status=READY)}
    messages, state = te.plan_run({"items": old, "idle_warning_at": None}, new, 0, NOW)
    assert messages == []
    assert state["items"][KEY_ONE]["status"] == READY


def test_diff_requires_both_snapshots_to_have_the_key():
    assert te.diff_status_moves({}, {KEY_ONE: _item(status=READY)}) == []
    assert te.diff_status_moves({KEY_ONE: _item(status=BOARD)}, {}) == []


# --- inactivity guard -------------------------------------------------------


def test_idle_days_between_counts_whole_days():
    assert te.idle_days_between(date(2026, 10, 26), date(2026, 12, 10)) == 45
    assert te.idle_days_between(date(2026, 12, 10), date(2026, 12, 10)) == 0
    assert te.idle_days_between(date(2026, 12, 11), date(2026, 12, 10)) == 0


def test_idle_below_threshold_stays_silent():
    assert te.idle_warning_due(44, None, NOW) is False
    assert te.idle_warning_due(0, None, NOW) is False


def test_idle_at_threshold_warns_once():
    assert te.idle_warning_due(45, None, NOW) is True
    assert te.idle_warning_due(60, None, NOW) is True


def test_warning_dedupe_under_24h_is_silent():
    last = NOW - timedelta(hours=23, minutes=59)
    assert te.idle_warning_due(45, last, NOW) is False


def test_warning_dedupe_at_24h_warns_again():
    last = NOW - timedelta(hours=24)
    assert te.idle_warning_due(45, last, NOW) is True


def test_warning_timestamps_do_not_fire_below_threshold():
    last = NOW - timedelta(hours=48)
    assert te.idle_warning_due(44, last, NOW) is False


def test_plan_run_appends_idle_warning_after_move_messages():
    old = {KEY_ONE: _item(status=BOARD)}
    new = {KEY_ONE: _item(status=READY)}
    messages, state = te.plan_run(
        {"items": old, "idle_warning_at": None}, new, 45, NOW, status_colors=PALETTE
    )
    assert len(messages) == 2
    assert messages[0].startswith("\U0001f500 Status change:")
    assert messages[1] == (
        "\u26a0\ufe0f Repo idle 45+ days\n"
        "Scheduled workflows auto-disable at 60 days of inactivity!\n"
        "Scheduled ticks stop on 2026-12-25"
    )
    assert state["idle_warning_at"] == NOW.isoformat()


def test_plan_run_keeps_last_warning_timestamp_when_not_due():
    last = NOW - timedelta(hours=2)
    state_in = {"items": {}, "idle_warning_at": last.isoformat()}
    messages, state = te.plan_run(state_in, {}, 50, NOW)
    assert messages == []
    assert state["idle_warning_at"] == last.isoformat()


def test_stop_date_is_the_auto_disable_day_computed_from_last_activity():
    # #205: the promised stop date is the 60-day auto-disable day computed
    # from LAST ACTIVITY, never from the warning day. The old "today + 15"
    # rule held only when the warning fired on idle day 45 and promised a
    # full 15 days even on idle day 59.
    assert te.warning_stop_date(date(2026, 10, 26)) == date(2026, 12, 25)
    assert te.warning_stop_date(date(2026, 12, 10)) == date(2027, 2, 8)
    assert te.warning_stop_date(date(2027, 1, 31)) == date(2027, 4, 1)


def test_idle_day_59_warning_promises_tomorrow_not_fifteen_days():
    # #205 regression: on idle day 59 (last activity 2026-10-12) the
    # schedule auto-disables tomorrow (2026-12-11); the old code promised
    # "today + 15" = 2026-12-25 on every warning day.
    messages, state = te.plan_run({"items": {}, "idle_warning_at": None}, {}, 59, NOW)
    assert messages == [
        "\u26a0\ufe0f Repo idle 45+ days\n"
        "Scheduled workflows auto-disable at 60 days of inactivity!\n"
        "Scheduled ticks stop on 2026-12-11"
    ]
    assert state["idle_warning_at"] == NOW.isoformat()


# --- GraphQL snapshot parsing ----------------------------------------------


def test_parse_board_snapshot_maps_status_column():
    data = _response([_node(KEY_ONE), _node(KEY_TWO, number=8, title=TITLE_TWO, url=URL_TWO)])
    items = te.parse_board_snapshot(data)
    assert items[KEY_ONE] == {
        "number": 7,
        "title": TITLE_ONE,
        "url": URL_ONE,
        "status": BOARD,
    }
    assert items[KEY_TWO]["status"] == BOARD


def test_parse_status_colors_reads_the_status_option_colors():
    data = _response([_node(KEY_ONE), _node(KEY_TWO, number=8, title=TITLE_TWO, url=URL_TWO)])
    assert te.parse_status_colors(data) == {
        BOARD: "GREEN",
        READY: "BLUE",
        IN_PROGRESS: "YELLOW",
    }


def test_parse_status_colors_ignores_other_fields():
    data = _response([_node(KEY_ONE, status=READY, other_field="P1")])
    colors = te.parse_status_colors(data)
    assert colors == {BOARD: "GREEN", READY: "BLUE", IN_PROGRESS: "YELLOW"}
    assert "P1" not in colors


def test_parse_status_colors_without_options_is_empty():
    data = _response(
        [
            {
                "id": KEY_ONE,
                "content": {"number": 7, "title": TITLE_ONE, "url": URL_ONE},
                "fieldValues": {"nodes": [{"name": BOARD, "field": {"name": "Status"}}]},
            }
        ]
    )
    assert te.parse_status_colors(data) == {}


def test_parse_board_snapshot_ignores_other_fields():
    data = _response([_node(KEY_ONE, status=READY, other_field="P1")])
    items = te.parse_board_snapshot(data)
    assert items[KEY_ONE]["status"] == READY


def test_parse_board_snapshot_unset_status_is_empty_string():
    data = _response([_node(KEY_ONE, status=None)])
    items = te.parse_board_snapshot(data)
    assert items[KEY_ONE]["status"] == ""


def test_parse_board_snapshot_keeps_drafts_without_content():
    data = _response(
        [
            {
                "id": KEY_ONE,
                "content": {},
                "fieldValues": {
                    "nodes": [
                        {"name": BOARD, "field": {"name": "Status", "options": STATUS_OPTIONS}},
                    ]
                },
            }
        ]
    )
    items = te.parse_board_snapshot(data)
    assert items[KEY_ONE] == {"number": None, "title": "", "url": "", "status": BOARD}


def test_parse_board_snapshot_without_project_raises():
    try:
        te.parse_board_snapshot({"data": {"user": {"projectV2": None}}})
    except ValueError:
        pass
    else:
        raise AssertionError("missing projectV2 must raise, never guess")


def test_parse_activity_takes_the_more_recent_of_push_and_update():
    data = {
        "data": {
            "repository": {
                "pushedAt": "2026-11-25T08:00:00Z",
                "updatedAt": "2026-12-01T22:30:00Z",
            }
        }
    }
    assert te.parse_activity(data) == date(2026, 12, 1)
    data["data"]["repository"] = {
        "pushedAt": "2026-12-05T08:00:00Z",
        "updatedAt": "2026-12-01T00:00:00Z",
    }
    assert te.parse_activity(data) == date(2026, 12, 5)


def test_parse_activity_empty_is_none():
    assert te.parse_activity({"data": {"repository": {}}}) is None


# --- state file -------------------------------------------------------------


def test_state_roundtrip(tmp_path):
    path = tmp_path / "board-state" / "state.json"
    state = {"version": 1, "items": {KEY_ONE: _item()}, "idle_warning_at": NOW.isoformat()}
    te.save_state(path, state)
    assert te.load_state(path) == state


def test_load_state_missing_file_is_baseline(tmp_path):
    assert te.load_state(tmp_path / "absent.json") is None


# --- delivery reliability (per-message state + retries, #204) ---------------


def _recording_send(sent, fail_on=None):
    """Fake ``send_message``: records delivered texts, optionally fails once.

    ``fail_on=<k>`` simulates a transient failure on the k-th send call (the
    SystemExit shape matches the real send_message's failure surface). Dry
    runs record nothing, mirroring the real send_message contract.
    """
    calls = {"n": 0}

    def fake_send(token, payload, dry_run=False):
        calls["n"] += 1
        if fail_on is not None and calls["n"] == fail_on:
            raise SystemExit("sendMessage failed: HTTP 429 Too Many Requests (simulated)")
        if not dry_run:
            sent.append(payload["text"])
        return {"ok": True, "result": {"message_id": calls["n"]}}

    return fake_send


def _watch_env(monkeypatch, state_path):
    """Fake the watch-mode environment and the two GraphQL fetches."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("OPENKB_COMMON_PAT", "fake-pat")
    monkeypatch.setenv("STATE_PATH", str(state_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "example-org/example-repo")


def test_transient_failure_does_not_resend_delivered_messages(monkeypatch, tmp_path):
    # Regression (#204): 3 moves, the SECOND send fails transiently. The
    # already-delivered first message must be recorded before the failure so
    # the next run resumes at message 2 -- never re-sending message 1.
    state_path = tmp_path / "board-state" / "state.json"
    old = {
        KEY_ONE: _item(status=BOARD),
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=BOARD),
    }
    new = {
        KEY_ONE: _item(status=IN_PROGRESS),
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=IN_PROGRESS),
    }
    te.save_state(state_path, {"version": 1, "items": old, "idle_warning_at": None})
    _watch_env(monkeypatch, state_path)
    monkeypatch.setattr(te, "fetch_board_items", lambda *args: (dict(new), dict(PALETTE)))
    monkeypatch.setattr(te, "fetch_repo_activity", lambda *args: None)

    msg_one = (
        f"\U0001f500 Status change:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog -> \U0001f7e1 In progress"
    )
    msg_two = (
        f'\U0001f500 Status change:\n<a href="{URL_TWO}">'
        f"#{8} {TITLE_TWO}</a>\n\n\U0001f7e2 Backlog -> \U0001f7e1 In progress"
    )

    # The pause is for Telegram's flood limit (#419); here it is recorded, not waited for.
    pauses: list[float] = []
    monkeypatch.setattr(te.time, "sleep", pauses.append)
    run1: list[str] = []
    monkeypatch.setattr(te, "send_message", _recording_send(run1, fail_on=2))
    try:
        te.main(["watch"])
    except SystemExit:
        pass  # the simulated transient failure surfaces exactly as in CI
    assert run1 == [msg_one]
    assert pauses == [te.SEND_PACE_SECONDS]  # one pause, between the two messages

    run2: list[str] = []
    monkeypatch.setattr(te, "send_message", _recording_send(run2))
    assert te.main(["watch"]) == 0
    assert run2 == [msg_two]  # message 1 is NOT re-sent; batch resumes at 2


def test_watch_run_saves_state_even_without_messages(monkeypatch, tmp_path):
    # Silent adds are still recorded by the final save of a message-less run.
    state_path = tmp_path / "board-state" / "state.json"
    old = {KEY_ONE: _item(status=BOARD)}
    new = {
        KEY_ONE: _item(status=BOARD),
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=BOARD),
    }
    te.save_state(state_path, {"version": 1, "items": old, "idle_warning_at": None})
    _watch_env(monkeypatch, state_path)
    monkeypatch.setattr(te, "fetch_board_items", lambda *args: (dict(new), dict(PALETTE)))
    monkeypatch.setattr(te, "fetch_repo_activity", lambda *args: None)
    run: list[str] = []
    monkeypatch.setattr(te, "send_message", _recording_send(run))
    assert te.main(["watch"]) == 0
    assert run == []
    assert te.load_state(state_path)["items"] == new


def test_dry_run_never_touches_state(monkeypatch, tmp_path):
    # The per-message save points must stay dry-run-clean (state untouched).
    state_path = tmp_path / "board-state" / "state.json"
    seeded = {"version": 1, "items": {KEY_ONE: _item(status=BOARD)}, "idle_warning_at": None}
    te.save_state(state_path, seeded)
    _watch_env(monkeypatch, state_path)
    monkeypatch.setattr(
        te,
        "fetch_board_items",
        lambda *args: ({KEY_ONE: _item(status=IN_PROGRESS)}, dict(PALETTE)),
    )
    monkeypatch.setattr(te, "fetch_repo_activity", lambda *args: None)
    run: list[str] = []
    monkeypatch.setattr(te, "send_message", _recording_send(run))
    assert te.main(["watch", "--dry-run"]) == 0
    assert run == []  # dry runs send nothing
    assert te.load_state(state_path) == seeded  # and persist nothing


# --- per-message delivery state (plan_delivery / deliver_messages) ----------


def test_plan_delivery_step_states_advance_one_message_at_a_time():
    old = {
        KEY_ONE: _item(status=BOARD),
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=BOARD),
    }
    new = {
        KEY_ONE: _item(status=IN_PROGRESS),
        KEY_TWO: _item(number=8, title=TITLE_TWO, url=URL_TWO, status=IN_PROGRESS),
    }
    steps, final_state = te.plan_delivery(
        {"items": old, "idle_warning_at": None}, new, 0, NOW, status_colors=PALETTE
    )
    assert [step["key"] for step in steps] == [KEY_ONE, KEY_TWO]
    # after message 1: move one advanced, move two still pending at its old column
    assert steps[0]["state"]["items"][KEY_ONE]["status"] == IN_PROGRESS
    assert steps[0]["state"]["items"][KEY_TWO]["status"] == BOARD
    # after message 2: everything advanced; the final state is the new snapshot
    assert steps[1]["state"]["items"][KEY_TWO]["status"] == IN_PROGRESS
    assert final_state["items"] == new


def test_plan_delivery_matches_plan_run_and_records_warning_on_delivery():
    state_in = {"items": {KEY_ONE: _item(status=BOARD)}, "idle_warning_at": None}
    new = {KEY_ONE: _item(status=READY)}
    steps, final_state = te.plan_delivery(state_in, new, 45, NOW, status_colors=PALETTE)
    messages, new_state = te.plan_run(state_in, new, 45, NOW, status_colors=PALETTE)
    assert [step["text"] for step in steps] == messages
    assert final_state == new_state
    assert steps[-1]["key"] == "idle-warning"
    # the 24h dedupe timestamp lands with the warning's own delivery
    assert steps[-1]["state"]["idle_warning_at"] == NOW.isoformat()


def test_plan_delivery_baseline_has_no_steps():
    steps, final_state = te.plan_delivery(None, {KEY_ONE: _item(status=READY)}, 99, NOW)
    assert steps == []
    assert final_state["items"][KEY_ONE]["status"] == READY


def test_deliver_messages_saves_progress_per_message_and_stops_on_failure():
    steps = [
        {"key": "a", "text": "one", "state": {"n": 1}},
        {"key": "b", "text": "two", "state": {"n": 2}},
        {"key": "c", "text": "three", "state": {"n": 3}},
    ]
    sent: list[str] = []
    saved: list[dict] = []

    def fake_send(text):
        sent.append(text)
        if text == "two":
            raise SystemExit("sendMessage failed (simulated)")

    try:
        te.deliver_messages(steps, fake_send, saved.append)
    except SystemExit:
        pass
    else:
        raise AssertionError("the send failure must propagate to the caller")
    assert sent == ["one", "two"]
    assert saved == [{"n": 1}]  # only delivered messages are recorded


def test_deliver_messages_pauses_between_messages_only():
    steps = [{"key": k, "text": k, "state": {"k": k}} for k in ("a", "b", "c")]
    events: list[str] = []
    te.deliver_messages(
        steps,
        lambda text: events.append("send " + text),
        lambda state: None,
        lambda: events.append("pause"),
    )
    assert events == ["send a", "pause", "send b", "pause", "send c"]


def test_send_pace_stays_below_the_telegram_group_limit():
    # About 20 messages a minute in a group: 3 s apart stays below it (#419).
    assert te.SEND_PACE_SECONDS >= 3.0


def test_deliver_messages_without_steps_saves_nothing():
    saved: list[dict] = []
    te.deliver_messages([], lambda text: None, saved.append)
    assert saved == []


# --- send retries honouring retry_after (#204) ------------------------------

OK_BODY = json.dumps({"ok": True, "result": {"message_id": 42}}).encode("utf-8")


def _http_error(code, payload):
    """A real HTTPError carrying ``payload`` as its response body."""
    return urllib.error.HTTPError(
        "https://api.telegram.org/botfake-token/sendMessage",
        code,
        "error",
        Message(),
        io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


class _FakeOpener:
    """Fake urlopen: raises/returns the given results in call order."""

    def __init__(self, *results):
        self.queue = list(results)
        self.calls: list = []

    def __call__(self, request, timeout=None):
        self.calls.append(request)
        item = self.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return io.BytesIO(item)


def test_send_message_honours_retry_after_on_429():
    opener = _FakeOpener(
        _http_error(429, {"ok": False, "parameters": {"retry_after": 7}}),
        OK_BODY,
    )
    waits: list[float] = []
    body = te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    assert body == {"ok": True, "result": {"message_id": 42}}
    assert waits == [7.0]  # the server's retry_after, honoured exactly
    assert len(opener.calls) == 2


def test_send_message_caps_retry_after_to_bound_the_run():
    opener = _FakeOpener(
        _http_error(429, {"ok": False, "parameters": {"retry_after": 600}}),
        OK_BODY,
    )
    waits: list[float] = []
    te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    assert waits == [te.RETRY_AFTER_CAP]


def test_send_message_429_without_retry_after_uses_flat_backoff():
    opener = _FakeOpener(_http_error(429, {"ok": False}), OK_BODY)
    waits: list[float] = []
    te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    assert waits == [te.SEND_BACKOFF_SECONDS]


def test_send_message_retries_transient_5xx_and_network_errors(capsys):
    opener = _FakeOpener(
        _http_error(502, {"ok": False}),
        urllib.error.URLError("connection reset (simulated)"),
        OK_BODY,
    )
    waits: list[float] = []
    te.send_message(BOT_TOKEN, {"text": "hi"}, opener=opener, sleep=waits.append)
    assert waits == [te.SEND_BACKOFF_SECONDS, te.SEND_BACKOFF_SECONDS]
    assert len(opener.calls) == 3
    log = capsys.readouterr().out
    assert "HTTP 502" in log and "URLError" in log
    assert BOT_TOKEN not in log


def test_send_message_gives_up_after_send_attempts():
    opener = _FakeOpener(
        *[_http_error(429, {"ok": False, "parameters": {"retry_after": 1}}) for _ in range(3)]
    )
    waits: list[float] = []
    try:
        te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    except SystemExit:
        pass
    else:
        raise AssertionError("exhausted retries must raise SystemExit")
    assert len(opener.calls) == te.SEND_ATTEMPTS
    assert waits == [1.0, 1.0]  # retry_after honoured between the attempts


def test_send_message_permanent_4xx_fails_without_retry():
    opener = _FakeOpener(_http_error(400, {"ok": False, "description": "chat not found"}))
    waits: list[float] = []
    try:
        te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    except SystemExit:
        pass
    else:
        raise AssertionError("permanent failures must raise SystemExit")
    assert len(opener.calls) == 1
    assert waits == []  # nothing to wait for: retrying cannot help


def test_retry_delay_classification():
    assert te.retry_delay(429, '{"parameters": {"retry_after": 7}}') == 7.0
    assert te.retry_delay(429, "not json") == te.SEND_BACKOFF_SECONDS
    assert te.retry_delay(500, "") == te.SEND_BACKOFF_SECONDS
    assert te.retry_delay(503, "") == te.SEND_BACKOFF_SECONDS
    assert te.retry_delay(400, "") is None
    assert te.retry_delay(403, "") is None


# --- Actions log hygiene (#250) ---------------------------------------------


def _stub_log_env(monkeypatch, tmp_path):
    """Hermetic ``main()`` environment: fake IDs from the approved fake pools."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_THREAD_ID", "111")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "54321" + ":" + "test-bot-token")
    monkeypatch.setenv("OPENKB_COMMON_PAT", "test" + "-pat-not-real")
    monkeypatch.setenv("STATE_PATH", str(tmp_path / "board-state" / "state.json"))


def _stub_delivery(monkeypatch, new_items):
    """Stub every network touch; return the list ``send_message`` records."""
    sent = []

    def fake_send(token, payload, dry_run=False):
        sent.append(dict(payload))
        return {"ok": True, "result": {"message_id": 424242}}

    monkeypatch.setattr(te, "send_message", fake_send)
    monkeypatch.setattr(te, "fetch_board_items", lambda *args: (new_items, PALETTE))
    monkeypatch.setattr(te, "fetch_repo_activity", lambda *args: date.today())
    return sent


def test_watch_run_log_carries_no_message_body(monkeypatch, tmp_path, capsys):
    """A moved item's message reaches Telegram but never the run log (#250).

    The Actions log is public and the board is private planning tooling
    (golden-principles), so the status-change body (title, URL, columns) must
    not be printed -- only the ``message_id`` delivery evidence.
    """
    _stub_log_env(monkeypatch, tmp_path)
    te.save_state(
        tmp_path / "board-state" / "state.json",
        {"version": 1, "items": {KEY_ONE: _item(status=READY)}, "idle_warning_at": None},
    )
    sent = _stub_delivery(monkeypatch, {KEY_ONE: _item(status=IN_PROGRESS)})

    assert te.main(["watch"]) == 0

    out = capsys.readouterr().out
    assert TITLE_ONE not in out
    assert URL_ONE not in out
    assert READY not in out and IN_PROGRESS not in out
    assert "message_id=424242" in out
    assert len(sent) == 1 and TITLE_ONE in sent[0]["text"]
    state = te.load_state(tmp_path / "board-state" / "state.json")
    assert state["items"][KEY_ONE]["status"] == IN_PROGRESS


def test_new_issue_run_log_carries_no_message_body(monkeypatch, tmp_path, capsys):
    """Same rule on the new-issue path: the title is delivered, not logged."""
    _stub_log_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("ISSUE_TITLE", TITLE_ONE)
    monkeypatch.setenv("ISSUE_URL", URL_ONE)
    sent = _stub_delivery(monkeypatch, {KEY_ONE: _item(status=IN_PROGRESS)})

    assert te.main(["new-issue"]) == 0

    out = capsys.readouterr().out
    assert TITLE_ONE not in out
    assert URL_ONE not in out
    assert "message_id=424242" in out
    assert len(sent) == 1 and TITLE_ONE in sent[0]["text"]


# --- pick_issue_status on real input shapes (#215) --------------------------
# The callers pass fetch_board_items() items (parse_board_snapshot() output)
# and raw GraphQL project items. The old single {} case never entered the
# loop body; every shape a producer actually emits returned (None, None).


def test_pick_issue_status_reads_parse_board_snapshot_items():
    data = _response([_node(KEY_ONE)])
    items = te.parse_board_snapshot(data)
    colors = te.parse_status_colors(data)
    assert te.pick_issue_status(items, colors, 7) == (BOARD, "GREEN")


def test_pick_issue_status_without_number_match_is_none():
    data = _response([_node(KEY_ONE)])
    items = te.parse_board_snapshot(data)
    assert te.pick_issue_status(items, te.parse_status_colors(data), 99) == (None, None)


def test_pick_issue_status_item_without_column_is_none():
    data = _response([_node(KEY_ONE, status=None)])
    items = te.parse_board_snapshot(data)
    assert te.pick_issue_status(items, te.parse_status_colors(data), 7) == (None, None)


def test_pick_issue_status_color_absent_from_palette_is_empty():
    data = _response([_node(KEY_ONE)])
    items = te.parse_board_snapshot(data)
    assert te.pick_issue_status(items, {}, 7) == (BOARD, "")


def test_pick_issue_status_reads_raw_graphql_nodes():
    assert te.pick_issue_status({KEY_ONE: _node(KEY_ONE)}, PALETTE, 7) == (BOARD, "GREEN")


# --- main(): the new-issue status line end to end (#215) --------------------
# Regression: with issue #7 in Backlog on the board, the payload must end in
# "🟢 Backlog" -- the old lookup returned (None, None) for every
# fetch_board_items() shape and emitted "⚪ no status" (the workflow sets
# OPENKB_COMMON_PAT, so the lookup runs in production).


def _no_network(*args, **kwargs):
    raise AssertionError("tests must never touch the network")


def test_main_new_issue_dry_run_reports_the_board_status(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)  # the text is local only (#250)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("OPENKB_COMMON_PAT", "FAKE_PAT_0000")
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("ISSUE_TITLE", TITLE_ONE)
    monkeypatch.setenv("ISSUE_URL", URL_ONE)
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
    monkeypatch.setattr(te, "graphql", _no_network)
    monkeypatch.setattr(
        te, "fetch_board_items", lambda token, owner, number: ({KEY_ONE: _item()}, PALETTE)
    )
    assert te.main(["new-issue", "--dry-run"]) == 0
    out = capsys.readouterr().out
    # A dry run prints the payload only; real runs never log bodies (#250).
    payload = json.loads(out.split("dry-run payload:\n", 1)[1])
    assert payload["text"] == f"\U0001f195 New issue:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog"


# --- entry points: main / send_message / graphql (#215) ---------------------
# Behaviour coverage for the three entry points (definition-line-only before
# #215). Every network surface is stubbed -- urllib.request.urlopen raises on
# touch, the lookups and send_message get local fakes. Fake-pool secrets
# only; every error path asserts the bot token is never echoed.

BOT_TOKEN = "***"
PAT_TOKEN = "***"
CHAT_ID = "-1001234567890"


class _FakeResponse:
    """urlopen stand-in: context manager returning a JSON body."""

    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_main_requires_telegram_chat_id(monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("ISSUE_TITLE", TITLE_ONE)
    monkeypatch.setenv("ISSUE_URL", URL_ONE)
    with pytest.raises(SystemExit) as excinfo:
        te.main(["new-issue", "--dry-run"])
    assert "TELEGRAM_CHAT_ID is not set" in str(excinfo.value)


def test_main_watch_requires_openkb_common_pat(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT_ID)
    monkeypatch.delenv("OPENKB_COMMON_PAT", raising=False)
    with pytest.raises(SystemExit) as excinfo:
        te.main(["watch", "--dry-run"])
    assert "OPENKB_COMMON_PAT is not set" in str(excinfo.value)


def test_main_watch_state_round_trip_and_move_message(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT_ID)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("OPENKB_COMMON_PAT", PAT_TOKEN)
    state_path = tmp_path / "board-state" / "state.json"
    monkeypatch.setenv("STATE_PATH", str(state_path))
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
    monkeypatch.setattr(
        te, "fetch_repo_activity", lambda token, repository: datetime.now(timezone.utc).date()
    )
    sent: list = []

    def fake_send(token, payload, dry_run=False):
        sent.append(dict(payload))
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(te, "send_message", fake_send)
    monkeypatch.setattr(
        te,
        "fetch_board_items",
        lambda token, owner, number: ({KEY_ONE: _item(status=BOARD)}, PALETTE),
    )

    # First run: no state file -> silent baseline, state recorded.
    assert te.main(["watch"]) == 0
    assert sent == []
    assert te.load_state(state_path)["items"][KEY_ONE]["status"] == BOARD

    # Second run: unchanged board -> silent, state stable.
    assert te.main(["watch"]) == 0
    assert sent == []

    # Third run: the item moves -> exactly one letter-exact message.
    monkeypatch.setattr(
        te,
        "fetch_board_items",
        lambda token, owner, number: ({KEY_ONE: _item(status=IN_PROGRESS)}, PALETTE),
    )
    assert te.main(["watch"]) == 0
    assert [payload["text"] for payload in sent] == [
        f"\U0001f500 Status change:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog -> \U0001f7e1 In progress"
    ]
    assert sent[0]["chat_id"] == CHAT_ID
    assert te.load_state(state_path)["items"][KEY_ONE]["status"] == IN_PROGRESS


def test_send_message_dry_run_prints_payload_and_sends_nothing(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)  # the text is local only (#250)
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
    result = te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "111", "hi"), dry_run=True)
    assert result is None
    out = capsys.readouterr().out
    assert "dry-run payload:" in out
    assert '"text": "hi"' in out


def test_send_message_success_returns_the_response_body(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["method"] = request.get_method()
        return _FakeResponse({"ok": True, "result": {"message_id": 42}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    body = te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "111", "hi"))
    assert body == {"ok": True, "result": {"message_id": 42}}
    assert seen["method"] == "POST"
    assert seen["url"] == f"{te.TELEGRAM_API}/bot{BOT_TOKEN}/sendMessage"


def test_send_message_rejected_body_exits_without_the_bot_token(monkeypatch):
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse({"ok": False, "description": "chat not found"}),
    )
    with pytest.raises(SystemExit) as excinfo:
        te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "", "hi"))
    assert "sendMessage rejected" in str(excinfo.value)
    assert BOT_TOKEN not in str(excinfo.value)


def test_send_message_http_error_exits_without_the_bot_token(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 500, "Server Error", Message(), io.BytesIO(b"upstream boom")
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(SystemExit) as excinfo:
        te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "", "hi"), sleep=lambda _s: None)
    assert "sendMessage failed: HTTP 500 upstream boom" in str(excinfo.value)
    assert BOT_TOKEN not in str(excinfo.value)


def test_send_message_url_error_exits_without_the_bot_token(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(SystemExit) as excinfo:
        te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "", "hi"), sleep=lambda _s: None)
    assert "sendMessage failed: connection refused" in str(excinfo.value)
    assert BOT_TOKEN not in str(excinfo.value)


def test_graphql_success_returns_the_body_and_auths_by_header(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["method"] = request.get_method()
        seen["auth"] = request.get_header("Authorization")
        return _FakeResponse({"data": {"viewer": {"login": "hermione"}}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    body = te.graphql(PAT_TOKEN, "query { viewer { login } }", {"owner": "example-org"})
    assert body == {"data": {"viewer": {"login": "hermione"}}}
    assert seen["method"] == "POST"
    assert seen["auth"] == f"Bearer {PAT_TOKEN}"


def test_graphql_http_error_exits_without_the_token(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            Message(),
            io.BytesIO(b'{"message": "bad credentials"}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(SystemExit) as excinfo:
        te.graphql(PAT_TOKEN, "query { viewer { login } }")
    assert "GraphQL failed: HTTP 401" in str(excinfo.value)
    assert PAT_TOKEN not in str(excinfo.value)


def test_graphql_url_error_exits_without_the_token(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(te.time, "sleep", lambda _s: None)  # the pause between two attempts
    with pytest.raises(SystemExit) as excinfo:
        te.graphql(PAT_TOKEN, "query { viewer { login } }")
    assert "GraphQL failed: name resolution failed" in str(excinfo.value)
    assert PAT_TOKEN not in str(excinfo.value)


# --- idle warning stays true on both sides of the auto-disable day (#389) ----

_IDLE_HEAD = (
    "\u26a0\ufe0f Repo idle 45+ days\nScheduled workflows auto-disable at 60 days of inactivity!\n"
)
_IDLE_TODAY = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def _idle_messages(idle_days: int) -> list[str]:
    messages, _state = te.plan_run(
        {"items": {}, "idle_warning_at": None}, {}, idle_days, _IDLE_TODAY
    )
    return messages


def test_idle_day_44_sends_no_warning():
    assert _idle_messages(44) == []


@pytest.mark.parametrize(
    ("idle_days", "stop"),
    [(45, "2027-01-07"), (59, "2026-12-24")],
)
def test_idle_warning_before_the_disable_day_names_a_future_date(idle_days, stop):
    # Only the SCHEDULED ticks stop: the external dispatch keeps the watcher
    # (and so the notifications) alive, so "Notifications will stop" was wrong.
    assert _idle_messages(idle_days) == [_IDLE_HEAD + f"Scheduled ticks stop on {stop}"]
    assert date.fromisoformat(stop) > _IDLE_TODAY.date()


@pytest.mark.parametrize(
    ("idle_days", "since"),
    [(60, "2026-12-23"), (75, "2026-12-08"), (400, "2026-01-17")],
)
def test_idle_warning_on_and_after_the_disable_day_never_promises_a_past_date(idle_days, since):
    # #389: from idle day 60 the old text read "Notifications will stop on
    # <a date already behind us>" (idle 75 on 2026-12-23 -> 2026-12-08). The
    # warning keeps being sent, and says what is true by then.
    messages = _idle_messages(idle_days)
    assert messages == [
        _IDLE_HEAD + f"Scheduled ticks have been disabled since {since}\n"
        "Only externally dispatched ticks still run. "
        "Re-enable: gh workflow enable board-watch.yml"
    ]
    assert "will stop" not in messages[0]
    assert " stop on " not in messages[0]


def test_format_idle_warning_is_pure_in_today():
    last = date(2026, 10, 24)  # disable day 2026-12-23
    before = te.format_idle_warning(last, date(2026, 12, 22))
    on_day = te.format_idle_warning(last, date(2026, 12, 23))
    assert before.endswith("Scheduled ticks stop on 2026-12-23")
    assert "have been disabled since 2026-12-23" in on_day


# --- a read timeout is transient too (#389) ---------------------------------


class _ReadFails:
    """A response that connects fine and fails while the body is read."""

    def __init__(self, error):
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        raise self.error


_TRANSIENT_SEND_ERRORS = [
    TimeoutError("The read operation timed out"),
    socket.timeout("timed out"),
    ConnectionResetError(104, "Connection reset by peer"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    http.client.IncompleteRead(b""),
]


@pytest.mark.parametrize("error", _TRANSIENT_SEND_ERRORS, ids=lambda e: type(e).__name__)
def test_send_message_retries_an_error_raised_while_sending(error):
    # urlopen wraps only connect/request errors into URLError; a timeout or a
    # dropped connection while waiting for the response arrives raw and used
    # to end the send after ONE attempt.
    opener = _FakeOpener(error, OK_BODY)
    waits: list[float] = []
    body = te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    assert body["result"]["message_id"] == 42
    assert len(opener.calls) == 2
    assert waits == [te.SEND_BACKOFF_SECONDS]


@pytest.mark.parametrize("error", _TRANSIENT_SEND_ERRORS, ids=lambda e: type(e).__name__)
def test_send_message_retries_an_error_raised_while_reading_the_response(error):
    queue: list = [_ReadFails(error), io.BytesIO(OK_BODY)]
    calls: list = []

    def opener(request, timeout=None):
        calls.append(request)
        return queue.pop(0)

    waits: list[float] = []
    body = te.send_message("fake-token", {"text": "hi"}, opener=opener, sleep=waits.append)
    assert body["ok"] is True
    assert len(calls) == 2
    assert waits == [te.SEND_BACKOFF_SECONDS]


def test_send_message_persistent_timeout_gives_up_bounded_and_keeps_the_token_out():
    opener = _FakeOpener(*[TimeoutError("timed out") for _ in range(te.SEND_ATTEMPTS)])
    waits: list[float] = []
    with pytest.raises(SystemExit) as excinfo:
        te.send_message(BOT_TOKEN, {"text": "hi"}, opener=opener, sleep=waits.append)
    assert len(opener.calls) == te.SEND_ATTEMPTS
    assert waits == [te.SEND_BACKOFF_SECONDS] * (te.SEND_ATTEMPTS - 1)
    message = str(excinfo.value)
    assert "sendMessage failed: TimeoutError" in message
    assert "delivery unconfirmed" in message
    assert BOT_TOKEN not in message


def test_timeout_after_delivery_duplicates_but_never_records_unconfirmed():
    # After a timeout the message MAY have reached Telegram. The retry can
    # then duplicate it -- accepted (owner rule: a duplicate is fine, a loss
    # is not) -- and the state advances only on a confirmed ``ok: true``.
    delivered: list[str] = []
    recorded: list[str] = []

    class _LostAnswerOnce:
        def __init__(self):
            self.lost = False

        def __call__(self, request, timeout=None):
            delivered.append(json.loads(request.data)["text"])  # Telegram got it
            if not self.lost:
                self.lost = True
                raise TimeoutError("The read operation timed out")
            return io.BytesIO(OK_BODY)

    opener = _LostAnswerOnce()

    def send(text):
        te.send_message("fake-token", {"text": text}, opener=opener, sleep=lambda _s: None)

    te.deliver_messages(
        [{"text": "one", "state": "after-one"}, {"text": "two", "state": "after-two"}],
        send,
        recorded.append,
    )
    assert delivered == ["one", "one", "two"]  # one duplicate, nothing lost
    assert recorded == ["after-one", "after-two"]


def test_unconfirmed_send_is_never_recorded_as_delivered():
    recorded: list[str] = []
    opener = _FakeOpener(*[TimeoutError("timed out") for _ in range(te.SEND_ATTEMPTS)])

    def send(text):
        te.send_message("fake-token", {"text": text}, opener=opener, sleep=lambda _s: None)

    with pytest.raises(SystemExit):
        te.deliver_messages([{"text": "one", "state": "after-one"}], send, recorded.append)
    assert recorded == []
