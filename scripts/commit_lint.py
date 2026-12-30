#!/usr/bin/env python3
"""PR-title / commit-message lint for commit discipline (#164).

Two rules, straight from CONTRIBUTING.md ("Change discipline") and
docs/golden-principles.md#change-discipline:

1. every subject is conventional — ``type(scope)?: description`` with the
   type drawn from ``ALLOWED_TYPES`` (the documented types plus the ones
   already proven in this history: ``bench``, ``sec``, ``release``);
2. every commit message references its ticket — ``Refs #N`` or
   ``Fixes #N``. The one documented exception (CONTRIBUTING.md "Dependency
   updates"): dependency pull requests carry no ticket — the pull request
   itself is the record — so CI runs this gate with ``--tickets optional``
   for them. Rule 1 applies there too.

This module is the one source of truth for those rules. The second gate,
``tests/test_message_lint.py``, imports ``ALLOWED_TYPES``, ``SUBJECT_RE``,
``TICKET_RE``, ``lint_commit`` and ``lint_pr_title`` from here and restates
none of them (#389), so the two gates cannot disagree about a message.
``lint_pr_title`` is the pull-request form of rule 2: the pull request names
its ticket as the ``(#N)`` suffix of the title or as ``Refs #N`` /
``Fixes #N`` in the description. It needs the description, so it is enforced
by the pytest gate (``PR_TITLE`` / ``PR_BODY`` / ``TICKETS``); the command
line below checks rule 1 on the title.

Motivation (review #162, GitHub #164): commits 463ca1e ("Fork: OpenKB CE
by sysadmins") and 8f74bdf ("Reorder title and link format in README")
landed with non-conventional subjects and no ticket reference anywhere —
README edits bypassed the ticket + PR flow. This gate makes both rules
mechanical for every future PR, whatever the touched files are.

Usage:
    python scripts/commit_lint.py [--range BASE..HEAD] [--pr-title TITLE]
        [--tickets {required,optional}] [--ticketless-author NAME]
        [--ignore-reachable REMOTE/BRANCH]

``--range`` walks ``git log --no-merges`` over the range (merge commits are
skipped: their subjects are git-generated). ``--pr-title`` lints the PR
title; it falls back to the ``PR_TITLE`` environment variable, which is how
CI passes it without shell-interpolating untrusted text. ``--tickets
optional`` skips rule 2 for the range (the dependency-PR exception above);
it defaults to ``required``. ``--ignore-reachable origin/main`` leaves out
the commits of the range that are already on that remote branch: a true merge
of ``main`` into ``dev`` brings them along, and their messages cannot be
rewritten (#815). A branch that does not exist is an error, never an empty
exemption. The checks are independent; omit one to skip
it. Exit codes: 0 clean, 1 violations, 2 usage/git error. Stdlib only — no
install needed to run the gate.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
from typing import NamedTuple

# Conventional Commits types + repo-proven extras (bench, sec, release).
ALLOWED_TYPES = frozenset(
    {
        "bench",
        "build",
        "chore",
        "ci",
        "docs",
        "feat",
        "fix",
        "perf",
        "refactor",
        "release",
        "revert",
        "sec",
        "style",
        "test",
    }
)

# type(scope)!: description — scope optional (bare `docs:` is established
# style here), `!` marks a breaking change, description starts non-blank.
SUBJECT_RE = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()\s]+)\))?!?: (?P<desc>\S.*)$")

# The documented ticket-reference forms (Refs #N / Fixes #N). A bare "(#N)"
# parenthetical is a PR/issue reference, not this.
TICKET_RE = re.compile(r"\b(?:fixes|refs)\s+#\d+\b", re.IGNORECASE)

_REMEDIATION = (
    'How to fix (CONTRIBUTING.md "Change discipline"):\n'
    "  - subject: `type(scope)?: description`, type one of: "
    + ", ".join(sorted(ALLOWED_TYPES))
    + "\n"
    "  - ticket: reference the ticket in the message body — `Refs #N` "
    "(stays open) or `Fixes #N` (closes it)"
)


class Commit(NamedTuple):
    sha: str
    subject: str
    message: str  # full raw message (%B), subject paragraph included


def lint_subject(subject: str) -> list[str]:
    """Return rule violations for a commit/PR subject line (empty = clean)."""
    text = subject.strip()
    match = SUBJECT_RE.match(text)
    if not match:
        return [f"{subject!r} is not a conventional subject — expected `type(scope)?: description`"]
    commit_type = match.group("type")
    if commit_type not in ALLOWED_TYPES:
        return [
            f"unknown commit type {commit_type!r} — expected one of: "
            + ", ".join(sorted(ALLOWED_TYPES))
        ]
    return []


def lint_commit(subject: str, message: str, *, require_ticket: bool = True) -> list[str]:
    """Return rule violations for a full commit message (empty = clean).

    ``require_ticket=False`` skips rule 2 (the dependency-pull-request
    exception, CONTRIBUTING.md "Dependency updates"); rule 1 (conventional
    subject) always applies.
    """
    problems = lint_subject(subject)
    if require_ticket and not TICKET_RE.search(f"{subject}\n{message}"):
        problems.append(
            "no ticket reference — add `Refs #N` or `Fixes #N` naming the "
            "ticket this change belongs to (it must survive the squash)"
        )
    return problems


# The pull-request form of the ticket reference: "(#N)" closing the title,
# as in "fix(bench): report --ctx scope honestly (#219)". Only the END of a
# title counts - a parenthetical in the middle is prose.
TITLE_TICKET_SUFFIX_RE = re.compile(r"\(#\d+\)\s*\Z")


def lint_pr_title(title: str, body: str = "", *, require_ticket: bool = True) -> list[str]:
    """Return rule violations for a pull-request title (empty = clean).

    Rule 1 is the commit rule (``lint_subject``). Rule 2 for a pull request:
    the ticket is named either by a ``(#N)`` suffix of the title or by
    ``Refs #N`` / ``Fixes #N`` in the title or the description (``body``).
    ``require_ticket=False`` is the dependency-pull-request exception, the
    same one ``lint_commit`` honours.
    """
    problems = lint_subject(title)
    if require_ticket and not (
        TITLE_TICKET_SUFFIX_RE.search(title.strip()) or TICKET_RE.search(f"{title}\n{body}")
    ):
        problems.append(
            "no ticket reference — end the pull request title with `(#N)` or "
            "put `Refs #N` / `Fixes #N` in the description"
        )
    return problems


def parse_log(raw: str) -> list[Commit]:
    """Parse ``git log`` output produced using the field/record separators.

    Fail closed on framing corruption (review round 1, finding 3): git
    accepts the ``\\x1f``/``\\x1e`` control bytes in commit messages, and one
    inside a message breaks the record framing. Every record must carry
    exactly the two ``\\x1f`` separators of the ``%H%x1f%s%x1f%B`` format —
    fewer used to escape as an uncaught ValueError (traceback, exit 1) and
    more silently truncated the subject that gets linted. Any other shape is
    refused with the documented exit code 2 and a clear message.
    """
    commits: list[Commit] = []
    for record in raw.split("\x1e"):
        record = record.lstrip("\n")
        if not record.strip():
            continue
        fields = record.split("\x1f")
        if len(fields) != 3:
            print(
                "commit_lint: unparseable git log record — a commit message "
                "contains the \\x1f/\\x1e control bytes used as separators; "
                "refusing to lint it",
                file=sys.stderr,
            )
            raise SystemExit(2)
        sha, subject, message = fields
        commits.append(Commit(sha, subject, message))
    return commits


def remote_branch_sha(name: str, repo: str | os.PathLike[str] = ".") -> str:
    """Return the commit of the remote-tracking branch ``name`` (``origin/main``).

    Only ``refs/remotes/`` is searched. Git itself prefers a tag of the same
    name, and CI fetches every tag, so a pushed tag ``origin/main`` could
    otherwise exempt any commit (#815). ``git show-ref --verify`` takes the
    exact ref; ``git rev-parse`` alone would also find a tag named
    ``refs/remotes/origin/main`` (#1004). Raises ``ValueError`` if the branch
    does not exist.
    """
    ref = f"refs/remotes/{name}"
    found = subprocess.run(
        ["git", "show-ref", "--verify", "--hash", ref],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if found.returncode == 0:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{found.stdout.strip()}^{{commit}}"],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    remote, _, branch = name.partition("/")
    if not remote or not branch:
        remote, branch = "origin", "main"
    # An explicit destination also creates the ref in a single-branch clone.
    fetch = shlex.join(["git", "fetch", remote, f"{branch}:refs/remotes/{remote}/{branch}"])
    raise ValueError(
        f"--ignore-reachable: there is no remote-tracking branch {name!r} here "
        f"- fetch it first (for example `{fetch}`)"
    )


def git_log(range_spec: str, ignore_sha: str | None = None) -> list[Commit]:
    """Return the non-merge commits of ``range_spec``, newest first.

    Commits reachable from ``ignore_sha`` are left out.
    """
    exclude = ["--not", ignore_sha] if ignore_sha else []
    proc = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H%x1f%s%x1f%B%x1e", range_spec, *exclude],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(
            f"commit_lint: git log failed for range {range_spec!r}:\n{proc.stderr.strip()}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return parse_log(proc.stdout)


def shas_by_author(range_spec: str, author: str) -> set[str]:
    """Return the commits in ``range_spec`` whose author name is ``author``."""
    proc = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H%x09%an", range_spec],
        capture_output=True,
        text=True,
        check=True,  # git_log has already accepted the same range
    )
    rows = (line.split("\t", 1) for line in proc.stdout.splitlines())
    return {sha for sha, name in rows if name == author}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Lint PR title and commit messages for commit discipline."
    )
    parser.add_argument(
        "--range",
        dest="range_spec",
        metavar="BASE..HEAD",
        help="git range whose commits to lint (merge commits skipped)",
    )
    parser.add_argument(
        "--pr-title",
        help="PR title to lint (default: the PR_TITLE environment variable)",
    )
    parser.add_argument(
        "--tickets",
        choices=("required", "optional"),
        default="required",
        help="'optional' skips the ticket rule for --range commits (the "
        "dependency-PR exception, CONTRIBUTING.md 'Dependency updates'); "
        "the subject rule always applies (default: required)",
    )
    parser.add_argument(
        "--ticketless-author",
        metavar="NAME",
        help="skip the ticket rule for --range commits by this author: the "
        "merge-result check, where the pull request author is not known "
        "(#165)",
    )
    parser.add_argument(
        "--ignore-reachable",
        metavar="REMOTE/BRANCH",
        help="skip --range commits that are already on this remote-tracking "
        "branch, e.g. origin/main (#815); it is an error if it does not exist",
    )
    args = parser.parse_args(argv)

    raw_title = args.pr_title if args.pr_title is not None else os.environ.get("PR_TITLE")
    title = raw_title.strip() if raw_title and raw_title.strip() else None
    if title is None and not args.range_spec:
        parser.error("nothing to lint: pass --range BASE..HEAD and/or --pr-title (or set PR_TITLE)")

    violations: list[str] = []
    if title is not None:
        violations.extend(f"PR title: {p}" for p in lint_subject(title))
    if args.range_spec:
        ignore_sha = None
        if args.ignore_reachable is not None:
            try:
                ignore_sha = remote_branch_sha(args.ignore_reachable)
            except ValueError as exc:
                parser.error(str(exc))
        commits = git_log(args.range_spec, ignore_sha)
        exempt: set[str] = set()
        if args.ticketless_author:
            exempt = shas_by_author(args.range_spec, args.ticketless_author)
        for commit in commits:
            violations.extend(
                f"commit {commit.sha[:7]}: {p}"
                for p in lint_commit(
                    commit.subject,
                    commit.message,
                    require_ticket=args.tickets == "required" and commit.sha not in exempt,
                )
            )

    if violations:
        for violation in violations:
            print(f"- {violation}")
        print(_REMEDIATION)
        return 1
    print("commit_lint: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
