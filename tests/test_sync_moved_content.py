"""Content that moves from one object to another stays in the knowledge base (#1095)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner
from s3_test_server import S3TestServer, make_kb, registry

from openkb import cli, doc_names, watcher
from openkb.agent.compiler import CompileOutcome
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.state import read_state, state_path
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import sync_bindings
from openkb.locks import kb_ingest_lock

pytest.importorskip("boto3")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("AWS_", "OPENKB_S3_")) or name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setattr("boto3.DEFAULT_SESSION", None)


@pytest.fixture
def server():
    made = S3TestServer()
    yield made
    made.close()


@pytest.fixture
def kb(tmp_path, monkeypatch, server):
    async def write_summary(doc_name, source_path, kb_dir, *args, **kwargs):
        page = Path(kb_dir) / "wiki" / "summaries" / f"{doc_name}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(Path(source_path).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", write_summary)
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    kb = make_kb(tmp_path)
    (kb / "raw").mkdir()
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    fields = {"name": "n", "region": "", "bucket": "docs"}
    upsert_binding(kb, parse_s3_binding(**fields, endpoint_url=server.url))
    return kb


def _sync(kb):
    (report,) = sync_bindings(kb, bundle=None).reports
    assert report.ok, report.error
    return report


def _texts(kb) -> dict[str, str]:
    """The document of each object and its text, as the add really saved them."""
    return {
        str(meta["name"]): (kb / str(meta["source_path"])).read_text(encoding="utf-8").strip()
        for meta in registry(kb).all_entries().values()
    }


def test_files_that_are_rotated(kb, server):
    server.objects = {"archive.md": b"January", "current.md": b"February"}
    _sync(kb)
    server.objects = {"archive.md": b"February", "current.md": b"March"}
    _sync(kb)
    _sync(kb)
    assert _texts(kb) == {"archive.md": "February", "current.md": "March"}

    server.requests.clear()
    assert _sync(kb).skipped == 2
    assert not [line for line in server.requests if ".md" in line]  # nothing is loaded again


def _numbers(report) -> tuple[int, int, int]:
    return report.updated, report.skipped, report.failed


@pytest.mark.parametrize("count", [2, 3, 4])
def test_files_that_exchange_their_texts(kb, server, count):
    """Each text was known under another name, so all kept their old one (#1108)."""
    names = [f"{letter}.md" for letter in "abcd"[:count]]
    texts = [f"text {number}".encode() for number in range(count)]
    server.objects = {**dict(zip(names, texts, strict=True)), "same.md": b"SAME"}
    _sync(kb)
    server.objects |= dict(zip(names, texts[1:] + texts[:1], strict=True))
    assert _numbers(_sync(kb)) == (count, 1, 0)

    assert _texts(kb) == {name: text.decode() for name, text in server.objects.items()}
    assert not any("original_hash" in meta for meta in registry(kb).all_entries().values())
    for name in names:  # also the copies in raw/, none of them twice
        assert (kb / "raw" / name).read_bytes() == server.objects[name]
    assert len(list((kb / "raw").iterdir())) == count + 1
    server.requests.clear()
    assert _numbers(_sync(kb)) == (0, count + 1, 0)
    assert not [line for line in server.requests if ".md" in line]


def test_two_pairs_and_a_file_that_waits_for_none_of_them(kb, server):
    server.objects = {f"{name}.md": name.encode() for name in "abcdef"}
    _sync(kb)
    # e.md is a copy of f.md now, which has not changed.
    changed = {"a.md": b"b", "b.md": b"a", "c.md": b"d", "d.md": b"c", "e.md": b"f"}
    server.objects |= changed
    assert _numbers(_sync(kb)) == (4, 2, 0)
    assert _texts(kb) == {**{k: v.decode() for k, v in changed.items()}, "e.md": "e", "f.md": "f"}


def test_an_exchange_that_fails_half_way_is_finished_later(kb, server, monkeypatch):
    server.objects = {"a.md": b"ONE", "b.md": b"TWO"}
    _sync(kb)
    server.objects = {"a.md": b"TWO", "b.md": b"ONE"}

    def no_model(*args, **kwargs):
        raise RuntimeError("the model does not answer")

    with monkeypatch.context() as broken:
        broken.setattr(cli, "_run_compile_with_retry", no_model)
        for _ in range(2):
            assert not sync_bindings(kb, bundle=None).reports[0].ok
            assert _texts(kb) == {"a.md": "ONE", "b.md": "TWO"}  # no document is lost
    _sync(kb)
    _sync(kb)
    assert _texts(kb) == {"a.md": "TWO", "b.md": "ONE"}


def test_with_a_third_copy_a_removal_helps(kb, server):
    """The case that docs/connectors-sync.md names as not solved."""
    server.objects = {"a.md": b"ONE", "b.md": b"TWO", "c.md": b"ONE"}
    _sync(kb)
    server.objects |= {"a.md": b"TWO", "b.md": b"ONE"}
    for _ in range(2):
        _sync(kb)
    assert sorted(_texts(kb).values()) == ["ONE", "TWO"]
    for name in ("a.md", "b.md"):
        args = ["--kb-dir", str(kb), "remove", f"s3://docs/{name}", "--yes"]
        run = CliRunner().invoke(cli.cli, args)
        assert run.exit_code == 0, run.output
    for _ in range(2):
        _sync(kb)
    texts = {
        record["path"]: (kb / str(meta["source_path"])).read_text(encoding="utf-8").strip()
        for meta in registry(kb).all_entries().values()
        for record in doc_names.all_names(meta)
    }
    assert texts == {f"s3://docs/{name}": v.decode() for name, v in server.objects.items()}


def _stopped_exchange(kb, server, monkeypatch) -> None:
    """a.md and b.md exchange their texts, and the sync is stopped at the first new add."""
    server.objects = {"a.md": b"ONE", "b.md": b"TWO"}
    _sync(kb)
    server.objects = {"a.md": b"TWO", "b.md": b"ONE"}

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as stopped:
        stopped.setattr(cli, "_run_compile_with_retry", stop)
        with pytest.raises(KeyboardInterrupt):
            sync_bindings(kb, bundle=None)
    assert any("original_hash" in meta for meta in registry(kb).all_entries().values())


def test_a_released_document_can_be_removed_with_its_copy(kb, server, monkeypatch):
    _stopped_exchange(kb, server, monkeypatch)
    server.objects = {}
    assert _sync(kb).removed == 2
    assert not registry(kb).all_entries() and not list((kb / "raw").iterdir())


def test_an_add_of_raw_after_a_stop_changes_nothing(kb, server, monkeypatch):
    """The copies in raw/ still belong to the objects, also for ``openkb watch``."""
    _stopped_exchange(kb, server, monkeypatch)
    before = registry(kb).all_entries()
    copies = sorted((kb / "raw").iterdir())
    assert watcher._already_added([str(copy) for copy in copies], kb) == {
        str(copy) for copy in copies
    }
    run = CliRunner().invoke(cli.cli, ["--kb-dir", str(kb), "add", str(kb / "raw")])
    assert run.exit_code == 0, run.output
    assert registry(kb).all_entries() == before

    _sync(kb)
    _sync(kb)
    assert _texts(kb) == {"a.md": "TWO", "b.md": "ONE"}
    server.objects = {}
    assert _sync(kb).removed == 2


def test_nothing_is_left_when_the_model_fails_in_an_exchange(kb, server, monkeypatch):
    server.objects = {"a.md": b"ONE", "b.md": b"TWO"}
    _sync(kb)
    before = registry(kb).all_entries()
    server.objects = {"a.md": b"TWO", "b.md": b"ONE"}
    monkeypatch.setattr(cli, "_run_compile_with_retry", lambda *a, **k: 1 / 0)
    assert sync_bindings(kb, bundle=None).reports[0].failed == 1
    assert registry(kb).all_entries() == before


def test_an_edited_copy_in_raw_is_kept_in_an_exchange(kb, server):
    server.objects = {"a.md": b"ONE", "b.md": b"TWO"}
    _sync(kb)
    for name in ("a.md", "b.md"):
        (kb / "raw" / name).write_text("my notes", encoding="utf-8")
    server.objects = {"a.md": b"TWO", "b.md": b"ONE"}
    assert not sync_bindings(kb, bundle=None).reports[0].ok
    assert {(kb / "raw" / name).read_text(encoding="utf-8") for name in ("a.md", "b.md")} == {
        "my notes"
    }


def test_the_other_document_was_not_finished(kb, server, monkeypatch):
    server.objects = {"a.md": b"ONE", "z.md": b"TWO"}
    _sync(kb)
    real = cli._run_compile_with_retry
    partial = CompileOutcome(False, ["c"], [])
    with monkeypatch.context() as broken:
        broken.setattr(cli, "_run_compile_with_retry", lambda *a, **k: (real(*a, **k), partial)[1])
        server.objects["z.md"] = b"X1"
        sync_bindings(kb, bundle=None)
    server.objects = {"a.md": b"X1", "z.md": b"X2"}
    for _ in range(3):
        _sync(kb)
    assert _texts(kb) == {"a.md": "X1", "z.md": "X2"}


def test_a_text_whose_first_document_goes_away(kb, server):
    server.objects = {"a.md": b"ONE", "b.md": b"TWO"}
    _sync(kb)
    server.objects = {"a.md": b"ONE", "b.md": b"ONE"}
    _sync(kb)
    del server.objects["a.md"]
    _sync(kb)
    _sync(kb)
    assert _texts(kb) == {"b.md": "ONE"}


def test_exact_copies(kb, server):
    server.objects = {"a.md": b"ONE", "b.md": b"ONE"}
    _sync(kb)
    _sync(kb)
    del server.objects["a.md"]
    _sync(kb)
    _sync(kb)
    assert list(_texts(kb).values()) == ["ONE"]


def _only_entry(kb) -> dict:
    (meta,) = registry(kb).all_entries().values()
    return meta


def test_a_file_that_moves_to_another_folder_keeps_its_document(kb, server, monkeypatch):
    """Also an edit by hand in its page: nothing is compiled again (#1086)."""
    server.objects = {"x/a.md": b"ONE"}
    _sync(kb)
    before = _only_entry(kb)
    page = kb / "wiki" / "summaries" / f"{before['doc_name']}.md"
    page.write_text("edited by hand", encoding="utf-8")

    server.objects = {"y/a.md": b"ONE"}
    with monkeypatch.context() as no_model:
        no_model.setattr(cli, "_run_compile_with_retry", lambda *a, **k: pytest.fail("compiled"))
        assert _sync(kb).removed == 0
        server.requests.clear()
        assert _sync(kb).skipped == 1

    assert not [line for line in server.requests if ".md" in line]
    assert _only_entry(kb) == {**before, "path": "s3://docs/y/a.md"}
    assert page.read_text(encoding="utf-8") == "edited by hand"
    server.objects = {}
    assert _sync(kb).removed == 1
    assert not registry(kb).all_entries()


def test_the_document_stays_with_a_copy_in_another_folder(kb, server):
    server.objects = {"x/a.md": b"ONE", "y/a.md": b"ONE"}
    _sync(kb)
    del server.objects["x/a.md"]
    assert _sync(kb).removed == 0
    assert _only_entry(kb)["path"] == "s3://docs/y/a.md"


def test_a_stopped_sync_at_the_wrong_server_leaves_no_text(kb, server, monkeypatch):
    """The address is put right by hand; the bucket and the file have the same name (#1107)."""
    server.objects = {"a.md": b"RIGHT", "b.md": b"SAME"}
    _sync(kb)
    wrong = S3TestServer()
    wrong.objects = {"a.md": b"WRONG", "b.md": b"SAME"}
    config = kb / ".openkb" / "config.yaml"
    right = config.read_text(encoding="utf-8")
    config.write_text(right.replace(server.url, wrong.url), encoding="utf-8")

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as stop:
        stop.setattr("openkb.connectors.sync._record", stopped)
        with pytest.raises(KeyboardInterrupt):
            sync_bindings(kb, bundle=None)
    wrong.close()
    assert _texts(kb)["a.md"] == "WRONG"

    config.write_text(right, encoding="utf-8")
    _sync(kb)
    assert _texts(kb) == {"a.md": "RIGHT", "b.md": "SAME"}


def test_each_of_several_names_moves_to_its_own_file(kb, server):
    server.objects = {"x/a.md": b"ONE", "x/b.md": b"ONE"}
    _sync(kb)
    server.objects = {"y/b.md": b"ONE"}  # a.md is deleted, b.md moves
    _sync(kb)
    entry = _only_entry(kb)
    assert (entry["name"], entry["path"]) == ("b.md", "s3://docs/y/b.md")
    assert (kb / "raw" / "b.md").exists() and not (kb / "raw" / "a.md").exists()

    server.objects = {"y/c.md": b"ONE", "y/b.md": b"ONE"}
    _sync(kb)
    server.objects = {"z/b.md": b"ONE", "z/c.md": b"ONE"}
    _sync(kb)
    entry = _only_entry(kb)
    names = {record["name"]: record["path"] for record in [entry, *entry["names"]]}
    assert names == {"b.md": "s3://docs/z/b.md", "c.md": "s3://docs/z/c.md"}


def test_a_changed_file_waits_for_another_add(kb, server, monkeypatch):
    """An add holds the lock during its requests to the model, often for minutes."""
    server.objects = {"a.md": b"ONE"}
    _sync(kb)
    server.objects = {"a.md": b"TWO"}
    monkeypatch.setattr("openkb.connectors.state.LOCK_TIMEOUT_SECONDS", 0.1)
    locked = threading.Event()

    def other_add():
        with kb_ingest_lock(kb / ".openkb"):
            locked.set()
            time.sleep(1)

    worker = threading.Thread(target=other_add)
    worker.start()
    locked.wait()
    assert _sync(kb).updated == 1
    worker.join()


@pytest.mark.parametrize("synced_before", [False, True])
def test_a_document_of_a_stopped_sync_goes_with_its_object(kb, server, monkeypatch, synced_before):
    """The next sync knows what the stopped one had added (#1123)."""
    server.objects = {"keep.md": b"KEEP"}
    if synced_before:
        _sync(kb)
    server.objects = {"keep.md": b"KEEP", "new.md": b"NEW"}

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as stop:
        stop.setattr("openkb.connectors.sync._record", stopped)
        with pytest.raises(KeyboardInterrupt):
            sync_bindings(kb, bundle=None)
    assert _texts(kb) == {"keep.md": "KEEP", "new.md": "NEW"}

    server.objects = {"keep.md": b"KEEP"}
    assert _sync(kb).removed == 1
    assert _texts(kb) == {"keep.md": "KEEP"}


def test_a_moved_document_of_a_stopped_sync_goes_with_its_object(kb, server, monkeypatch):
    server.objects = {"x/a.md": b"ONE"}
    _sync(kb)
    server.objects = {"y/a.md": b"ONE"}

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as stop:
        stop.setattr("openkb.connectors.sync._record", stopped)
        with pytest.raises(KeyboardInterrupt):
            sync_bindings(kb, bundle=None)
    server.objects = {}
    _sync(kb)
    assert _texts(kb) == {}


def test_a_source_that_is_removed_during_its_sync_gets_no_status(kb, server):
    server.objects = {"a.md": b"ONE", "b.md": b"TWO"}
    add = cli.add_single_file

    def add_and_remove_the_source(path, kb_dir, *, identity):
        config = kb / ".openkb" / "config.yaml"
        config.write_text("model: gpt-4o-mini\n", encoding="utf-8")
        state_path(kb).unlink(missing_ok=True)
        return add(path, kb_dir, identity=identity)

    sync_bindings(kb, add=add_and_remove_the_source)
    assert read_state(kb) == {}
