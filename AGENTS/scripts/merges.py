"""Merge branches on paper: real commits, but no branch and no file changes (#1177).

Shared by ``integrate.py``, ``trial_merge.py`` and ``update_branches.py``.

A pull request lands as one squash commit. Git does not see that this squash S and its
branch L are the same change, so a branch that was built on L gets conflicts with S, or the
same code twice. ``bring_up_to_date`` merges S with the merge of L and the parent of S as the
base. When the squash is just that merge, this step changes no file.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import board
import work

CHANGELOG = "CHANGELOG.md"
PAPER = "paper@localhost"  # the address in commits that only try something
# Two entries at the same place of this file are no clash of two changes.
_JOIN = f"{CHANGELOG} merge=union\n"

Made = tuple[str, list[str]]  # a commit and no files, or "" and the files in conflict


def git(*args: str) -> str:
    done = work.git(*args)
    if done.returncode:
        raise SystemExit(f"git {args[0]} failed: {done.stderr.strip()[:400]}")
    return done.stdout.strip()


def has(commit: str, ancestor: str) -> bool:
    return not work.git("merge-base", "--is-ancestor", ancestor, commit).returncode


class Paper:
    """Makes commits in the name of *name*; with *join* both entries of the changelog stay."""

    def __init__(self, name: str = "paper", email: str = PAPER, join: bool = False):
        self.who = ("-c", f"user.name={name}", "-c", f"user.email={email}")
        self.join = join

    def commit(self, tree: str, message: str, *parents: str) -> str:
        above = [part for parent in parents for part in ("-p", parent)]
        return git(*self.who, "commit-tree", tree, *above, "-m", message)

    def merge(self, ours: str, theirs: str, message: str, base: str | None = None) -> Made:
        if base is None and has(ours, theirs):
            return ours, []
        command = [
            "-c",
            "core.quotePath=off",
            "merge-tree",
            "--write-tree",
            "--name-only",
            "--no-messages",
        ]
        command += ["--merge-base", base] if base else []
        with tempfile.TemporaryDirectory() as folder:
            if self.join:
                attributes = Path(folder) / "attributes"
                attributes.write_text(_JOIN, encoding="utf-8")
                command = ["-c", f"core.attributesFile={attributes}", *command]
            done = work.git(*command, ours, theirs)
        if done.returncode > 1:
            raise SystemExit(f"git merge-tree failed: {done.stderr.strip()[:400]}")
        tree, *clash = done.stdout.split("\n")
        if done.returncode:
            return "", [name for name in clash if name]
        return self.commit(tree, message, ours, theirs), []

    def squash(self, head: str, onto: str, message: str = "squash") -> Made:
        """*head* as GitHub merges it: one commit on top of *onto*."""
        merged, clash = self.merge(onto, head, message)
        return ("", clash) if clash else (self.commit(f"{merged}^{{tree}}", message, onto), [])

    def bring_up_to_date(self, head: str, landed: list[tuple[str, str]], target: str) -> Made:
        """*head* with *target* merged in. *landed*: branch and squash, the oldest first."""
        for place in built_on(head, landed):
            lower, squash = landed[place]
            before = git("rev-parse", f"{squash}^")
            steps = [(lower, "the lower branch"), (before, "the target from before the squash")]
            for commit, what in steps:
                head, clash = self.merge(head, commit, f"chore: merge {what}")
                if clash:
                    return "", clash
            # The lower branch can itself be built on one that has landed.
            base, clash = self.bring_up_to_date(lower, landed[:place], before)
            if clash:
                return "", clash
            head, clash = self.merge(head, squash, f"chore: merge the squash {squash[:9]}", base)
            if clash:
                return "", clash
        return self.merge(head, target, "chore: merge the target branch")


def built_on(head: str, landed: list[tuple[str, str]]) -> list[int]:
    """The places in *landed* whose own commits are in *head*, but whose squash is not."""
    found = []
    for place, (lower, squash) in enumerate(landed):
        if has(head, squash):
            continue
        earlier = [f"^{branch}" for branch, _ in landed[:place]]
        own = git("rev-list", "--no-merges", lower, f"^{squash}^", *earlier).split()
        if any(has(head, commit) for commit in own):
            found.append(place)
    return found


def _pulls(state: str, target: str, fields: str) -> list[dict]:
    """Pull requests into *target*, with their heads in the clone."""
    pulls = json.loads(
        board.gh(
            *("pr", "list", "-R", board.REPOSITORY, "-B", target, "-s", state),
            *("-L", "150", "--json", f"number,headRefOid,{fields}"),
        )
    )
    # A branch of a fork, or one that is deleted: GitHub keeps its commits under the number.
    gone = [p for p in pulls if work.git("cat-file", "-e", p["headRefOid"]).returncode]
    if gone:
        git("fetch", "-q", "origin", *(f"pull/{pull['number']}/head" for pull in gone))
    return pulls


def open_pulls(target: str) -> dict[int, dict]:
    git("fetch", "-q", "origin")
    found = _pulls("open", target, "headRefName,isCrossRepository,author")
    return {pull["number"]: pull for pull in found}


def landed_on(target: str) -> list[tuple[str, str]]:
    """Branch and squash of the last pull requests that were merged, the oldest first."""
    merged = sorted(_pulls("merged", target, "mergeCommit,mergedAt"), key=lambda p: p["mergedAt"])
    return [(pull["headRefOid"], pull["mergeCommit"]["oid"]) for pull in merged]
