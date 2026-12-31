"""Bring your own open pull requests up to date with the target branch (#1177).

    python3 AGENTS/scripts/update_branches.py 12 15            say what would happen
    python3 AGENTS/scripts/update_branches.py 12 15 --push     do it
    python3 AGENTS/scripts/update_branches.py --stacked        those built on a merged branch

The target branch is merged in, without a worktree. For a branch that was built on another one
which has landed since, a plain merge shows conflicts that are none; this knows the way around
(``merges.py``). A real conflict leaves the branch as it is.

Only pull requests of the account that is signed in, and only a normal push, never a forced
one. After a plain merge a verdict still counts. A stacked branch needs a new one, because the
script cannot prove that its merge is clean.
Exit code: 0, or 1 when a branch needs a person.
"""

from __future__ import annotations

import argparse
import json

import board
import merges
import work


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge the target branch into your branches.")
    parser.add_argument("numbers", type=int, nargs="*", metavar="PR")
    parser.add_argument("--stacked", action="store_true", help="all that need it after a merge")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--into", default="dev", metavar="BRANCH")
    args = parser.parse_args(argv)
    if bool(args.numbers) == args.stacked:
        parser.error("name pull requests, or --stacked")
    account = json.loads(board.gh("api", "user"))
    # The address of the account at GitHub: the one in the settings of the clone can be wrong.
    email = f"{account['id']}+{account['login']}@users.noreply.github.com"
    paper = merges.Paper(account["login"], email)
    pulls, landed = merges.open_pulls(args.into), merges.landed_on(args.into)
    top, failed = merges.git("rev-parse", f"origin/{args.into}"), False
    for number in args.numbers or pulls:
        pull = pulls.get(number)
        own = pull and pull["author"]["login"] == account["login"]
        shared = pull and (pull["isCrossRepository"] or pull["headRefName"] in ("dev", "main"))
        if not own or shared:
            if args.numbers:
                print(f"#{number} is no open pull request of {account['login']} into {args.into}")
                failed = True
            continue
        head, stacked = pull["headRefOid"], merges.built_on(pull["headRefOid"], landed)
        if args.stacked and not stacked:
            continue
        new, clash = paper.bring_up_to_date(head, landed, top)
        if clash:
            print(f"#{number} CONFLICT: {', '.join(clash)}")
            failed = True
        elif new == head:
            print(f"#{number} is up to date")
        elif not args.push:
            print(f"#{number} would get {args.into}, without a conflict")
        else:
            done = work.git("push", "-q", "origin", f"{new}:refs/heads/{pull['headRefName']}")
            failed = failed or bool(done.returncode)
            again = "; ask for a new review" if stacked else ""
            print(f"#{number} {done.stderr.strip()[-300:] or 'updated'}{again}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
