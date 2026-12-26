"""Small findings of the review of search, questions and chat (#565)."""

from __future__ import annotations

import asyncio

import pytest
from test_chat_ollama import _ask, ollama  # noqa: F401  (a fixture)

from openkb.agent import tools
from openkb.agent.ollama_adapter import run_streamed_with_retry
from openkb.agent.query import run_query
from openkb.lint import find_missing_entries, find_orphans, run_structural_lint


@pytest.mark.parametrize("name", ["chart.emf", "figure.svg", "scan.tiff", "index.md", "noext"])
def test_a_file_that_is_no_picture_is_not_sent_as_one(tmp_path, name):
    (tmp_path / name).write_bytes(b"data")
    result = tools.read_wiki_image(name, str(tmp_path))
    assert result["type"] == "text"
    assert name in result["text"]


def test_a_picture_with_an_upper_case_suffix_is_still_sent(tmp_path):
    (tmp_path / "Фото.JPG").write_bytes(b"data")
    result = tools.read_wiki_image("Фото.JPG", str(tmp_path))
    assert result["image_url"].startswith("data:image/jpeg;base64,")


def _page(tmp_path, name: str, text: str) -> None:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("name", ["gpt-4.5", "версія-2.0", "node.js"])
def test_a_dot_in_a_page_name_does_not_give_another_page(tmp_path, name):
    _page(tmp_path, f"concepts/{name.rsplit('.', 1)[0]}.md", "the wrong page")
    result = tools.read_wiki_file(f"concepts/{name}", str(tmp_path))
    assert result == f"File not found: concepts/{name}"


def test_a_page_with_a_dot_in_its_name_is_read_without_md(tmp_path):
    _page(tmp_path, "concepts/gpt-4.md", "old")
    _page(tmp_path, "concepts/gpt-4.5.md", "new")
    assert tools.read_wiki_file("concepts/gpt-4.5", str(tmp_path)) == "new"


@pytest.mark.parametrize("suffix", [".pdf", ".DOCX", ".json"])
def test_a_document_suffix_still_leads_to_the_page(tmp_path, suffix):
    _page(tmp_path, "summaries/paper.md", "summary")
    assert tools.read_wiki_file(f"summaries/paper{suffix}", str(tmp_path)) == "summary"


BEFORE = "Let me look at the index."
AFTER = "Paris is the capital."
CALL = {"function": {"name": "list_directory", "arguments": {"directory": "concepts"}}}


def test_chat_keeps_text_around_a_tool_call_apart(kb_dir, ollama, capsys):  # noqa: F811
    answers, _ = ollama
    answers += [{"content": BEFORE, "tool_calls": [CALL]}, {"content": AFTER}]
    session = _ask(kb_dir, "What is the capital of France?")
    assert session.assistant_texts == [f"{BEFORE}\n\n{AFTER}"]
    # The screen shows one empty line between the tool line and the answer.
    assert f")\n\n{AFTER}" in capsys.readouterr().out


def test_query_keeps_text_around_a_tool_call_apart(kb_dir, ollama, capsys):  # noqa: F811
    answers, _ = ollama
    answers += [{"content": BEFORE, "tool_calls": [CALL]}, {"content": AFTER}]
    answer = asyncio.run(run_query("Столиця Франції?", kb_dir, "ollama/x", stream=True))
    assert answer == f"{BEFORE}\n\n{AFTER}"


def test_space_written_by_the_model_is_not_doubled(kb_dir, ollama, capsys):  # noqa: F811
    answers, _ = ollama
    answers += [{"content": f"{BEFORE}\n", "tool_calls": [CALL]}, {"content": AFTER}]
    assert _ask(kb_dir, "Capital?").assistant_texts == [f"{BEFORE}\n{AFTER}"]


def test_old_lint_reports_are_not_orphans(tmp_path):
    _page(tmp_path, "reports/lint_20260101.md", "Broken link [[concepts/alone]]")
    _page(tmp_path, "concepts/alone.md", "no links")
    # A report does not count as a page, and its quoted link does not count either.
    assert find_orphans(tmp_path) == ["concepts/alone"]


def test_system_files_in_raw_are_not_missing(kb_dir):
    for name in (".DS_Store", "._notes.pdf", "Thumbs.db", "desktop.ini", "звіт.pdf"):
        (kb_dir / "raw" / name).write_bytes(b"x")
    assert find_missing_entries(kb_dir / "raw", kb_dir / "wiki") == ["звіт.pdf"]
    assert ".DS_Store" not in run_structural_lint(kb_dir)


def test_the_unused_write_function_is_gone():
    assert not hasattr(tools, "write_wiki_file")


def test_a_streamed_run_is_started_without_a_loop(monkeypatch):
    """The loop returned in its first round, and never ran with a count below zero."""
    from agents import Runner

    monkeypatch.setattr(Runner, "run_streamed", lambda *args, **kwargs: "run")
    wrapper = run_streamed_with_retry(object(), "q", max_retries=-1, timeout=1.0)
    assert wrapper._result == "run"
