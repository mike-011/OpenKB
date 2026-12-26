"""The retention score counts only pages the model wrote (#773)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from benchmarks import model_suite as ms

DOCS = Path(__file__).resolve().parent.parent / "docs" / "local-llm"
STORED = sorted(
    p for p in DOCS.rglob("results.json") if "groups" in json.loads(p.read_text("utf-8"))
)
ADDED = f"Summary: Added: {len(ms.FIXTURES)}, Skipped: 0, Failed: 0, Deleted: 0"


def _recall(monkeypatch, folder: str | None) -> dict:
    """One pass with a stand-in for the CLI.

    It copies the input as ``openkb add`` does without the model. With *folder*,
    it also writes each document as a page into that folder of the wiki.
    """

    def fake_run_cli(args, cwd, env):
        if args[1] == "add":
            everything = "\n\n".join(ms.FIXTURES.values())
            for name, text in ms.FIXTURES.items():
                for target in ("sources", folder):
                    if target:
                        page = cwd / "wiki" / target / name
                        page.parent.mkdir(parents=True, exist_ok=True)
                        page.write_text(text, encoding="utf-8")
            for name in ("log.md", "index.md"):
                (cwd / "wiki" / name).write_text(everything, encoding="utf-8")
            return 0, ADDED, ""
        return 0, "", ""

    monkeypatch.setattr(ms, "_run_cli", fake_run_cli)
    once = ms._run_pipeline_once("http://localhost:9", "openai", "m", with_queries=False)
    return once["context_recall"]


def test_a_wiki_without_a_page_from_the_model_scores_zero(monkeypatch):
    recall = _recall(monkeypatch, None)
    assert (recall["score"], recall["total"]) == (0, len(ms.FACTS))
    assert all(row["found_in"] == [] for row in recall["facts"])


@pytest.mark.parametrize("folder", ["summaries", "concepts", "entities"])
def test_facts_on_pages_of_the_model_count(monkeypatch, folder):
    recall = _recall(monkeypatch, folder)
    assert recall["score"] == recall["total"]
    for row in recall["facts"]:
        assert row["found_in"] and all(n.startswith(f"wiki/{folder}/") for n in row["found_in"])


@pytest.mark.parametrize("folder", ["reports", "explorations"])
def test_other_folders_of_the_wiki_do_not_count(monkeypatch, folder):
    assert _recall(monkeypatch, folder)["score"] == 0


def _facts(*found_in: list[str]) -> dict:
    facts = [
        {"id": str(i), "src": "x.md", "retained": True, "found_in": f}
        for i, f in enumerate(found_in)
    ]
    return {"groups": {"context_recall": {"facts": facts, "score": len(facts)}}}


def test_a_stored_run_is_counted_again_from_its_lists():
    from benchmarks.retention import recount

    page, copy = "wiki/concepts/a.md", "wiki/sources/a.md"
    assert recount(_facts([copy, page], [copy], ["wiki/log.md"])) == (1, ["1", "2"])
    assert recount({"groups": {}}) is None
    repeated = {"id": "r", "src": "x.md", "retained": True}
    repeated["runs"] = [{"found_in": [page]}, {"found_in": [copy]}]
    assert recount({"groups": {"context_recall": {"facts": [repeated]}}}) == (0, ["r"])


@pytest.mark.parametrize("path", STORED, ids=lambda p: p.parent.name)
def test_the_leaderboard_shows_the_recounted_score(path):
    from benchmarks.retention import recount

    counted = recount(json.loads(path.read_text(encoding="utf-8")))
    assert counted is not None
    link = f"{path.parent.relative_to(DOCS).as_posix()}/report.md"
    table = (DOCS / "README.md").read_text(encoding="utf-8")
    row = re.search(rf"^\|.*\({re.escape(link)}\) \|$", table, re.M)
    assert row, link
    assert row.group(0).split("|")[5].strip() == str(counted[0])
    # The report of the run shows the old number: it must also name the new one.
    report = (path.parent / "report.md").read_text(encoding="utf-8")
    old = json.loads(path.read_text(encoding="utf-8"))["groups"]["context_recall"]["score"]
    assert old == counted[0] or f"recounted: {counted[0]}/10" in report.lower()


def test_the_recount_prints_old_and_new_numbers(capsys):
    from benchmarks.retention import main

    main([str(DOCS)])
    out = capsys.readouterr().out
    assert "| qwen3.5-9b-ctx32768 | 9/10 | 6/10 | disk-15, " in out
    assert len(out.splitlines()) == 2 + len(STORED)
