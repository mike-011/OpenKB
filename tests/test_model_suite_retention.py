"""The retention score counts only pages the model wrote (#773)."""

from __future__ import annotations

import pytest

from benchmarks import model_suite as ms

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
