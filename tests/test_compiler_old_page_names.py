"""A page that was written as ``C.md`` for "C++" before #612 is still updated."""

from __future__ import annotations

import pytest

from openkb.agent.compiler import _sanitize_concept_name
from openkb.agent.page_names import keep_old_pages


@pytest.fixture
def names(tmp_path):
    def run(pages: dict[str, str], items: list[str], related: list[str] | None = None):
        for stem, text in pages.items():
            (tmp_path / f"{stem}.md").write_text(text, encoding="utf-8")
        plan = [{"name": name} for name in items]
        related = related or []
        keep_old_pages(tmp_path, plan, related, _sanitize_concept_name)
        return [_sanitize_concept_name(item["name"]) for item in plan], related, plan

    return run


@pytest.mark.parametrize(
    ("page", "name", "stem"),
    [
        ("# C++\n\nA language.", "C++", "C"),
        ("---\ntype: Concept\n---\n\n## Язык C#\n\nТекст.", "C#", "C"),
        ("# Телеканал Україна+\n\nТекст.", "Україна+", "Україна"),
        ("Google+ was a network.", "Google+", "Google"),
    ],
)
def test_the_old_page_is_updated(names, page, name, stem):
    files, _, plan = names({stem: page}, [name])

    assert files == [stem]
    assert plan == [{"name": stem, "title": name}]


@pytest.mark.parametrize(
    ("page", "name", "new"),
    [
        ("# C\n\nThe base of C++.", "C++", "Cpp"),
        ("# C#\n\nText.", "C++", "Cpp"),
        ("# Україна\n\nКраїна.", "Україна+", "Українаplus"),
    ],
)
def test_a_page_about_something_else_is_left_alone(names, page, name, new):
    stem = "C" if name == "C++" else "Україна"

    assert names({stem: page}, [name])[0] == [new]


def test_the_page_under_the_new_name_comes_first(names):
    assert names({"C": "# C++", "Cpp": "# C++"}, ["C++"])[0] == ["Cpp"]


def test_an_item_keeps_its_own_file(names):
    assert names({"C": "# C and C++"}, ["C++", "C"])[0] == ["Cpp", "C"]
    assert names({"C": "# C++ / C#"}, ["C++", "C#"])[0] == ["C", "Csharp"]


def test_a_related_name_finds_the_old_page(names):
    assert names({"C": "# C++"}, [], ["C++", "go"])[1] == ["C", "go"]


def test_a_very_long_name_is_no_error(names):
    assert names({}, ["Їжак" * 200])[0] == [_sanitize_concept_name("Їжак" * 200)]
