"""Show or fill the card of a ticket or a pull request on the project board (#1177).

    python3 AGENTS/scripts/card.py 1177                          show the fields
    python3 AGENTS/scripts/card.py 1177 --status "In progress"   take the ticket
    python3 AGENTS/scripts/card.py 1177 --difficulty Medium --size M --minutes 90 \\
        --priority Normal --cost 7                               fill the fields

A field that has a value is kept, except the status; ``--replace`` overwrites the others too.
A ticket that is In progress or Done already cannot be taken again without it.
"""

from __future__ import annotations

import argparse

import board

_VALUE = """{... on ProjectV2ItemFieldSingleSelectValue{name}
 ... on ProjectV2ItemFieldNumberValue{number}}"""
_CARD = f"""projectItems(first:10){{nodes{{id project{{number}}
 Status:fieldValueByName(name:"Status"){_VALUE} Priority:fieldValueByName(name:"Priority"){_VALUE}
 Size:fieldValueByName(name:"Size"){_VALUE} Estimate:fieldValueByName(name:"Estimate"){_VALUE}
 Cost:fieldValueByName(name:"Cost"){_VALUE}}}}}"""
_QUERY = f"""query($owner:String!,$name:String!,$number:Int!){{
repository(owner:$owner,name:$name){{it:issueOrPullRequest(number:$number){{__typename
 ... on Issue{{id title url {_CARD}
  issueFieldValues(first:10){{nodes{{... on IssueFieldSingleSelectValue{{name}}}}}}}}
 ... on PullRequest{{id title url {_CARD}}}}}}}}}"""
# The value stands in the query: `gh` cannot send a fraction as a number.
_SET = """mutation($project:ID!,$item:ID!,$field:ID!){updateProjectV2ItemFieldValue(input:{
projectId:$project,itemId:$item,fieldId:$field,value:{%s}}){clientMutationId}}"""
_SET_DIFFICULTY = """mutation($issue:ID!,$field:ID!,$value:ID!){setIssueFieldValue(input:{
issueId:$issue,issueFields:[{fieldId:$field,singleSelectOptionId:$value}]}){clientMutationId}}"""

NUMBERS = ("Estimate", "Cost")
TAKEN = ("In progress", "Done")
FIELDS = ("Status", "Difficulty", "Priority", "Size", *NUMBERS)


def read(number: int) -> dict:
    """``id``, ``item``, ``url``, ``title``, ``is_ticket`` and the ``values`` by field."""
    found = board.graphql(_QUERY, owner=board.OWNER, name=board.NAME, number=number)
    it = found["repository"]["it"]
    cards = [c for c in it["projectItems"]["nodes"] if c["project"]["number"] == board.PROJECT]
    values: dict[str, str | float] = {}
    for field in FIELDS:
        value = (cards[0].get(field) if cards else None) or {}
        value = value.get("name", value.get("number"))
        if value is not None:
            values[field] = value
    levels = board.fields()[1]["Difficulty"]["options"]
    for node in it.get("issueFieldValues", {}).get("nodes", ()):
        if node.get("name") in levels:
            values["Difficulty"] = node["name"]
    return {
        **{key: it[key] for key in ("id", "url", "title")},
        "item": cards[0]["id"] if cards else None,
        "is_ticket": it["__typename"] == "Issue",
        "values": values,
    }


def check(wanted: dict[str, str | float]) -> None:
    """Refuse a value that the board does not take."""
    if "Estimate" in wanted and (wanted["Estimate"] <= 0 or wanted["Estimate"] % 15):
        raise SystemExit("the estimate is a multiple of 15 minutes")
    if "Cost" in wanted and not wanted["Cost"] > 0:
        raise SystemExit("the cost is more than 0 USD")
    for field, value in wanted.items():
        if field not in NUMBERS:
            board.option(field, value)


def fill(number: int, wanted: dict[str, str | float], replace: bool = False) -> str:
    """Set the *wanted* fields and say what was set and what was kept."""
    check(wanted)
    ticket = read(number)
    for field in ("Cost", "Difficulty"):
        if field in wanted and not ticket["is_ticket"]:
            raise SystemExit(f"{field} belongs to the ticket, #{number} is a pull request")
    status = ticket["values"].get("Status")
    if wanted.get("Status") == "In progress" and status in TAKEN and not replace:
        raise SystemExit(f"#{number} is {status} already: ask for the next one")
    project, known = board.fields()
    item = ticket["item"] or board.card(ticket["url"])
    report = []
    for field, value in wanted.items():
        old = ticket["values"].get(field)
        if old is not None and not replace and field != "Status":
            report.append(f"{field} kept {old}")
            continue
        target = {"field": known[field]["id"]}
        if field == "Difficulty":
            chosen = board.option(field, value)
            board.graphql(_SET_DIFFICULTY, issue=ticket["id"], value=chosen, **target)
        else:
            if field in NUMBERS:
                chosen = f"number:{value}"
            else:
                chosen = f'singleSelectOptionId:"{board.option(field, value)}"'
            board.graphql(_SET % chosen, project=project, item=item, **target)
        report.append(f"{field} = {value}")
    return f"#{number}: " + ", ".join(report)


def add_field_options(parser: argparse.ArgumentParser, required: bool = False) -> None:
    parser.add_argument("--difficulty", required=required, help="Trivial to Extreme")
    parser.add_argument("--size", required=required, help="XS to XL")
    parser.add_argument("--minutes", type=int, required=required, help="a multiple of 15")
    parser.add_argument("--priority", required=required, help="Low to Blocker")
    parser.add_argument("--cost", type=float, required=required, help="USD, for a ticket")
    parser.add_argument("--status", default="Backlog" if required else None)


def wanted_fields(args: argparse.Namespace) -> dict[str, str | float]:
    given = {
        "Status": args.status,
        "Difficulty": args.difficulty,
        "Priority": args.priority,
        "Size": args.size,
        "Estimate": args.minutes,
        "Cost": args.cost,
    }
    return {field: value for field, value in given.items() if value is not None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show or fill the card of a ticket.")
    parser.add_argument("number", type=int)
    add_field_options(parser)
    parser.add_argument("--replace", action="store_true", help="overwrite values that are there")
    args = parser.parse_args(argv)
    if wanted := wanted_fields(args):
        print(fill(args.number, wanted, args.replace))
        return 0
    ticket = read(args.number)
    print(f"#{args.number} {ticket['title']}")
    for field in FIELDS:
        if ticket["is_ticket"] or field not in ("Cost", "Difficulty"):
            print(f"  {field}: {ticket['values'].get(field, '-')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
