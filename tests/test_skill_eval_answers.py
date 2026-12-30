"""``skill eval`` counts only clear answers of the model (#759)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.cli import cli
from openkb.skill.evaluator import grade_coverage, grade_one

GOOD = json.dumps({"should_trigger": ["q1", "q2"], "should_not": ["q3", "q4"]})


@pytest.fixture
def kb(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "kb"
    (root / ".openkb").mkdir(parents=True)
    (root / ".openkb" / "config.yaml").write_text("model: openai/gpt-4o\n", encoding="utf-8")
    (root / "wiki").mkdir()
    for folder in (root / "output" / "skills" / "one", root / "output" / "x"):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            "---\nname: one\ndescription: What the skill is for.\n---\n\nBody.\n", encoding="utf-8"
        )
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    return root


def _model(generator: str = GOOD, trigger: str | None = None, coverage: str = "SUPPORTED"):
    async def run(agent, text, **kwargs):
        good = "TRIGGER" if text[-1] in "12" else "NO-TRIGGER"
        answers = {
            "eval-set-generator": generator,
            "trigger-grader": good if trigger is None else trigger,
            "coverage-grader": coverage,
        }
        return SimpleNamespace(final_output=answers[agent.name])

    return patch("agents.Runner.run", new=run)


def _eval(kb: Path, *args: str, name: str = "one", **answers: str):
    with _model(**answers):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "skill", "eval", name, *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


@pytest.mark.parametrize(
    "answer",
    [
        "{}",
        '{"questions": ["a"]}',
        '{"should_trigger": "abc", "should_not": ["b"]}',
        '{"should_trigger": ["a"], "should_not": []}',
        '{"should_trigger": ["a"]}',
        '{"should_trigger": [1], "should_not": ["b"]}',
        '{"should_trigger": [" "], "should_not": ["b"]}',
        '["a", "b"]',
        "null",
        "```",
        "``````",
        "",
    ],
)
def test_wrong_generator_answer_is_a_short_error(kb: Path, answer: str):
    result = _eval(kb, generator=answer)

    assert result.exit_code == 1
    assert "[ERROR]" in result.output and "val set generator" in result.output
    assert "Eval set:" not in result.output


@pytest.mark.parametrize("answer", [GOOD, f"```json\n{GOOD}\n```", f"```\n{GOOD}\n```"])
def test_good_answers_pass(kb: Path, answer: str):
    result = _eval(kb, generator=answer)

    assert result.exit_code == 0
    assert "Trigger accuracy: 4/4" in result.output
    assert "All prompts graded correctly" in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "graded"),
    [
        ("TRIGGER", "trigger"),
        ("trigger.", "trigger"),
        ("**TRIGGER**", "trigger"),
        ("Answer: TRIGGER", "trigger"),
        ("TRIGGER - the question is about it", "trigger"),
        ("The question is close.\n\nTRIGGER", "trigger"),
        ("NO-TRIGGER", "no-trigger"),
        ("No trigger, it is off topic.", "no-trigger"),
        ("`NO-TRIGGER`", "no-trigger"),
        ("TRIGGER (load the skill)", "trigger"),
        ("NO-TRIGGER (don't load)", "no-trigger"),
        ("NO_TRIGGER", "no-trigger"),
        ("NO\u2011TRIGGER", "no-trigger"),
        ("NO-TRIGGER\nNo trigger.", "no-trigger"),
        ("NO-TRIGGER, the text does not trigger the skill.", "no-trigger"),
        ("NO-TRIGGER: trigger conditions are not met", "no-trigger"),
        ("**NO-TRIGGER** - trigger words are missing", "no-trigger"),
        ("TRIGGER, NO-TRIGGER.", "ambiguous"),
        ("TRIGGER: NO-TRIGGER", "ambiguous"),
        ("Trigger: no-trigger since it asks about cooking", "ambiguous"),
        ("NO-TRIGGER: trigger because it asks about it", "ambiguous"),
        ("TRIGGER (load the skill) or NO-TRIGGER (don't load).", "ambiguous"),
        ("This should not trigger.", "ambiguous"),
        ("Do not trigger", "ambiguous"),
        ("TRIGGER would be wrong", "ambiguous"),
        ("TRIGGER\nNO-TRIGGER", "ambiguous"),
        ("Maybe", "ambiguous"),
        ("", "ambiguous"),
    ],
)
async def test_trigger_answers(answer: str, graded: str):
    with _model(trigger=answer):
        assert await grade_one("d", "q1", model="m") == graded


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "graded"),
    [
        ("VERDICT: SUPPORTED\nREASON: the body has it", "supported"),
        ("**VERDICT:** SUPPORTED", "supported"),
        ("Supported.", "supported"),
        ("VERDICT: UNSUPPORTED\nREASON: not supported by the text", "unsupported"),
        ("VERDICT: UNSUPPORTED (no material)", "unsupported"),
        ("Supported: unsupported because the skill does not say it", "ambiguous"),
        ("UNSUPPORTED: supported claims are missing", "unsupported"),
        ("NOT SUPPORTED", "ambiguous"),
        ("VERDICT: NOT SUPPORTED", "ambiguous"),
        ("VERDICT: SUPPORTED  (or UNSUPPORTED)", "ambiguous"),
        ("", "ambiguous"),
    ],
)
async def test_coverage_answers(answer: str, graded: str):
    with _model(coverage=answer):
        assert (await grade_coverage("c", "q1", model="m"))[0] == graded


def test_unclear_answers_are_left_out_of_the_score(kb: Path):
    result = _eval(kb, trigger="")

    assert "Trigger accuracy: 0/0" in result.output
    assert "no clear answer on 4 prompt(s)" in result.output
    assert "All prompts graded correctly" not in result.output


def test_name_is_checked(kb: Path):
    result = _eval(kb, "--save", name="../x")

    assert result.exit_code == 1
    assert "Skill name" in result.output
    assert not list(kb.rglob("x.json"))


@pytest.mark.parametrize(
    "content", [None, "{", "{}", "[]", '{"should_trigger": "abc"}', b"\xff\xfe"]
)
def test_bad_eval_set_file_is_a_short_error(kb: Path, content):
    path = kb / "set.json"
    if content is not None:
        path.write_bytes(content if isinstance(content, bytes) else content.encode())

    result = _eval(kb, "--eval-set", str(path))

    assert result.exit_code == 1
    assert "[ERROR]" in result.output and "eval set" in result.output


def test_own_eval_set_may_have_one_side(kb: Path):
    path = kb / "set.json"
    path.write_text('{"should_trigger": ["q1"]}', encoding="utf-8")

    assert "Trigger accuracy: 1/1" in _eval(kb, "--eval-set", str(path)).output


def test_saved_eval_set_can_be_used_again(kb: Path):
    assert _eval(kb, "--save").exit_code == 0
    saved = kb / ".openkb" / "eval-sets" / "one.json"

    result = _eval(kb, "--eval-set", str(saved), generator="not used")

    assert result.exit_code == 0
    assert "(4 prompts)" in result.output
