"""Open a ticket with its assignee and all fields of its card (#1177).

    python3 AGENTS/scripts/open_ticket.py "fix(images): lost picture" body.md mike-011 \\
        --difficulty Easy --size S --minutes 30 --priority Normal --cost 4

``scripts/estimate.py`` counts the cost. The status is Backlog when no other is given.
"""

from __future__ import annotations

import argparse

import board
import card


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open a ticket with a complete card.")
    parser.add_argument("title")
    parser.add_argument("body", help="a file with the text")
    parser.add_argument("assignee")
    card.add_field_options(parser, required=True)
    args = parser.parse_args(argv)
    wanted = card.wanted_fields(args)
    card.check(wanted)  # a wrong value must not leave a ticket with half a card
    address = board.gh(
        *("issue", "create", "-R", board.REPOSITORY, "--title", args.title),
        *("--body-file", args.body, "--assignee", args.assignee),
    )
    print(address)
    print(card.fill(int(address.rpartition("/")[2]), wanted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
