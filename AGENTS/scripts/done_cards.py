"""List the cards that should be in Done, and move them with ``--apply`` (#1177).

    python3 AGENTS/scripts/done_cards.py [--apply]

These are cards of closed tickets and of merged or closed pull requests. The board moves
most of them by itself; this finds the rest. Cards without a status are left alone. It
closes no ticket: that is the work of ``scripts/close_fixed.py``.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator

import board

_QUERY = """query($owner:String!,$project:Int!,$after:String){
user(login:$owner){projectV2(number:$project){items(first:100,after:$after){
 pageInfo{hasNextPage endCursor} nodes{id
 status:fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}
 content{... on Issue{number title state} ... on PullRequest{number title state}}}}}}}"""


def cards() -> Iterator[dict]:
    after = None
    while True:
        data = board.graphql(_QUERY, owner=board.OWNER, project=board.PROJECT, after=after)
        page = data["user"]["projectV2"]["items"]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return
        after = page["pageInfo"]["endCursor"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find finished cards outside of Done.")
    parser.add_argument("--apply", action="store_true", help="move them")
    apply = parser.parse_args(argv).apply
    found = 0
    for item in cards():
        content, status = item["content"] or {}, (item["status"] or {}).get("name")
        if content.get("state") not in ("CLOSED", "MERGED") or status in (None, "Done"):
            continue
        found += 1
        if apply:
            board.set_status(item["id"], "Done")
        print(f"#{content['number']} {content['state'].lower()}, {status}: {content['title']}")
    print(f"{found} cards {'moved' if apply else 'to move'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
