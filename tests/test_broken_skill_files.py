"""One broken ``SKILL.md`` stops nothing and is named (#756)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.agent.skills import scan_local_skills
from openkb.cli import cli
from openkb.skill import extract_description
from openkb.skill.evaluator import _read_description
from openkb.skill.validator import validate_skill
from openkb.skill.workspace import write_diff

# PyYAML raises another kind of error for each of them.
VALUES = {
    "no such day": "metadata:\n  date: 2026-02-30",
    "no number": "metadata: !!int x",
    "empty number": "metadata: !!int ''",
    "no time": "metadata: !!timestamp x",
    "no bool": "metadata: !!bool x",
    "too deep": "metadata: " + "[" * 5000,
    "open list": "metadata: [bad",
}
broken = pytest.mark.parametrize("value", VALUES.values(), ids=list(VALUES))


def _skill(root: Path, value: str, description: str = "Про пам\u2019ятки.") -> Path:
    root.mkdir(parents=True)
    text = f"---\nname: bad\ndescription: {description}\n{value}\n---\nBody.\n"
    (root / "SKILL.md").write_text(text, encoding="utf-8")
    return root


@broken
def test_scan_skips_the_file_and_names_it(tmp_path: Path, caplog, value: str):
    bad = _skill(tmp_path / "skills" / "bad", value)

    names = [s["name"] for s in scan_local_skills(tmp_path)]

    assert "bad" not in names and "openkb-deck-neon" in names
    assert [str(bad / "SKILL.md") in r.getMessage() for r in caplog.records] == [True]


def test_scan_names_a_file_whose_frontmatter_is_a_list(tmp_path: Path, caplog):
    folder = tmp_path / "skills" / "bad"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\n- a\n- b\n---\n", encoding="utf-8")

    scan_local_skills(tmp_path)

    assert str(folder / "SKILL.md") in caplog.text


def test_deck_new_runs_beside_a_broken_skill(tmp_path: Path, monkeypatch, caplog):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    bad = _skill(tmp_path / ".claude" / "skills" / "bad", VALUES["no such day"])
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: openai/gpt-4o\n", encoding="utf-8")
    (kb / "wiki" / "concepts").mkdir(parents=True)
    (kb / "wiki" / "concepts" / "a.md").write_text("# A\n", encoding="utf-8")
    calls = []

    async def run(agent, *args, **kwargs):
        calls.append(agent.name)

    with patch("agents.Runner.run", new=run):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "deck", "new", "one", "i"])

    assert calls, result.output  # the model was asked; it wrote nothing, so there is no deck
    assert "out of range" not in result.output
    assert str(bad / "SKILL.md") in caplog.text


@broken
def test_diff_is_written(tmp_path: Path, value: str):
    old = _skill(tmp_path / "old", value, "Before.")
    new = _skill(tmp_path / "new", value, "After.")

    write_diff(old, new, tmp_path / "diff.md")

    diff = (tmp_path / "diff.md").read_text(encoding="utf-8")
    assert "- before: Before." in diff and "- after:  After." in diff
    assert extract_description(new / "SKILL.md") == "After."


@broken
def test_validator_and_evaluator_give_the_reason(tmp_path: Path, value: str):
    skill = _skill(tmp_path / "bad", value)

    assert "Frontmatter is not valid YAML" in " ".join(validate_skill(skill).errors)
    with pytest.raises(RuntimeError, match="SKILL.md: the frontmatter is not valid YAML"):
        _read_description(skill)
