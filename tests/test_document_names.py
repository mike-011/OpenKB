"""One document with several names instead of a lost exact copy (#874).

Only the compile step (the model calls) is a stand-in.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.agent.compiler import CompileOutcome
from openkb.api import create_app
from openkb.cli import add_single_file, cli
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import S3Binding
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import _add_file, _remove_file, _sync_one
from openkb.state import HashRegistry
from openkb.watch_service import WatchRegistry


@pytest.fixture(autouse=True)
def compiled(monkeypatch) -> list[str]:
    """The texts that were compiled."""
    texts: list[str] = []

    async def compile_short_doc(doc_name, source_path, kb_dir, *args, **kwargs):
        text = source_path.read_text(encoding="utf-8")
        texts.append(text)
        page = kb_dir / "wiki" / "summaries" / f"{doc_name}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(text, encoding="utf-8")
        return CompileOutcome("partial" not in text, ["missing"] if "partial" in text else [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    return texts


@pytest.fixture
def docs(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("docs")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _run(kb_dir: Path, *args: str) -> str:
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), *args])
    assert result.exit_code == 0, result.output
    return result.output


def _entries(kb_dir: Path) -> dict[str, dict]:
    return json.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))


def _names(kb_dir: Path) -> dict[str, list[str]]:
    """``doc_name`` -> the file names of the document, the main one first."""
    return {
        meta["doc_name"]: [meta["name"], *(other["name"] for other in meta.get("names", []))]
        for meta in _entries(kb_dir).values()
    }


def _raw(kb_dir: Path) -> dict[str, str]:
    raw = kb_dir / "raw"
    return {
        p.relative_to(raw).as_posix(): p.read_text(encoding="utf-8")
        for p in raw.rglob("*")
        if p.is_file()
    }


def _pages(kb_dir: Path) -> dict[str, str]:
    return {p.stem: p.read_text(encoding="utf-8") for p in (kb_dir / "wiki/summaries").glob("*.md")}


@pytest.fixture(params=["in raw", "outside"])
def two(request, kb_dir, docs, compiled) -> tuple[Path, Path]:
    """``a.md`` and ``b.md`` with one content, both added."""
    folder = kb_dir / "raw" if request.param == "in raw" else docs
    a, b = _write(folder / "a.md", "same"), _write(folder / "b.md", "same")
    assert add_single_file(a, kb_dir) == "added"
    assert add_single_file(b, kb_dir) == "skipped"
    return a, b


# --- add --------------------------------------------------------------------


def test_a_copy_becomes_a_second_name_without_a_compile(kb_dir, two, compiled):
    assert compiled == ["same"]
    assert _names(kb_dir) == {"a": ["a.md", "b.md"]}
    assert _raw(kb_dir) == {"a.md": "same", "b.md": "same"}
    assert (kb_dir / "raw/a.md").stat().st_ino != (kb_dir / "raw/b.md").stat().st_ino

    before = _entries(kb_dir)
    for path in two:
        assert add_single_file(path, kb_dir) == "skipped"
    _run(kb_dir, "add")
    assert _entries(kb_dir) == before and compiled == ["same"]


def test_the_output_names_both(kb_dir, docs):
    _run(kb_dir, "add", str(_write(docs / "звіт.md", "same")))
    output = _run(kb_dir, "add", str(_write(docs / "копія звіту.md", "same")))
    assert "копія звіту.md is now another name of звіт.md" in output
    assert "копія звіту.md" in _run(kb_dir, "list")


def test_the_same_file_name_in_another_folder_is_no_new_name(kb_dir, docs):
    assert add_single_file(_write(docs / "x/a.md", "same"), kb_dir) == "added"
    before = _entries(kb_dir)
    assert add_single_file(_write(docs / "y/a.md", "same"), kb_dir) == "skipped"
    assert _entries(kb_dir) == before
    assert _raw(kb_dir) == {"a.md": "same"}


def test_another_file_in_raw_is_not_replaced_by_the_copy(kb_dir, docs):
    assert add_single_file(_write(docs / "a.md", "same"), kb_dir) == "added"
    _write(kb_dir / "raw/b.md", "NOT ADDED YET")
    add_single_file(_write(docs / "b.md", "same"), kb_dir)
    assert _raw(kb_dir)["b.md"] == "NOT ADDED YET"
    (other,) = _entries(kb_dir).popitem()[1]["names"]
    assert (kb_dir / other["raw_path"]).read_text() == "same"


def test_a_failed_registration_leaves_nothing(kb_dir, docs, monkeypatch):
    assert add_single_file(_write(docs / "a.md", "same"), kb_dir) == "added"
    before, raw = _entries(kb_dir), _raw(kb_dir)

    def no_space(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(HashRegistry, "add", no_space)
    assert add_single_file(_write(docs / "b.md", "same"), kb_dir) == "failed"
    assert _entries(kb_dir) == before and _raw(kb_dir) == raw


def test_a_partial_document_gets_the_name_and_is_tried_again(kb_dir, docs, monkeypatch):
    assert add_single_file(_write(docs / "a.md", "partial"), kb_dir) == "added_partial"
    tried = []
    monkeypatch.setattr(
        "openkb.cli._retry_partial_doc", lambda kb, h, meta, *a: tried.append(meta) or "added"
    )
    assert add_single_file(_write(docs / "b.md", "partial"), kb_dir) == "added"
    assert [meta["names"][0]["name"] for meta in tried] == ["b.md"]


def test_an_entry_of_an_older_release_gets_a_name(kb_dir, docs):
    a = _write(kb_dir / "raw/a.md", "same")
    old = {HashRegistry.hash_file(a): {"name": "a.md", "type": "md"}}
    (kb_dir / ".openkb/hashes.json").write_text(json.dumps(old))
    assert add_single_file(a, kb_dir) == "skipped"
    assert _entries(kb_dir) == old

    add_single_file(_write(docs / "b.md", "same"), kb_dir)
    assert _names(kb_dir) == {"a": ["a.md", "b.md"]}
    _run(kb_dir, "remove", "a.md", "-y")
    assert _names(kb_dir) == {"a": ["b.md"]} and _raw(kb_dir) == {"b.md": "same"}


# --- remove -----------------------------------------------------------------


@pytest.mark.parametrize(("gone", "left"), [("a.md", "b.md"), ("b.md", "a.md")])
def test_remove_takes_one_name_while_another_is_left(kb_dir, two, compiled, gone, left):
    pages = _pages(kb_dir)
    preview = _run(kb_dir, "remove", gone, "--dry-run")
    assert f"raw/{gone}" in preview and f"raw/{left}" not in preview
    assert _names(kb_dir) == {"a": ["a.md", "b.md"]}

    assert left in _run(kb_dir, "remove", gone, "--yes")

    assert _names(kb_dir) == {"a": [left]}
    assert _raw(kb_dir) == {left: "same"}
    assert _pages(kb_dir) == pages and (kb_dir / "wiki/sources/a.md").exists()

    _run(kb_dir, "remove", left, "--yes")
    assert _entries(kb_dir) == {} and _raw(kb_dir) == {} and _pages(kb_dir) == {}
    assert compiled == ["same"]


@pytest.mark.parametrize("by", ["doc_name", "hash"])
def test_the_document_goes_with_all_names(kb_dir, two, by):
    identifier = "a" if by == "doc_name" else next(iter(_entries(kb_dir)))
    output = _run(kb_dir, "remove", identifier, "--yes")
    assert "raw/a.md" in output and "raw/b.md" in output
    assert _entries(kb_dir) == {} and _raw(kb_dir) == {} and _pages(kb_dir) == {}


def test_a_part_of_several_names_removes_nothing(kb_dir, docs):
    for name in ("report.md", "report old.md"):
        add_single_file(_write(docs / name, "same"), kb_dir)
    before = _entries(kb_dir)
    output = _run(kb_dir, "remove", "repor", "--yes")
    assert "report.md" in output and "report old.md" in output
    assert _entries(kb_dir) == before


def test_remove_never_deletes_a_copy_that_was_not_recorded(kb_dir):
    """A knowledge base of an older release: ``b.md`` was skipped, without a record."""
    add_single_file(_write(kb_dir / "raw/a.md", "same"), kb_dir)
    _write(kb_dir / "raw/b.md", "same")
    _write(kb_dir / "raw/folder/a.md", "same")

    _run(kb_dir, "remove", "a.md", "--yes")

    assert _raw(kb_dir) == {"b.md": "same"}
    assert _names(kb_dir) == {"a": ["b.md"]}


def test_a_changed_file_stays_when_its_name_goes(kb_dir, two):
    (kb_dir / "raw/b.md").write_text("NOT ADDED YET", encoding="utf-8")
    assert "KEEP" in _run(kb_dir, "remove", "b.md", "--yes")
    assert _names(kb_dir) == {"a": ["a.md"]}
    assert _raw(kb_dir) == {"a.md": "same", "b.md": "NOT ADDED YET"}


def test_keep_raw_keeps_the_file_of_the_name(kb_dir, two):
    _run(kb_dir, "remove", "b.md", "--yes", "--keep-raw")
    assert _names(kb_dir) == {"a": ["a.md"]}
    assert _raw(kb_dir) == {"a.md": "same", "b.md": "same"}


# --- update -----------------------------------------------------------------


@pytest.mark.parametrize(("changed", "left"), [(0, "b.md"), (1, "a.md")])
def test_a_changed_name_becomes_its_own_document(kb_dir, two, compiled, changed, left):
    source = two[changed]
    source.write_text("new", encoding="utf-8")

    assert add_single_file(source, kb_dir) == "added"

    assert compiled == ["same", "new"]
    names = _names(kb_dir)
    assert names.pop("a") == [left]
    ((doc_name, own),) = names.items()
    assert own == [source.name]
    assert _pages(kb_dir) == {"a": "same", doc_name: "new"}
    assert _raw(kb_dir) == {left: "same", source.name: "new"}

    source.write_text("newer", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "added"
    assert _names(kb_dir) == {"a": [left], doc_name: [source.name]}

    _run(kb_dir, "remove", source.name, "--yes")
    assert _pages(kb_dir) == {"a": "same"} and _raw(kb_dir) == {left: "same"}


def test_a_failed_update_keeps_both_names(kb_dir, two, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("no model")

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", broken)
    monkeypatch.setattr("openkb.cli.time.sleep", lambda seconds: None)
    before = _entries(kb_dir)
    two[0].write_text("new", encoding="utf-8")
    assert add_single_file(two[0], kb_dir) == "failed"
    assert _entries(kb_dir) == before and _pages(kb_dir) == {"a": "same"}


def test_an_edited_copy_of_a_second_name_stops_the_update(kb_dir, docs):
    add_single_file(_write(docs / "a.md", "same"), kb_dir)
    b = _write(docs / "b.md", "same")
    add_single_file(b, kb_dir)
    (kb_dir / "raw/b.md").write_text("EDIT OF THE USER", encoding="utf-8")
    b.write_text("new", encoding="utf-8")
    before = _entries(kb_dir)
    assert add_single_file(b, kb_dir) == "failed"
    assert _entries(kb_dir) == before and _raw(kb_dir)["b.md"] == "EDIT OF THE USER"


def test_names_that_change_one_after_the_other(kb_dir, docs):
    """Every step takes a free page name; no document replaces another one."""
    a, b = _write(docs / "a.md", "one"), _write(docs / "b.md", "one")
    for path in (a, b):
        add_single_file(path, kb_dir)
    a.write_text("two")
    add_single_file(a, kb_dir)
    add_single_file(_write(docs / "c.md", "two"), kb_dir)
    a.write_text("three")
    add_single_file(a, kb_dir)
    assert sorted(_pages(kb_dir).values()) == ["one", "three", "two"]
    assert sorted(_names(kb_dir).values()) == [["a.md"], ["b.md"], ["c.md"]]


def test_a_document_that_becomes_equal_to_another_one_stays(kb_dir, docs, capsys):
    a, b = _write(docs / "a.md", "one"), _write(docs / "b.md", "two")
    for path in (a, b):
        add_single_file(path, kb_dir)
    before = _entries(kb_dir)
    b.write_text("one", encoding="utf-8")
    assert add_single_file(b, kb_dir) == "skipped"
    assert _entries(kb_dir) == before
    assert "keeps its older version" in capsys.readouterr().out


# --- REST -------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch, kb_dir):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    return TestClient(create_app(), base_url="http://localhost")


def _upload(client, name, text, **fields):
    response = client.post(
        "/api/v1/add",
        data={"kb": "test-kb", "stream": "false", **fields},
        files=[("files", (name, text.encode(), "text/markdown"))],
    )
    assert response.status_code == 200, response.text
    return response.json()["files"][0]


def test_uploads_share_one_document(client, kb_dir, compiled):
    assert _upload(client, "a.md", "same")["status"] == "added"
    item = _upload(client, "b.md", "same")
    assert item["status"] == "skipped" and "another name of a.md" in item["message"]
    assert item["saved_path"] == "raw/b.md"

    # The same file once more: a spare copy, not a name "b-1.md".
    for mode in ("keep_both", "replace"):
        assert _upload(client, "b.md", "same", on_conflict=mode)["status"] == "skipped"
    assert _raw(kb_dir) == {"a.md": "same", "b.md": "same"}
    (document,) = client.post("/api/v1/list", json={"kb": "test-kb"}).json()["documents"]
    assert document["names"] == ["a.md", "b.md"]

    assert _upload(client, "b.md", "new", on_conflict="replace")["status"] == "added"
    assert _names(kb_dir) == {"a": ["a.md"], "b": ["b.md"]}
    assert _raw(kb_dir) == {"a.md": "same", "b.md": "new"}
    assert compiled == ["same", "new"]


def test_rest_remove_of_one_name(client, kb_dir, two):
    answer = client.post("/api/v1/remove", json={"kb": "test-kb", "identifier": "a.md"}).json()
    assert answer["status"] == "removed" and "b.md" in answer["message"]
    assert _names(kb_dir) == {"a": ["b.md"]}
    (file_hash,) = _entries(kb_dir)
    client.post("/api/v1/remove", json={"kb": "test-kb", "identifier": file_hash})
    assert _entries(kb_dir) == {}


# --- links, watch, cloud sources ---------------------------------------------


def test_the_same_link_again_is_no_new_name(kb_dir, monkeypatch):
    def fetch(url, kb):
        raw = kb / "raw"
        free = next(p for p in (raw / "Title.md", raw / "Title_2.md") if not p.exists())
        return _write(free, "same")

    monkeypatch.setattr("openkb.url_ingest.fetch_url_to_raw", fetch)
    for _ in range(2):
        _run(kb_dir, "add", "https://noname099.xyz/a")
    assert _names(kb_dir) == {"Title": ["Title.md"]} and _raw(kb_dir) == {"Title.md": "same"}


def test_watch_records_the_name(kb_dir, compiled):
    _write(kb_dir / "raw/a.md", "same")
    _write(kb_dir / "raw/b.md", "same")
    watching = WatchRegistry()
    watching.start("kb", kb_dir, debounce=0.1)
    try:
        for name in ("b.md", "c.md"):
            _write(kb_dir / "raw" / name, "same")
            deadline = time.monotonic() + 15
            while name not in sum(_names(kb_dir).values(), []):
                assert time.monotonic() < deadline, f"{name} was not recorded"
                time.sleep(0.02)
    finally:
        watching.stop("kb")
    assert _names(kb_dir) == {"a": ["a.md", "b.md", "c.md"]} and compiled == ["same"]


def test_cloud_objects_share_one_document(kb_dir, compiled):
    remote = {"a.md": "same", "b.md": "same"}
    downloads: list[str] = []

    class Backend:
        def list_objects(self):
            return [RemoteObject(f"s3://bucket/{n}", n, version=text) for n, text in remote.items()]

        def download(self, obj, dest):
            downloads.append(obj.name)
            dest.write_text(remote[obj.name], encoding="utf-8")

    binding = S3Binding(name="docs", region="eu", bucket="bucket", prefix="")
    upsert_binding(kb_dir, binding)

    def sync():
        downloads.clear()
        report = _sync_one(kb_dir, binding, Backend(), _add_file, _remove_file)
        assert report.ok, report.error
        return report

    sync()
    assert _names(kb_dir) == {"a": ["a.md", "b.md"]}
    sync()
    assert downloads == []

    remote["c.md"] = remote.pop("a.md")  # renamed in the bucket: no model call
    assert sync().removed == 1
    assert _names(kb_dir) == {"a": ["b.md", "c.md"]} and compiled == ["same"]

    remote["b.md"] = "new"
    assert sync().updated == 1
    assert _names(kb_dir) == {"a": ["c.md"], "b": ["b.md"]}

    remote.clear()
    assert sync().removed == 2
    assert _entries(kb_dir) == {} and _raw(kb_dir) == {}


def test_a_deleted_object_leaves_the_file_of_the_user(kb_dir):
    """``raw/b.md`` has the same text, and no add recorded it."""
    remote = {"a.md": "same"}

    class Backend:
        def list_objects(self):
            return [RemoteObject(f"s3://bucket/{n}", n, version=text) for n, text in remote.items()]

        def download(self, obj, dest):
            dest.write_text(remote[obj.name], encoding="utf-8")

    binding = S3Binding(name="docs", region="eu", bucket="bucket", prefix="")
    upsert_binding(kb_dir, binding)
    assert _sync_one(kb_dir, binding, Backend(), _add_file, _remove_file).added == 1
    _write(kb_dir / "raw/b.md", "same")
    remote.clear()
    assert _sync_one(kb_dir, binding, Backend(), _add_file, _remove_file).removed == 1
    assert _names(kb_dir) == {"a": ["b.md"]} and _raw(kb_dir) == {"b.md": "same"}


@pytest.mark.parametrize("doc_name", [{}, {"doc_name": "notes"}], ids=["bare", "doc_name"])
@pytest.mark.parametrize("versions", [1, 2])
def test_the_original_of_an_older_release_is_updated(kb_dir, docs, versions, doc_name):
    """Up to 0.3.0 no entry says where the file came from, and an update left the old one."""
    texts = ["old", "same"][-versions:]
    raw = _write(kb_dir / "raw/notes.md", "same")
    old = {
        HashRegistry.hash_file(_write(docs / "x", text)): {
            "name": "notes.md",
            "type": "md",
            **doc_name,
        }
        for text in texts
    }
    (kb_dir / ".openkb/hashes.json").write_text(json.dumps(old))
    _write(kb_dir / "wiki/sources/notes.md", "same")
    add_single_file(_write(docs / "копія.md", "same"), kb_dir)

    for text in ("new", "newer"):
        assert add_single_file(_write(docs / "notes.md", text), kb_dir) == "added"
        names = _names(kb_dir)
        assert sorted(names.values()) == [["notes.md"], ["копія.md"]]
        assert names["notes"] == ["копія.md"]
        assert raw.read_text() == text and _raw(kb_dir)["копія.md"] == "same"
    _run(kb_dir, "remove", "notes.md", "--yes")
    assert _names(kb_dir) == {"notes": ["копія.md"]}


@pytest.fixture
def old_kb(kb_dir, docs):
    """``notes.md`` from a release up to 0.3.0, in two versions, with ``копія.md`` as a name."""
    _write(kb_dir / "raw/notes.md", "same")
    texts = [_write(docs / "x", text) and HashRegistry.hash_file(docs / "x") for text in OLD_TEXTS]
    old = {digest: {"name": "notes.md", "type": "md", "doc_name": "notes"} for digest in texts}
    (kb_dir / ".openkb/hashes.json").write_text(json.dumps(old))
    _write(kb_dir / "wiki/sources/notes.md", "same")
    add_single_file(_write(docs / "копія.md", "same"), kb_dir)
    return kb_dir


OLD_TEXTS = ["old", "same"]


def test_an_object_is_never_the_file_of_the_user(old_kb, docs):
    remote = _write(docs / "download/notes.md", "from the bucket")
    assert add_single_file(remote, old_kb, identity="s3://b/notes.md") == "added"
    assert _raw(old_kb)["notes.md"] == "same"
    assert _names(old_kb)["notes"] == ["notes.md", "копія.md"]
    assert _remove_file(old_kb, "s3://b/notes.md") == "removed"
    assert _raw(old_kb) == {"notes.md": "same", "копія.md": "same"}


def test_another_file_with_the_same_stem_is_another_document(old_kb, docs):
    assert add_single_file(_write(docs / "notes.txt", "text"), old_kb) == "added"
    names = _names(old_kb)
    assert names["notes"] == ["notes.md", "копія.md"] and ["notes.txt"] in names.values()


def test_a_copy_of_an_older_version_is_a_document(old_kb, docs, compiled):
    """The text of that version is on no page any more."""
    assert add_single_file(_write(docs / "notes-old.md", "old"), old_kb) == "added"
    assert compiled[-1] == "old"
    assert add_single_file(_write(docs / "notes.md", "new"), old_kb) == "added"
    names = _names(old_kb)
    assert names["notes-old"] == ["notes-old.md"] and names["notes"] == ["копія.md"]


def test_a_link_in_raw_goes_with_the_document(kb_dir, docs):
    add_single_file(_write(docs / "a.md", "same"), kb_dir)
    (kb_dir / "raw/l.md").symlink_to(_write(docs / "original.md", "same"))
    _run(kb_dir, "add")
    assert _names(kb_dir) == {"a": ["a.md", "l.md"]}
    _run(kb_dir, "remove", "a", "--yes")
    assert _raw(kb_dir) == {} and (docs / "original.md").exists()


def test_a_file_that_cannot_be_deleted_is_named(kb_dir, two, monkeypatch):
    def refuse(self, missing_ok=False):
        if self.name == "b.md":
            raise PermissionError(13, "Permission denied")
        unlink(self, missing_ok=missing_ok)

    unlink = Path.unlink
    monkeypatch.setattr(Path, "unlink", refuse)
    assert "raw/b.md could not be deleted" in _run(kb_dir, "remove", "b.md", "--yes")


def test_a_page_name_with_a_digest_can_be_taken_too(kb_dir):
    """``december.md`` keeps the page that was made for the second ``report.md``."""
    raw = kb_dir / "raw"
    add_single_file(_write(raw / "report.md", "one"), kb_dir)
    add_single_file(_write(raw / "copy.md", "one"), kb_dir)
    add_single_file(_write(raw / "report.md", "two"), kb_dir)
    add_single_file(_write(raw / "december.md", "two"), kb_dir)
    _run(kb_dir, "remove", "report.md", "--yes")
    assert add_single_file(_write(raw / "report.md", "three"), kb_dir) == "added"
    assert sorted(_names(kb_dir).values()) == [["copy.md"], ["december.md"], ["report.md"]]
    raw_texts = _raw(kb_dir)
    assert [raw_texts[f"{n}.md"] for n in ("copy", "december", "report")] == ["one", "two", "three"]
