"""A start of watching adds the new files that are already in raw/ (#654).

Every case runs through both entry points, ``openkb watch`` and the REST API,
with real files, the real observer and the real add; only the compile step
(the model calls) is a stand-in that writes down which document it got.

"Nothing happens" is checked without a sleep: a new file named ``zz-new.md`` is
always added last, so once it is there the other files have had their turn.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb import watcher
from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file, cli
from openkb.locks import kb_ingest_lock
from openkb.state import HashRegistry
from openkb.watch_service import WatchRegistry

_LIMIT = 15
_NEVER = 3600.0


class CommandLine:
    """``openkb watch``; a stop of the observer ends it like Ctrl+C."""

    def __init__(self, kb_dir: Path, monkeypatch) -> None:
        self._kb_dir = kb_dir
        self._debounce = 0.2
        self._observer = None
        self._started = threading.Event()
        real_start = watcher.start_watch

        def start_watch(raw_dir, callback, debounce=2.0):
            self._observer = real_start(raw_dir, callback, self._debounce)
            self._started.set()
            return self._observer

        monkeypatch.setattr(watcher, "start_watch", start_watch)

    def start(self, debounce: float = 0.2) -> None:
        self._debounce = debounce
        self._started.clear()
        self._thread = threading.Thread(
            target=lambda: CliRunner().invoke(cli, ["--kb-dir", str(self._kb_dir), "watch"]),
            daemon=True,
        )
        self._thread.start()
        assert self._started.wait(_LIMIT)

    def stop(self) -> None:
        self._observer.stop()
        self._thread.join(_LIMIT)


class RestApi:
    """The registry behind ``/watch/start`` and ``/watch/stop``."""

    def __init__(self, kb_dir: Path, monkeypatch) -> None:
        self._kb_dir = kb_dir
        self._registry = WatchRegistry()

    def start(self, debounce: float = 0.2) -> None:
        self._registry.start("kb", self._kb_dir, debounce=debounce)

    def stop(self) -> None:
        self._registry.stop("kb")


@pytest.fixture
def compiled(monkeypatch) -> list[str]:
    names: list[str] = []

    async def compile_short_doc(doc_name, *args, **kwargs):
        names.append(doc_name)
        return CompileOutcome(doc_name != "partial", [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    return names


@pytest.fixture(params=[CommandLine, RestApi])
def watch(request, kb_dir, compiled, monkeypatch):
    entry_point = request.param(kb_dir, monkeypatch)
    yield entry_point
    entry_point.stop()


def _documents(kb_dir: Path) -> dict[str, str]:
    entries = json.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
    return {file_hash: meta["doc_name"] for file_hash, meta in entries.items()}


def _wait_for(kb_dir: Path, name: str) -> None:
    deadline = time.monotonic() + _LIMIT
    while name not in _documents(kb_dir).values():
        assert time.monotonic() < deadline, f"{name} was never added"
        time.sleep(0.02)


def _write(kb_dir: Path, name: str, text: str) -> Path:
    path = kb_dir / "raw" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_file_copied_just_before_a_stop_is_added_by_the_next_start(kb_dir, watch, compiled):
    watch.start(debounce=_NEVER)
    _write(kb_dir, "early.md", "# Early")
    watch.stop()
    assert compiled == []

    watch.start()
    _wait_for(kb_dir, "early")
    assert compiled == ["early"]


def test_files_copied_while_watching_was_off_are_added(kb_dir, watch, compiled):
    _write(kb_dir, "folder/inner.md", "# Inner")
    _write(kb_dir, "zz-new.md", "# New")
    watch.start()
    _wait_for(kb_dir, "zz-new")
    assert compiled == ["inner", "zz-new"]


def test_added_files_and_their_copies_cost_no_model_call(kb_dir, watch, compiled):
    assert add_single_file(_write(kb_dir, "paper.md", "# Paper"), kb_dir) == "added"
    assert add_single_file(_write(kb_dir, "partial.md", "# Part"), kb_dir) == "added_partial"
    assert add_single_file(_write(kb_dir, "renamed.md", "# Renamed"), kb_dir) == "added"
    (kb_dir / "raw" / "renamed.md").rename(kb_dir / "raw" / "other.md")
    _write(kb_dir, "copy.md", "# Paper")
    before = _documents(kb_dir)
    compiled.clear()

    _write(kb_dir, "zz-new.md", "# New")
    watch.start()
    _wait_for(kb_dir, "zz-new")
    assert compiled == ["zz-new"]
    assert before.items() <= _documents(kb_dir).items()
    assert len(_documents(kb_dir)) == len(before) + 1


def test_changed_file_updates_its_document(kb_dir, watch, compiled):
    paper = _write(kb_dir, "paper.md", "# Paper")
    assert add_single_file(paper, kb_dir) == "added"
    compiled.clear()

    paper.write_text("# Paper, second edition", encoding="utf-8")
    _write(kb_dir, "zz-new.md", "# New")
    watch.start()
    _wait_for(kb_dir, "zz-new")
    assert compiled == ["paper", "zz-new"]
    assert sorted(_documents(kb_dir).values()) == ["paper", "zz-new"]
    assert _documents(kb_dir)[HashRegistry.hash_file(paper)] == "paper"


def test_same_new_content_under_two_names_is_added_once(kb_dir, watch, compiled):
    _write(kb_dir, "one.md", "# Same")
    _write(kb_dir, "two.md", "# Same")
    _write(kb_dir, "zz-new.md", "# New")
    watch.start()
    _wait_for(kb_dir, "zz-new")
    assert compiled == ["one", "zz-new"]


def test_document_being_added_during_the_start_is_not_added_again(kb_dir, watch, compiled):
    """An upload or the worker of a stopped watcher may still be at work."""
    paper = _write(kb_dir, "paper.md", "# Paper")
    _write(kb_dir, "zz-new.md", "# New")
    with kb_ingest_lock(kb_dir / ".openkb"):
        watch.start(debounce=0.01)
        time.sleep(0.2)  # the look through raw/ now waits for this document
        assert add_single_file(paper, kb_dir) == "added"
    _wait_for(kb_dir, "zz-new")
    assert compiled == ["paper", "zz-new"]


def test_hidden_and_unsupported_files_are_not_reported(tmp_path):
    kb_dir = tmp_path / "kb"
    _write(kb_dir, ".draft.md", "x")
    _write(kb_dir, ".stversions/old.md", "x")
    _write(kb_dir, "photo.xyz", "x")
    new = _write(kb_dir, "new.MD", "x")
    batches, arrived = [], threading.Event()
    observer = watcher.start_watch(
        kb_dir / "raw", lambda paths: (batches.append(paths), arrived.set()), debounce=0.05
    )
    try:
        assert arrived.wait(_LIMIT)
    finally:
        observer.stop()
        observer.join()
    assert batches == [[str(new)]]


def test_file_still_being_copied_at_the_start_waits_for_the_debounce(tmp_path):
    kb_dir = tmp_path / "kb"
    growing = _write(kb_dir, "big.md", "start ")
    contents, arrived = [], threading.Event()

    def callback(paths):
        contents.extend(Path(path).read_text(encoding="utf-8") for path in paths)
        arrived.set()

    observer = watcher.start_watch(kb_dir / "raw", callback, debounce=1.0)
    try:
        for part in ("middle ", "end"):
            time.sleep(0.6)
            with growing.open("a", encoding="utf-8") as fh:
                fh.write(part)
        assert arrived.wait(_LIMIT)
    finally:
        observer.stop()
        observer.join()
    assert contents == ["start middle end"]
