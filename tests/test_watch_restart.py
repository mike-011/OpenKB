"""Stop and start of watching while a document is still being added (#551).

No real timing: the observer is a fake that hands over the callback, a document
"takes long" until the test releases it, and the join timeouts of ``stop`` are
cut to zero.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from openkb.cli import AddFileResult
from openkb.watch_service import WatcherState, WatchRegistry

# Upper bound for a wait that is expected to end at once; never slept through.
_LIMIT = 10


class FakeObserver:
    """Stands in for the watchdog observer; ``drop`` reports a new file."""

    def __init__(self, callback) -> None:
        self._callback = callback
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float | None = None) -> None:
        pass

    def drop(self, path: Path) -> None:
        if not self.stopped:
            self._callback([str(path)])


class SlowAdd:
    """An add pipeline where ``slow*`` documents wait until they are released."""

    def __init__(self) -> None:
        self.slow_started = threading.Event()
        self.release = threading.Event()
        self.last_done = threading.Event()
        self.added: list[str] = []
        self.most_at_once = 0
        self._running = 0
        self._lock = threading.Lock()

    def __call__(self, path: Path, kb_dir: Path, bundle=None) -> AddFileResult:
        with self._lock:
            self._running += 1
            self.most_at_once = max(self.most_at_once, self._running)
        if path.name.startswith("slow"):
            self.slow_started.set()
            assert self.release.wait(_LIMIT)
        with self._lock:
            self._running -= 1
            self.added.append(path.name)
        if path.name == "last.md":
            self.last_done.set()
        return AddFileResult(path.name, str(path), "added", "ok")


@pytest.fixture
def add(monkeypatch):
    slow_add = SlowAdd()
    monkeypatch.setattr("openkb.watch_service._add_for_api", slow_add)
    monkeypatch.setattr(
        "openkb.watch_service.start_watch",
        lambda raw_dir, callback, debounce=2.0: FakeObserver(callback),
    )
    yield slow_add
    slow_add.release.set()


def _stop_while_busy(reg: WatchRegistry, state: WatcherState) -> None:
    """``stop`` whose wait for the worker runs out at once."""
    worker = state.worker_thread
    real_join = worker.join
    worker.join = lambda timeout=None: None
    try:
        assert reg.stop(state.kb) is True
    finally:
        worker.join = real_join
    assert worker.is_alive()


def _start_busy(reg: WatchRegistry, kb_dir: Path, add: SlowAdd) -> WatcherState:
    state = reg.start("kb", kb_dir)
    state.observer.drop(kb_dir / "raw" / "slow.md")
    assert add.slow_started.wait(_LIMIT)
    return state


def test_new_file_is_added_after_restart_during_a_long_add(kb_dir, add):
    reg = WatchRegistry()
    old = _start_busy(reg, kb_dir, add)
    _stop_while_busy(reg, old)
    # Otherwise the settings page offers "Stop" again instead of "Start".
    assert reg.status("kb")["active"] is False

    new = reg.start("kb", kb_dir)
    assert reg.status("kb")["active"] is True
    assert not new.observer.stopped
    new.observer.drop(kb_dir / "raw" / "last.md")
    add.release.set()

    assert add.last_done.wait(_LIMIT)
    assert add.added == ["slow.md", "last.md"]
    old.worker_thread.join(_LIMIT)
    assert reg.status("kb")["active"] is True
    reg.stop("kb")
    assert reg.status("kb") == {"kb": "kb", "active": False}


def test_restart_never_adds_two_documents_at_once(kb_dir, add):
    reg = WatchRegistry()
    old = _start_busy(reg, kb_dir, add)
    old.observer.drop(kb_dir / "raw" / "slow-queued.md")
    _stop_while_busy(reg, old)
    middle = reg.start("kb", kb_dir)
    middle.observer.drop(kb_dir / "raw" / "middle.md")
    _stop_while_busy(reg, middle)

    new = reg.start("kb", kb_dir)
    new.observer.drop(kb_dir / "raw" / "last.md")
    # The new worker is alive and has a file, but the first document still runs.
    new.worker_thread.join(0.05)
    assert add.added == []
    add.release.set()

    assert add.last_done.wait(_LIMIT)
    assert add.added == ["slow.md", "slow-queued.md", "middle.md", "last.md"]
    assert add.most_at_once == 1
    reg.stop("kb")


def test_failed_restart_does_not_forget_the_running_document(kb_dir, add, monkeypatch):
    reg = WatchRegistry()
    old = _start_busy(reg, kb_dir, add)
    _stop_while_busy(reg, old)

    def no_observer(*args, **kwargs):
        raise OSError("inotify watch limit reached")

    with monkeypatch.context() as patch:
        patch.setattr("openkb.watch_service.start_watch", no_observer)
        with pytest.raises(OSError):
            reg.start("kb", kb_dir)

    new = reg.start("kb", kb_dir)
    assert new.previous_worker is old.worker_thread
    new.observer.drop(kb_dir / "raw" / "last.md")
    add.release.set()
    assert add.last_done.wait(_LIMIT)
    assert add.added == ["slow.md", "last.md"]
    reg.stop("kb")


def test_restart_while_stop_still_waits(kb_dir, add):
    """The start may come before the stop call has returned."""
    reg = WatchRegistry()
    old = _start_busy(reg, kb_dir, add)
    waiting = threading.Event()
    real_join = old.worker_thread.join

    def join(timeout=None):
        waiting.set()
        real_join(_LIMIT)

    old.worker_thread.join = join
    stopper = threading.Thread(target=reg.stop, args=("kb",))
    stopper.start()
    assert waiting.wait(_LIMIT)

    new = reg.start("kb", kb_dir)
    assert new is not old
    new.observer.drop(kb_dir / "raw" / "last.md")
    add.release.set()
    stopper.join(_LIMIT)

    assert add.last_done.wait(_LIMIT)
    assert reg.get("kb") is new
    assert reg.status("kb")["active"] is True
    reg.stop("kb")


def test_event_stream_of_the_old_watcher_is_ended(kb_dir, add):
    """A client that follows the old watcher must learn that it is over."""
    reg = WatchRegistry()
    old = _start_busy(reg, kb_dir, add)
    _stop_while_busy(reg, old)
    reg.start("kb", kb_dir)
    add.release.set()
    old.worker_thread.join(_LIMIT)

    names = [event["event"] for event in old.events]
    assert names[-2:] == ["file_done", "watcher_stopped"]
    reg.stop("kb")
