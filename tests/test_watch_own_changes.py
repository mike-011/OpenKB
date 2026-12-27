"""What an add writes to raw/ does not start the next add (#687).

Real files, the real observer and the real add, through ``openkb watch`` and the
REST API; only the compile step (the model calls) is a stand-in.

"Nothing more happens" is checked without a fixed sleep: a file added after the
add in question goes through the same queue, and is reported last.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb import watcher
from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file, cli
from openkb.watch_service import WatchRegistry

_LIMIT = 15
_DEBOUNCE = 0.2
NAMES = ["paper.md", "my paper.md", "мой отчёт.md", "папка звітів/мій звіт.md"]


@pytest.fixture
def compiled(monkeypatch) -> list[str]:
    """The texts that were compiled. "partial" ends as partial, "broken" fails."""
    texts: list[str] = []

    async def compile_short_doc(doc_name, source_path, *args, **kwargs):
        text = source_path.read_text(encoding="utf-8")
        texts.append(text)
        if "broken" in text:
            raise RuntimeError("no model")
        return CompileOutcome("partial" not in text, ["missing"], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    monkeypatch.setattr("openkb.cli._run_compile_with_retry", _run_once)
    return texts


def _run_once(coro_factory, label):
    import asyncio

    return asyncio.run(coro_factory())


@pytest.fixture(params=["cli", "rest"])
def added(request, kb_dir, compiled, monkeypatch):
    """Watching runs. Returns the (file name, status) of every add, in order."""
    results: list[tuple[str, str]] = []

    def add(path, *args, **kwargs):
        status = add_single_file(path, *args, **kwargs)
        results.append((path.name, status))
        return status

    monkeypatch.setattr("openkb.cli.add_single_file", add)
    if request.param == "rest":
        registry = WatchRegistry()
        registry.start("kb", kb_dir, debounce=_DEBOUNCE)
        yield results
        registry.stop("kb")
        return

    observers, started = [], threading.Event()
    real_start = watcher.start_watch

    def start_watch(raw_dir, callback, debounce=2.0):
        observers.append(real_start(raw_dir, callback, _DEBOUNCE))
        started.set()
        return observers[0]

    monkeypatch.setattr(watcher, "start_watch", start_watch)
    thread = threading.Thread(
        target=lambda: CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "watch"]), daemon=True
    )
    thread.start()
    assert started.wait(_LIMIT)
    yield results
    observers[0].stop()
    thread.join(_LIMIT)


def _write(kb_dir: Path, name: str, text: str) -> None:
    path = kb_dir / "raw" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _wait_until(condition) -> None:
    deadline = time.monotonic() + _LIMIT
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _let_the_echo_pass(kb_dir: Path, added: list, compiled: list) -> None:
    """Two more files, one after the other, each after a whole debounce."""
    for name in ("next.md", "last.md"):
        _write(kb_dir, name, name)
        _wait_until(lambda name=name: (name, "added") in added)
    compiled[:] = [text for text in compiled if text not in ("next.md", "last.md")]
    added[:] = [item for item in added if item[0] not in ("next.md", "last.md")]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    ("text", "status"), [("partial", "added_partial"), ("broken", "failed"), ("fine", "added")]
)
def test_one_file_is_one_add(kb_dir, added, compiled, name, text, status):
    _write(kb_dir, name, text)
    _wait_until(lambda: added)
    _let_the_echo_pass(kb_dir, added, compiled)

    assert compiled == [text]
    assert added == [(Path(name).name, status)]
    assert (kb_dir / "raw" / name).read_text(encoding="utf-8") == text


def test_partial_document_is_added_again_when_the_file_changed(kb_dir, added, compiled):
    _write(kb_dir, "мой отчёт.md", "partial")
    _wait_until(lambda: added)
    _write(kb_dir, "мой отчёт.md", "now fine")
    _wait_until(lambda: len(added) > 1)
    _let_the_echo_pass(kb_dir, added, compiled)

    assert compiled == ["partial", "now fine"]
    assert added == [("мой отчёт.md", "added_partial"), ("мой отчёт.md", "added")]


def test_failed_document_is_tried_again_when_the_file_is_copied_again(kb_dir, added, compiled):
    _write(kb_dir, "paper.md", "broken")
    _wait_until(lambda: added)
    _write(kb_dir, "paper.md", "broken")
    _wait_until(lambda: len(added) > 1)
    _let_the_echo_pass(kb_dir, added, compiled)

    assert added == [("paper.md", "failed")] * 2


def test_partial_document_is_retried_when_the_user_asks(kb_dir, compiled):
    _write(kb_dir, "paper.md", "partial")
    for _ in range(2):
        assert add_single_file(kb_dir / "raw" / "paper.md", kb_dir) == "added_partial"
    assert compiled == ["partial", "partial"]


def test_target_of_a_link_in_raw_is_not_touched(kb_dir, tmp_path_factory, compiled):
    """A link must not count as "already in its place": remove would delete the target."""
    target = tmp_path_factory.mktemp("home") / "мой отчёт.md"
    target.write_text("fine", encoding="utf-8")
    link = kb_dir / "raw" / "paper.md"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("no symlinks here")
    add_single_file(link, kb_dir)
    CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "remove", "paper", "--yes"])
    assert target.read_text(encoding="utf-8") == "fine"


def test_watching_a_folder_that_is_no_knowledge_base_leaves_nothing_behind(tmp_path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    arrived = threading.Event()
    observer = watcher.start_watch(raw_dir, lambda paths: arrived.set(), debounce=0.05)
    try:
        (raw_dir / "звіт.md").write_text("text", encoding="utf-8")
        assert arrived.wait(_LIMIT)
    finally:
        observer.stop()
        observer.join()
    assert [path.name for path in tmp_path.iterdir()] == ["raw"]
