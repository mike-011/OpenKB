"""A link in a knowledge base does not bring the text of another file to the model (#1093)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb import add_failure, cli, fts, lint, page_ops, schema, visualize
from openkb.agent import compiler, query
from openkb.converter import _registry_path
from openkb.removed_text import RemovalFailedError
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


PATHS = [
    {"name": "x.md", "doc_name": "images/x"},
    {"name": "x.md", "doc_name": "../../../home/notes"},
    {"name": "x.md", "doc_name": ".."},
    {"name": ".."},
]


@pytest.mark.parametrize("entry", PATHS)
def test_an_entry_whose_document_name_is_a_path_is_not_used(kb: Path, entry, caplog):
    good = {"name": "own.md", "doc_name": "own", "type": "md", "raw_path": "raw/own.md"}
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    path = kb / ".openkb" / "hashes.json"
    path.write_text(json.dumps({"a": {"type": "md", **entry}, "b": good}), encoding="utf-8")

    registry = HashRegistry(path)
    assert set(registry.all_entries()) == {"b"}
    assert "the entry a is not used" in caplog.text
    with patch("openkb.agent.compiler.compile_short_doc") as compiled:
        run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "recompile", "--all", "--yes"])
        assert run.exit_code == 0, run.output
    assert [call.args[0] for call in compiled.call_args_list] == ["own"]

    registry.add("c", good)
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"a", "b", "c"}


def test_other_entries_are_used(tmp_path: Path):
    names = ["a..b", "...", "отчёт 2.0", "Q&A: x"]
    entries = {n: {"name": f"{n}.md", "doc_name": n, "path": "s3://b/../x"} for n in names}
    entries["cloud"] = {"name": "/Report 1/2", "doc_name": "Report-1-2"}
    entries["linked raw/ in 0.4"] = {"name": "x.md", "doc_name": "x", "raw_path": "/data/x.md"}
    (tmp_path / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")
    assert HashRegistry(tmp_path / "hashes.json").all_entries() == entries


@pytest.mark.parametrize(
    "raw_path", ["home/notes.md", "raw/../home/notes.md", "raw", "raw/f/notes.md"]
)
def test_remove_deletes_nothing_elsewhere(kb: Path, outside: Path, raw_path):
    # The entry knows the content, so the file does not count as edited by hand (#908).
    content = HashRegistry.hash_file(outside)
    _registry_with(kb, {"raw_path": raw_path, "original_hash": content})
    (kb / "raw").mkdir(exist_ok=True)
    (kb / "raw" / "other.md").write_text("other", encoding="utf-8")
    (kb / "raw" / "f").symlink_to(outside.parent)

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", "own", "--yes"])

    assert run.exit_code != 0 and "in none of the folders" in run.output, run.output
    assert outside.exists() and (kb / "raw" / "other.md").exists()
    assert (kb / "wiki" / "summaries" / "own.md").exists()


@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("over_rest", [False, True])
def test_the_removal_of_one_name_deletes_nothing_elsewhere(kb, outside, absolute, over_rest):
    raw_path = str(outside) if absolute else "home/notes.md"
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    entry = {"name": "own.md", "doc_name": "own", "type": "md"}
    entry["names"] = [{"name": "x.md", "path": "raw/x.md", "raw_path": raw_path}]
    entries = {HashRegistry.hash_file(outside): entry}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    if over_rest:
        with pytest.raises(RemovalFailedError, match="in none of the folders"):
            cli.run_remove_for_api(kb, "x.md")
    else:
        run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", "x.md", "--yes"])
        assert run.exit_code != 0 and "in none of the folders" in run.output, run.output

    assert outside.exists()
    assert HashRegistry(kb / ".openkb" / "hashes.json").all_entries() == entries


def test_remove_follows_no_pageindex_id_to_another_place(kb: Path, outside: Path):
    _registry_with(kb, {"type": "long_pdf", "doc_id": "../../../x"})
    (kb / ".openkb" / "files" / "default").mkdir(parents=True)
    (kb / ".openkb" / "pageindex.db").touch()
    (kb / "x-notes.md").write_text("mine", encoding="utf-8")

    CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", "own", "--yes"])

    assert (kb / "x-notes.md").exists()


@pytest.mark.parametrize("linked", ["files", "files/default"])
def test_remove_deletes_nothing_behind_a_linked_pageindex_folder(kb: Path, tmp_path: Path, linked):
    _registry_with(kb, {"type": "long_pdf", "doc_id": "thesis"})
    documents = tmp_path / "home" / "default"
    documents.mkdir(parents=True)
    (documents / "thesis.md").write_text("mine", encoding="utf-8")
    link = kb / ".openkb" / linked
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(documents.parent if linked == "files" else documents)
    (kb / ".openkb" / "pageindex.db").touch()

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", "own", "--yes"])

    assert (
        run.exit_code != 0 and f"{link.relative_to(kb)} is a link to another place" in run.output
    ), run.output
    assert (documents / "thesis.md").exists()


@pytest.mark.parametrize(
    "doc_id",
    ["../../../raw/ot", "/", "../default/0f", "../../files/default/0f", "0", "*", "0f9e.pdf"],
)
def test_remove_deletes_no_other_document_by_a_pageindex_id(kb: Path, doc_id):
    _registry_with(kb, {"type": "long_pdf", "doc_id": doc_id})
    stored = kb / ".openkb" / "files" / "default"
    (stored / "0f9e").mkdir(parents=True)
    (stored / "0f9e.pdf").touch()
    (kb / ".openkb" / "pageindex.db").touch()
    (kb / "raw").mkdir(exist_ok=True)
    (kb / "raw" / "other.md").write_text("other", encoding="utf-8")

    CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", "own", "--yes"])

    assert (kb / "raw" / "other.md").exists()
    assert sorted(p.name for p in stored.iterdir()) == ["0f9e", "0f9e.pdf"]


def test_an_absolute_raw_path_does_not_stop_a_removal(kb: Path, tmp_path_factory):
    outside = tmp_path_factory.mktemp("home") / "notes.md"
    outside.touch()
    _registry_with(kb, {"raw_path": str(outside)})

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", "own", "--yes"])

    assert run.exit_code == 0 and "outside of the knowledge base" in run.output, run.output
    assert outside.exists() and not (kb / "wiki" / "summaries" / "own.md").exists()


def _registry_with(kb: Path, entry: dict) -> None:
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    meta = {"name": "own.md", "doc_name": "own", "type": "md", **entry}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps({"b": meta}), encoding="utf-8")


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


@pytest.mark.parametrize("one_name", [False, True])
@pytest.mark.parametrize("raw_path", ["raw/other.md", "raw/../raw/other.md", "wiki/summaries/z.md"])
def test_remove_keeps_a_file_of_another_document(kb: Path, raw_path, one_name):
    """Also when the entry names the checksum of that file as its own (#1119)."""
    for path in ("raw/other.md", "wiki/summaries/z.md", "wiki/summaries/own.md"):
        (kb / path).parent.mkdir(parents=True, exist_ok=True)
        (kb / path).write_text(f"text of {path}", encoding="utf-8")
    content = HashRegistry.hash_file(kb / raw_path)
    own = {"name": "own.md", "doc_name": "own", "type": "md", "original_hash": content}
    if one_name:
        named = {"name": "x.md", "path": "x.md", "raw_path": raw_path, "original_hash": content}
        own["names"] = [named]
    else:
        own["raw_path"] = raw_path
    other = {"name": "other.md", "doc_name": "other", "type": "md", "raw_path": "raw/other.md"}
    _registry_with(kb, {})
    entries = {"b": own, HashRegistry.hash_file(kb / "raw" / "other.md"): other}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    name = "x.md" if one_name else "own.md"
    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", name, "--yes"])

    assert (kb / raw_path).read_text(encoding="utf-8").startswith("text of "), run.output
    left = HashRegistry(kb / ".openkb" / "hashes.json").all_entries()
    if "other" in raw_path:
        assert run.exit_code == 0 and "belongs to another document" in run.output, run.output
        assert len(left) == (2 if one_name else 1)
    else:
        assert run.exit_code == 1 and "in none of the folders" in run.output, run.output
        assert left == entries


OTHERS = {  # how another document can own a file in raw/
    "copy": ("raw/other.md", {"path": "other.md", "raw_path": "raw/other.md"}),
    "before 0.4": ("raw/other.md", {}),
    "original": ("raw/my other.md", {"path": "raw/my other.md", "raw_path": "raw/other.md"}),
}


@pytest.mark.parametrize("named", ["main", "further name", "original"])
@pytest.mark.parametrize("owned", OTHERS)
def test_remove_keeps_every_kind_of_file_of_another_document(kb: Path, owned, named):
    file, other = OTHERS[owned]
    (kb / "raw").mkdir(exist_ok=True)
    (kb / "raw" / "own.md").write_text("own", encoding="utf-8")
    (kb / file).write_text("text of the other", encoding="utf-8")
    own: dict = {"name": "own.md", "doc_name": "own", "type": "md", "raw_path": "raw/own.md"}
    content = HashRegistry.hash_file(kb / file)
    if named == "main":
        own["raw_path"] = file
    elif named == "original":
        own["path"] = file
    else:
        own["names"] = [{"name": "x.md", "path": "x.md", "raw_path": file}]
    others = {"name": Path(file).name, "doc_name": "other", "type": "md", **other}
    _registry_with(kb, {})
    entries = {content: own, "c" * 64: others}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", content, "--yes"])

    assert run.exit_code == 0 and "belongs to another document" in run.output, run.output
    assert (kb / file).exists()
    assert list(HashRegistry(kb / ".openkb" / "hashes.json").all_entries()) == ["c" * 64]


def test_an_imported_cloud_document_owns_no_file_in_raw(kb: Path):
    """It can have the same name as a file of the user."""
    (kb / "raw").mkdir(exist_ok=True)
    (kb / "raw" / "звіт.md").write_text("text", encoding="utf-8")
    content = HashRegistry.hash_file(kb / "raw" / "звіт.md")
    own = {"name": "звіт.md", "doc_name": "звіт", "type": "md", "raw_path": "raw/звіт.md"}
    cloud = {"name": "звіт.md", "doc_name": "звіт-1", "type": "pageindex_cloud", "origin": "cloud"}
    cloud |= {"path": "pageindex-cloud:pi-1", "doc_id": "pi-1"}
    _registry_with(kb, {})
    entries = {content: own, "c" * 64: cloud}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", content, "--yes"])

    assert run.exit_code == 0, run.output
    assert not (kb / "raw" / "звіт.md").exists()


def test_a_second_entry_of_the_same_document_keeps_no_file(kb: Path):
    (kb / "raw").mkdir(exist_ok=True)
    (kb / "raw" / "a.md").write_text("new", encoding="utf-8")
    entry = {"name": "a.md", "doc_name": "a", "type": "md", "raw_path": "raw/a.md"}
    content = HashRegistry.hash_file(kb / "raw" / "a.md")
    _registry_with(kb, {})
    entries = {"c" * 64: entry, content: entry}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", content, "--yes"])

    assert run.exit_code == 0, run.output
    assert not (kb / "raw" / "a.md").exists()


@pytest.mark.parametrize("stream", [False, True])
def test_a_refused_removal_over_rest_gives_the_reason(kb, outside, monkeypatch, stream):
    """And no path of the server (#1126)."""
    fastapi_testclient = pytest.importorskip("fastapi.testclient")
    from openkb.api import create_app
    from openkb.config import register_kb_alias

    monkeypatch.setenv("OPENKB_API_TOKEN", "t")
    content = HashRegistry.hash_file(outside)
    _registry_with(kb, {"raw_path": "home/notes.md", "original_hash": content})
    register_kb_alias("linked", kb)
    client = fastapi_testclient.TestClient(
        create_app(), base_url="http://localhost", raise_server_exceptions=False
    )
    body = {"kb": "linked", "identifier": "own", "stream": stream}
    answer = client.post("/api/v1/remove", json=body, headers={"Authorization": "Bearer t"})

    assert answer.status_code == (200 if stream else 409), answer.text
    assert "home/notes.md is in none of the folders" in answer.text
    assert str(kb) not in answer.text
    assert outside.exists()


def test_an_add_names_raw_as_a_link_before_it_converts(kb, tmp_path_factory, monkeypatch):
    place = tmp_path_factory.mktemp("disk")  # ``tmp_path`` is the knowledge base
    file = tmp_path_factory.mktemp("home") / "a.md"
    file.write_text("# A\n\ntext", encoding="utf-8")
    _registry_with(kb, {})
    (kb / "raw").rmdir() if (kb / "raw").exists() else None
    (kb / "raw").symlink_to(place)
    monkeypatch.setenv("LLM_API_KEY", "fake")

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(file)])

    assert run.exit_code == 1 and "raw/ is a link to a place outside" in run.output, run.output
    assert isinstance(run.exception, SystemExit)
    assert add_failure.failure_code() == "link_outside"
    assert not list(place.iterdir())
    assert not list((kb / ".openkb").glob("journal/*.json"))


