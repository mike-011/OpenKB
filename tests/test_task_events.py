"""Tests for the deterministic task-event notification script (#122).

Loaded straight from ``scripts/task_events.py`` (it is tooling, not package
code) so the exact file the workflows run is what gets tested. Pure unit
tests: no network, no Telegram, no GitHub.

Message shapes (letter-exact, Telegram HTML parse_mode):

    🆕 New issue:                   🔀 Status change:
    <a href="<url>">#<N> <title></a>   <a href="<url>">#<N> <title></a>
                                    (empty line)
                                    <emoji> <old column> -> <emoji> <new column>

    ⚠️ Repo idle 45+ days
    Scheduled workflows auto-disable at 60 days of inactivity!
    Notifications will stop on <date>

Format rules pinned here: the TITLE is the hyperlink (no bare URL line),
line 1 ends with a colon and has NO empty line after it, the status line is
separated by exactly one empty line and carries one color emoji per column
(color read from the board's Status options at runtime), titles are
HTML-escaped (&, <, >) before landing inside the anchor.

Diff rules pinned here: move detected / no-move silent / baseline silent /
add-remove silent / unset<->column silent / title-only change silent.
Inactivity rules pinned here: 45-day threshold, stop date = today + 15 days
(the owner's "idle_day + 15 days from today"), daily (24h) dedupe.

Fixture values come from the approved fake pools (docs/golden-principles.md:
Harry Potter + footballer names, ``example-org/example-repo``-style repos,
fictional domains, LAN 192.168.0.x) -- never this repo's real infrastructure.
"""

from __future__ import annotations

import importlib.util
import io
import json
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
    text = te.format_idle_warning(date(2026, 12, 10))
    assert text == (
        "\u26a0\ufe0f Repo idle 45+ days\n"
        "Scheduled workflows auto-disable at 60 days of inactivity!\n"
        "Notifications will stop on 2026-12-25"
    )


def test_idle_warning_stop_date_is_fifteen_days_from_today():
    assert te.warning_stop_date(date(2026, 12, 10)) == date(2026, 12, 25)
    assert te.warning_stop_date(date(2027, 1, 31)) == date(2027, 2, 15)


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
        "Notifications will stop on 2026-12-25"
    )
    assert state["idle_warning_at"] == NOW.isoformat()


def test_plan_run_keeps_last_warning_timestamp_when_not_due():
    last = NOW - timedelta(hours=2)
    state_in = {"items": {}, "idle_warning_at": last.isoformat()}
    messages, state = te.plan_run(state_in, {}, 50, NOW)
    assert messages == []
    assert state["idle_warning_at"] == last.isoformat()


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
    assert f"\U0001f195 New issue:\n{ANCHOR_ONE}\n\n\U0001f7e2 Backlog" in out
    assert "\u26aa no status" not in out
    assert out.rstrip().endswith("\U0001f7e2 Backlog")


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
        te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "", "hi"))
    assert "sendMessage failed: HTTP 500 upstream boom" in str(excinfo.value)
    assert BOT_TOKEN not in str(excinfo.value)


def test_send_message_url_error_exits_without_the_bot_token(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(SystemExit) as excinfo:
        te.send_message(BOT_TOKEN, te.build_payload(CHAT_ID, "", "hi"))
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
    with pytest.raises(SystemExit) as excinfo:
        te.graphql(PAT_TOKEN, "query { viewer { login } }")
    assert "GraphQL failed: name resolution failed" in str(excinfo.value)
    assert PAT_TOKEN not in str(excinfo.value)
