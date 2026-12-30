"""A long PDF whose model calls fail (#589), with the real PageIndex.

PageIndex goes on with an empty text when a call has failed ten times, so
OpenKB has to notice it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import litellm
import pymupdf
import pytest

from openkb.indexer import _check_summaries, index_long_document


def _answer(prompt: str) -> str:
    """What PageIndex needs to build a flat tree of a document without contents."""
    if "generate the tree structure" in prompt or "hierarchical tree structure" in prompt:
        items = [
            {
                "structure": str(n),
                "title": f"Chapter {n}",
                "start_index": f"<physical_index_{page}>",
                "physical_index": f"<physical_index_{page}>",
            }
            for n, page in ((1, 1), (2, 9), (3, 17))
        ]
        return json.dumps(items)
    if _is_summary(prompt):
        return json.dumps({"summary": "What this part of the document is about."})
    return json.dumps({"toc_detected": "no", "answer": "yes", "start_begin": "yes"})


def _is_summary(prompt: str) -> bool:
    return "generate a concise description of everything that is covered" in prompt


class _Model:
    def __init__(self, fails, empty):
        self.fails, self.empty, self.calls = fails, empty, 0

    def __call__(self, *, messages, **kwargs):
        self.calls += 1
        prompt = messages[-1]["content"]
        if self.fails(prompt):
            raise litellm.AuthenticationError("wrong key", llm_provider="x", model="x")
        message = SimpleNamespace(content="" if self.empty(prompt) else _answer(prompt))
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    async def acompletion(self, **kwargs):
        return self(**kwargs)


@pytest.fixture
def index(kb_dir, monkeypatch, real_model_check):
    monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "x")

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr("pageindex.utils.time.sleep", lambda _seconds: None)
    monkeypatch.setattr("pageindex.utils.asyncio.sleep", no_wait)
    pdf = pymupdf.open()
    for number in range(1, 26):
        chapter = {1: "Chapter 1", 9: "Chapter 2", 17: "Chapter 3"}.get(number, "")
        pdf.new_page().insert_text(
            (72, 72),
            f"{chapter}\n"
            + "\n".join(f"Line {n} of page {number} says something." for n in range(40)),
        )
    path = kb_dir / "raw" / "long.pdf"
    pdf.save(path)

    def run(fails, empty=lambda prompt: False):
        model = _Model(fails, empty)
        monkeypatch.setattr(litellm, "completion", model)
        monkeypatch.setattr(litellm, "acompletion", model.acompletion)
        return model, lambda: index_long_document(path, kb_dir)

    return run


def test_a_working_model_adds_the_document(index, kb_dir):
    _, run = index(lambda prompt: False)
    run()
    assert "Summary: " in (kb_dir / "wiki" / "summaries" / "long.md").read_text("utf-8")


def test_failed_summaries_refuse_the_document(index, kb_dir):
    _, run = index(_is_summary)
    with pytest.raises(RuntimeError, match="Failed to index long.pdf: .*wrong key"):
        run()
    assert not (kb_dir / "wiki" / "summaries" / "long.md").exists()

    # Nothing stays in PageIndex, so the next try indexes the document again.
    _, run = index(lambda prompt: False)
    run()
    assert "What this part" in (kb_dir / "wiki" / "summaries" / "long.md").read_text("utf-8")
    assert list((kb_dir / ".openkb" / "staging").iterdir()) == []


def test_summaries_that_are_only_the_start_of_the_text_refuse_the_document(index, kb_dir):
    """When a summary call gives nothing, PageIndex puts the first characters
    of the section there instead. Two of three sections like that: refused."""
    _, run = index(
        lambda prompt: False,
        empty=lambda prompt: _is_summary(prompt) and "Chapter 1" not in prompt,
    )
    with pytest.raises(RuntimeError, match="no summary for 2 of 3 sections"):
        run()
    assert not (kb_dir / "wiki" / "summaries" / "long.md").exists()


def test_a_wrong_key_ends_after_one_call(index):
    model, run = index(lambda prompt: True)
    with pytest.raises(RuntimeError, match="does not answer: .*wrong key"):
        run()
    assert model.calls == 1


def test_single_gaps_give_a_warning(capsys):
    long_text = "word " * 400
    nodes = [
        {"text": "t", "summary": "a"},
        {"text": "short section", "summary": "short section"},  # its own summary: fine
        {"text": long_text, "summary": long_text.strip()[:600]},  # stand-in
    ]
    _check_summaries([{"text": "t", "summary": "x", "nodes": nodes}, {"text": " "}])
    assert "gave no summary for 1 of 4 sections" in capsys.readouterr().out


def test_subsection_titles_instead_of_a_summary_count_as_missing(capsys):
    children = [
        {"title": "One", "text": "t", "summary": "a"},
        {"title": "Two", "text": "t", "summary": "b"},
    ]
    _check_summaries(
        [{"text": "t", "summary": "One; Two", "nodes": children}, {"text": "t", "summary": "c"}]
    )
    assert "gave no summary for 1 of 4 sections" in capsys.readouterr().out


@pytest.fixture
def add_over_rest(kb_dir, tmp_path, monkeypatch):
    """Upload ``long.pdf`` as the web interface does; the wiki pages are not compiled."""
    from openkb.agent.compiler import CompileOutcome
    from openkb.cli import _add_for_api

    async def compiled(*args, **kwargs):
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.cli.compile_long_doc", compiled, raising=False)
    monkeypatch.setattr("openkb.agent.compiler.compile_long_doc", compiled)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)

    def run():
        upload = tmp_path / "long.pdf"
        (kb_dir / "raw" / "long.pdf").replace(upload)
        return _add_for_api(upload, kb_dir)

    return run


def test_a_rest_add_with_a_single_gap_returns_the_warning(index, add_over_rest):
    """The web interface learns about the missing summary, not only the server output (#991)."""
    index(lambda prompt: False, empty=lambda prompt: _is_summary(prompt) and "Chapter 3" in prompt)
    result = add_over_rest()
    assert (result.status, result.warning_code) == ("added", "summaries_missing")
    assert result.warning_details == {"missing": "1", "sections": "3"}
    assert "no summary for 1 of 3 sections" in result.message


def test_a_rest_add_without_most_summaries_says_why(index, add_over_rest):
    index(lambda prompt: False, empty=_is_summary)
    result = add_over_rest()
    assert (result.status, result.reason_code) == ("failed", "no_summaries")
    assert "choose another model" in result.message


def test_most_but_not_all_summaries_missing_has_the_same_reason(index, add_over_rest):
    index(
        lambda prompt: False,
        empty=lambda prompt: _is_summary(prompt) and "Chapter 1" not in prompt,
    )
    assert add_over_rest().reason_code == "no_summaries"


@pytest.mark.parametrize("modes", [("flash", "standard"), ("standard", "flash")])
def test_the_reason_is_the_one_of_the_mode_that_could_read_the_file(
    index, add_over_rest, monkeypatch, modes
):
    index(_is_summary)
    monkeypatch.setattr("openkb.indexer._local_modes", lambda path: modes)
    assert add_over_rest().reason_code == "model_key"
