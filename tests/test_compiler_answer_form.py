"""Answers in the wrong form are neither dropped nor saved as raw JSON (#610)."""

from __future__ import annotations

import asyncio
import json

import pytest

import openkb.agent.compiler as compiler


@pytest.mark.parametrize(
    "raw",
    [
        "# Attention\n\nAttention is a mechanism. See [[summaries/doc]] and [[concepts/a]].",
        '# Attention\n\nIt uses weights {w1, w2} and "keys".',
        "[[concepts/a]] is related to this page.",
        "```markdown\n# Attention\n\nSee [[summaries/doc]].\n```",
    ],
)
def test_a_page_answered_in_markdown_is_taken_as_the_page(raw):
    assert compiler._page_fields(raw) == ("", raw, None)


def test_page_json_is_still_read():
    raw = json.dumps({"description": "A mechanism.", "content": "# Attention"})

    assert compiler._page_fields(raw)[:2] == ("A mechanism.", "# Attention")
    assert compiler._page_fields(f"```json\n{raw}\n```")[:2] == ("A mechanism.", "# Attention")
    assert compiler._page_fields(f"Here is the page:\n{raw}")[:2] == ("A mechanism.", "# Attention")


@pytest.mark.parametrize("raw", ['{"description": "d"}', '{"content": ""}', "[1, 2]", "[]"])
def test_page_json_without_text_is_still_an_empty_page(raw):
    assert compiler._page_fields(raw)[1] == ""


@pytest.fixture
def compile_doc(tmp_path, monkeypatch):
    kb_dir = tmp_path
    (kb_dir / ".openkb").mkdir()
    (kb_dir / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    for name in ("sources", "summaries", "concepts"):
        (kb_dir / "wiki" / name).mkdir(parents=True)
    source = kb_dir / "wiki" / "sources" / "doc.md"
    source.write_text("text", encoding="utf-8")
    monkeypatch.setattr(compiler, "_max_input_tokens", lambda model: None)

    def run(summary: str, rewrite: str) -> str:
        answers = {
            "summary": summary,
            "concepts-plan": json.dumps(
                {"concepts": {"create": [{"name": "a", "title": "A"}], "update": [], "related": []}}
            ),
            "summary-rewrite": rewrite,
        }
        page = json.dumps({"description": "d", "content": "Concept text"})

        def sync_call(model, messages, step, *args, **kwargs):
            return answers[step]

        async def async_call(model, messages, step, *args, **kwargs):
            return page

        monkeypatch.setattr(compiler, "_llm_call", sync_call)
        monkeypatch.setattr(compiler, "_llm_call_async", async_call)
        asyncio.run(compiler.compile_short_doc("doc", source, kb_dir, "fake/m"))
        return (kb_dir / "wiki" / "summaries" / "doc.md").read_text(encoding="utf-8")

    return run


def test_summary_under_another_key_is_not_saved_as_raw_json(compile_doc):
    text = compile_doc(json.dumps({"description": "About x.", "summary": "# The real summary"}), "")

    assert "# The real summary" in text
    assert 'description: "About x."' in text
    assert '{"description"' not in text


def test_summary_json_without_any_text_fails_the_compile(compile_doc):
    with pytest.raises(ValueError, match="without a usable 'content'"):
        compile_doc(json.dumps({"description": "About x.", "pages": 3}), "")


def test_summary_answered_in_markdown_is_taken_as_it_is(compile_doc):
    text = compile_doc("# Summary\n\nUses {a, b} and [[concepts/a]].", "")

    assert "# Summary\n\nUses {a, b} and [[concepts/a]]." in text


def test_summary_rewrite_answered_in_json_is_unwrapped(compile_doc):
    first = json.dumps({"description": "d", "content": "# First"})
    text = compile_doc(first, json.dumps({"description": "d", "content": "# Rewritten"}))

    assert "# Rewritten" in text
    assert '{"description"' not in text


def test_summary_rewrite_in_unknown_json_keeps_the_first_version(compile_doc):
    first = json.dumps({"description": "d", "content": "# First"})
    text = compile_doc(first, json.dumps({"result": "ok"}))

    assert "# First" in text
    assert '"result"' not in text


@pytest.mark.parametrize(
    "summary",
    [
        "[Договор аренды]\n\n# Условия\n\nДлинный текст о сроках.",
        "[1] Vaswani et al. wrote this.",
    ],
)
def test_summary_that_starts_with_a_bracket_is_saved_whole(compile_doc, summary):
    assert summary in compile_doc(summary, "")


@pytest.mark.parametrize(
    "rewrite",
    [
        "[Attention](https://noname099.xyz/a) is new.\n\n# Rewritten",
        'Here is the summary:\n{"description": "d", "content": "# Rewritten"}',
    ],
    ids=["link", "introduction"],
)
def test_summary_rewrite_in_these_forms_is_used(compile_doc, rewrite):
    text = compile_doc(json.dumps({"description": "d", "content": "# First"}), rewrite)

    assert "# Rewritten" in text
    assert "# First" not in text
    assert '{"description"' not in text


@pytest.mark.parametrize("intro", ["**Готово:**\n\n", "<think>Треба описати.</think>\n"])
def test_an_answer_behind_any_introduction_is_not_saved_as_raw_json(compile_doc, intro):
    answer = json.dumps(
        {"description": "Опис", "content": "# Договір\n\nТекст."}, ensure_ascii=False
    )
    text = compile_doc(f"{intro}```json\n{answer}\n```", "")

    assert "# Договір\n\nТекст." in text
    assert "```" not in text and '"content"' not in text
