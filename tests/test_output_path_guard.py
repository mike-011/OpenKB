"""The folder of a skill or deck is always inside its root (second line, #754)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.agent.skill_runner import run_skill
from openkb.cli import cli
from openkb.deck import deck_dir, deck_workspace_dir
from openkb.skill import skill_dir, skill_workspace_dir

FOLDERS = [skill_dir, skill_workspace_dir, deck_dir, deck_workspace_dir]


@pytest.mark.parametrize("folder", FOLDERS)
@pytest.mark.parametrize("name", ["../x", "../../../x", "a/../../x", "/etc/x", "../skills-x/a"])
def test_name_that_leaves_the_root_is_refused(tmp_path: Path, folder, name: str):
    with pytest.raises(ValueError, match="Not a path inside"):
        folder(tmp_path, name)


@pytest.mark.parametrize("kb", ["/kb", "kb", ".", "../kb", "a/../kb"])
def test_good_name_keeps_the_spelling_of_the_root(kb: str):
    assert skill_dir(Path(kb), "one") == Path(kb) / "output" / "skills" / "one"
    assert deck_workspace_dir(Path(kb), "one") == Path(kb) / "output/decks/one-workspace"


def test_skill_that_writes_outside_the_knowledge_base_is_refused(tmp_path: Path):
    skill = tmp_path / "kb" / "skills" / "bad"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: bad\ndescription: d\nod:\n  output_path_template: '../{slug}.html'\n---\nx\n",
        encoding="utf-8",
    )

    with patch("agents.Runner.run", side_effect=AssertionError("the model was called")):
        with pytest.raises(RuntimeError, match="wrong output path"):
            asyncio.run(
                run_skill(
                    skill_name="bad", intent="i", kb_dir=tmp_path / "kb", model="m", slug="one"
                )
            )


def test_skill_validate_does_not_leave_the_root(tmp_path: Path):
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("")
    for folder in ("skills/one", "x"):
        (tmp_path / "output" / folder).mkdir(parents=True)

    def validate(name: str) -> str:
        return (
            CliRunner().invoke(cli, ["--kb-dir", str(tmp_path), "skill", "validate", name]).output
        )

    assert "Skill '../x' not found" in validate("../x")
    assert "not found" not in validate("one/")