def test_an_add_of_a_file_in_a_linked_raw_works(kb, tmp_path_factory, monkeypatch):
    """Nothing is copied then, so there is nothing to undo."""
    place = tmp_path_factory.mktemp("disk")
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    (kb / "raw").rmdir() if (kb / "raw").exists() else None
    (kb / "raw").symlink_to(place)
    monkeypatch.setenv("LLM_API_KEY", "fake")

    async def compiled(doc_name, source_path, kb_dir, *args, **kwargs):
        (kb / "wiki" / "summaries" / f"{doc_name}.md").write_text("page", encoding="utf-8")

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compiled)
    for text in ("first", "second"):
        (place / "a.md").write_text(text, encoding="utf-8")
        run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(kb / "raw" / "a.md")])
        assert run.exit_code == 0, run.output
        (entry,) = HashRegistry(kb / ".openkb" / "hashes.json").all_entries().values()
        page = kb / entry["source_path"]
        assert page.read_text(encoding="utf-8").strip() == text


def test_a_further_name_is_not_copied_through_a_linked_raw(kb, tmp_path_factory, monkeypatch):
    place, home = tmp_path_factory.mktemp("disk"), tmp_path_factory.mktemp("home")
    for file in (place / "n.md", home / "k.md"):
        file.write_text("the same text", encoding="utf-8")
    content = HashRegistry.hash_file(place / "n.md")
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    entry = {"name": "n.md", "doc_name": "n", "type": "md", "path": "raw/n.md"}
    entries = {content: {**entry, "raw_path": "raw/n.md"}}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")
    (kb / "raw").rmdir() if (kb / "raw").exists() else None
    (kb / "raw").symlink_to(place)
    monkeypatch.setenv("LLM_API_KEY", "fake")

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(home / "k.md")])

    assert run.exit_code == 1 and "raw/ is a link to a place outside" in run.output, run.output
    assert isinstance(run.exception, SystemExit)
    assert [path.name for path in place.iterdir()] == ["n.md"]
    assert not list((kb / ".openkb").glob("journal/*.json"))
    assert HashRegistry(kb / ".openkb" / "hashes.json").all_entries() == entries


