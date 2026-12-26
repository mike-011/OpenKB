"""A concept the model lists as new must not replace an existing page (#608)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import openkb.agent.compiler as compiler


def _page(body: str) -> str:
    return json.dumps({"description": "d", "content": body})


def _plan(create: list[str], update: list[str] | None = None) -> str:
    def items(names):
        return [{"name": n, "title": n} for n in names]

    return json.dumps(
        {"concepts": {"create": items(create), "update": items(update or []), "related": []}}
    )


@pytest.fixture
def compile_doc(tmp_path, monkeypatch):
    """Compile a short document with a fake model; returns the prompts it got."""
    kb_dir = tmp_path
    (kb_dir / ".openkb").mkdir()
    (kb_dir / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    for name in ("sources", "summaries", "concepts"):
        (kb_dir / "wiki" / name).mkdir(parents=True)
    monkeypatch.setattr(compiler, "_max_input_tokens", lambda model: None)

    def run(doc: str, plan: str, page: str) -> list[tuple[str, str]]:
        seen: list[tuple[str, str]] = []

        def answer(step: str, messages: list[dict]) -> str:
            seen.append((step, str(messages[-1]["content"])))
            if step == "summary":
                return _page(f"Summary of {doc}")
            if step == "concepts-plan":
                return plan
            if step == "summary-rewrite":
                return f"Summary of {doc}"
            return page

        def sync_call(model, messages, step, *args, **kwargs):
            return answer(step, messages)

        async def async_call(model, messages, step, *args, **kwargs):
            return answer(step, messages)

        monkeypatch.setattr(compiler, "_llm_call", sync_call)
        monkeypatch.setattr(compiler, "_llm_call_async", async_call)
        source = kb_dir / "wiki" / "sources" / f"{doc}.md"
        source.write_text("text", encoding="utf-8")
        outcome = asyncio.run(compiler.compile_short_doc(doc, source, kb_dir, "fake/m"))
        assert outcome is not None and outcome.complete
        return seen

    return run


def _concept(kb_dir: Path) -> str:
    return (kb_dir / "wiki" / "concepts" / "attention.md").read_text(encoding="utf-8")


def test_create_for_an_existing_concept_is_done_as_an_update(tmp_path, compile_doc):
    compile_doc("doc1", _plan(["attention"]), _page("Text from doc1."))
    seen = compile_doc("doc2", _plan(["attention"]), _page("Text from doc1 and doc2."))

    page = _concept(tmp_path)
    assert 'sources: ["summaries/doc2.md", "summaries/doc1.md"]' in page
    # The model was asked to update, and it was given the current text.
    step, prompt = next(x for x in seen if "attention" in x[0])
    assert step == "update: attention"
    assert "Text from doc1." in prompt

    # Removing the second document leaves the page, with the first as its source.
    result = compiler.remove_doc_from_concept_pages(tmp_path / "wiki", "doc2")
    assert result["deleted"] == []
    assert 'sources: ["summaries/doc1.md"]' in _concept(tmp_path)


def test_a_concept_in_both_lists_is_generated_once(tmp_path, compile_doc):
    compile_doc("doc1", _plan(["attention"]), _page("Text from doc1."))
    seen = compile_doc("doc2", _plan(["attention"], update=["attention"]), _page("Both."))

    assert [step for step, _ in seen if "attention" in step] == ["update: attention"]
    assert 'sources: ["summaries/doc2.md", "summaries/doc1.md"]' in _concept(tmp_path)


def test_a_new_concept_is_still_created(tmp_path, compile_doc):
    seen = compile_doc("doc1", _plan(["attention"]), _page("Text from doc1."))

    assert [step for step, _ in seen if "attention" in step] == ["concept: attention"]
    assert 'sources: ["summaries/doc1.md"]' in _concept(tmp_path)
