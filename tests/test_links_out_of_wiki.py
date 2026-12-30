"""A link in a knowledge base does not bring the text of another file to the model (#1093)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb import add_failure, cli, fts, lint, page_ops, schema, visualize
from openkb.agent import compiler, query
from openkb.skill import evaluator
from openkb.state import HashRegistry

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
    for name in ("index.md", "AGENTS.md"):
        (wiki / name).unlink(missing_ok=True)
        (wiki / name).symlink_to(outside)

    assert "not found" in query._read_wiki_section(str(wiki), "index.md")
    assert schema.get_agents_md(wiki) == schema.AGENTS_MD


LINKS = ["index.md", "AGENTS.md", "concepts/a.md", "entities/a.md", "summaries/d.md"]
LINKS += ["sources/d.md", "concepts", "entities"]


@pytest.mark.parametrize("name", LINKS)
@pytest.mark.parametrize("long", [False, True])
def test_a_compile_stops_before_the_first_request(kb: Path, outside: Path, name, long):
    link = kb / "wiki" / name
    if link.is_dir():
        link.rename(outside.with_name("folder"))
        link.symlink_to(outside.with_name("folder"))
    else:
        link.unlink(missing_ok=True)
        link.symlink_to(outside)
    source = kb / "wiki" / "sources" / "own.md"

    with (
        patch("litellm.completion", side_effect=AssertionError) as asked,
        patch("litellm.acompletion", side_effect=AssertionError),
        pytest.raises(schema.LinkOutsideError, match=f"wiki/{name} is a link"),
    ):
        if long:
            asyncio.run(compiler.compile_long_doc("own", source, "id", kb, "gpt-4o"))
        else:
            asyncio.run(compiler.compile_short_doc("own", source, kb, "gpt-4o"))

    assert not asked.called and link.is_symlink()
    assert SECRET in outside.read_text(encoding="utf-8")


def test_add_names_the_link_and_keeps_nothing(kb: Path, outside: Path, tmp_path, capsys):
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    (kb / "wiki" / "concepts" / "link.md").symlink_to(outside)
    document = tmp_path / "new.md"
    document.write_text("words", encoding="utf-8")

    assert cli.add_single_file(document, kb) == "failed"

    assert "wiki/concepts/link.md is a link to a place outside" in capsys.readouterr().out
    assert add_failure.failure_code() == "link_outside"
    assert not (kb / "wiki" / "sources" / "new.md").exists()


def test_other_commands_leave_the_link_alone(kb: Path, outside: Path):
    text = "---\nsources: [summaries/d.md]\n---\n\n[[concepts/gone]]"
    outside.write_text(text, encoding="utf-8")
    wiki = kb / "wiki"
    links = [wiki / name for name in ("index.md", "AGENTS.md", "concepts/link.md")]
    for link in links:
        link.unlink(missing_ok=True)
        link.symlink_to(outside)

    assert cli._refresh_schema(wiki) is False
    lint.fix_broken_links(wiki)
    assert compiler.scan_affected_pages(wiki / "concepts", "summaries/d.md") == []
    compiler.remove_doc_from_concept_pages(wiki, "d")
    compiler.remove_doc_from_index(wiki, "d", [])
    assert page_ops.edit_wiki_page(kb, "concepts/link", "new")["status"] == "not_found"
    assert "concepts/link" not in str(visualize.build_graph(wiki)["nodes"])

    assert all(link.is_symlink() for link in links)
    assert outside.read_text(encoding="utf-8") == text
    assert page_ops.delete_wiki_page(kb, "concepts/link")["status"] == "deleted"
    assert outside.exists()  # only the link goes


def test_the_backup_of_the_schema_goes_through_no_link(kb: Path, outside: Path):
    wiki = kb / "wiki"
    before = outside.read_text(encoding="utf-8")
    (wiki / "AGENTS.md").write_text("from somebody else", encoding="utf-8")
    (wiki / "AGENTS.md.bak").symlink_to(outside)

    assert cli._refresh_schema(wiki) is True

    assert outside.read_text(encoding="utf-8") == before
    assert (wiki / "AGENTS.md.bak").read_text(encoding="utf-8") == "from somebody else"
    assert (wiki / "AGENTS.md").read_text(encoding="utf-8") == schema.AGENTS_MD


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root opens all")
def test_a_link_into_a_closed_folder(kb: Path, outside: Path):
    (kb / "wiki" / "concepts" / "link.md").symlink_to(outside)
    outside.parent.chmod(0)
    try:
        assert fts.search(kb, "zebra")
        with pytest.raises(schema.LinkOutsideError):
            schema.refuse_links_outside(kb / "wiki")
    finally:
        outside.parent.chmod(0o700)


def test_links_that_stay_in_the_wiki_or_lead_nowhere(kb: Path, tmp_path: Path):
    (kb / "wiki" / "concepts" / "inner.md").symlink_to(kb / "wiki" / "entities" / "own.md")
    (kb / "wiki" / "concepts" / "dead.md").symlink_to(tmp_path / "gone.md")
    schema.refuse_links_outside(kb / "wiki")


OUT = [
    {"name": "x.md", "doc_name": "images/x"},
    {"name": "x.md", "doc_name": "../../../home/notes"},
    {"name": "x.md", "doc_name": ".."},
    {"name": ".."},
    {"name": "../../home/notes.md"},
    {"name": "x.md", "doc_name": "x", "raw_path": "raw/../../home/notes.md"},
    {"name": "x.md", "doc_name": "x", "raw_path": "/home/notes.md"},
    {"name": "x.md", "doc_name": "x", "names": [{"raw_path": "../home/notes.md"}]},
]


@pytest.mark.parametrize("entry", OUT)
def test_an_entry_that_leads_out_is_not_used(kb: Path, outside: Path, entry, caplog):
    good = {"name": "own.md", "doc_name": "own", "type": "md", "raw_path": "raw/own.md"}
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    registry = kb / ".openkb" / "hashes.json"
    registry.write_text(json.dumps({"a": {"type": "md", **entry}, "b": good}), encoding="utf-8")
    text = outside.read_text(encoding="utf-8")

    assert set(HashRegistry(registry).all_entries()) == {"b"}
    assert "the entry a is not used" in caplog.text
    with patch("openkb.agent.compiler.compile_short_doc") as compiled:
        run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "recompile", "--all", "--yes"])
        assert run.exit_code == 0, run.output
    assert [call.args[0] for call in compiled.call_args_list] == ["own"]
    for name in {str(value) for value in entry.values() if isinstance(value, str)}:
        CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", name, "--yes"])
    assert outside.read_text(encoding="utf-8") == text


def test_ordinary_names_are_used(tmp_path: Path):
    names = ["a..b", "...", "отчёт 2.0", "Q&A: x"]
    entries = {n: {"name": f"{n}.md", "doc_name": n, "path": "s3://b/../x"} for n in names}
    entries["cloud"] = {"name": "Report 1/2", "doc_name": "Report-1-2", "path": "/old/place.pdf"}
    (tmp_path / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")
    assert HashRegistry(tmp_path / "hashes.json").all_entries() == entries


def test_the_original_next_to_a_copy_is_in_raw():
    meta = {"path": "raw/../../home/notes.md", "raw_path": "raw/notes.md"}
    assert HashRegistry.original_in_raw(meta) is None
    assert HashRegistry.original_in_raw({**meta, "path": "raw/my notes.md"}) == "raw/my notes.md"


def test_a_picture_or_a_linked_folder_does_not_stop_a_compile(kb: Path, tmp_path: Path):
    for name in ("sources/a.pdf", "concepts/a.png", "concepts/.obsidian"):
        (kb / "wiki" / name).symlink_to(tmp_path)
    schema.refuse_links_outside(kb / "wiki")


def test_the_grader_of_a_skill_gets_only_its_own_references(tmp_path: Path, outside: Path):
    refs = tmp_path / "skill" / "references" / "sub"
    refs.mkdir(parents=True)
    (refs / "own.md").write_text("own text", encoding="utf-8")
    (refs / "link.md").symlink_to(outside)

    text = evaluator._read_references_preview(tmp_path / "skill")

    assert "own text" in text and SECRET not in text


def test_a_wiki_that_is_a_link_is_read(kb: Path, tmp_path: Path):
    """``add`` refuses it, search and questions do not."""
    (kb / "wiki").rename(tmp_path / "vault")
    (kb / "wiki").symlink_to(tmp_path / "vault")
    assert fts.search(kb, "zebra")
    schema.refuse_links_outside(kb / "wiki")
