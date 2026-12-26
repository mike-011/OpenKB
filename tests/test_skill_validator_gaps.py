"""What the skill validator did not see, and the diff of a long description (#760)."""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb.skill import extract_body, extract_description
from openkb.skill.validator import validate_skill
from openkb.skill.workspace import write_diff

HEAD = "name: one\ndescription: What the skill is for, in one line."


def _skill(root: Path, body: str = "Body.", head: str = HEAD, close: str = "---") -> Path:
    skill = root / "one"
    (skill / "references").mkdir(parents=True)
    (skill / "references" / "here.md").write_text("x", encoding="utf-8")
    (skill / "references" / "методы и цели.md").write_text("x", encoding="utf-8")
    (skill / "SKILL.md").write_text(f"---\n{head}\n{close}\n{body}\n", encoding="utf-8")
    return skill


@pytest.mark.parametrize("kind", ["entities", "explorations", "concepts"])
@pytest.mark.parametrize("place", ["body", "description", "reference"])
def test_links_to_the_wiki_of_the_producer(tmp_path: Path, kind: str, place: str):
    link = f"[[{kind}/a|A]]"
    skill = _skill(
        tmp_path,
        body=link if place == "body" else "Body.",
        head=f"{HEAD} {link}" if place == "description" else HEAD,
    )
    if place == "reference":
        (skill / "references" / "here.md").write_text(link, encoding="utf-8")

    assert any("foreign" in e for e in validate_skill(skill).errors)


@pytest.mark.parametrize(
    "link",
    [
        "nope",
        "nope|text",
        "nope#part",
        "nope#part|text",
        "методы",
        "my file",
        "nope.md|x",
        "a" * 300,
    ],
)
def test_broken_reference_links(tmp_path: Path, link: str):
    result = validate_skill(_skill(tmp_path, body=f"See [[references/{link}]]."))

    assert len(result.errors) == 1 and "doesn't exist" in result.errors[0]


@pytest.mark.parametrize(
    "link", ["here", "here|text", "here#part", "here.md#part|text", "методы и цели", "here |text"]
)
def test_good_reference_links(tmp_path: Path, link: str):
    result = validate_skill(_skill(tmp_path, body=f"See [[references/{link}]]."), strict=True)

    assert result.passed_strict, result


@pytest.mark.parametrize("body", ["", "  \n\n\t"])
def test_empty_body(tmp_path: Path, body: str):
    assert any("empty" in e for e in validate_skill(_skill(tmp_path, body=body)).errors)


@pytest.mark.parametrize(
    "tools", ["Bash(*)", "Read, Bash(*)", "[Read, 'Bash(*)']", "Bash", "Bash(:*)", "'*'"]
)
def test_any_command_is_a_warning(tmp_path: Path, tools: str):
    result = validate_skill(_skill(tmp_path, head=f"{HEAD}\nallowed-tools: {tools}"))

    assert result.passed
    assert any("any command" in w for w in result.warnings)


@pytest.mark.parametrize("tools", ["Read", "Bash(git log:*), Read", "[Read, 'Bash(npm test)']", ""])
def test_named_commands_are_fine(tmp_path: Path, tools: str):
    result = validate_skill(_skill(tmp_path, head=f"{HEAD}\nallowed-tools: {tools}"))

    assert result.passed_strict, result


def test_space_after_the_closing_line(tmp_path: Path):
    skill = _skill(tmp_path, close="---  ")

    assert validate_skill(skill, strict=True).passed_strict
    assert extract_body((skill / "SKILL.md").read_text(encoding="utf-8")).strip() == "Body."


@pytest.mark.parametrize("style", ["|", ">", ">-"])
def test_diff_shows_a_long_description(tmp_path: Path, style: str):
    skills = [
        _skill(tmp_path / v, head=f"name: one\ndescription: {style}\n  Line one.\n  Then {v}.")
        for v in ("old", "new")
    ]

    write_diff(*skills, tmp_path / "diff.md")

    diff = (tmp_path / "diff.md").read_text(encoding="utf-8")
    assert "- before: Line one. Then old." in diff
    assert "- after:  Line one. Then new." in diff


def test_description_of_a_broken_frontmatter(tmp_path: Path):
    skill = _skill(tmp_path, head="name: one\ndescription: Use when: a, b")

    assert extract_description(skill / "SKILL.md") == "Use when: a, b"
