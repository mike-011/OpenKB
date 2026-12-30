"""Close the tickets that a push to ``dev`` fixes (#1144).

GitHub closes a ticket named by ``Fixes #N`` only when the commit reaches the default
branch, ``main``. Run by ``.github/workflows/close-fixed.yml``. The board moves the card to
Done by itself when a ticket is closed, so no token for the board is needed.

The names come from the commit and from the description of its pull request: one in seven
names its ticket only there. A name counts only at the start of a line, so "this does not
fix #12" closes nothing. A commit that was on another branch before is skipped: a ticket
that somebody opened again stays open when ``main`` is merged back.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

_LINE = re.compile(
    r"^[ \t*-]*(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?):?((?:[ \t,]+(?:and[ \t]+)?#\d+\b)+)",
    re.IGNORECASE | re.MULTILINE,
)


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def fixed(text: str) -> list[int]:
    """The tickets that *text* closes, each once."""
    found = [number for names in _LINE.findall(text) for number in re.findall(r"\d+", names)]
    return list(dict.fromkeys(map(int, found)))


def description(message: str, repository: str) -> str:
    """The description of the pull request that a squashed commit names in its subject."""
    named = re.search(r"\(#(\d+)\)$", message.partition("\n")[0].strip())
    if not named:
        return ""
    return json.loads(gh("api", f"repos/{repository}/pulls/{named[1]}"))["body"] or ""


def close(number: int, commit: str, repository: str) -> str:
    """Close ticket *number* when it is open, and say what was done."""
    ticket = json.loads(gh("api", f"repos/{repository}/issues/{number}"))
    if "pull_request" in ticket or ticket["state"] != "open":
        return f"#{number}: is a pull request or closed already"
    comment = f"Fixed on `dev` by {commit}. It is part of the next release."
    gh("issue", "close", str(number), "-R", repository, "-r", "completed", "-c", comment)
    return f"#{number}: closed"


def main() -> int:
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as file:
        commits = json.load(file)["commits"]
    repository, failed = os.environ["GITHUB_REPOSITORY"], False
    for commit in commits:
        if not commit["distinct"]:
            continue
        text = commit["message"]
        try:
            text += "\n" + description(text, repository)
        except subprocess.CalledProcessError as exc:
            print(f"{commit['id']}: no description: {exc.stderr.strip()}")
            failed = True
        for number in fixed(text):
            try:
                print(close(number, commit["id"], repository))
            except subprocess.CalledProcessError as exc:  # the other tickets have their turn
                print(f"#{number}: not closed: {exc.stderr.strip()}")
                failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
