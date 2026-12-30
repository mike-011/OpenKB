"""A push to ``dev`` closes the tickets it fixes, and no others (#1144)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import close_fixed  # noqa: E402


@pytest.mark.parametrize(
    ("text", "tickets"),
    [
        ("fix(x): y (#9)\n\nFixes #1", [1]),
        ("* one\n\nfixes #1\n\n* two\n\nCloses: #2\nResolves #3, #4 and #5", [1, 2, 3, 4, 5]),
        ("- Fixes #1\nFixes #1\r\nFixed #2.", [1, 2]),
        ("Refs #1\nThis does not fix #2\nIt fixes #3 only in part\nFixes the rest of #4", []),
        ("Fixes\n#1 is another ticket", []),
        ("Fixes #1\n\n#2 is a follow-up and stays open.\nFixes #3,\n#4 too", [1, 3]),
        ("Fixes #12abc\nFixes other/place#5\nPrefixes #6", []),
    ],
)
def test_the_tickets_of_a_text(text, tickets):
    assert close_fixed.fixed(text) == tickets


@pytest.fixture
def github(tmp_path, monkeypatch):
    """Runs the script for a push; answers for ``gh`` by path. Returns what was closed."""

    def push(commits, answers):
        closed = []

        def gh(command, **_):
            if command[1] == "api":
                answer = answers.get(command[2].removeprefix("repos/o/r/"))
                if answer is None:
                    raise subprocess.CalledProcessError(1, command, stderr="HTTP 502")
                return subprocess.CompletedProcess(command, 0, json.dumps(answer))
            assert command[1:3] == ["issue", "close"]
            closed.append((command[3], command[-1]))
            return subprocess.CompletedProcess(command, 0, "")

        event = tmp_path / "event.json"
        event.write_text(json.dumps({"commits": commits}), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
        monkeypatch.setattr(close_fixed.subprocess, "run", gh)
        return close_fixed.main(), closed

    return push


def _commit(message, distinct=True):
    return {"id": "abc123", "message": message, "distinct": distinct}


def test_the_commit_and_its_pull_request_count(github):
    answers = {
        "pulls/9": {"body": "Fixes #2\r\n"},
        "issues/1": {"state": "open"},
        "issues/2": {"state": "open"},
    }
    code, closed = github([_commit("fix: x (#9)\n\nFixes #1")], answers)
    assert code == 0
    assert [number for number, _ in closed] == ["1", "2"]
    assert "abc123" in closed[0][1]


def test_what_stays_as_it_is(github):
    """Closed tickets, pull requests, and commits that were on another branch before."""
    answers = {
        "pulls/9": {"body": None},
        "issues/1": {"state": "closed"},
        "issues/2": {"state": "open", "pull_request": {}},
        "issues/3": {"state": "open"},
    }
    commits = [_commit("fix: x (#9)\n\nFixes #1, #2"), _commit("Fixes #3", distinct=False)]
    assert github(commits, answers) == (0, [])


def test_one_failure_stops_no_other_ticket(github):
    """Neither a missing description nor a ticket without an answer."""
    code, closed = github([_commit("fix: x (#9)\n\nFixes #1, #2")], {"issues/2": {"state": "open"}})
    assert code == 1
    assert [number for number, _ in closed] == ["2"]
