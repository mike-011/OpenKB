"""Decision logic for the board-watch self-perpetuating chain (#122).

GitHub's `schedule` trigger chronically drops ticks (documented: queued jobs
may be dropped at high load). Plan A (owner-approved): every run dispatches
the NEXT run itself (workflow_dispatch with the built-in token). Two live
chains must not coexist: before dispatching, the run skips the dispatch when
another board-watch run is already active.
"""

from scripts.chain_next import should_dispatch

# Statuses GitHub reports for runs that will still execute work.
ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")


def test_no_other_runs_dispatches():
    assert should_dispatch([], self_id=1) is True


def test_only_self_dispatches():
    assert should_dispatch([{"databaseId": 1, "status": "in_progress"}], self_id=1) is True


def test_other_in_progress_skips():
    assert should_dispatch([{"databaseId": 2, "status": "in_progress"}], self_id=1) is False


def test_other_queued_skips():
    assert should_dispatch([{"databaseId": 2, "status": "queued"}], self_id=1) is False


def test_other_waiting_skips():
    assert should_dispatch([{"databaseId": 2, "status": "waiting"}], self_id=1) is False


def test_other_requested_skips():
    assert should_dispatch([{"databaseId": 2, "status": "requested"}], self_id=1) is False


def test_other_pending_skips():
    assert should_dispatch([{"databaseId": 2, "status": "pending"}], self_id=1) is False


def test_finished_runs_do_not_block():
    finished = [
        {"databaseId": 2, "status": "completed"},
        {"databaseId": 3, "status": "failure"},
    ]
    assert should_dispatch(finished, self_id=1) is True


def test_self_active_and_other_finished_dispatches():
    rows = [
        {"databaseId": 1, "status": "in_progress"},
        {"databaseId": 2, "status": "completed"},
    ]
    assert should_dispatch(rows, self_id=1) is True


def test_active_self_plus_one_active_other_skips():
    rows = [
        {"databaseId": 1, "status": "in_progress"},
        {"databaseId": 2, "status": "queued"},
    ]
    assert should_dispatch(rows, self_id=1) is False
