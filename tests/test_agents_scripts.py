"""The scripts in ``AGENTS/scripts`` for tickets, the board and the hand-in (#1177)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT / "AGENTS" / "scripts"))

import board  # noqa: E402
import card  # noqa: E402
import done_cards  # noqa: E402
import hand_in  # noqa: E402
import merge_list  # noqa: E402
import next_ticket  # noqa: E402
import open_ticket  # noqa: E402
import work  # noqa: E402

ME, OTHER = "paskoaleks1986-prog", "paleroyal33-cmd"
HEAD, OLD = "a1" * 20, "b2" * 20


def _names(field, *names):
    return field, {"id": f"id-{field}", "options": {name: f"o-{name}" for name in names}}


FIELDS = dict(
    [
        _names("Status", "Backlog", "Ready", "In progress", "In review", "Done"),
        _names("Difficulty", *next_ticket.DIFFICULTY),
        _names("Priority", *next_ticket.PRIORITY),
        _names("Size", "S", "M"),
        _names("Estimate"),
        _names("Cost"),
    ]
)


@pytest.fixture(autouse=True)
def no_github(monkeypatch):
    """No test reaches GitHub or the repository; the calls are collected."""
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("project", "item-add"):
            return json.dumps({"id": "card-of-" + args[args.index("--url") + 1].split("/")[-1]})
        if args[:2] in (("pr", "create"), ("issue", "create")):
            return board.url("pull", 77)
        return "[]"

    monkeypatch.setattr(board, "gh", gh)
    monkeypatch.setattr(board, "me", lambda: ME)
    monkeypatch.setattr(board, "fields", lambda: ("the-board", FIELDS))
    monkeypatch.setattr(board, "graphql", lambda *a, **k: pytest.fail("not expected"))
    monkeypatch.setattr(work, "git", lambda *a: subprocess.CompletedProcess(a, 1, "", ""))
    return calls


def _note(body, login=ME, day=20, **more):
    return {
        "author": {"login": login},
        "body": body,
        "createdAt": f"2026-12-{day}T00:00:00Z",
        **more,
    }


def _pull(number=5, login=ME, *, comments=(), reviews=(), branch="fix/x", **more):
    commit = {"statusCheckRollup": {"state": "SUCCESS"}}
    return {
        "number": number,
        "title": f"pull {number}",
        "body": "Fixes #1",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "headRefName": branch,
        "headRefOid": HEAD,
        "author": {"login": login},
        "commits": {"nodes": [{"commit": commit}]},
        "comments": {"nodes": list(comments)},
        "reviews": {"nodes": list(reviews)},
        **more,
    }


def _review(verdict, commit=HEAD, text="", **more):
    body = f"## Review: {verdict}\n{text}"
    return _note(body, state="COMMENTED", commit={"oid": commit}, **more)


def _ticket(
    number,
    difficulty="Easy",
    priority="Normal",
    status="Ready",
    people=(ME,),
    comments=(),
):
    values = [("Status", status), ("Priority", priority)]
    return {
        "number": number,
        "title": f"ticket {number}",
        "assignees": {"nodes": [{"login": login} for login in people]},
        "issueFieldValues": {"nodes": [{}, {"name": difficulty}] if difficulty else []},
        "comments": {"nodes": list(comments)},
        "projectItems": {
            "nodes": [
                {
                    "project": {"number": board.PROJECT},
                    "fieldValues": {
                        "nodes": [{}, *({"name": v, "field": {"name": f}} for f, v in values if v)]
                    },
                }
            ]
        },
    }


def _queue(tickets, pulls=(), **more):
    return next_ticket.queue(tickets, list(pulls), **{"account": ME, "first": [ME], **more})


def _numbers(rows):
    return [row["ticket"] for row in rows]


# --- the order


def test_difficulty_goes_before_priority_person_and_status():
    rows = _queue(
        [
            _ticket(1, "Extreme", "Blocker", "On hold"),
            _ticket(2, "Easy", "Blocker", "In review"),
            _ticket(3, "Hard", "Low", "Backlog", people=()),
            _ticket(4, "Hard", "Low", "Ready", people=(OTHER,)),
            _ticket(5, "Hard", "Low", "Backlog"),
            _ticket(6, "Hard", "Low", "Ready"),
            _ticket(7, "Hard", "High", "Backlog", people=()),
        ]
    )
    assert _numbers(rows) == [7, 6, 5, 4, 3, 2, 1]


def test_tickets_of_the_named_accounts_come_first():
    tickets = [_ticket(1), _ticket(2, people=("mike-011",)), _ticket(3, people=(OTHER,))]
    assert _numbers(_queue(tickets, first=[OTHER, "mike-011"])) == [3, 2, 1]


def test_a_ticket_above_the_limit_waits():
    tickets = [_ticket(1, "Hard"), _ticket(2, "Medium"), _ticket(3, None)]
    rows = {row["ticket"]: row for row in _queue(tickets, highest="Medium")}
    assert [rows[n]["action"] for n in (1, 2, 3)] == ["", "work", "work"]
    assert "fill them first" in rows[3]["detail"]


def test_a_ticket_in_progress_is_left_to_the_one_who_works_on_it():
    assert _queue([_ticket(1, status="In progress"), _ticket(2, status="Done")]) == []


@pytest.mark.parametrize(
    ("reason", "action"),
    [("the owner decides", ""), ("after #5", ""), ("after #6", "work"), ("waits for #6, #5", "")],
)
def test_a_reason_to_leave_a_ticket_out(reason, action):
    rows = _queue([_ticket(1)], [_pull(5, body="", branch="fix/x")], skip={1: reason})
    assert rows[0]["action"] == action


def test_the_file_with_reasons(tmp_path):
    file = tmp_path / "skip"
    file.write_text("# mine\n# 11 off\n12 after #5\n\n13\n#14 x\n15: later\n")
    reasons = {12: "after #5", 13: "left out", 14: "x", 15: "later"}
    assert next_ticket.read_skip(file) == reasons
    file.write_text("the owner decides 12\n")
    with pytest.raises(SystemExit, match="starts with the number"):
        next_ticket.read_skip(file)


def test_material_waits_until_somebody_answers():
    material = _note("## Material for the decision\n…")
    waiting = _queue([_ticket(1, comments=[material, _note("one more fact")])])
    answered = _queue([_ticket(1, comments=[material, _note("option A", OTHER)])])
    assert (waiting[0]["action"], answered[0]["action"]) == ("", "work")


def test_a_ticket_whose_pull_request_is_gone_waits():
    assert _queue([_ticket(1, status="In review")])[0]["action"] == ""


def test_a_card_on_another_board_does_not_count():
    ticket = _ticket(1, status="Ready")
    other = _ticket(1, status="Done")["projectItems"]["nodes"][0]
    ticket["projectItems"]["nodes"].append({**other, "project": {"number": board.PROJECT + 1}})
    assert _queue([ticket])[0]["status"] == "Ready"


def test_the_own_pull_request_to_repair_stays_in_the_queue():
    pull = _pull(reviews=[_review("needs changes")], isDraft=True)
    assert _queue([_ticket(1, status="In progress")], [pull])[0]["action"] == "fix"


def test_a_stranger_cannot_set_a_ticket_aside():
    note = _note(next_ticket.MATERIAL, login="stranger")
    assert _queue([_ticket(1, comments=[note])])[0]["action"] == "work"


def test_the_rules_name_the_order_of_the_script():
    text = (board.ROOT / "AGENTS/rules/tickets.md").read_text(encoding="utf-8")
    assert f"**Difficulty:** {', '.join(next_ticket.DIFFICULTY)}\n" in text
    assert f"**Priority:** {', '.join(next_ticket.PRIORITY)}\n" in text
    assert f"**Status:** {', '.join(next_ticket.STATUS)}\n" in text


def test_a_review_by_the_own_account_is_named():
    assert work.own_review(_pull(reviews=[_review("ready to merge")]))
    assert not work.own_review(_pull(login=OTHER, reviews=[_review("ready to merge")]))
    assert not work.own_review(_pull())


# --- pull requests and verdicts


@pytest.mark.parametrize(
    ("pull", "action"),
    [
        (_pull(), "review"),
        (_pull(login=OTHER), "review"),
        (_pull(login=OTHER, isDraft=True), ""),
        (_pull(isDraft=True), ""),
        (_pull(reviews=[_review("needs changes")]), "fix"),
        (_pull(login=OTHER, reviews=[_review("needs changes")]), ""),
        (_pull(reviews=[_review("needs changes", OLD)]), "review"),
        (_pull(reviews=[_review("ready to merge")]), ""),
    ],
)
def test_what_a_pull_request_needs(pull, action):
    assert _queue([_ticket(1, status="In review")], [pull])[0]["action"] == action


@pytest.mark.parametrize(
    ("notes", "answer"),
    [
        ({}, (None, False)),
        ({"reviews": [_review("ready to merge")]}, (work.READY, True)),
        # The text names the commit that was read; a push came before the verdict.
        ({"reviews": [_review("ready to merge", text=f"at {OLD}")]}, (work.READY, False)),
        ({"reviews": [_review("ready to merge", OLD, f"at {HEAD[:9]}")]}, (work.READY, True)),
        ({"reviews": [_review("ready to merge", text=f"at {OLD[:7]}")]}, (work.READY, False)),
        (
            {"reviews": [_review("ready to merge", text=f"Reviewed at `{OLD}`, now {HEAD}")]},
            (work.READY, False),
        ),
        # The number of a CI run is no commit.
        ({"reviews": [_review("ready to merge", text="run 12345678901")]}, (work.READY, True)),
        ({"comments": [_note(f"## Review: ready to merge\nat {HEAD}")]}, (work.READY, True)),
        # A comment without a commit: the author of a commit sets its date, so it proves nothing.
        ({"comments": [_note("## Review: ready to merge")]}, (work.READY, False)),
        ({"comments": [_note("## Review: ready to merge", "stranger")]}, (None, False)),
        (
            {"reviews": [_review("needs changes", day=21), _review("ready to merge", day=20)]},
            (work.CHANGES, True),
        ),
    ],
)
def test_the_latest_verdict_and_whether_it_still_counts(notes, answer):
    assert work.verdict(_pull(**notes)) == answer


def _run_git(repo, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def test_only_clean_merges_of_dev_keep_a_verdict(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(board, "ROOT", tmp_path)

    def commit(name):
        (tmp_path / name).write_text(name)
        _run_git(tmp_path, "add", ".")
        _run_git(tmp_path, "commit", "-q", "-m", name)
        return _run_git(tmp_path, "rev-parse", "HEAD")

    _run_git(tmp_path, "init", "-q", "-b", "dev")
    commit("first")
    _run_git(tmp_path, "checkout", "-q", "-b", "task")
    reviewed = commit("task")
    _run_git(tmp_path, "checkout", "-q", "dev")
    commit("news")
    _run_git(tmp_path, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _run_git(tmp_path, "checkout", "-q", "task")
    _run_git(tmp_path, "merge", "-q", "--no-edit", "dev")
    clean = _run_git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "task").write_text("changed inside of the merge")
    _run_git(tmp_path, "commit", "-q", "-a", "--amend", "--no-edit")
    dirty = _run_git(tmp_path, "rev-parse", "HEAD")
    later = commit("more")
    answers = [
        work.only_dev_added(head, {reviewed[:9]}) for head in (reviewed, clean, dirty, later)
    ]
    assert answers == [True, True, False, False]


@pytest.mark.parametrize(
    ("body", "branch", "tickets"),
    [
        ("Fixes #12\nCloses #13", "fix/x", {12, 13}),
        ("Refs #20 and #12", "fix/12-x", {12}),
        ("Refs #12", "docs/404-page", {12}),
        ("This does not fix #99.\nRefs #12", "fix/x", {12}),
        ("Fixed #12", "fix/x", {12}),
        ("Fixes: #12, #13", "fix/x", {12, 13}),
        ("Refs #20, #21", "fix/x", {20}),
        (None, "fix/x", set()),
    ],
)
def test_tickets_of_a_pull_request(body, branch, tickets):
    assert work.tickets_of({"body": body, "headRefName": branch}) == tickets


# --- the merge list


def test_what_is_missing_until_the_merge():
    ready = _pull(reviews=[_review("ready to merge")])
    assert merge_list.missing(ready) == []
    red = {"statusCheckRollup": {"state": "FAILURE"}}
    bad = {**ready, "isDraft": True, "mergeable": "CONFLICTING"}
    bad["commits"] = {"nodes": [{"commit": red}]}
    assert merge_list.missing(bad) == ["conflict", "checks: failure", "draft"]
    no_checks = {"nodes": [{"commit": {**red, "statusCheckRollup": None}}]}
    assert merge_list.missing({**ready, "commits": no_checks}) == ["checks: missing"]
    assert merge_list.missing(_pull(reviews=[_review("needs changes")])) == ["needs changes"]


def test_a_pull_request_comes_after_those_it_contains(monkeypatch):
    chain = {"c": "cba", "b": "ba", "a": "a"}
    monkeypatch.setattr(merge_list, "contains", lambda x, y: x is not y and y["t"] in chain[x["t"]])
    pulls = [{"number": 1, "t": "c"}, {"number": 2, "t": "b"}, {"number": 3, "t": "a"}]
    assert [(p["number"], below) for p, below in merge_list.in_order(pulls)] == [
        (3, []),
        (2, [3]),
        (1, [2, 3]),
    ]


# --- writing


def _known_card(monkeypatch, *, is_ticket=True, **values):
    sent = []
    known = {
        **{"id": "node", "item": "card", "url": "u", "title": "t"},
        **{"is_ticket": is_ticket, "values": values},
    }
    monkeypatch.setattr(card, "read", lambda number: known)
    monkeypatch.setattr(board, "graphql", lambda query, **ids: sent.append((query, ids)))
    return sent


def test_a_value_that_is_there_is_kept(monkeypatch):
    sent = _known_card(monkeypatch, Status="Backlog", Size="S", Estimate=30.0)
    wanted = {"Status": "Ready", "Difficulty": "Hard", "Size": "M", "Estimate": 45, "Cost": 1.5}
    assert card.fill(1, wanted) == (
        "#1: Status = Ready, Difficulty = Hard, Size kept S, Estimate kept 30.0, Cost = 1.5"
    )
    assert [ids["field"] for _, ids in sent] == ["id-Status", "id-Difficulty", "id-Cost"]
    assert "number:1.5}" in sent[-1][0]
    assert "Size = M" in card.fill(1, wanted, replace=True)


@pytest.mark.parametrize(
    "wanted", [{"Estimate": 20}, {"Estimate": 0}, {"Cost": 0}, {"Size": "XXL"}, {"Status": "Later"}]
)
def test_a_wrong_value_changes_nothing(wanted, monkeypatch):
    sent = _known_card(monkeypatch)
    with pytest.raises(SystemExit):
        card.fill(1, {"Priority": "High", **wanted})
    assert sent == []


@pytest.mark.parametrize("status", ["In progress", "Done"])
def test_a_ticket_is_taken_only_once(status, monkeypatch):
    sent = _known_card(monkeypatch, Status=status)
    with pytest.raises(SystemExit, match="ask for the next one"):
        card.fill(1, {"Status": "In progress"})
    assert sent == []


def test_a_pull_request_gets_no_cost(monkeypatch):
    sent = _known_card(monkeypatch, is_ticket=False)
    with pytest.raises(SystemExit, match="Cost belongs to the ticket"):
        card.fill(1, {"Size": "S", "Cost": 2})
    assert sent == []


def test_a_wrong_field_leaves_no_ticket_behind(no_github):
    options = "--difficulty Easy --size XXL --minutes 30 --priority Low --cost 2".split()
    with pytest.raises(SystemExit):
        open_ticket.main(["title", "body.md", ME, *options])
    assert no_github == []


def test_hand_in_opens_the_pull_request_and_moves_the_cards(no_github, tmp_path, capsys):
    text = tmp_path / "pr.md"
    text.write_text("Fixes #12")
    hand_in.main(["fix/x", "--title", "fix: x", "--body", str(text)])
    created = next(call for call in no_github if call[:2] == ("pr", "create"))
    assert "--draft" not in created and created[created.index("--base") + 1] == "dev"
    moved = [call[call.index("--id") + 1] for call in no_github if "item-edit" in call]
    assert moved == ["card-of-77", "card-of-12"]
    assert capsys.readouterr().out.endswith("In review: 77 12\n")


MINE = {"baseRefName": "dev", "isCrossRepository": False, "author": {"login": ME}}


def _open_pulls(monkeypatch, *listed):
    plain = board.gh
    monkeypatch.setattr(
        board, "gh", lambda *a: json.dumps(listed) if a[:2] == ("pr", "list") else plain(*a)
    )


@pytest.mark.parametrize(
    "strange",
    [{"isCrossRepository": True}, {"author": {"login": "stranger"}}, {"baseRefName": "main"}],
)
def test_hand_in_does_not_touch_another_pull_request(no_github, monkeypatch, tmp_path, strange):
    other = {"number": 6, "url": board.url("pull", 6), "isDraft": True, "body": "Fixes #9"}
    other |= {"headRefName": "fix/x", **MINE, **strange}
    _open_pulls(monkeypatch, other)
    with pytest.raises(SystemExit):
        hand_in.main(["fix/x"])
    assert no_github == []
    text = tmp_path / "pr.md"
    text.write_text("Fixes #12")
    hand_in.main(["fix/x", "--title", "fix: x", "--body", str(text)])
    assert ("pr", "create") in [call[:2] for call in no_github]
    assert not any(other["url"] in call for call in no_github)


def test_a_draft_leaves_the_cards_alone(no_github, tmp_path):
    text = tmp_path / "pr.md"
    text.write_text("Fixes #12")
    hand_in.main(["fix/x", "--draft", "--title", "fix: x", "--body", str(text)])
    assert "--draft" in no_github[-1]
    assert not any("project" in call for call in no_github)


def test_the_branch_alone_takes_a_draft_out_of_draft(no_github, monkeypatch):
    listed = {"number": 5, "url": board.url("pull", 5), "isDraft": True}
    listed |= {"body": "Refs #12", "headRefName": "fix/x", **MINE}
    _open_pulls(monkeypatch, listed)
    hand_in.main(["fix/x"])
    assert ("pr", "ready", listed["url"]) in no_github
    assert not any("--body-file" in call for call in no_github)


def test_done_cards_moves_only_with_apply(no_github, monkeypatch, capsys):
    def item(number, state, status):
        content = {"number": number, "title": "t", "state": state}
        return {"id": f"c{number}", "content": content, "status": status and {"name": status}}

    items = [
        item(1, "CLOSED", "Ready"),
        item(2, "MERGED", "In review"),
        item(3, "OPEN", "Ready"),
        item(4, "CLOSED", "Done"),
        item(5, "CLOSED", None),
        {"id": "draft", "content": None, "status": None},
    ]
    monkeypatch.setattr(done_cards, "cards", lambda: iter(items))
    done_cards.main([])
    assert no_github == [] and capsys.readouterr().out.endswith("2 cards to move\n")
    done_cards.main(["--apply"])
    assert [call[call.index("--id") + 1] for call in no_github] == ["c1", "c2"]


# --- the map


def test_agents_md_names_every_rule_and_script():
    text = (_REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    shared = {"board.py", "work.py", "merges.py"}
    files = [*(_REPO_ROOT / "AGENTS").rglob("*.md"), *(_REPO_ROOT / "AGENTS").rglob("*.py")]
    names = {p.relative_to(_REPO_ROOT).as_posix() for p in files if p.name not in shared}
    assert len(names) >= 9
    assert {name for name in names if name not in text} == set()


def test_links_in_the_rules_lead_somewhere():
    for page in (_REPO_ROOT / "AGENTS.md", *(_REPO_ROOT / "AGENTS").rglob("*.md")):
        for target, anchor in re.findall(r"\]\((?!http)([^)#]*)(#[^)]*)?\)", page.read_text()):
            file = (page.parent / target) if target else page
            assert file.exists(), f"{page.name}: {target}"
            if anchor:
                text = file.read_text(encoding="utf-8")
                titles = re.findall(r"^#+ (.*)$", text, re.M)
                made = {"#" + re.sub(r"[^\w -]", "", t.lower()).replace(" ", "-") for t in titles}
                made |= {f"#{name}" for name in re.findall(r'<a id="([^"]+)"', text)}
                assert anchor in made, f"{page.name}: {target}{anchor}"
