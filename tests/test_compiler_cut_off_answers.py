"""An answer cut off at the length limit is never used as if it were whole (#609)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import openkb.agent.compiler as compiler

FULL_SUMMARY = "# Summary\n\n" + " ".join(f"Finding {i}." for i in range(1, 11))
PLAN = json.dumps(
    {"concepts": {"create": [{"name": n, "title": n} for n in "abcd"], "update": [], "related": []}}
)


def _response(text: str, finish: str = "stop"):
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, prompt_tokens_details=None)
    choice = SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)
    return SimpleNamespace(choices=[choice], usage=usage)


def _question(messages: list[dict]) -> str:
    content = messages[-1]["content"]
    return content if isinstance(content, str) else "".join(b.get("text", "") for b in content)


@pytest.fixture
def compile_with(tmp_path, monkeypatch):
    """Compile one short document; ``cut`` maps a step to how often it is cut off."""
    kb_dir = tmp_path
    (kb_dir / ".openkb").mkdir()
    (kb_dir / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    for name in ("sources", "summaries", "concepts"):
        (kb_dir / "wiki" / name).mkdir(parents=True)
    source = kb_dir / "wiki" / "sources" / "doc.md"
    source.write_text("text", encoding="utf-8")
    monkeypatch.setattr(compiler, "_max_input_tokens", lambda model: None)

    def run(cut: dict[str, int]):
        calls: dict[str, int] = {}

        def answer(messages: list[dict]):
            question = _question(messages)
            if question.startswith("New document"):
                step, text = "summary", json.dumps({"description": "d", "content": FULL_SUMMARY})
            elif question.startswith("Based on the summary"):
                step, text = "plan", PLAN
            elif question.startswith("Task: Rewrite"):
                step, text = "rewrite", FULL_SUMMARY
            else:
                step, text = "page", json.dumps({"description": "d", "content": "Concept text"})
            calls[step] = calls.get(step, 0) + 1
            if calls[step] <= cut.get(step, 0):
                return _response(text[: len(text) // 2], "length")
            return _response(text)

        def completion(model, messages, **kwargs):
            return [answer(messages)]

        async def acompletion(model, messages, **kwargs):
            return [answer(messages)]

        monkeypatch.setattr(compiler.litellm, "completion", completion)
        monkeypatch.setattr(compiler.litellm, "acompletion", acompletion)
        outcome = asyncio.run(compiler.compile_short_doc("doc", source, kb_dir, "fake/m"))
        return outcome, calls

    return run


def _concepts(kb_dir) -> list[str]:
    return sorted(p.stem for p in (kb_dir / "wiki" / "concepts").glob("*.md"))


def _findings(kb_dir) -> int:
    return (kb_dir / "wiki" / "summaries" / "doc.md").read_text(encoding="utf-8").count("Finding")


def test_plan_cut_off_once_is_asked_again(tmp_path, compile_with):
    outcome, calls = compile_with({"plan": 1})

    assert outcome.complete
    assert calls["plan"] == 2
    assert _concepts(tmp_path) == ["a", "b", "c", "d"]


def test_plan_cut_off_twice_is_not_used_and_the_document_is_partial(tmp_path, compile_with, capsys):
    outcome, calls = compile_with({"plan": 2})

    assert not outcome.complete
    assert calls["plan"] == 2
    assert _concepts(tmp_path) == []  # not the first half of the plan
    assert _findings(tmp_path) == 10  # the summary is kept
    assert "cut off at the length limit" in capsys.readouterr().out


def test_cut_off_summary_rewrite_keeps_the_first_version(tmp_path, compile_with):
    outcome, _calls = compile_with({"rewrite": 1})

    assert outcome.complete
    assert _findings(tmp_path) == 10


def test_summary_cut_off_once_is_asked_again(tmp_path, compile_with):
    outcome, calls = compile_with({"summary": 1})

    assert outcome.complete
    assert calls["summary"] == 2
    assert _findings(tmp_path) == 10


def test_summary_cut_off_twice_fails_instead_of_writing_half(tmp_path, compile_with):
    with pytest.raises(compiler.TruncatedResponseError):
        compile_with({"summary": 2})

    assert not (tmp_path / "wiki" / "summaries" / "doc.md").exists()
    assert _concepts(tmp_path) == []


def test_overview_of_a_long_document_cut_off_twice_fails(tmp_path, monkeypatch):
    (tmp_path / ".openkb").mkdir()
    (tmp_path / "wiki" / "summaries").mkdir(parents=True)
    summary = tmp_path / "wiki" / "summaries" / "doc.md"
    summary.write_text("---\ndoc_type: pageindex\n---\n\nTree", encoding="utf-8")
    monkeypatch.setattr(
        compiler.litellm, "completion", lambda model, messages, **kw: [_response("Half", "length")]
    )

    with pytest.raises(compiler.TruncatedResponseError):
        asyncio.run(compiler.compile_long_doc("doc", summary, "id1", tmp_path, "fake/m"))
