"""The open tickets and pull requests, and which verdicts still count (#1177).

Shared by ``next_ticket.py``, ``merge_list.py`` and ``hand_in.py``.
"""

from __future__ import annotations

import re
import subprocess
import sys

import board

sys.path.insert(0, str(board.ROOT / "scripts"))

import verdict_label  # noqa: E402

READY, CHANGES = verdict_label.READY, verdict_label.CHANGES

_QUERY = """query($owner:String!,$name:String!,$issues:String,$pulls:String){
repository(owner:$owner,name:$name){
issues(states:OPEN,first:100,after:$issues)@include(if:%s){pageInfo{hasNextPage endCursor}
 nodes{number title assignees(first:5){nodes{login}}
 issueFieldValues(first:10){nodes{... on IssueFieldSingleSelectValue{name}}}
 comments(last:30){nodes{author{login} body createdAt}}
 projectItems(first:5){nodes{fieldValues(first:30){nodes{... on ProjectV2ItemFieldSingleSelectValue{
  name field{... on ProjectV2FieldCommon{name}}}}}}}}}
pullRequests(states:OPEN,first:100,after:$pulls)@include(if:%s){pageInfo{hasNextPage endCursor}
 nodes{number title body isDraft mergeable headRefName headRefOid author{login}
 commits(last:1){nodes{commit{committedDate statusCheckRollup{state}}}}
 comments(last:30){nodes{author{login} body createdAt}}
 reviews(last:20){nodes{author{login} body createdAt state commit{oid}}}}}}}"""
_HASH = re.compile(r"\b(?=\d*[a-f])[0-9a-f]{9,40}\b")


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(board.ROOT), *args], capture_output=True, text=True)


def fetch(issues: bool = True) -> tuple[list[dict], list[dict]]:
    """The open tickets (left out with ``issues=False``) and the open pull requests."""
    git("fetch", "-q", "origin")
    found: dict[str, list[dict]] = {"issues": [], "pullRequests": []}
    more = {"issues": issues, "pullRequests": True}
    after: dict[str, str | None] = {"issues": None, "pullRequests": None}
    while any(more.values()):
        query = _QUERY % tuple(str(more[kind]).lower() for kind in found)
        cursors = {"issues": after["issues"], "pulls": after["pullRequests"]}
        data = board.graphql(query, owner=board.OWNER, name=board.NAME, **cursors)
        for kind, page in data["repository"].items():
            found[kind] += page["nodes"]
            more[kind] = page["pageInfo"]["hasNextPage"]
            after[kind] = page["pageInfo"]["endCursor"]
    return found["issues"], found["pullRequests"]


def tickets_of(pull: dict) -> set[int]:
    """What a pull request closes and the number in its branch name, else its first ``Refs``."""
    body = pull["body"] or ""
    closing = re.findall(r"(?:fix(?:es)?|close[sd]?|resolve[sd]?) #(\d+)", body, re.I)
    branch = re.findall(r"/(\d{2,5})\b", pull["headRefName"])
    named = re.findall(r"^\W*(?:refs|part of)\b\D*#(\d+)", body, re.I | re.M)
    return {int(number) for number in closing + branch or named[:1]}


def only_dev_added(head: str, reviewed: set[str]) -> bool:
    """Whether nothing but clean merges of ``dev`` came after one of the *reviewed* commits."""
    while not any(head.startswith(commit) for commit in reviewed):
        parents = git("rev-parse", f"{head}^@").stdout.split()
        if (
            len(parents) != 2
            or git("merge-base", "--is-ancestor", parents[1], "origin/dev").returncode
        ):
            return False
        tree = git("merge-tree", "--write-tree", *parents)
        made = git("rev-parse", f"{head}^{{tree}}").stdout.strip()
        if tree.returncode or tree.stdout.strip() != made:  # somebody changed the merge by hand
            return False
        head = parents[0]
    return True


def verdict(pull: dict) -> tuple[str | None, bool]:
    """The latest verdict of a reviewer of record, and whether it is about the present head.

    What is a verdict is decided by ``scripts/verdict_label.py``. The reviewed commit is the
    one that the text names, else the one GitHub noted; a comment that names none counts
    when it is newer than the last commit.
    """
    found = None
    for note in pull["comments"]["nodes"] + pull["reviews"]["nodes"]:
        entry = {**note, "user": note["author"], "submitted_at": note["createdAt"]}
        for when, label in verdict_label.verdicts([entry], board.OWNER):
            if found is None or when > found[0]:
                found = when, label, note
    if found is None:
        return None, False
    when, label, note = found
    reviewed = set(_HASH.findall(note["body"]))
    if not reviewed and note.get("commit"):
        reviewed = {note["commit"]["oid"]}
    if not reviewed:
        return label, when > pull["commits"]["nodes"][0]["commit"]["committedDate"]
    return label, only_dev_added(pull["headRefOid"], reviewed)
