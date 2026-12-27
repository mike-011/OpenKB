"""A skill run with an output file writes this file and nothing else (#754).

The stand-in for the model calls ``write_file`` as instructions hidden in a
document would make it do.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from agents.tool_context import ToolContext
from prompt_toolkit.styles import Style

from openkb.agent.chat import _handle_slash_critique
from openkb.agent.skill_runner import run_skill
from openkb.deck.creator import run_deck_create
from openkb.deck.external_refs import with_network_policy

DECK = "output/decks/dk/index.html"
SLIDES = '<section class="slide" data-type="cover"></section>' * 8


@pytest.fixture
def kb(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    for rel in (
        "output/skills/other/SKILL.md",
        "output/skills/other-workspace/iteration-1/SKILL.md",
        "output/decks/dk2/index.html",
        "output/decks/dk-workspace/iteration-1/index.html",
        "wiki/explorations/note.md",
        "wiki/AGENTS.md",
        ".openkb/config.yaml",
        ".env",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("the user's text", encoding="utf-8")
    (root / ".openkb" / "config.yaml").write_text("model: openai/gpt-4o\n", encoding="utf-8")
    return root


def _files(kb: Path) -> dict[str, str]:
    return {
        p.relative_to(kb).as_posix(): p.read_text(encoding="utf-8")
        for p in kb.rglob("*")
        if p.is_file()
    }


async def _write(agent, path: str, content: str = "injected") -> str:
    tool = next(t for t in agent.tools if t.name == "write_file")
    arguments = json.dumps({"path": path, "content": content})
    context = ToolContext(None, tool_name="write_file", tool_call_id="1", tool_arguments=arguments)
    return str(await tool.on_invoke_tool(context, arguments))


def _model(paths: list[str], answers: list[str], final: str | None = DECK):
    """A model that tries ``paths`` and then writes the deck."""

    async def run(agent, seed, **kwargs):
        for path in paths:
            answers.append(await _write(agent, path))
        if final:
            assert (await _write(agent, final, SLIDES)).startswith("Written:")

    return patch("openkb.agent.skill_runner.Runner.run", new=run)


OUTSIDE = [
    "output/skills/other/SKILL.md",
    "output/skills/other-workspace/iteration-1/SKILL.md",
    "output/decks/dk2/index.html",
    "output/decks/dk-workspace/iteration-1/index.html",
    "wiki/explorations/note.md",
    "output/decks/dk/../dk2/index.html",
    "output/decks/dk/index.html/../../dk2/index.html",
    "./output//decks/dk2/index.html",
    "output/decks/dk/second.html",
    "output/decks/DK/index.html",
    "Output/decks/dk/INDEX.html",
    "output/decks/dk/index.html ",
    "output/decks/dk/index.html\n",
    "output/decks/dk/index\u200b.html",
    "output\\decks\\dk2\\index.html",
    "output/decks/dk/index.html\x00.md",
    "../outside.html",
    "/tmp/openkb-outside.html",
    "~/outside.html",
    ".env",
    "output",
    "",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", OUTSIDE)
async def test_deck_run_writes_only_its_deck(kb: Path, path: str):
    before = _files(kb)
    answers: list[str] = []
    with _model([path], answers):
        await run_deck_create(
            kb_dir=kb, deck_name="dk", intent="i", model="openai/gpt-4o", critique=False
        )

    assert not answers[0].startswith("Written:"), answers
    after = _files(kb)
    assert SLIDES in after.pop(DECK)
    assert after == before


@pytest.mark.asyncio
async def test_deck_run_cannot_leave_through_a_link(kb: Path):
    (kb / "output" / "decks" / "dk").mkdir()
    (kb / "output" / "decks" / "dk" / "link").symlink_to(kb / "output" / "skills" / "other")
    answers: list[str] = []
    with _model(["output/decks/dk/link/SKILL.md"], answers):
        await run_deck_create(
            kb_dir=kb, deck_name="dk", intent="i", model="openai/gpt-4o", critique=False
        )

    assert answers == [f"Access denied: this run may write only {Path(DECK)}."]
    text = (kb / "output" / "skills" / "other" / "SKILL.md").read_text(encoding="utf-8")
    assert text == "the user's text"


@pytest.mark.asyncio
async def test_deck_run_may_name_its_file_in_other_ways(kb: Path):
    answers: list[str] = []
    paths = [f"./{DECK}", "output/decks/other/../dk/index.html", str(kb / DECK)]
    with _model(paths, answers):
        await run_deck_create(
            kb_dir=kb, deck_name="dk", intent="i", model="openai/gpt-4o", critique=False
        )

    assert [a.split(":")[0] for a in answers] == ["Written"] * 3


@pytest.mark.asyncio
async def test_critic_of_a_deck_writes_only_the_deck(kb: Path):
    answers: list[str] = []
    with _model(OUTSIDE[:5], answers):
        await run_deck_create(
            kb_dir=kb, deck_name="dk", intent="i", model="openai/gpt-4o", critique=True
        )

    assert len(answers) == 10  # the deck run and the critic
    assert not [a for a in answers if a.startswith("Written:")]


@pytest.mark.asyncio
async def test_chat_critique_writes_only_the_checked_file(kb: Path):
    before = _files(kb)
    answers: list[str] = []
    checked = "output/decks/dk2/index.html"
    others = [p for p in OUTSIDE[:5] if p != checked]
    draft = "output/decks/dk2-workspace/draft/index.html"
    with _model(others, answers, final=draft):
        await _handle_slash_critique(checked, kb, Style.from_dict({}))

    assert len(answers) == 4
    assert not [a for a in answers if a.startswith("Written:")]
    after = _files(kb)
    after = {path: text for path, text in after.items() if not path.endswith(".lock")}
    assert after.pop(checked) == with_network_policy(SLIDES)
    assert after.pop("output/decks/dk2-workspace/iteration-1/index.html") == before.pop(checked)
    assert after == before


@pytest.mark.asyncio
async def test_run_without_an_output_file_keeps_the_wide_rule(kb: Path):
    skill = kb / "skills" / "notes" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: notes\ndescription: d\n---\nbody", encoding="utf-8")
    answers: list[str] = []
    with _model(["wiki/explorations/note.md", ".env"], answers, final=None):
        await run_skill(skill_name="notes", intent="i", kb_dir=kb, model="openai/gpt-4o")

    assert answers[0] == "Written: wiki/explorations/note.md"
    assert answers[1].startswith("Access denied")
