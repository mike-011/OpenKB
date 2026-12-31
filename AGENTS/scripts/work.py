"""The open tickets and pull requests, and which verdicts still count (#1177).

Shared by ``next_ticket.py``, ``merge_list.py`` and ``hand_in.py``.
"""

from __future__ import annotations

import re
import subprocess
import sys

import board

# Behind the own folder, so that a new file in `scripts/` cannot take the place of one here.
sys.path.append(str(board.ROOT / "scripts"))

import close_fixed  # noqa: E402
import verdict_label  # noqa: E402

READY, CHANGES = verdict_label.READY, verdict_label.CHANGES

_QUERY = """query($owner:String!,$name:String!,$issues:String,$pulls:String){
repository(owner:$owner,name:$name){
issues(states:OPEN,first:100,after:$issues)@include(if:%s){pageInfo{hasNextPage endCursor}
 nodes{number title assignees(first:5){nodes{login}}
 issueFieldValues(first:10){nodes{... on IssueFieldSingleSelectValue{name}}}
 comments(last:30){nodes{author{login} body createdAt}}
 projectItems(first:10){nodes{project{number}
  fieldValues(first:30){nodes{... on ProjectV2ItemFieldSingleSelectValue{
  name field{... on ProjectV2FieldCommon{name}}}}}}}}}
pullRequests(states:OPEN,first:100,after:$pulls)@include(if:%s){pageInfo{hasNextPage endCursor}
 nodes{number title body isDraft mergeable headRefName headRefOid author{login}
 commits(last:1){nodes{commit{statusCheckRollup{state}}}}
 comments(last:30){nodes{author{login} body createdAt}}
 reviews(last:20){nodes{author{login} body createdAt state commit{oid}}}}}}}"""
# A word of digits only is the number of a CI run, one of letters only is a word.
_HASH = re.compile(r"\b(?=\d*[a-f])(?=[a-f]*\d)[0-9a-f]{7,40}\b")
_REVIEWED_AT = re.compile(r"\breviewed at\W*([0-9a-f]{7,40})\b", re.IGNORECASE)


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
    """What a pull request closes and the ticket of its branch name, else its first ``Refs``.

    The words that close a ticket are those of ``scripts/close_fixed.py``. The number in the
    name of a branch counts only when the text names it too: ``docs/404-page`` is no ticket.
    """
    body = pull["body"] or ""
    branch = re.findall(r"/(\d+)\b", pull["headRefName"])
    named = [int(number) for number in branch if re.search(rf"#{number}\b", body)]
    refs = re.findall(r"^\W*(?:refs|part of)\b[^\d\n]*#(\d+)", body, re.I | re.M)
    return {*close_fixed.fixed(body), *named} or {int(number) for number in refs[:1]}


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


def _latest_verdict(pull: dict) -> tuple[str, str, dict] | None:
    """When the latest verdict came, which one it is, and its comment or review."""
    found = None
    for note in pull["comments"]["nodes"] + pull["reviews"]["nodes"]:
        entry = {**note, "user": note["author"], "submitted_at": note["createdAt"]}
        for when, label in verdict_label.verdicts([entry], board.OWNER):
            if found is None or when > found[0]:
                found = when, label, note
    return found


def own_review(pull: dict) -> bool:
    """Whether the latest verdict comes from the account that wrote the pull request."""
    found = _latest_verdict(pull)
    return bool(found) and found[2]["author"] == pull["author"]


def verdict(pull: dict) -> tuple[str | None, bool]:
    """The latest verdict of a reviewer of record, and whether it is about the present head.

    What is a verdict is decided by ``scripts/verdict_label.py``. The reviewed commit is the
    one after "Reviewed at", else one that the text names, else the one GitHub noted. A
    comment that names none is about no head: the date of a commit is set by its author and
    proves nothing.
    """
    found = _latest_verdict(pull)
    if found is None:
        return None, False
    _, label, note = found
    reviewed = set(_REVIEWED_AT.findall(note["body"]) or _HASH.findall(note["body"]))
    if not reviewed and note.get("commit"):
        reviewed = {note["commit"]["oid"]}
    return label, bool(reviewed) and only_dev_added(pull["headRefOid"], reviewed)