@pytest.fixture
def linked(kb, tmp_path_factory, monkeypatch):
    """``raw/`` is a link to a folder on another disk; returns that folder."""
    place = tmp_path_factory.mktemp("disk")
    (kb / ".openkb").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    (kb / "raw").rmdir() if (kb / "raw").exists() else None
    (kb / "raw").symlink_to(place)
    monkeypatch.setenv("LLM_API_KEY", "fake")

    async def write_summary(doc_name, source_path, kb_dir, *args, **kwargs):
        page = Path(kb_dir) / "wiki" / "summaries" / f"{doc_name}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(Path(source_path).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", write_summary)
    return place


def _add(kb: Path, path: Path) -> str:
    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(path)])
    assert run.exit_code == 0, run.output
    assert not list((kb / ".openkb").glob("journal/*.json"))
    return run.output


def test_a_file_that_is_in_a_linked_raw_already_is_added(kb, linked, tmp_path_factory):
    """It needs no copy (#1130)."""
    outside = tmp_path_factory.mktemp("home") / "k.md"
    for file in (outside, linked / "k.md"):
        file.write_text("the same text", encoding="utf-8")

    _add(kb, outside)

    (meta,) = HashRegistry(kb / ".openkb" / "hashes.json").all_entries().values()
    assert (meta["name"], kb / meta["raw_path"]) == ("k.md", linked / "k.md")
    assert [path.name for path in linked.iterdir()] == ["k.md"]


