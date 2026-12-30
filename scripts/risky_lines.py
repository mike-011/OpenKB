"""Show the added lines of a change that a reviewer must understand (#1173).

usage: risky_lines.py <base> <head>

It helps with the security checklist in ``docs/golden-principles.md`` and refuses nothing:
most of these lines are fine. A clean result proves nothing either, so the diff is still
read. In CI the list is in the summary of the job ``check``. Standard library only.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator

RISKS = {
    "runs text as code": re.compile(
        r"(?<![\w.])(?:eval|exec|compile|__import__)\(|\bimport_module\((?!['\"])"
        r"|\b(?:pickle|marshal|dill)\.loads?\(|\byaml\.(?:unsafe_)?load\(|\bnew Function\("
    ),
    "starts a process": re.compile(
        r"\bsubprocess\.\w+\(|\bos\.(?:system|popen|exec\w+|spawn\w+)\(|\bshell=True"
        r"|\bchild_process\b|\|\s*(?:ba|z)?sh\b"
    ),
    "opens a connection": re.compile(
        r"\b(?:urlopen|create_connection|socket\.socket|XMLHttpRequest|WebSocket)\("
        r"|\b(?:requests|httpx|aiohttp)\.\w+\(|(?<![\w.])fetch\(|\b(?:curl|wget)\s"
    ),
    "nobody can read it": re.compile(
        r"\bb(?:ase)?(?:64|85|32)decode\(|\bfromhex\(|\batob\(|[A-Za-z0-9+/]{120,}"
        r"|(?:\\x[0-9a-fA-F]{2}){12,}"
    ),
    "invisible or reordering character": re.compile(
        "[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
    ),
    "a workflow with more rights": re.compile(
        r"\bpull_request_target\b|\bworkflow_run\b|:\s*write\b|\bsecrets\.\w+|\bwrite-all\b"
    ),
    "may give orders to an agent": re.compile(
        r"(?i)\b(?:ignore|disregard|forget)\b.{0,30}\b(?:instructions?|rules|prompt)\b"
        r"|\byou are (?:now|an? (?:ai|agent|assistant))\b|\bsystem prompt\b"
    ),
}
_WORKFLOW_ONLY = "a workflow with more rights"
_LOCK_FILES = ("uv.lock", "package-lock.json")  # hashes: read them with the manifest
_HOST = re.compile(r"\b(?:https?|wss?|s3)://([\w.-]*[a-zA-Z][\w.-]*)")


def added_lines(diff: str) -> Iterator[tuple[str, int, str]]:
    """``(file, line number, text)`` of each added line of a ``git diff``."""
    path, number, in_hunk = "", 0, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@ "):
            number = int(line.split("+", 1)[1].split(",")[0].split(" ")[0])
            in_hunk = True
        elif not in_hunk:
            if line.startswith("+++ "):
                path = line[4:].rstrip("\t").removeprefix("b/")
        elif line.startswith("+"):
            yield path, number, line[1:]
            number += 1


def risky(diff: str, known_hosts: set[str]) -> dict[str, list[str]]:
    """What to look at -> the places. A host counts when the base does not name it."""
    found: dict[str, list[str]] = defaultdict(list)
    for path, number, text in added_lines(diff):
        if path.endswith(_LOCK_FILES):
            continue
        place = f"{path}:{number}: {ascii(text.strip()[:160])[1:-1]}"
        for risk, pattern in RISKS.items():
            if pattern.search(text) and (
                risk != _WORKFLOW_ONLY or path.startswith(".github/workflows/")
            ):
                found[risk].append(place)
        if {host.lower() for host in _HOST.findall(text)} - known_hosts:
            found["a new host"].append(place)
    return dict(found)


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], check=True, capture_output=True)
    return done.stdout.decode("utf-8", "replace")


def main(base: str, head: str) -> None:
    base = _git("merge-base", base, head).strip()
    found = risky(
        _git(
            "-c", "core.quotepath=off", "diff", "--no-ext-diff", "--no-renames", "-U0", base, head
        ),
        {host.lower() for host in _HOST.findall(_git("grep", "-hIE", "://", base))},
    )
    changes = _git("diff", "--numstat", "--no-renames", "-z", base, head).split("\0")
    if binary := [line.split("\t")[2] for line in changes if line.startswith("-\t-\t")]:
        found["a binary file"] = [ascii(path)[1:-1] for path in binary]
    print("## Lines to understand before the merge\n")
    if not found:
        print("None found. This proves nothing: read the diff.")
    for risk, places in found.items():
        print(f"**{risk}** ({len(places)})\n\n```text")
        print("\n".join(place.replace("```", "'''") for place in places[:20]))
        if len(places) > 20:
            print(f"... and {len(places) - 20} more")
        print("```\n")


if __name__ == "__main__":
    main(*sys.argv[1:3])
