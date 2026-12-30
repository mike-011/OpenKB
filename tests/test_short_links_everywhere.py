"""Short links such as ``[[attention]]`` outside ``lint --fix`` (#661, #662, #679).

Saving a page, deleting a page, the graph and the lint count follow the rule of
#563: a short link names the one page that has this file name.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.agent.chat import _save_transcript
from openkb.agent.chat_session import ChatSession
from openkb.agent.compiler import compile_short_doc
from openkb.cli import cli, run_lint_report, save_exploration
from openkb.lint import find_broken_links, fix_broken_links
from openkb.page_ops import delete_wiki_page, edit_wiki_page, page_link_context
from openkb.visualize import build_graph

NAMES = ["attention", "внимание", "увага"]
each_language = pytest.mark.parametrize("name", NAMES)


def _write(wiki: Path, pages: dict[str, str]) -> None:
    for name, text in pages.items():
        path = wiki / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _read(wiki: Path, page: str) -> str:
    return (wiki / f"{page}.md").read_text(encoding="utf-8")


def _answer(name: str) -> str:
    return f"see [[{name}]], [[{name.title()}|alias]] and [[no-page]]"


def _saved(name: str) -> str:
    return f"see [[concepts/{name}]], [[concepts/{name}|alias]] and no page"


# --- #661: page editor -------------------------------------------------------


@each_language
def test_page_editor_keeps_a_short_link(kb_dir, name):
    _write(kb_dir / "wiki", {f"concepts/{name}": "# Page\n", "concepts/b": "old"})
    result = edit_wiki_page(kb_dir, "concepts/b", _answer(name))
    assert _read(kb_dir / "wiki", "concepts/b") == _saved(name)
    assert result["ghosts_stripped"] == ["no-page"]


@each_language
def test_page_editor_leaves_a_link_that_several_pages_match(kb_dir, name):
    pages = dict.fromkeys([f"concepts/{name}", f"entities/{name}", "concepts/b"], "# Page\n")
    _write(kb_dir / "wiki", pages)
    result = edit_wiki_page(kb_dir, "concepts/b", f"see [[{name}]]")
    assert _read(kb_dir / "wiki", "concepts/b") == f"see [[{name}]]"
    assert result["ghosts_stripped"] == []


def test_page_editor_keeps_a_link_to_a_saved_answer(kb_dir):
    _write(kb_dir / "wiki", {"explorations/ответ": "# Ответ\n", "concepts/b": "old"})
    edit_wiki_page(kb_dir, "concepts/b", "see [[explorations/ответ]]")
    assert _read(kb_dir / "wiki", "concepts/b") == "see [[explorations/ответ]]"


# --- #661: saved answers and chat transcripts --------------------------------


@each_language
def test_query_save_keeps_a_short_link(kb_dir, name):
    async def fake_run_query(*_args, **_kwargs):
        return _answer(name)

    _write(kb_dir / "wiki", {f"concepts/{name}": "# Page\n"})
    with (
        patch("openkb.agent.query.run_query", side_effect=fake_run_query),
        patch("openkb.cli._setup_llm_key"),
    ):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "query", "What is it", "--save"])
    assert result.exit_code == 0, result.output
    assert _saved(name) in _read(kb_dir / "wiki", "explorations/what-is-it")


@each_language
def test_answer_saved_over_the_api_keeps_a_short_link(kb_dir, name):
    _write(kb_dir / "wiki", {f"concepts/{name}": "# Page\n"})
    path = save_exploration(kb_dir, "What is it", _answer(name))
    assert path is not None
    assert _saved(name) in path.read_text(encoding="utf-8")


@each_language
def test_chat_transcript_keeps_a_short_link(kb_dir, name):
    _write(kb_dir / "wiki", {f"concepts/{name}": "# Page\n"})
    session = ChatSession.new(kb_dir, "gpt-4o-mini", "en")
    session.record_turn("first", _answer(name), [])
    session.record_turn("second", _answer(name), [])
    text = _save_transcript(kb_dir, session, "talk").read_text(encoding="utf-8")
    assert text.count(_saved(name)) == 2


# --- #661: compiler ----------------------------------------------------------


def _compile(kb_dir: Path, summary: str, plan: str, rewrite: str = "", page: str = "") -> None:
    """Compile one document with a model that gives fixed answers."""

    def chunk(text: str) -> list:
        choice = SimpleNamespace(
            delta=SimpleNamespace(content=text),
            message=SimpleNamespace(content=text),
            finish_reason="stop",
        )
        usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, prompt_tokens_details=None)
        return [SimpleNamespace(choices=[choice], usage=usage)]

    answers = iter([json.dumps({"description": "d", "content": summary}), plan, rewrite])

    async def page_answer(*_args, **_kwargs):
        return chunk(json.dumps({"description": "d", "content": page}))

    source = kb_dir / "wiki" / "sources" / "doc.md"
    source.write_text("Body.", encoding="utf-8")
    _write(kb_dir / "wiki", {"index": "# Index\n\n## Documents\n\n## Concepts\n\n## Entities\n"})
    with patch("openkb.agent.compiler.litellm") as model:
        model.completion.side_effect = lambda *_a, **_k: chunk(next(answers))
        model.acompletion = page_answer
        asyncio.run(compile_short_doc("doc", source, kb_dir, "gpt-4o-mini"))


PLAN = json.dumps(
    {
        "concepts": {"create": [{"name": "нова-сторінка", "title": "Нова"}]},
        "entities": {"create": [{"name": "Київ", "title": "Київ", "type": "place"}]},
    }
)
NEW = " [[нова-сторінка]] [[київ]]"
NEW_SAVED = " [[concepts/нова-сторінка]] [[entities/Київ]]"


@each_language
def test_compiler_keeps_short_links_in_all_pages(kb_dir, name):
    """Links to pages on disk and to pages that this run creates."""
    wiki = kb_dir / "wiki"
    _write(wiki, {f"concepts/{name}": "# Page\n"})
    text = _answer(name) + NEW
    _compile(kb_dir, "first version", PLAN, rewrite=text, page=text)
    for page in ("concepts/нова-сторінка", "entities/Київ", "summaries/doc"):
        assert _saved(name) + NEW_SAVED in _read(wiki, page), page


@pytest.mark.parametrize("plan", [PLAN, "not json"], ids=["empty-rewrite", "bad-plan"])
@each_language
def test_compiler_keeps_short_links_in_the_first_summary(kb_dir, name, plan):
    """The first version of the summary is saved when a later answer is unusable."""
    _write(kb_dir / "wiki", {f"concepts/{name}": "# Page\n"})
    _compile(kb_dir, _answer(name), plan, page="text")
    assert _saved(name) in _read(kb_dir / "wiki", "summaries/doc")


# --- #662, item 1: deleting a page -------------------------------------------


@each_language
def test_deleting_a_page_turns_short_links_to_it_into_text(kb_dir, name):
    wiki = kb_dir / "wiki"
    _write(wiki, {f"concepts/{name}": "# Page\n", "explorations/note": f"see [[{name}]]"})
    preview = delete_wiki_page(kb_dir, f"concepts/{name}", dry_run=True)
    assert preview["backlinks"] == ["explorations/note"]
    result = delete_wiki_page(kb_dir, f"concepts/{name}")
    assert result["backlinks"] == ["explorations/note"]
    assert _read(wiki, "explorations/note") == f"see {name}"


def test_deleting_one_of_two_pages_leaves_the_short_link(kb_dir):
    """The link does not name the deleted page, and still works afterwards."""
    wiki = kb_dir / "wiki"
    _write(wiki, dict.fromkeys(["concepts/увага", "entities/увага"], "# Page\n"))
    _write(wiki, {"explorations/note": "see [[увага]]"})
    assert delete_wiki_page(kb_dir, "concepts/увага")["backlinks"] == []
    assert _read(wiki, "explorations/note") == "see [[увага]]"


@each_language
def test_link_panel_of_the_editor_shows_short_links(kb_dir, name):
    _write(kb_dir / "wiki", {f"concepts/{name}": "# Page\n", "concepts/b": f"[[{name}]]"})
    assert page_link_context(kb_dir, "concepts/b")["outlinks"] == [f"concepts/{name}"]
    assert page_link_context(kb_dir, f"concepts/{name}")["backlinks"] == ["concepts/b"]


# --- #662, item 2: graph -----------------------------------------------------


@each_language
def test_graph_draws_an_edge_for_a_short_link(tmp_path, name):
    _write(tmp_path, {f"concepts/{name}": "# Page\n", "concepts/b": f"[[{name}]]"})
    edges = build_graph(tmp_path)["edges"]
    assert edges == [{"source": "concepts/b", "target": f"concepts/{name}"}]


def test_graph_draws_no_edge_when_several_pages_match(tmp_path):
    _write(tmp_path, dict.fromkeys(["concepts/увага", "entities/увага"], "# Page\n"))
    _write(tmp_path, {"concepts/b": "[[увага]]"})
    assert build_graph(tmp_path)["edges"] == []


# --- #662, item 3: count of `lint --fix` -------------------------------------


@pytest.mark.parametrize(
    ("note", "count"),
    [
        ("[[attention]] [[внимание|фокус]] [[увага]]", 3),
        ("[[внимание]] [[no-page]] [[concepts/увага]]", 2),
        ("[[no-page]]", 1),
    ],
)
def test_lint_fix_counts_rewritten_links(kb_dir, note, count):
    pages = {**dict.fromkeys((f"concepts/{n}" for n in NAMES), "# Page\n"), "concepts/b": note}
    expected = f"Fixed {count} wikilink(s) across 1 file(s)."

    _write(kb_dir / "wiki", pages)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "lint", "--fix"])
    assert expected in result.output

    _write(kb_dir / "wiki", pages)
    report = asyncio.run(run_lint_report(kb_dir, fix=True))
    assert report["message"].startswith(expected)
    assert report["lint_ghosts_removed"] == note.count("no-page")


# --- #679: the text and the summary of a document share the name -------------

DOCUMENTS = ["paper", "статья", "стаття"]
each_document = pytest.mark.parametrize("doc", DOCUMENTS)


def _write_document(wiki: Path, doc: str, note: str) -> None:
    _write(wiki, {f"sources/{doc}": "text", f"summaries/{doc}": "# Summary\n", "concepts/b": note})


@each_document
def test_lint_fix_writes_out_a_link_to_a_document(tmp_path, doc):
    _write_document(tmp_path, doc, f"[[{doc}]] [[{doc.title()}|alias]] [[sources/{doc}]]")
    fix_broken_links(tmp_path)
    expected = f"[[summaries/{doc}]] [[summaries/{doc}|alias]] [[sources/{doc}]]"
    assert _read(tmp_path, "concepts/b") == expected


@each_document
def test_saving_writes_out_a_link_to_a_document(kb_dir, doc):
    wiki = kb_dir / "wiki"
    _write_document(wiki, doc, "old")
    edit_wiki_page(kb_dir, "concepts/b", f"[[{doc}]]")
    assert _read(wiki, "concepts/b") == f"[[summaries/{doc}]]"
    path = save_exploration(kb_dir, "What is it", f"[[{doc}]]")
    assert path is not None
    assert f"[[summaries/{doc}]]" in path.read_text(encoding="utf-8")


def test_compiler_writes_out_a_link_to_the_new_document(kb_dir):
    """The summary is not on disk yet when the pages are cleaned."""
    _compile(kb_dir, "first version", PLAN, rewrite="text", page="see [[doc]]")
    assert "see [[summaries/doc]]" in _read(kb_dir / "wiki", "concepts/нова-сторінка")


@each_document
def test_graph_draws_an_edge_to_the_summary(tmp_path, doc):
    _write_document(tmp_path, doc, f"[[{doc}]]")
    edges = build_graph(tmp_path)["edges"]
    assert edges == [{"source": "concepts/b", "target": f"summaries/{doc}"}]


@each_language
@pytest.mark.parametrize("folder", ["sources", "reports"])
def test_deleting_a_page_that_shares_its_name_with_a_generated_file(kb_dir, name, folder):
    """The link names the page, not the file, so it is a backlink."""
    wiki = kb_dir / "wiki"
    _write(wiki, {f"concepts/{name}": "# Page\n", f"{folder}/{name}": "text"})
    _write(wiki, {"concepts/b": f"[[{name}]]"})
    _write(wiki, {"concepts/c": f"[[{name}]] [[{folder}/{name}]]"})
    assert delete_wiki_page(kb_dir, f"concepts/{name}")["backlinks"] == ["concepts/b", "concepts/c"]
    # The word stays as text; only a link that names the file still leads to it (#877).
    assert _read(wiki, "concepts/b") == name
    assert _read(wiki, "concepts/c") == f"{name} [[{folder}/{name}]]"


@each_document
def test_two_wiki_pages_with_the_name_stay_ambiguous(tmp_path, doc):
    _write_document(tmp_path, doc, f"[[{doc}]]")
    _write(tmp_path, {f"concepts/{doc}": "# Page\n"})
    assert fix_broken_links(tmp_path) == (0, 0)
    assert _read(tmp_path, "concepts/b") == f"[[{doc}]]"
    assert build_graph(tmp_path)["edges"] == []


@each_document
def test_a_name_that_only_sources_has_resolves_to_it(tmp_path, doc):
    _write(tmp_path, {f"sources/{doc}": "text", "concepts/b": f"[[{doc}]]"})
    fix_broken_links(tmp_path)
    assert _read(tmp_path, "concepts/b") == f"[[sources/{doc}]]"
    assert find_broken_links(tmp_path) == []