@pytest.mark.parametrize("edit", [None, "edited"])
def test_the_file_changes_during_the_conversion(kb, linked, tmp_path_factory, monkeypatch, edit):
    """Nothing new is written through the link then, and the next file has its turn."""
    home = tmp_path_factory.mktemp("home")
    for name in ("b.md", "c.md"):
        for folder in (home, linked):
            (folder / name).write_text(f"text of {name}", encoding="utf-8")
    real = cli.convert_document

    def convert(path, *args, **kwargs):
        result = real(path, *args, **kwargs)
        if path.name == "b.md":
            (linked / "b.md").unlink()
            if edit:
                (linked / "b.md").write_text(edit, encoding="utf-8")
        return result

    monkeypatch.setattr(cli, "convert_document", convert)
    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(home)])

    assert isinstance(run.exception, SystemExit), run.output
    assert "raw/ is a link to a place outside" in run.output
    files = {path.name: path.read_text(encoding="utf-8") for path in linked.iterdir()}
    assert files == {"c.md": "text of c.md"} | ({"b.md": edit} if edit else {})
    (meta,) = HashRegistry(kb / ".openkb" / "hashes.json").all_entries().values()
    assert meta["name"] == "c.md"
    assert not list((kb / ".openkb").glob("journal/*.json"))


