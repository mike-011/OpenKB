"""The numbers about waiting pull requests and lost CI runs (#1148)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sdlc_metrics  # noqa: E402

READY, CHANGES = "## Review: ready to merge", "## Review: needs changes"
NOW = datetime.now(UTC).replace(microsecond=0)


def _ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pull(*verdicts, merged=None):
    """A pull request with verdicts as (hours ago, first line); every second is a review."""
    nodes = [
        {"author": {"login": "paskoaleks1986-prog"}, "body": body, "when": _ago(hours)}
        for hours, body in verdicts
    ]
    reviews = [{**n, "submittedAt": n["when"], "state": "COMMENTED"} for n in nodes[::2]]
    comments = [{**n, "createdAt": n["when"]} for n in nodes[1::2]]
    merged_at = None if merged is None else _ago(merged)
    return {"mergedAt": merged_at, "reviews": {"nodes": reviews}, "comments": {"nodes": comments}}


@pytest.mark.parametrize(
    ("pull", "hours"),
    [
        (_pull(), None),
        (_pull((5, READY)), 5),
        (_pull((9, READY), (7, CHANGES), (5, READY), (3, READY)), 5),
        (_pull((9, READY), (7, CHANGES)), None),
        (_pull((9, READY), (3, CHANGES), merged=4), 9),  # what comes after the merge is no news
    ],
)
def test_since_when_a_pull_request_is_ready(pull, hours):
    since = sdlc_metrics.ready_since(pull, "o")
    assert since == (None if hours is None else NOW - timedelta(hours=hours))


def _job(name, conclusion, minutes, number=1):
    end = NOW - timedelta(hours=1)
    start = end - timedelta(minutes=minutes)
    return {
        "id": number,
        "name": name,
        "conclusion": conclusion,
        "started_at": start.isoformat(),
        "completed_at": end.isoformat(),
    }


def _run(number, conclusion, attempt=1, status="completed", hours=1.0):
    return {
        "id": number,
        "status": status,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "created_at": _ago(hours),
    }


def test_the_report(monkeypatch):
    limit = [{"message": "The job has exceeded the maximum execution time of 10m0s"}]
    jobs = {  # by run and try
        (2, 1): [_job("extras", "cancelled", 10, 21), _job("check", "success", 9)],
        (3, 1): [_job("check", "cancelled", 8, 31), _job("web", "cancelled", 1)],
        (4, 1): [_job("check", "failure", 9)],
        (5, 1): [_job("check", "failure", 9)],
        (5, 2): [_job("check", "failure", 9)],
        # A cut-off job hides the failed one in the conclusion of the run.
        (8, 1): [_job("extras", "cancelled", 10, 21), _job("check", "failure", 9)],
        (9, 1): [_job("extras", "cancelled", 10, 21)],  # its repeat was green
    }
    notes = {21: limit, 31: [{"message": "The operation was canceled."}]}
    listed = [
        *(_run(1, "success"), _run(2, "cancelled"), _run(3, "cancelled")),
        *(_run(4, "success", attempt=3), _run(5, "failure", attempt=2)),
        *(_run(6, None, status="in_progress"), _run(7, "failure", hours=30)),
        *(_run(8, "cancelled"), _run(9, "success", attempt=2)),
    ]
    waiting, done = [_pull((6, READY)), _pull()], [_pull((5, READY), merged=2)]

    def gh(*args):
        text = " ".join(args)
        if "graphql" in args:
            nodes = done if "merged:>=" in text else waiting
            return json.dumps([{"data": {"search": {"nodes": nodes}}}])
        if "/workflows/ci.yml/runs?" in text:
            return json.dumps([{"workflow_runs": listed}])
        parts = text.split("/")
        if "check-runs" in text:
            return json.dumps(notes[int(parts[-2])])
        return json.dumps({"jobs": jobs[int(parts[-4]), int(parts[-2])]})

    class Clock(datetime):  # the suite can reach this test minutes after NOW was taken
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(sdlc_metrics, "gh", gh)
    monkeypatch.setattr(sdlc_metrics, "datetime", Clock)
    rows = dict(
        line.strip("| ").split(" | ")
        for line in sdlc_metrics.report("o/r", 1).splitlines()
        if line.count(" | ") == 1 and line != "| | |"
    )
    assert rows["Pull requests merged"] == "1"
    assert rows["Time from the verdict to the merge, median"] == "3.0 h (longest 3.0 h)"
    assert rows['With the verdict "ready", waiting now'] == "1"
    assert rows["They wait, median"] == "6.0 h (longest 6.0 h)"
    assert rows["CI runs"] == "7, green 3, red 2"
    assert rows["CI runs replaced by a newer one"] == "1"
    assert rows["CI runs cut off by a time limit"] == "1"
    assert rows["Jobs that were cut off, first tries too"] == "extras 3×"
    assert rows["CI runs started again"] == "4"
    assert rows["Unstable: a job failed, the repeat was green"] == "1"


def test_the_reason_of_github_is_shown(monkeypatch, capsys):
    def gh(*args):
        raise subprocess.CalledProcessError(1, args, stderr="API rate limit exceeded\n")

    monkeypatch.setattr(sdlc_metrics, "gh", gh)
    assert sdlc_metrics.main([]) == 1
    assert capsys.readouterr().err == "GitHub gave no answer: API rate limit exceeded\n"
