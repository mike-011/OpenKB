"""Structural regression tests for ``.github/workflows/board-watch.yml`` (#184).

The workflow used to end every run with a self-perpetuating ``chain`` job:
it slept 14 minutes on a GitHub runner (``sleep 840``) and then dispatched
the successor run. Live run data of that design: every run occupied a runner
~14 minutes (~48k runner-minutes per month, free only while the repo is
public), the sleeping job held the shared ``board-watch`` concurrency group
so manual dispatches queued behind it, and every tick stacked two check runs
(watch + chain) on the head of ``main``.

Ticks are now driven externally: a 15-minute cron on an owner-side machine
dispatches the workflow (``workflow_dispatch``) and ``schedule`` stays as the
best-effort backup igniter. These tests pin that shape and fail if a
runner-holding sleep or a self-dispatching chain ever comes back, and that
every checkout drops its persisted credentials (#253).
"""

from pathlib import Path

import yaml

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "board-watch.yml"


def _workflow():
    data = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(data):
    # YAML 1.1 parses a bare `on:` key as the boolean True.
    return data.get("on") or data[True]


def _run_steps(data):
    runs = []
    for job in data["jobs"].values():
        for step in job.get("steps", []):
            if "run" in step:
                runs.append(step["run"])
    return runs


def test_no_step_sleeps_on_a_runner():
    """No runner may be held idle between ticks (#184: ``sleep 840``)."""
    for run in _run_steps(_workflow()):
        assert "sleep" not in run, f"runner-holding sleep step came back: {run!r}"


def test_no_self_dispatching_chain():
    """The run must not dispatch its own successor (#184: the chain job)."""
    data = _workflow()
    assert "chain" not in data["jobs"], "self-perpetuating chain job came back"
    for run in _run_steps(data):
        assert "gh workflow run" not in run, f"self-dispatch step came back: {run!r}"


def test_each_run_adds_exactly_one_check_run():
    """One job per run: one check run per tick on the head of the ref (#184)."""
    assert set(_workflow()["jobs"]) == {"watch"}


def test_external_dispatch_trigger_is_open():
    """The external 15-min trigger and manual runs dispatch via this entry."""
    assert "workflow_dispatch" in _triggers(_workflow())


def test_schedule_backup_stays_ignited():
    """``schedule`` remains the best-effort backup igniter (#122)."""
    assert "schedule" in _triggers(_workflow())


def test_watcher_runs_are_never_cancelled():
    """Serial group, never cancel in progress -- a cancelled run loses moves."""
    concurrency = _workflow()["concurrency"]
    assert concurrency["group"] == "board-watch"
    assert concurrency["cancel-in-progress"] is False


def test_every_checkout_persists_no_credentials():
    doc = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    checkouts = [
        step
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts, "the watch job must check out"
    for step in checkouts:
        with_block = step.get("with") or {}
        assert with_block.get("persist-credentials") is False, step
