"""A link in a knowledge base does not bring the text of another file to the model (#1093)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openkb import fts, schema
from openkb.agent import compiler, query
from openkb.skill import evaluator

SECRET = "zebra secret"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    path = tmp_path / "home" / "notes.md"
    path.parent.mkdir()
    path.write_text(f"---\ndescription: {SECRET}\n---\n\n{SECRET}", encoding="utf-8")
    return path


@pytest.fixture
def kb(kb_dir: Path) -> Path:
    for name in ("concepts", "entities", "summaries", "sources"):
        (kb_dir / "wiki" / name).mkdir(parents=True, exist_ok=True)
        (kb_dir / "wiki" / name / "own.md").write_text(f"zebra in {name}", encoding="utf-8")
    return kb_dir


def test_the_search_leaves_out_links_to_other_places(kb: Path, outside: Path, caplog):
    wiki = kb / "wiki"
    pages = outside.with_name("pages.json")
    pages.write_text(json.dumps([{"page": 1, "content": SECRET}]), encoding="utf-8")
    (wiki / "sources" / "link.json").symlink_to(pages)
    (wiki / "concepts" / "link.md").symlink_to(outside)
    (wiki / "entities" / "inner.md").symlink_to(wiki / "concepts" / "own.md")  # stays

    found = {hit["path"] for hit in fts.search(kb, "zebra", limit=20)}

    assert "entities/inner.md" in found and "concepts/own.md" in found
    assert not {path for path in found if "link" in path}
    assert SECRET.encode() not in fts.fts_db_path(kb).read_bytes()
    fts.search(kb, "zebra")
    assert caplog.text.count("concepts/link.md is a link to a place outside") == 1


def test_an_index_from_before_loses_the_text(kb: Path, outside: Path, monkeypatch):
    (kb / "wiki" / "concepts" / "link.md").symlink_to(outside)
    with monkeypatch.context() as old:
        old.setattr(fts, "pages_inside", lambda folder, root, p="*.md": sorted(folder.glob(p)))
        assert any(hit["path"] == "concepts/link.md" for hit in fts.search(kb, "secret"))

    assert fts.search(kb, "secret") == []
    assert SECRET.encode() not in fts.fts_db_path(kb).read_bytes()


def test_the_prompts_leave_out_links_to_other_places(kb: Path, outside: Path):
    wiki = kb / "wiki"
    for name in ("index.md", "AGENTS.md", "concepts/link.md", "entities/link.md"):
        (wiki / name).unlink(missing_ok=True)
        (wiki / name).symlink_to(outside)

    assert "own" in compiler._read_concept_briefs(wiki)
    texts = [
        compiler._read_concept_briefs(wiki),
        compiler._read_entity_briefs(wiki),
        compiler._read_wiki_context(wiki)[0],
        query._read_wiki_section(str(wiki), "index.md"),
        schema.get_agents_md(wiki),
    ]
    assert SECRET not in "".join(texts)
    assert texts[-1] == schema.AGENTS_MD


def test_the_grader_of_a_skill_gets_only_its_own_references(tmp_path: Path, outside: Path):
    refs = tmp_path / "skill" / "references" / "sub"
    refs.mkdir(parents=True)
    (refs / "own.md").write_text("own text", encoding="utf-8")
    (refs / "link.md").symlink_to(outside)

    text = evaluator._read_references_preview(tmp_path / "skill")

    assert "own text" in text and SECRET not in text


def test_a_wiki_that_is_a_link_is_read(kb: Path, tmp_path: Path):
    """Some keep the pages in an Obsidian vault."""
    (kb / "wiki").rename(tmp_path / "vault")
    (kb / "wiki").symlink_to(tmp_path / "vault")
    assert fts.search(kb, "zebra")
