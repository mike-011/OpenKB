"""One test for each protection of user data that no test noticed (#787).

Each test fails when its protection is removed from the product code.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import portalocker
import pytest

import openkb
from openkb import config, page_ops
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import sync_bindings
from openkb.fts import fts_db_path, search
from openkb.kb_admin import delete_kb
from openkb.locks import kb_ingest_lock, kb_lock
from openkb.state import HashRegistry

# Holds the writer lock of a knowledge base until its input is closed.
_WRITER = """
import sys
from pathlib import Path
from openkb.locks import kb_ingest_lock

with kb_ingest_lock(Path(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.read()
"""


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    for folder in (".openkb", "raw", "wiki/summaries", "wiki/concepts"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
    return kb


def test_a_second_process_cannot_write_while_a_writer_holds_the_lock(tmp_path):
    openkb_dir = _kb(tmp_path) / ".openkb"
    source = str(Path(openkb.__file__).parents[1])
    writer = subprocess.Popen(
        [sys.executable, "-c", _WRITER, str(openkb_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": source},
    )
    watchdog = threading.Timer(60, writer.kill)
    watchdog.start()
    try:
        assert writer.stdout is not None
        assert writer.stdout.readline().strip() == "held"
        with pytest.raises(portalocker.LockException):
            with kb_lock(openkb_dir, exclusive=True, timeout=0.5):
                pass
    finally:
        writer.communicate(timeout=60)
        watchdog.cancel()

    assert writer.returncode == 0
    with kb_lock(openkb_dir, exclusive=True, timeout=30):
        pass


def test_deleting_a_knowledge_base_waits_for_a_running_add(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG_DIR", tmp_path / "global")
    monkeypatch.setattr(config, "GLOBAL_CONFIG_PATH", tmp_path / "global" / "global.yaml")
    kb = _kb(tmp_path)
    deleting = threading.Thread(target=delete_kb, args=(kb,), daemon=True)

    # A running add holds the writer lock of the knowledge base.
    with kb_ingest_lock(kb / ".openkb"):
        deleting.start()
        deleting.join(timeout=2)
        assert deleting.is_alive(), "the delete did not wait for the add"
        assert (kb / "wiki" / "index.md").is_file()

    deleting.join(timeout=30)
    assert not deleting.is_alive()
    assert not (kb / "wiki").exists()


def test_saving_a_page_does_not_bring_back_a_page_deleted_meanwhile(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    page = kb / "wiki" / "concepts" / "attention.md"
    page.write_text("---\ntype: concept\n---\n\nOld text.\n", encoding="utf-8")
    real_lock = page_ops.kb_ingest_lock
    deleted = []

    @contextlib.contextmanager
    def delete_first(openkb_dir):
        # The save has found the page and is about to take the lock. A delete
        # of the same page gets the lock before it.
        if not deleted:
            deleted.append(True)
            assert page_ops.delete_wiki_page(kb, "concepts/attention")["status"] == "deleted"
        with real_lock(openkb_dir):
            yield

    monkeypatch.setattr(page_ops, "kb_ingest_lock", delete_first)

    result = page_ops.edit_wiki_page(kb, "concepts/attention", "New text.\n")

    assert deleted
    assert result["status"] == "not_found"
    assert not page.exists()


class _Source:
    """A connected S3 prefix, and the add and remove steps of a sync."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.kb = _kb(tmp_path)
        (self.kb / ".env").write_text(
            "OPENKB_S3_ACCESS_KEY_ID=AKIA_TEST\nOPENKB_S3_SECRET_ACCESS_KEY=secret-test\n",
            encoding="utf-8",
        )
        monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
        monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)
        upsert_binding(
            self.kb, parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="")
        )
        self.objects = [RemoteObject(identity="s3://acme/a.txt", name="a.txt", version="v1")]
        self.remove_result = "removed"
        self.removals: list[str] = []

    def registry(self) -> HashRegistry:
        return HashRegistry(self.kb / ".openkb" / "hashes.json")

    def list_objects(self) -> list[RemoteObject]:
        return list(self.objects)

    def download(self, obj: RemoteObject, dest: Path) -> None:
        dest.write_bytes(b"text")

    def add(self, path: Path, kb_dir: Path, identity: str) -> str:
        self.registry().add("hash-a", {"doc_name": "a", "path": identity, "name": "a.txt"})
        return "added"

    def remove(self, kb_dir: Path, doc_id: str) -> str:
        self.removals.append(doc_id)
        if self.remove_result == "raise":
            raise OSError("disk is full")
        if self.remove_result == "removed":
            self.registry().remove_by_hash("hash-a")
        return self.remove_result

    def sync(self):
        outcome = sync_bindings(
            self.kb, add=self.add, remove=self.remove, backend_for=lambda *_args: self
        )
        return outcome.reports[0]


@pytest.mark.parametrize("failure", ["failed", "raise"])
def test_a_failed_removal_is_tried_again_at_the_next_sync(tmp_path, monkeypatch, failure):
    source = _Source(tmp_path, monkeypatch)
    assert source.sync().added == 1

    source.objects = []
    source.remove_result = failure
    assert source.sync().failed == 1

    source.remove_result = "removed"
    report = source.sync()

    assert report.removed == 1
    assert len(source.removals) == 2
    assert source.registry().get_by_path("s3://acme/a.txt") is None


def test_a_document_removed_by_hand_comes_back_with_a_sync(tmp_path, monkeypatch):
    source = _Source(tmp_path, monkeypatch)
    assert source.sync().added == 1

    assert source.registry().remove_by_hash("hash-a")
    report = source.sync()

    assert report.added == 1
    assert source.registry().get_by_path("s3://acme/a.txt") is not None


def test_a_search_waits_for_another_one_that_writes_the_index(tmp_path):
    kb = _kb(tmp_path)
    page = kb / "wiki" / "concepts" / "attention.md"
    page.write_text("alpha\n", encoding="utf-8")
    assert search(kb, "alpha")
    page.write_text("alpha and now also bravo\n", encoding="utf-8")

    hits: list = []
    errors: list = []
    finished = threading.Event()

    def run() -> None:
        try:
            hits.extend(search(kb, "bravo"))
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()

    # The write transaction of another search that updates the index now.
    other = sqlite3.connect(str(fts_db_path(kb)), isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        searching = threading.Thread(target=run, daemon=True)
        searching.start()
        # Without the write lock the search fails at once. With it, it waits.
        finished.wait(timeout=1.5)
        other.execute("COMMIT")
    finally:
        other.close()

    assert finished.wait(timeout=30)
    assert errors == []
    assert [hit["path"] for hit in hits] == ["concepts/attention.md"]
