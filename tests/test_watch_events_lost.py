"""``openkb watch`` when the system drops file events (#947).

Linux and Windows do that when too many files change at once; watchdog reports it
with ``on_events_lost``. The observer is a stand-in that reports what a test tells
it to; the registry of the knowledge base is real.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import pytest
from watchdog.events import EventsLostEvent, FileCreatedEvent, FileSystemEventHandler

from openkb import watcher
from openkb.state import HashRegistry

MESSAGE = "lost file events"


class FakeObserver:
    """Delivers events to the handler as the thread of a real observer does."""

    def __init__(self) -> None:
        self.handler: FileSystemEventHandler | None = None
        self.path = ""

    def schedule(self, handler, path, recursive=False) -> None:
        self.handler, self.path = handler, path

    def start(self) -> None:
        pass

    def created(self, path: Path) -> None:
        self.handler.dispatch(FileCreatedEvent(str(path)))

    def lose_events(self) -> None:
        self.handler.dispatch(EventsLostEvent(self.path, is_directory=True))


class Timers:
    """Stands in for ``threading.Timer``: the debounce ends when a test says so."""

    def __init__(self) -> None:
        self.waiting: list[Timers.Timer] = []

    def __call__(self, delay, function):
        return self.Timer(self, function)

    class Timer:
        daemon = False

        def __init__(self, timers: Timers, function) -> None:
            self.timers, self.function = timers, function

        def start(self) -> None:
            self.timers.waiting.append(self)

        def cancel(self) -> None:
            if self in self.timers.waiting:
                self.timers.waiting.remove(self)

    def run(self) -> None:
        waiting, self.waiting = self.waiting, []
        for timer in waiting:
            timer.function()


class Watch:
    def __init__(self, kb_dir: Path, monkeypatch) -> None:
        self.raw = kb_dir / "raw"
        self.registry_file = kb_dir / ".openkb" / "hashes.json"
        self.batches: list[list[str]] = []
        self.timers = Timers()
        monkeypatch.setattr(watcher, "Observer", FakeObserver)
        monkeypatch.setattr(threading, "Timer", self.timers)

    def start(self) -> None:
        self.observer = watcher.start_watch(self.raw, self._add)
        self.timers.run()

    def _add(self, paths: list[str]) -> None:
        """What an add leaves behind: the content is in the registry."""
        self.batches.append([Path(path).relative_to(self.raw).as_posix() for path in paths])
        registry = HashRegistry(self.registry_file)
        for path in paths:
            registry.add(HashRegistry.hash_file(Path(path)), {"name": Path(path).name})

    def write(self, name: str, text: str) -> Path:
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


@pytest.fixture
def watch(kb_dir, monkeypatch) -> Watch:
    return Watch(kb_dir, monkeypatch)


def test_a_file_without_an_event_is_added(watch, caplog):
    watch.write("before.md", "before")
    watch.start()
    watch.observer.created(watch.write("seen.md", "seen"))
    watch.timers.run()
    watch.write("missed.md", "missed")
    watch.write("deep/missed-too.md", "missed too")
    watch.write(".hidden/part.md", "part")
    assert watch.batches == [["before.md"], ["seen.md"]]

    watch.observer.lose_events()
    watch.timers.run()

    assert watch.batches[2:] == [["deep/missed-too.md", "missed.md"]]
    assert MESSAGE in caplog.text


def test_files_that_were_handled_are_not_added_again(watch):
    watch.write("before.md", "before")
    watch.start()
    watch.observer.lose_events()
    watch.timers.run()
    assert watch.batches == [["before.md"]]


def test_an_event_and_the_second_look_give_one_add(watch):
    watch.start()
    watch.observer.created(watch.write("both.md", "both"))
    watch.observer.lose_events()
    watch.timers.run()
    assert watch.batches == [["both.md"]]


def test_many_losses_cost_one_look_and_one_message(watch, monkeypatch, caplog):
    watch.start()
    looks = []
    real = watcher._files_in
    monkeypatch.setattr(watcher, "_files_in", lambda folder: looks.append(folder) or real(folder))
    watch.write("missed.md", "missed")
    for _ in range(50):
        watch.observer.lose_events()
    watch.timers.run()
    watch.timers.run()
    assert (len(looks), watch.batches) == (1, [["missed.md"]])
    messages = [r for r in caplog.records if MESSAGE in r.getMessage()]
    assert [r.levelno for r in messages] == [logging.WARNING]


def test_without_a_loss_nothing_is_looked_through(watch, caplog):
    watch.start()
    watch.write("missed.md", "missed")
    watch.observer.created(watch.write("seen.md", "seen"))
    watch.timers.run()
    assert watch.batches == [["seen.md"]]
    assert MESSAGE not in caplog.text
