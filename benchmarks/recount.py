"""Count the published scores again from stored runs, without a model (#773, #806).

    python -m benchmarks.recount docs/local-llm

Every column of the leaderboard is judged by the present rules, from what
``results.json`` holds:

- tools: the calls of every scenario are stored, so all of it can be counted;
- retention: the pages of every fact are stored, so all of it can be counted;
- pipeline: only the last 600 characters of an answer are stored. A question
  whose verdict cannot be told from them keeps the stored verdict and is
  reported under ``kept``. Nothing is guessed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from benchmarks import model_suite as suite
from benchmarks.cli_run import command_error
from benchmarks.refusal import asserts_value
from benchmarks.retention import is_model_page

EXCERPT = 600  # characters of an answer that model_suite stores
_SCENARIOS = {s["id"]: s for s in suite.SCENARIOS}
_QUESTIONS = {(q["lang"], q["q"]): q for q in suite.PIPELINE_QUESTIONS}


def _runs(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The passes of an item; a run made before #220 has one, on the item itself."""
    return row.get("runs") or [row]


def _tools(row: dict[str, Any], run: dict[str, Any]) -> bool | None:
    scenario = _SCENARIOS.get(row["id"])
    if scenario is None:
        return None
    turns = scenario.get("turns") or [{}]
    if len(turns) != len(run["turns"]) or any("error" in t for t in run["turns"]):
        return False
    return all(
        suite.judge_scenario({**scenario, **turn}, stored["form"], stored["calls"])["pass"]
        for turn, stored in zip(turns, run["turns"], strict=True)
    )


def _question(row: dict[str, Any], run: dict[str, Any]) -> bool | None:
    """Verdict on a stored answer; ``None`` when the stored part does not decide it."""
    text = run["answer_excerpt"]
    if run.get("error") or command_error(0, text, ""):
        return False
    question = _QUESTIONS.get((row["lang"], row["q"]))
    if question is None:
        return None
    # Masking an address after the cut makes a text up to 2 characters shorter.
    cut = len(text) + 2 * text.count(suite.PLACEHOLDER_HOST) >= EXCERPT
    if cut:
        text = text.partition(" ")[2]  # the first word may be the rest of a word
    if question.get("unanswerable"):
        if not cut:
            return suite.judge_unanswerable(0, text)["pass"]
        return False if asserts_value(text) else None
    cited = bool(suite.answer_cites(text, question["expect_pages"]))
    facts = [f for f in suite.FACTS if f["id"] in question["expect_facts"]]
    if cited and all(suite.fact_in_text(text, f["needles"]) for f in facts):
        return True
    # No page cited in the whole answer: the older check was softer, so its "no" holds.
    return None if cut and run["grounded"] else False


def _fact(row: dict[str, Any], run: dict[str, Any]) -> bool | None:
    return any(map(is_model_page, run["found_in"]))


# group -> list of its items, name of the stored verdict, judge, name of an item
_GROUPS = {
    "tools": ("scenarios", "pass", _tools, lambda r: r["id"]),
    "pipeline": ("queries", "pass", _question, lambda r: f"{r['lang']}: {r['q']}"),
    "context_recall": ("facts", "retained", _fact, lambda r: r["id"]),
}


def recount(results: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per stored group: ``stored`` and ``now`` (scores), ``total``, and the items
    that were ``lost``, ``gained`` or ``kept`` (not decidable, stored verdict used).
    """
    out: dict[str, dict[str, Any]] = {}
    for group, (items, field, judge, name) in _GROUPS.items():
        stored = results["groups"].get(group)
        if stored is None:
            continue
        row_out: dict[str, Any] = {"stored": stored["score"], "total": stored["total"], "now": 0}
        row_out |= {"lost": [], "gained": [], "kept": []}
        for row in stored[items]:
            verdicts = [judge(row, run) for run in _runs(row)]
            if False in verdicts:
                now = False
            elif None in verdicts:
                now = row[field]
                row_out["kept"].append(name(row))
            else:
                now = True
            row_out["now"] += now
            if now != row[field]:
                row_out["gained" if now else "lost"].append(name(row))
        out[group] = row_out
    return out


def main(argv: list[str] | None = None) -> None:
    folders = sys.argv[1:] if argv is None else argv
    print("| Run | Column | Stored | Recounted | Changed items | Not decidable |")
    print("|---|---|---|---|---|---|")
    for path in sorted(p for folder in folders for p in Path(folder).rglob("results.json")):
        results = json.loads(path.read_text(encoding="utf-8"))
        if "groups" not in results:
            continue
        for group, row in recount(results).items():
            changed = [f"-{n}" for n in row["lost"]] + [f"+{n}" for n in row["gained"]]
            print(
                f"| {results['label']} | {group} | {row['stored']}/{row['total']} "
                f"| {row['now']}/{row['total']} | {', '.join(changed) or '-'} "
                f"| {len(row['kept'])} |"
            )


if __name__ == "__main__":
    main()
