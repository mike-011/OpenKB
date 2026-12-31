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
        r"|\bfrom (?:subprocess|os) import\b|\bcreate_subprocess_\w+\("
        r"|['\"](?:pre|post)?(?:install|prepare)['\"]\s*:"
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
        "[\u00ad\u034f\u061c\u115f\u1160\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
        "\u2800\u3164\ufe00-\ufe0e\ufeff\uffa0\U000e0000-\U000e01ef]"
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
# Full of hashes, so only a new host counts here. Read them with the manifest.
_LOCK_FILES = ("uv.lock", "package-lock.json")
# After a login: https://github.com@noname099.xyz goes to noname099.xyz.
_HOST = re.compile(r"(?i)\b(?:https?|wss?|ftp|s3)://(?:[^\s/@'\"]*@)?([\w.-]*\w|\[[\da-f:.]+\])")


def hosts(text: str) -> set[str]:
    return {host.lower() for host in _HOST.findall(text)}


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
    added = list(added_lines(diff))
    binary = {path for path, _, text in added if "\0" in text}
    if binary:
        found["a binary file"] = [ascii(path)[1:-1] for path in sorted(binary)]
    for path, number, text in added:
        if path in binary:
            continue
        risks = {} if path.endswith(_LOCK_FILES) else RISKS
        place = f"{ascii(path)[1:-1]}:{number}: {ascii(text.strip()[:160])[1:-1]}"
        for risk, pattern in risks.items():
            if pattern.search(text) and (
                risk != _WORKFLOW_ONLY or path.startswith(".github/workflows/")
            ):
                found[risk].append(place)
        if hosts(text) - known_hosts:
            found["a new host"].append(place)
    return dict(found)


def _git(*args: str, allowed: tuple[int, ...] = (0,)) -> str:
    done = subprocess.run(["git", "-c", "core.quotepath=off", *args], capture_output=True)
    if done.returncode not in allowed:
        raise SystemExit(done.stderr.decode("utf-8", "replace"))
    return done.stdout.decode("utf-8", "replace")


def main(base: str, head: str) -> None:
    base = _git("merge-base", base, head).strip()
    # --text and -a: a pull request can declare its files as binary in .gitattributes.
    options = ("--text", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "-U0")
    known = _git("grep", "-haE", "://", base, allowed=(0, 1))  # 1: nothing found
    found = risky(_git("diff", *options, base, head), hosts(known))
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
