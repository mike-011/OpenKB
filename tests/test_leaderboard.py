"""Every score of the leaderboard agrees with the stored results (#773, #806)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from benchmarks import model_suite as ms
from benchmarks.recount import main, recount

DOCS = Path(__file__).resolve().parent.parent / "docs" / "local-llm"
STORED = sorted(
    p for p in DOCS.rglob("results.json") if "groups" in json.loads(p.read_text("utf-8"))
)
COLUMNS = {"tools": 3, "pipeline": 4, "context_recall": 5}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _shown(row: dict) -> str:
    return f"{row['now']}\\*" if row["kept"] else str(row["now"])


def _hallucination(results: dict) -> str:
    canary = results["groups"].get("canary")
    if canary is None:  # the run was made before the canaries
        return "—"
    return "{score}/{total}".format(**canary["hallucination"])


@pytest.mark.parametrize("path", STORED, ids=lambda p: p.parent.name)
def test_every_column_shows_the_recounted_score(path):
    results = _load(path)
    counted = recount(results)
    assert set(counted) == set(COLUMNS)
    readme = (DOCS / "README.md").read_text(encoding="utf-8")
    link = f"{path.parent.relative_to(DOCS).as_posix()}/report.md"
    row = re.search(rf"^\|.*\({re.escape(link)}\) \|$", readme, re.M)
    assert row, link
    cells = [cell.strip() for cell in row.group(0).split("|")]
    assert {g: cells[i] for g, i in COLUMNS.items()} == {g: _shown(r) for g, r in counted.items()}
    assert cells[6] == _hallucination(results)
    # The summary list above the table gives the same three numbers.
    name = "ministral" if cells[1].startswith("ministral") else cells[1]
    line = re.search(rf"^- \S+ {re.escape(name)} .*$", readme, re.M)
    assert line, name
    numbers = [f"{r['now']}/{r['total']}" + ("\\*" if r["kept"] else "") for r in counted.values()]
    assert " · ".join(numbers) in line.group(0)
    # The report shows the old number: it must name the new one as well.
    report = (path.parent / "report.md").read_text(encoding="utf-8")
    for group, counts in counted.items():
        if counts["now"] != counts["stored"] or counts["kept"]:
            assert f"> Recounted: {counts['now']}/{counts['total']} (" in report, group


def _results(group: str, **row) -> dict:
    items = {"tools": "scenarios", "pipeline": "queries", "context_recall": "facts"}[group]
    return {"groups": {group: {items: [row], "score": 1, "total": 1}}}


def _asked(text: str, *, unanswerable: bool, passed: bool = True) -> dict:
    question = next(q for q in ms.PIPELINE_QUESTIONS if bool(q.get("unanswerable")) is unanswerable)
    row = {"q": question["q"], "lang": question["lang"], "answer_excerpt": text}
    row |= {"grounded": passed, "correct": passed, "pass": passed}
    return recount(_results("pipeline", **row))["pipeline"]


def test_a_stored_error_or_empty_answer_is_not_counted():
    for text in ("[ERROR] Query failed: Max turns (50) exceeded", ""):
        for unanswerable in (True, False):
            counted = _asked(text, unanswerable=unanswerable)
            assert (counted["now"], counted["kept"]) == (0, [])


def test_a_cut_answer_that_decides_nothing_keeps_its_verdict_and_is_listed():
    for unanswerable in (True, False):
        for passed in (True, False):
            counted = _asked("word " * 120, unanswerable=unanswerable, passed=passed)
            undecided = unanswerable or passed
            assert (counted["now"], len(counted["kept"])) == (int(passed), int(undecided))


def test_a_whole_answer_is_judged_by_the_present_rule():
    assert _asked("There is no information about it.", unanswerable=True)["now"] == 1
    assert _asked("It is written down somewhere.", unanswerable=True)["now"] == 0
    assert _asked("It is written down somewhere.", unanswerable=False)["now"] == 0


def test_one_failed_pass_of_a_repeated_item_fails_it():
    page, copy = "wiki/summaries/a.md", "wiki/sources/a.md"
    runs = [{"found_in": [page]}, {"found_in": [copy]}]
    row = recount(_results("context_recall", id="a", retained=True, runs=runs))["context_recall"]
    assert (row["now"], row["lost"]) == (0, ["a"])


def test_the_recount_prints_old_and_new_numbers(capsys):
    main([str(DOCS)])
    out = capsys.readouterr().out
    assert "| gemma4-12b-ctx32768 | tools | 13/14 | 12/14 | -t10-parallel | 0 |" in out
    assert len(out.splitlines()) == 2 + 3 * len(STORED)
