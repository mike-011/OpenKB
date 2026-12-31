"""Requests to GitHub and to the project board, shared by the scripts next to this file (#1177).

Everything goes through the ``gh`` program, which takes the token from ``GH_TOKEN`` or from
its own sign-in. The ids of the board are looked up by name, so none is written down here.
"""

from __future__ import annotations

import functools
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OWNER, NAME, PROJECT = "mike-011", "OpenKB", 6
REPOSITORY = f"{OWNER}/{NAME}"

_FIELDS = """query($owner:String!,$name:String!,$project:Int!){
repository(owner:$owner,name:$name){issueFields(first:20){nodes{
 ... on IssueFieldSingleSelect{id name options{id name}}}}}
user(login:$owner){projectV2(number:$project){id fields(first:50){nodes{
 ... on ProjectV2Field{id name}
 ... on ProjectV2SingleSelectField{id name options{id name}}}}}}}"""


def gh(*args: str) -> str:
    """The answer of ``gh``, or the end of the script with one line that says why."""
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"gh {' '.join(args[:2])} failed: {done.stderr.strip()[:400]}")
    return done.stdout.strip()


def graphql(query: str, **variables: str | int | None) -> dict:
    # "Difficulty" is an issue field, which GitHub still calls a preview.
    args = ["api", "graphql", "-H", "GraphQL-Features: issue_fields", "-f", f"query={query}"]
    for name, value in variables.items():
        if value is not None:
            args += ["-F" if isinstance(value, int) else "-f", f"{name}={value}"]
    return json.loads(gh(*args))["data"]


def me() -> str:
    """The account that is signed in."""
    return gh("api", "user", "-q", ".login")


@functools.cache
def fields() -> tuple[str, dict[str, dict]]:
    """The id of the board, and its fields by name: ``id`` and ``options`` (name to id)."""
    data = graphql(_FIELDS, owner=OWNER, name=NAME, project=PROJECT)
    board = data["user"]["projectV2"]
    if board is None:
        raise SystemExit("the token cannot read the project board (it needs the scope `project`)")
    # The issue fields come last: the board has an empty "Difficulty" of its own.
    nodes = board["fields"]["nodes"] + data["repository"]["issueFields"]["nodes"]
    return board["id"], {
        node["name"]: {
            "id": node["id"],
            "options": {option["name"]: option["id"] for option in node.get("options", ())},
        }
        for node in nodes
        if node.get("name")
    }


def option(field: str, name: str) -> str:
    """The id of an option such as ``In review`` of the field ``Status``."""
    options = fields()[1][field]["options"]
    if name not in options:
        raise SystemExit(f"{field} has no option {name!r}, only: {', '.join(options)}")
    return options[name]


def url(kind: str, number: int) -> str:
    """The address of ``issues`` or ``pull`` *number*."""
    return f"https://github.com/{REPOSITORY}/{kind}/{number}"


def card(address: str) -> str:
    """The id of the card for a ticket or a pull request, which is made when there is none."""
    added = gh(
        *("project", "item-add", str(PROJECT), "--owner", OWNER),
        *("--url", address, "--format", "json"),
    )
    return json.loads(added)["id"]


def set_status(item: str, status: str) -> None:
    gh(
        *("project", "item-edit", "--id", item, "--project-id", fields()[0]),
        *("--field-id", fields()[1]["Status"]["id"]),
        *("--single-select-option-id", option("Status", status)),
    )
