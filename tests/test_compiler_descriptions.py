"""Only real descriptions reach the page header and index.md (#488)."""

from __future__ import annotations

import json

import pytest

from openkb.agent.compiler import _clean_description, _page_fields, _write_concept


@pytest.mark.parametrize(
    "answer",
    [
        "No change from previous output.",
        "unchanged",
        "(none)",
        "N/A",
        " ",
        None,
        ["a"],
        {"a": 1},
        7,
    ],
)
def test_other_answers_are_dropped(answer):
    assert _clean_description(answer) == ""


@pytest.mark.parametrize(
    "text",
    ["No changes to the tax rate in 2026.", "How None works in Python", "Опис документа"],
)
def test_real_descriptions_are_kept(text):
    assert _clean_description(text) == text


def test_a_description_is_one_line():
    assert _clean_description(" First part\n second part ") == "First part second part"


def test_an_update_keeps_the_old_description(tmp_path):
    _write_concept(tmp_path, "gist", "# Old", "summaries/a.md", False, brief="A short memory.")
    answer = json.dumps({"description": "unchanged", "content": "# New"})
    brief, content, _ = _page_fields(answer)
    _write_concept(tmp_path, "gist", content, "summaries/b.md", True, brief=brief)
    page = (tmp_path / "concepts/gist.md").read_text(encoding="utf-8")
    assert "A short memory." in page
    assert "# New" in page
