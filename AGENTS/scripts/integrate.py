"""Merge a batch of pull requests in a worktree and run the whole test suite there (#1177).

    python3 AGENTS/scripts/integrate.py 12 15 14              conflicts only, changes no file
    python3 AGENTS/scripts/integrate.py 12 15 14 --test       and run the tests on the result
    python3 AGENTS/scripts/integrate.py 12 --into main --tree ../batch

The pull requests are squashed one after another in the order given, as GitHub will do it.
This finds what the checks of each one cannot: two pull requests that are green alone and
break each other's tests. Run it before a batch is merged into a branch that does not ask for
up-to-date branches.

One with a conflict is left out and named. Two entries at the same place of ``CHANGELOG.md``
are joined and named: GitHub will still see a conflict there. ``--test`` runs the code of the
pull requests on this machine, so it takes none from a fork. It needs ``uv``.

Pushes nothing. Exit code: 0 all fit (and the tests pass), 1 not.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from pathlib import Path

import board
import merges

TREE = board.ROOT.parent / f"{board.ROOT.name}-integrate"
SUITE = "uv run --locked --extra dev --extra api pytest -q -n 4".split()  # as in ci.yml


def batch(numbers: list[int], pulls: dict[int, dict], target: str) -> tuple[str, bool]:
    """The commit with all that fit, and whether every one did."""
    top = merges.git("rev-parse", f"origin/{target}")
    landed, all_fit = merges.landed_on(target), True
    before = len(landed)
    for number in numbers:
        if number not in pulls:
            print(f"#{number} is no open pull request into {target}")
            all_fit = False
            continue
        head = pulls[number]["headRefOid"]
        paper = merges.Paper()
        ready, clash = paper.bring_up_to_date(head, landed, top)
        if clash == [merges.CHANGELOG]:
            print(f"#{number} {merges.CHANGELOG}: both entries stay, to be resolved on its branch")
            paper = merges.Paper(join=True)
            ready, clash = paper.bring_up_to_date(head, landed, top)
        if clash:
            print(f"#{number} CONFLICT, left out: {', '.join(clash)}")
            all_fit = False
            continue
        message = f"chore: pull request #{number}\n\nRefs #{number}"  # the suite checks it too
        top = paper.commit(f"{ready}^{{tree}}", message, top)
        lower = any(place >= before for place in merges.built_on(head, landed))
        landed.append((head, top))
        note = ", but it is built on an earlier one: update its branch after that merge"
        print(f"#{number} fits{note if lower else ''}")
    return top, all_fit


def check_out(commit: str, tree: Path) -> None:
    """Put *commit* into the worktree *tree*, which is made when it is missing."""
    if not tree.exists():
        merges.git("worktree", "add", "-q", "--detach", str(tree), commit)
        return
    listed = merges.git("worktree", "list", "--porcelain").splitlines()
    if f"worktree {tree.resolve()}" not in listed or tree.resolve() == board.ROOT:
        raise SystemExit(f"{tree} is not a second worktree of this repository")
    inside = ("-C", str(tree))
    if merges.git(*inside, "branch", "--show-current"):
        raise SystemExit(f"{tree} has a branch checked out, name another folder with --tree")
    if merges.git(*inside, "status", "--porcelain"):
        raise SystemExit(f"{tree} has changes")
    folder = Path(merges.git(*inside, "rev-parse", "--absolute-git-dir"))
    if any((folder / name).exists() for name in ("rebase-merge", "rebase-apply", "BISECT_LOG")):
        raise SystemExit(f"{tree} has a rebase or a bisect that is not finished")
    maker = merges.git(*inside, "log", "-1", "--format=%ce")
    if maker != merges.PAPER and not merges.git(*inside, "branch", "-r", "--contains", "HEAD"):
        raise SystemExit(f"{tree} has a commit that is on no branch, give it one first")
    merges.git(*inside, "checkout", "-q", "--detach", commit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Try a batch of pull requests together.")
    parser.add_argument("numbers", type=int, nargs="+", metavar="PR")
    parser.add_argument("--into", default="dev", metavar="BRANCH")
    parser.add_argument("--test", action="store_true", help="run the whole test suite")
    parser.add_argument("--tree", type=Path, help=f"the worktree for the result ({TREE})")
    args = parser.parse_args(argv)
    pulls = merges.open_pulls(args.into)
    foreign = [n for n in args.numbers if n in pulls and pulls[n]["isCrossRepository"]]
    if args.test and foreign:
        raise SystemExit(f"from a fork, read the code first: {', '.join(map(str, foreign))}")
    commit, good = batch(args.numbers, pulls, args.into)
    if merges.has(f"origin/{args.into}", commit):
        print("nothing to try")
        return 1
    if args.test or args.tree:
        tree = (args.tree or TREE).resolve()  # git and the tests start in different folders
        check_out(commit, tree)
        print(f"the result is in {tree}; `git worktree remove {tree}` when you are done")
    if args.test:
        print("$", *SUITE, flush=True)
        # The code of the pull requests gets no keys.
        names = [name for name in os.environ if not re.search("KEY|TOKEN|SECRET|PASSWORD", name)]
        clean = {name: os.environ[name] for name in names}
        good = not subprocess.run(SUITE, cwd=tree, env=clean).returncode and good
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
