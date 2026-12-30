"""End-to-end tests for `openkb skill new` via click.testing.CliRunner.

The agent runner is patched so these tests don't burn LLM tokens. They
verify the CLI wiring: KB detection, name validation, overwrite logic,
marketplace.json regeneration, exit codes."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from openkb.cli import cli


def _make_kb(tmp_path):
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n")
    (tmp_path / "wiki" / "concepts").mkdir(parents=True)
    (tmp_path / "wiki" / "summaries").mkdir(parents=True)
    (tmp_path / "wiki" / "index.md").write_text("# index\n")
    # Populate the wiki with compiled content so the wiki-content gate accepts it.
    (tmp_path / "wiki" / "concepts" / "demo.md").write_text("# demo\n")
    (tmp_path / "wiki" / "summaries" / "demo.md").write_text("# demo\n")
    return tmp_path


def _fake_compile(target, skill_name):
    """Side-effect for the patched run_skill_create: write a minimal SKILL.md."""
    (target / "SKILL.md").write_text(
        f"---\nname: {skill_name}\ndescription: test description\n---\n\n# {skill_name}\n"
    )


def _make_skill_dir(kb_dir, name="demo", description="Triggers for demo questions."):
    """Create a minimal compiled skill on disk under <kb>/output/skills/<name>."""
    skill_dir = kb_dir / "output" / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


def _make_iterations(kb, descriptions):
    """Save one earlier version of the skill "demo" for each description."""
    for number, description in enumerate(descriptions, 1):
        folder = kb / "output" / "skills" / "demo-workspace" / f"iteration-{number}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: demo\ndescription: {description}\n---\n")


def test_skill_new_succeeds_and_writes_files(tmp_path):
    kb = _make_kb(tmp_path)
    runner = CliRunner()

    async def fake_run(skill_name, skill_root, **_kw):
        _fake_compile(skill_root, skill_name)

    with (
        patch("openkb.cli._find_kb_dir", return_value=kb),
        patch("openkb.skill.generator.run_skill_create", new=AsyncMock(side_effect=fake_run)),
    ):
        result = runner.invoke(cli, ["skill", "new", "demo", "test intent"])

    assert result.exit_code == 0, result.output
    assert (kb / "output" / "skills" / "demo" / "SKILL.md").exists()
    assert (kb / ".claude-plugin" / "marketplace.json").exists()
    manifest = json.loads((kb / ".claude-plugin" / "marketplace.json").read_text())
    assert manifest["plugins"][0]["skills"] == ["./output/skills/demo"]


def test_skill_new_rejects_invalid_name(tmp_path):
    kb = _make_kb(tmp_path)
    runner = CliRunner()
    with patch("openkb.cli._find_kb_dir", return_value=kb):
        result = runner.invoke(cli, ["skill", "new", "BadName", "x"])
    assert result.exit_code != 0
    assert "lowercase" in result.output.lower()


def test_skill_new_errors_without_kb(tmp_path):
    runner = CliRunner()
    with patch("openkb.cli._find_kb_dir", return_value=None):
        result = runner.invoke(cli, ["skill", "new", "demo", "x"])
    assert result.exit_code != 0
    assert "No knowledge base" in result.output


@pytest.mark.parametrize(
    ("folders", "message"),
    [
        pytest.param([], "No wiki found", id="no-wiki"),
        # What ``openkb init`` makes: nothing has been added yet.
        pytest.param(["concepts", "summaries"], "no compiled content", id="fresh-wiki"),
    ],
)
def test_skill_new_needs_a_wiki_with_content(tmp_path, folders, message):
    """The skill factory must not spend tokens on an empty wiki."""
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n")
    for folder in folders:
        (tmp_path / "wiki" / folder).mkdir(parents=True)
    with patch("openkb.cli._find_kb_dir", return_value=tmp_path):
        result = CliRunner().invoke(cli, ["skill", "new", "demo", "x"])
    assert result.exit_code != 0
    assert message in result.output


def test_skill_new_aborts_when_target_exists_without_yes(tmp_path):
    kb = _make_kb(tmp_path)
    (kb / "output" / "skills" / "demo").mkdir(parents=True)
    runner = CliRunner()
    with patch("openkb.cli._find_kb_dir", return_value=kb):
        # Simulate non-interactive abort (CliRunner doesn't supply a TTY,
        # which our error path treats as "must pass -y").
        result = runner.invoke(cli, ["skill", "new", "demo", "x"], input="n\n")
    assert result.exit_code != 0
    # Either it asked and we said no, or it detected non-TTY and errored out.
    out = result.output.lower()
    assert "exists" in out or "overwrite" in out or "aborted" in out


def test_skill_new_with_yes_replaces_the_skill_and_saves_the_old_one(tmp_path):
    """The old skill goes to iteration-1/ of the workspace, with a diff.md."""
    kb = _make_kb(tmp_path)
    target = kb / "output" / "skills" / "demo"
    target.mkdir(parents=True)
    (target / "stale.txt").write_text("old")
    (target / "SKILL.md").write_text(
        "---\nname: demo\ndescription: original description\n---\n\n# demo\n"
    )

    async def fake_run(skill_name, skill_root, **_kw):
        _fake_compile(skill_root, skill_name)

    with (
        patch("openkb.cli._find_kb_dir", return_value=kb),
        patch("openkb.skill.generator.run_skill_create", new=AsyncMock(side_effect=fake_run)),
    ):
        result = CliRunner().invoke(cli, ["skill", "new", "demo", "x", "-y"])

    assert result.exit_code == 0, result.output
    assert not (target / "stale.txt").exists()
    assert "test description" in (target / "SKILL.md").read_text()
    iter1 = kb / "output" / "skills" / "demo-workspace" / "iteration-1"
    assert "original description" in (iter1 / "SKILL.md").read_text()
    assert (iter1 / "diff.md").exists()


@pytest.mark.parametrize(
    ("iterations", "expected"),
    [
        # The folder tells the list from the help text below it.
        pytest.param(
            ["v1", "v2"],
            ["demo-workspace/iteration-1", "demo-workspace/iteration-2"],
            id="two",
        ),
        pytest.param([], ["No previous iterations"], id="none"),
    ],
)
def test_skill_history_lists_the_iterations(tmp_path, iterations, expected):
    kb = _make_kb(tmp_path)
    _make_skill_dir(kb)
    _make_iterations(kb, iterations)
    with patch("openkb.cli._find_kb_dir", return_value=kb):
        result = CliRunner().invoke(cli, ["skill", "history", "demo"])
    assert result.exit_code == 0, result.output
    assert [text for text in expected if text not in result.output] == []


@pytest.mark.parametrize(("saved", "exit_code"), [([], 1), (["v1"], 0)])
def test_skill_history_of_a_skill_that_is_not_there(tmp_path, saved, exit_code):
    """An unknown name is an error (#877); a deleted skill still has its versions."""
    kb = _make_kb(tmp_path)
    _make_iterations(kb, saved)
    with patch("openkb.cli._find_kb_dir", return_value=kb):
        result = CliRunner().invoke(cli, ["skill", "history", "demo"])
    assert result.exit_code == exit_code
    assert ("Skill 'demo' not found" in result.output) == (not saved)


@pytest.mark.parametrize(
    ("saved", "options", "restored"),
    [
        pytest.param(["v1", "v2"], [], "v2", id="latest"),
        pytest.param(["v1", "v2"], ["--to", "1"], "v1", id="chosen"),
        pytest.param(["v1"], [], "v1", id="only-one"),
    ],
)
def test_skill_rollback_restores_an_iteration(tmp_path, saved, options, restored):
    kb = _make_kb(tmp_path)
    _make_iterations(kb, saved)
    skill_md = _make_skill_dir(kb, description="broken") / "SKILL.md"

    with patch("openkb.cli._find_kb_dir", return_value=kb):
        result = CliRunner().invoke(cli, ["skill", "rollback", "demo", *options, "-y"])

    assert result.exit_code == 0, result.output
    assert skill_md.read_text() == f"---\nname: demo\ndescription: {restored}\n---\n"
    assert f"Restored output/skills/demo/ from iteration-{restored[1:]}." in result.output
    # Marketplace manifest regenerated
    assert (kb / ".claude-plugin" / "marketplace.json").exists()


def test_skill_rollback_errors_when_no_iterations(tmp_path):
    kb = _make_kb(tmp_path)
    runner = CliRunner()
    with patch("openkb.cli._find_kb_dir", return_value=kb):
        result = runner.invoke(cli, ["skill", "rollback", "demo", "-y"])
    assert result.exit_code != 0
    assert "No iterations" in result.output


@pytest.mark.parametrize(
    ("skill_md", "exit_code", "expected"),
    [
        pytest.param(
            "---\nname: demo\n"
            "description: A useful and descriptive activation signal for this skill.\n"
            "---\n\n# demo\n",
            0,
            ["[OK] demo"],
            id="valid",
        ),
        pytest.param(
            "# just a body, no frontmatter\n", 1, ["[FAIL] demo", "ERROR"], id="no-frontmatter"
        ),
    ],
)
def test_skill_validate_reports_the_result(tmp_path, skill_md, exit_code, expected):
    kb = _make_kb(tmp_path)
    (_make_skill_dir(kb) / "SKILL.md").write_text(skill_md)

    with patch("openkb.cli._find_kb_dir", return_value=kb):
        result = CliRunner().invoke(cli, ["skill", "validate", "demo"])

    assert result.exit_code == exit_code, result.output
    assert [text for text in expected if text not in result.output] == []


def test_skill_new_keeps_existing_skill_when_key_setup_fails(tmp_path):
    """If LLM key setup raises (e.g. no API key), the old skill output
    must be preserved — don't rmtree before key setup is verified."""
    kb = _make_kb(tmp_path)
    target = kb / "output" / "skills" / "demo"
    target.mkdir(parents=True)
    (target / "stale.txt").write_text("priceless")

    runner = CliRunner()
    with (
        patch("openkb.cli._find_kb_dir", return_value=kb),
        patch("openkb.cli._setup_llm_key", side_effect=RuntimeError("no API key configured")),
    ):
        result = runner.invoke(cli, ["skill", "new", "demo", "x", "-y"])

    assert result.exit_code != 0
    # Old skill must still be there
    assert (target / "stale.txt").read_text() == "priceless"


# --------------------------------------------------------------------------
# `openkb skill eval` — trigger-accuracy evaluator
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("grade", "expected"),
    [
        pytest.param(
            lambda question: "trigger" if question.startswith("t") else "no-trigger",
            ["Trigger accuracy: 4/4", "Body coverage", "All prompts graded correctly"],
            id="all-correct",
        ),
        # Every missed prompt is listed.
        pytest.param(
            lambda question: "trigger",
            ["Trigger accuracy: 2/4", "Trigger misses (2)", "n0", "n1"],
            id="misses",
        ),
    ],
)
def test_skill_eval_reports_the_score_of_a_saved_eval_set(tmp_path, grade, expected):
    kb = _make_kb(tmp_path)
    _make_skill_dir(kb)
    eval_path = tmp_path / "demo.json"
    eval_path.write_text(json.dumps({"should_trigger": ["t0", "t1"], "should_not": ["n0", "n1"]}))

    async def grader(description, question, *, model):
        return grade(question)

    async def perfect_coverage(content, question, *, model):
        return "supported", ""

    with (
        patch("openkb.cli._find_kb_dir", return_value=kb),
        patch("openkb.cli._setup_llm_key", return_value=None),
        patch("openkb.skill.evaluator.grade_one", side_effect=grader),
        patch("openkb.skill.evaluator.grade_coverage", side_effect=perfect_coverage),
    ):
        result = CliRunner().invoke(cli, ["skill", "eval", "demo", "--eval-set", str(eval_path)])

    assert result.exit_code == 0, result.output
    assert [text for text in expected if text not in result.output] == []
