"""``deck new``: the critic, unsuitable skills and broken skill files (#756)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from agents.exceptions import MaxTurnsExceeded
from agents.tool_context import ToolContext
from click.testing import CliRunner

from openkb.agent.skills import scan_local_skills
from openkb.cli import cli

KINDS = ("cover", "thesis", "quote", "data", "thesis", "compare", "chapter", "closing")


def _deck(mark: str, kinds=KINDS, end: str = "</body></html>") -> str:
    slides = "".join(f'<section class="slide" data-type="{k}">{mark}</section>' for k in kinds)
    return f"<!doctype html><html><body>{slides}{end}"


@pytest.fixture
def kb(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "kb"
    (root / ".openkb").mkdir(parents=True)
    (root / ".openkb" / "config.yaml").write_text("model: openai/gpt-4o\n", encoding="utf-8")
    (root / "wiki" / "concepts").mkdir(parents=True)
    (root / "wiki" / "concepts" / "a.md").write_text("# A\n", encoding="utf-8")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("HOME", str(tmp_path))
    return root


def _skill(root: Path, name: str, od: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: A deck skill.\n{od}---\nBody.\n", encoding="utf-8"
    )


def _run(kb: Path, *args: str, critic: str | None = None, error: Exception | None = None):
    """``deck new``; the model writes a good deck, the critic ``critic`` and may fail."""
    calls: list[str] = []

    async def run(agent, seed, **kwargs):
        calls.append(agent.name)
        text = critic if "critic" in agent.name else _deck("first")
        if text is not None:
            path = next((kb / "output" / "decks").glob("*/draft")) / "index.html"
            tool = next(t for t in agent.tools if t.name == "write_file")
            arguments = json.dumps({"path": str(path.relative_to(kb)), "content": text})
            context = ToolContext(
                None, tool_name="write_file", tool_call_id="1", tool_arguments=arguments
            )
            answer = await tool.on_invoke_tool(context, arguments)
            assert answer.startswith("Written:"), answer
        if "critic" in agent.name and error is not None:
            raise error

    with patch("agents.Runner.run", new=run):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "deck", "new", "one", "i", *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result, calls


def _file(kb: Path) -> str:
    return (kb / "output" / "decks" / "one" / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "critic",
    [
        "<html><body>cut off",
        _deck("patched", end=""),
        _deck("patched", kinds=("cover", "thesis", "quote", "data", "closing")),
        _deck("patched <img src='https://foreign.example/a.png'>"),
        "",
        _deck(""),
        _deck("<style>.patched{}</style><p>&nbsp;</p>"),
        _deck("patched").replace(">patched<", "><", 1),
    ],
    ids=[
        "cut off early",
        "no end",
        "fewer slides",
        "foreign picture",
        "empty",
        "empty slides",
        "slides without a text",
        "one empty slide",
    ],
)
def test_worse_result_of_the_critic_is_thrown_away(kb: Path, critic: str):
    result, _ = _run(kb, "--critique", critic=critic)

    assert result.exit_code == 0, result.output
    assert "[WARN] The critic changed nothing" in result.output
    assert "first" in _file(kb) and "patched" not in _file(kb)


def test_slides_with_only_a_picture_are_not_empty(kb: Path):
    picture = "<img alt='patched' src='data:image/gif;base64,R0lGODlhAQABAAAAACw='>"

    result, _ = _run(kb, "--critique", critic=_deck(picture))

    assert "critic changed nothing" not in result.output
    assert "patched" in _file(kb)


def test_good_result_of_the_critic_is_kept(kb: Path):
    result, _ = _run(kb, "--critique", critic=_deck("patched"))

    assert result.exit_code == 0
    assert "critic changed nothing" not in result.output
    assert "patched" in _file(kb)


@pytest.mark.parametrize("critic", [None, _deck("half", kinds=KINDS[:2])])
@pytest.mark.parametrize("error", [MaxTurnsExceeded("limit"), ConnectionError("down")])
def test_failed_critic_is_a_warning(kb: Path, critic, error: Exception):
    result, _ = _run(kb, "--critique", critic=critic, error=error)

    assert result.exit_code == 0, result.output
    assert "[WARN] The critic changed nothing, it failed" in result.output
    assert "first" in _file(kb)


@pytest.mark.parametrize(
    "od",
    [
        "",
        "od: deck\n",
        "od:\n  mode: deck\n",
        "od:\n  mode: deck\n  output_path_template: 5\n",
        "od:\n  mode: deck\n  output_path_template: output/decks/{slug}/deck.html\n",
        "od:\n  mode: deck\n  output_path_template: output/{other}/index.html\n",
    ],
    ids=["no od", "od is a text", "no template", "a number", "other file", "other placeholder"],
)
def test_skill_without_a_deck_file_is_refused_before_the_model_runs(kb: Path, od: str):
    _skill(kb / "skills", "mine", od)

    result, calls = _run(kb, "--skill", "mine")

    assert result.exit_code == 1
    assert "output_path_template: output/decks/{slug}/index.html" in result.output
    assert calls == []
    assert not (kb / "output" / "decks" / "one").exists()


def test_the_critic_is_no_deck_skill(kb: Path):
    result, calls = _run(kb, "--skill", "openkb-html-critic")

    assert result.exit_code == 1
    assert calls == []


def test_unreadable_skill_file_is_skipped_with_a_warning(kb: Path, caplog):
    bad = kb.parent / ".claude" / "skills" / "bad"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_bytes(b"---\nname: bad\ndescription: caf\xe9\n---\n")

    result, _ = _run(kb)

    assert result.exit_code == 0, result.output
    assert "bad" not in [s["name"] for s in scan_local_skills(kb)]
    assert any("Skipped the skill" in r.getMessage() for r in caplog.records)