def test_a_further_name_that_is_in_a_linked_raw_already_is_added(kb, linked, tmp_path_factory):
    outside = tmp_path_factory.mktemp("home") / "k.md"
    for file in (linked / "n.md", linked / "k.md", outside):
        file.write_text("the same text", encoding="utf-8")
    _add(kb, kb / "raw" / "n.md")
    _add(kb, outside)
    (meta,) = HashRegistry(kb / ".openkb" / "hashes.json").all_entries().values()
    assert [record["name"] for record in meta["names"]] == ["k.md"]
    assert sorted(path.name for path in linked.iterdir()) == ["k.md", "n.md"]


def test_a_failed_add_of_such_a_file_leaves_nothing(kb, linked, tmp_path_factory, monkeypatch):
    outside = tmp_path_factory.mktemp("home") / "k.md"
    for file in (outside, linked / "k.md"):
        file.write_text("the same text", encoding="utf-8")
    monkeypatch.setattr(cli, "_run_compile_with_retry", lambda *args, **kwargs: 1 / 0)

    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(outside)])

    assert run.exit_code == 1 and isinstance(run.exception, SystemExit), run.output
    assert (linked / "k.md").read_text(encoding="utf-8") == "the same text"
    assert not HashRegistry(kb / ".openkb" / "hashes.json").all_entries()
    assert not list((kb / ".openkb").glob("journal/*.json"))


def test_a_changed_further_name_in_a_linked_raw_is_added(kb, linked):
    for name in ("n.md", "x.md"):
        (linked / name).write_text("the same text", encoding="utf-8")
        _add(kb, kb / "raw" / name)
    (linked / "x.md").write_text("another text", encoding="utf-8")

    _add(kb, kb / "raw" / "x.md")

    entries = HashRegistry(kb / ".openkb" / "hashes.json").all_entries().values()
    files = {meta["name"]: (kb / meta["raw_path"]).read_text(encoding="utf-8") for meta in entries}
    assert files == {"n.md": "the same text", "x.md": "another text"}
    assert sorted(path.name for path in linked.iterdir()) == ["n.md", "x.md"]


def test_raw_as_a_link_inside_the_knowledge_base_is_fine(kb):
    (kb / "files").mkdir()
    (kb / "raw").rmdir() if (kb / "raw").exists() else None
    (kb / "raw").symlink_to("files")
    schema.refuse_linked_raw(kb)


