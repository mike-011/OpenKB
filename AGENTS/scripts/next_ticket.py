"""Name the ticket that comes next, in the one order for all agents (#1177).

    python3 AGENTS/scripts/next_ticket.py                  the first ticket, as a JSON line
    python3 AGENTS/scripts/next_ticket.py --top 3          the first three
    python3 AGENTS/scripts/next_ticket.py --all            the whole queue, one line each
    python3 AGENTS/scripts/next_ticket.py --waiting        what waits for a person, and why

The order and the meaning of ``action`` are in ``AGENTS/rules/tickets.md``. Two settings
differ between agents: ``--for`` names the accounts whose tickets come first (without it the
account that is signed in), ``--max`` is the highest difficulty the agent takes.
``--skip FILE`` leaves tickets out, a number and the reason on each line ("# " starts a
comment); "after #12" ends by itself when pull request #12 is no longer open.

Changes nothing on GitHub; it fetches the branches of the clone.
Exit code: 0 there is a ticket, 3 nothing to do, 1 an error.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import board
import work
from verdict_label import REVIEWERS

DIFFICULTY = ["Extreme", "Hard", "Medium", "Easy", "Trivial"]
PRIORITY = ["Blocker", "Critical", "High", "Normal", "Low"]
STATUS = ["In review", "Ready", "Backlog"]
LAST = "On hold"  # only when no other ticket is left
MATERIAL = "## Material for the decision"


def _place(names: list[str], value: str | None) -> int:
    return names.index(value) if value in names else len(names)


def _login(entry: dict) -> str | None:
    return (entry["author"] or {}).get("login")


def action(ticket: dict, pulls: list[dict], account: str) -> tuple[str, str]:
    """What to do and the detail. An empty first part: a person has to act."""
    for pull in pulls:
        label, current = work.verdict(pull)
        name, own = f"pull request #{pull['number']}", _login(pull) == account
        if own and current and label == work.CHANGES:
            return "fix", name
        if not current and not pull["isDraft"]:  # a draft is not handed in yet
            by = ", own work: not by the session that wrote it" if own else f" of {_login(pull)}"
            return "review", name + by
    if pulls:
        return "", "waits for a merge or the author: " + ", ".join(
            f"#{pull['number']}" for pull in pulls
        )
    notes = ticket["comments"]["nodes"]
    last = max(
        (
            i
            for i, note in enumerate(notes)
            # Anybody may write a comment; only these accounts can set a ticket aside.
            if _login(note) in {*REVIEWERS, board.OWNER, account}
            and note["body"].lstrip().startswith(MATERIAL)
        ),
        default=-1,
    )
    if last >= 0 and {_login(note) for note in notes[last:]} == {_login(notes[last])}:
        return "", "the material is there, waits for a decision"
    return "work", "read the ticket: do it, or prepare the material for a decision"


def _skipped(reason: str | None, open_pulls: set[int]) -> str | None:
    """The reason to leave a ticket out, unless it names pull requests that are all gone."""
    if reason and re.match(r"(?:after|waits for) #\d", reason):
        if not {int(number) for number in re.findall(r"#(\d+)", reason)} & open_pulls:
            return None
    return reason


def queue(
    tickets: list[dict],
    pulls: list[dict],
    *,
    account: str,
    first: list[str],
    highest: str = DIFFICULTY[0],
    skip: dict[int, str] | None = None,
) -> list[dict]:
    rows = []
    open_pulls = {pull["number"] for pull in pulls}
    for ticket in tickets:
        number = ticket["number"]
        fields = {
            value["field"]["name"]: value["name"]
            for item in ticket["projectItems"]["nodes"]
            if item["project"]["number"] == board.PROJECT  # a ticket can be on other boards too
            for value in item["fieldValues"]["nodes"]
            if value.get("name")
        }
        levels = [value.get("name") for value in ticket["issueFieldValues"]["nodes"]]
        difficulty = next((level for level in levels if level in DIFFICULTY), None)
        status, priority = fields.get("Status"), fields.get("Priority")
        people = [person["login"] for person in ticket["assignees"]["nodes"]]
        # The own person, then the others, then tickets of nobody.
        person = min((_place(first, login) for login in people), default=len(first) + 1)
        own = [pull for pull in pulls if number in work.tickets_of(pull)]
        todo, detail = action(ticket, own, account)
        if status and status not in (*STATUS, LAST) and todo not in ("review", "fix"):
            continue  # somebody works on it; a card is often moved late, so a verdict counts
        if reason := _skipped((skip or {}).get(number), open_pulls):
            todo, detail = "", reason
        elif DIFFICULTY.index(highest) > _place(DIFFICULTY, difficulty):
            todo, detail = "", f"{difficulty} is above the limit {highest}"
        elif todo == "work" and status == "In review":
            todo, detail = "", "In review without an open pull request: is it merged?"
        elif not (status and priority and difficulty):
            detail += "; fields of the card are missing, fill them first"
        rows.append(
            {
                "key": (
                    status == LAST,
                    _place(DIFFICULTY, difficulty),
                    _place(PRIORITY, priority),
                    person,
                    _place(STATUS, status),
                    number,
                ),
                "ticket": number,
                "action": todo,
                "detail": detail,
                "difficulty": difficulty,
                "priority": priority,
                "assignees": people,
                "status": status,
                "title": ticket["title"],
            }
        )
    return sorted(rows, key=lambda row: row["key"])


def read_skip(path: Path | None) -> dict[int, str]:
    if path is None:
        return {}
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("# "):  # a comment; "#12" is a ticket
            continue
        entry = re.fullmatch(r"#?(\d+)(?:[:\s]\s*(.*))?", line.strip())
        if entry is None:
            raise SystemExit(f"{path}: a line starts with the number of a ticket, not {line!r}")
        found[int(entry[1])] = entry[2] or "left out"
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Name the ticket that comes next.")
    parser.add_argument("--top", type=int, default=1, metavar="N")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--waiting", action="store_true")
    parser.add_argument("--for", dest="first", metavar="LOGIN[,LOGIN]")
    parser.add_argument("--max", dest="highest", choices=DIFFICULTY, default=DIFFICULTY[0])
    parser.add_argument("--skip", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    skip = read_skip(args.skip)
    account = board.me()
    first = args.first.split(",") if args.first else [account]
    rows = queue(*work.fetch(), account=account, first=first, highest=args.highest, skip=skip)
    rows = [row for row in rows if bool(row["action"]) != args.waiting]
    if args.all or args.waiting:
        for row in rows:
            print(
                f"#{row['ticket']:<5} {row['difficulty'] or '-':7} {row['priority'] or '-':8} "
                f"{row['status'] or '-':9} {row['action'] or 'wait':6} {row['detail']}"
                f" | {row['title']}"
            )
    else:
        for row in rows[: args.top]:
            print(json.dumps({k: v for k, v in row.items() if k != "key"}, ensure_ascii=False))
    return 0 if rows else 3


if __name__ == "__main__":
    raise SystemExit(main())
