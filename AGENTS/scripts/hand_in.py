"""Hand in a branch: its pull request into ``dev``, and the cards to In review (#1177).

    python3 AGENTS/scripts/hand_in.py fix/12-lost-picture --title "fix(images): …" --body pr.md
    python3 AGENTS/scripts/hand_in.py fix/12-lost-picture --draft --title … --body pr.md
    python3 AGENTS/scripts/hand_in.py fix/12-lost-picture

The first form opens the pull request, or gives an open one the new text. The second keeps
it a draft and leaves the cards alone, for example to let CI run. The third takes a draft
out of draft, and then it waits for a review. Nothing is merged and nothing is pushed.

Only a pull request of the signed-in account counts, from a branch of this repository into
``dev``: anybody may open one from a fork with the same branch name.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import board
import work


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hand in a pushed branch.")
    parser.add_argument("branch")
    parser.add_argument("--title")
    parser.add_argument("--body", type=Path, help="a file with the text")
    parser.add_argument("--draft", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.title) != bool(args.body):
        parser.error("--title and --body belong together")

    repo = ("-R", board.REPOSITORY)
    listed = board.gh(
        *("pr", "list", *repo, "--head", args.branch, "--state", "open"),
        *("--json", "number,url,isDraft,body,headRefName,baseRefName,isCrossRepository,author"),
        *("--limit", "100"),
    )
    account = board.me()
    found = [
        pull
        for pull in json.loads(listed)
        if pull["author"]["login"] == account
        and pull["baseRefName"] == "dev"
        and not pull["isCrossRepository"]
    ]
    texts = ("--title", args.title, "--body-file", str(args.body)) if args.title else ()
    if found:
        pull = found[0]
        board.gh("pr", "edit", pull["url"], *texts, "--add-assignee", board.OWNER)
        if pull["isDraft"] and not args.draft:
            board.gh("pr", "ready", pull["url"])
        address = pull["url"]
    elif texts:
        address = board.gh(
            *("pr", "create", *repo, "--base", "dev", "--head", args.branch, *texts),
            *("--assignee", board.OWNER, *(["--draft"] if args.draft else [])),
        )
        pull = {"headRefName": args.branch}
    else:
        parser.error(
            "no open pull request of yours into dev for this branch: --title and --body are needed"
        )
    if args.body:
        pull["body"] = args.body.read_text(encoding="utf-8")
    print(address)
    if args.draft:
        return 0
    tickets = sorted(work.tickets_of(pull))
    for page in (address, *(board.url("issues", number) for number in tickets)):
        board.set_status(board.card(page), "In review")
    print("In review:", address.rpartition("/")[2], *tickets)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