@pytest.mark.parametrize("which", ["x.md", "x.md --keep-raw", "n"])
def test_the_file_of_a_further_name_behind_a_linked_raw_is_kept(kb, tmp_path_factory, which):
    """Also a third file that nobody added, and when the whole document goes (#1138)."""
    place = tmp_path_factory.mktemp("disk")
    for name in ("n.md", "x.md", "third.md"):
        (place / name).write_text("the same text", encoding="utf-8")
    (kb / "raw").rmdir() if (kb / "raw").exists() else None
    (kb / "raw").symlink_to(place)
    content = HashRegistry.hash_file(place / "n.md")
    main, further = (
        {"name": name, "path": f"{place}/{name}", "raw_path": f"{place}/{name}"}
        for name in ("n.md", "x.md")
    )
    _registry_with(kb, {})
    entries = {content: {**main, "doc_name": "n", "type": "md", "names": [further]}}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    args = ["--kb-dir", str(kb), "remove", *which.split(), "--yes"]
    run = CliRunner().invoke(cli.cli, args)

    assert run.exit_code == 0, run.output
    assert sorted(path.name for path in place.iterdir()) == ["n.md", "third.md", "x.md"]
    noted = [line for line in run.output.splitlines() if "outside of the knowledge base" in line]
    assert len(noted) == {"x.md": 1, "x.md --keep-raw": 0, "n": 2}[which], run.output
    left = list(HashRegistry(kb / ".openkb" / "hashes.json").all_entries().values())
    assert [entry.get("name") for entry in left] == ([] if which == "n" else ["n.md"])
    assert all("x.md" not in json.dumps(entry) for entry in left)


def _same_text(kb, place, *names):
    """A document whose further names are *names*, all with one text in *place*."""
    for name in names:
        (place / name).write_text("the same text", encoding="utf-8")
    recorded = [
        {"name": name, "path": _registry_path(kb / "raw" / name, kb)}
        | {"raw_path": _registry_path(kb / "raw" / name, kb)}
        for name in names
    ]
    content = HashRegistry.hash_file(place / names[0])
    entry = {**recorded[0], "doc_name": "n", "type": "md", "names": recorded[1:]}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps({content: entry}), encoding="utf-8")


def _link_raw_to(kb, place):
    shutil.rmtree(kb / "raw", ignore_errors=True)
    (kb / "raw").symlink_to(place)


def test_each_name_behind_a_linked_raw_can_be_removed(kb, tmp_path_factory):
    """A kept file does not count as a name again, so the last one takes the document."""
    place = tmp_path_factory.mktemp("disk")
    _link_raw_to(kb, place)
    _same_text(kb, place, "n.md", "x.md")
    for name in ("x.md", "n.md"):
        run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", name, "--yes"])
        assert run.exit_code == 0, run.output
    assert HashRegistry(kb / ".openkb" / "hashes.json").all_entries() == {}
    assert sorted(path.name for path in place.iterdir()) == ["n.md", "x.md"]


@pytest.mark.parametrize("which", ["x.md", "n"])
def test_a_raw_that_became_a_link_later_loses_the_files_of_the_document(
    kb, tmp_path_factory, which
):
    """OpenKB CE put them there. The plan does not name a deleted file as kept."""
    (kb / "raw").mkdir(exist_ok=True)
    _same_text(kb, kb / "raw", "n.md", "x.md")
    place = tmp_path_factory.mktemp("disk")
    for name in ("n.md", "x.md", "third.md"):
        (place / name).write_text("the same text", encoding="utf-8")
    _link_raw_to(kb, place)
    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "remove", which, "--yes"])
    assert run.exit_code == 0, run.output
    assert "KEEP" not in run.output
    left = sorted(path.name for path in place.iterdir())
    assert left == (["n.md", "third.md"] if which == "x.md" else ["third.md"])


def test_rest_keeps_the_file_of_a_further_name_behind_a_linked_raw(
    kb, tmp_path_factory, monkeypatch
):
    fastapi_testclient = pytest.importorskip("fastapi.testclient")
    from openkb.api import create_app
    from openkb.config import register_kb_alias

    monkeypatch.setenv("OPENKB_API_TOKEN", "t")
    register_kb_alias("linked", kb)
    place = tmp_path_factory.mktemp("disk")
    _link_raw_to(kb, place)
    _same_text(kb, place, "n.md", "x.md")
    client = fastapi_testclient.TestClient(create_app(), base_url="http://localhost")
    client.headers["Authorization"] = "Bearer t"
    body = {"kb": "linked", "identifier": "x.md"}
    plan = client.post("/api/v1/remove", json={**body, "dry_run": True})
    assert "outside of the knowledge base" in plan.text, plan.text
    done = client.post("/api/v1/remove", json=body)
    assert done.status_code == 200, done.text
    assert (place / "x.md").exists()
