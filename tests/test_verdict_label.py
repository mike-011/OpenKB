"""The label of a pull request shows its latest verdict (#1140)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import verdict_label  # noqa: E402
from verdict_label import CHANGES, READY  # noqa: E402

PASKO, OWNER = "paskoaleks1986-prog", "mike-011"


def _comment(when, body, login=PASKO):
    return {"user": {"login": login}, "created_at": f"2026-12-{when}", "body": body}


def _review(when, state, body="", login=PASKO):
    return {
        "user": {"login": login},
        "submitted_at": f"2026-12-{when}",
        "body": body,
        "state": state,
    }


@pytest.mark.parametrize(
    ("entries", "label"),
    [
        ([], None),
        ([_comment(1, "## Review: ready to merge\r\n\r\nmore")], READY),
        ([_review(12, "COMMENTED", "## Review: needs changes")], CHANGES),
        # The latest counts, wherever it stands.
        (
            [
                _review(12, "COMMENTED", "## Review: needs changes"),
                _comment(13, "## Review: ready to merge"),
                _comment(14, "Thanks for the review."),
            ],
            READY,
        ),
        ([_review(12, "APPROVED", login=OWNER)], READY),
        ([_review(12, "CHANGES_REQUESTED", login=OWNER)], CHANGES),
        # Not a verdict: other people, another line, a withdrawn review, a mere approval.
        ([_comment(12, "## Review: ready to merge", login="stranger")], None),
        ([_comment(12, "See below\n## Review: ready to merge")], None),
        ([_comment(12, "## Review: ready to merge, after #5")], None),
        ([_review(12, "DISMISSED", "## Review: ready to merge")], None),
        ([_review(12, "APPROVED", login="stranger")], None),
        ([{"user": None, "created_at": "2026-12-12", "body": None}], None),
    ],
)
def test_the_latest_verdict(entries, label):
    assert verdict_label.verdict(entries, OWNER) == label


@pytest.mark.parametrize(
    ("body", "present", "changes"),
    [
        ("## Review: ready to merge", [CHANGES, "bug"], ["+" + READY, "-" + CHANGES]),
        ("## Review: ready to merge", [READY], []),
        ("no verdict", [READY, "bug"], ["-" + READY]),
    ],
)
def test_only_the_label_of_the_verdict_stays(monkeypatch, body, present, changes):
    made = []

    def run(command, **_):
        out = ""
        if command[1] == "api":
            path = command[-1].partition("?")[0]
            answer = {
                "repos/o/r/pulls/7/reviews": [],
                "repos/o/r/issues/7/comments": [_comment(12, body)],
                "repos/o/r/issues/7/labels": [{"name": name} for name in present],
            }[path]
            out = json.dumps([answer])
        elif command[1:3] == ["pr", "edit"]:
            signs = {"--add-label": "+", "--remove-label": "-"}
            made.extend(signs[a] + b for a, b in zip(command[6::2], command[7::2]))
        return subprocess.CompletedProcess(command, 0, out)

    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(verdict_label.subprocess, "run", run)
    assert verdict_label.main(["7"]) == 0
    assert made == changes


def test_one_failure_stops_no_other_pull_request(monkeypatch, capsys):
    def update(number, repository):
        if number == 7:
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
        return f"#{number}: fine"

    monkeypatch.setattr(verdict_label, "gh", lambda *args: "")
    monkeypatch.setattr(verdict_label, "update", update)
    assert verdict_label.main(["7", "8"]) == 1
    assert capsys.readouterr().out == "#7: HTTP 502\n#8: fine\n"
