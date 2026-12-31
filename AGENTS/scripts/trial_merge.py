"""Find the conflicts that a branch would bring to the other open pull requests (#1177).

    python3 AGENTS/scripts/trial_merge.py [BRANCH] [--into dev]

Without a branch it takes the commit that is checked out. It prints only new conflicts, not
those that the other pull request has with the target branch already. Changes nothing.
Exit code: 0 no new conflict, 1 there is one.
"""

from __future__ import annotations

import argparse

import merges


def conflicts(mine: str, pulls: dict[int, dict], target: str) -> dict[int, list[str]]:
    """The files in conflict by pull request; 0 is the target branch itself."""
    paper = merges.Paper()
    top = merges.git("rev-parse", f"origin/{target}")
    landed, clash = paper.squash(mine, top)
    if clash:
        return {0: clash}
    found = {}
    for number, pull in pulls.items():
        head = pull["headRefOid"]
        if head == mine or paper.merge(top, head, "alone")[1]:
            continue
        if merges.has(mine, head):  # built on that one, which goes in first
            lower = paper.squash(head, top)[0]
            clash = paper.bring_up_to_date(mine, [(head, lower)], lower)[1]
        else:
            clash = paper.bring_up_to_date(head, [(mine, landed)], landed)[1]
        if clash:
            found[number] = clash
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find new conflicts with open pull requests.")
    parser.add_argument("branch", nargs="?", default="HEAD")
    parser.add_argument("--into", default="dev", metavar="BRANCH")
    args = parser.parse_args(argv)
    pulls = merges.open_pulls(args.into)
    mine = merges.git("rev-parse", "--verify", f"{args.branch}^{{commit}}")
    name = merges.git("rev-parse", "--abbrev-ref", args.branch).removeprefix("origin/")
    pulls = {n: pull for n, pull in pulls.items() if pull["headRefName"] != name}
    found = conflicts(mine, pulls, args.into)
    for number, files in found.items():
        print(f"CONFLICT with {f'#{number}' if number else args.into}: {', '.join(files)}")
    if 0 not in found:
        print(f"{len(found)} new conflicts, {len(pulls)} open pull requests")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
