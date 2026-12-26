"""Tests for openkb.watcher (Task 12)."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from openkb.watcher import DebouncedHandler, start_watch


def _make_file_event(src_path: str, is_directory: bool = False):
    """Create a mock watchdog file event."""
    event = MagicMock()
    event.src_path = src_path
    event.is_directory = is_directory
    return event


class TestDebouncedHandler:
    def test_collects_created_files(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler.on_created(_make_file_event("/raw/doc.pdf"))
        handler.on_created(_make_file_event("/raw/notes.md"))

        # Cancel pending timer; check pending set
        if handler._timer:
            handler._timer.cancel()

        assert "/raw/doc.pdf" in handler._pending
        assert "/raw/notes.md" in handler._pending

    def test_collects_modified_files(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler.on_modified(_make_file_event("/raw/paper.txt"))

        if handler._timer:
            handler._timer.cancel()

        assert "/raw/paper.txt" in handler._pending

    def test_ignores_directories(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler.on_created(_make_file_event("/raw/subdir", is_directory=True))

        if handler._timer:
            handler._timer.cancel()

        assert len(handler._pending) == 0

    def test_ignores_hidden_files(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler.on_created(_make_file_event("/raw/.hidden_file"))
        handler.on_created(_make_file_event("/raw/.DS_Store"))

        if handler._timer:
            handler._timer.cancel()

        assert len(handler._pending) == 0

    def test_flush_calls_callback_with_sorted_paths(self):
        received = []

        def callback(paths):
            received.extend(paths)

        handler = DebouncedHandler(callback, debounce_seconds=100)
        handler._pending = {"/raw/b.pdf", "/raw/a.md", "/raw/c.txt"}

        handler._flush()

        assert received == ["/raw/a.md", "/raw/b.pdf", "/raw/c.txt"]

    def test_flush_clears_pending(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)
        handler._pending = {"/raw/doc.pdf"}

        handler._flush()

        assert len(handler._pending) == 0

    def test_flush_does_not_call_callback_when_empty(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler._flush()

        callback.assert_not_called()

    def test_debounce_resets_timer_on_new_event(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler.on_created(_make_file_event("/raw/a.pdf"))
        first_timer = handler._timer

        handler.on_created(_make_file_event("/raw/b.pdf"))
        second_timer = handler._timer

        # Timer should have been replaced
        assert first_timer is not second_timer

        if handler._timer:
            handler._timer.cancel()

    def test_mixed_events_collected(self):
        callback = MagicMock()
        handler = DebouncedHandler(callback, debounce_seconds=100)

        handler.on_created(_make_file_event("/raw/new.pdf"))
        handler.on_modified(_make_file_event("/raw/existing.md"))
        handler.on_created(_make_file_event("/raw/.hidden"))  # should be ignored
        handler.on_created(_make_file_event("/raw/subdir", is_directory=True))  # ignored

        if handler._timer:
            handler._timer.cancel()

        assert handler._pending == {"/raw/new.pdf", "/raw/existing.md"}


@pytest.mark.parametrize("temporary", [".report.md.X1", "report.md.crdownload"])
def test_a_file_renamed_to_its_final_name_is_noticed(tmp_path, temporary):
    """Real files and a real observer (#510)."""
    final = str(tmp_path / "report.md")
    reported, arrived = [], threading.Event()

    def callback(paths):
        reported.extend(paths)
        # Not the first batch: under load the debounce can end between the write
        # and the rename, and then the temporary name comes first, alone (#835).
        if final in paths:
            arrived.set()

    observer = start_watch(tmp_path, callback, debounce=0.3)
    try:
        (tmp_path / temporary).write_text("text", encoding="utf-8")
        (tmp_path / temporary).rename(final)
        assert arrived.wait(30), f"the final name was not reported: {reported}"
    finally:
        observer.stop()
        observer.join()
    others = [path for path in reported if path != final]
    hidden = temporary.startswith(".")
    assert others == [] or (not hidden and others == [str(tmp_path / temporary)])


def test_renaming_before_the_debounce_ends_drops_the_temporary_name():
    handler = DebouncedHandler(MagicMock(), debounce_seconds=100)
    handler.on_created(_make_file_event("/raw/report.md.crdownload"))
    event = _make_file_event("/raw/report.md.crdownload")
    event.dest_path = "/raw/report.md"
    handler.on_moved(event)
    handler._timer.cancel()
    assert handler._pending == {"/raw/report.md"}


def test_renaming_to_a_hidden_name_drops_the_file():
    handler = DebouncedHandler(MagicMock(), debounce_seconds=100)
    handler.on_created(_make_file_event("/raw/a.md"))
    event = _make_file_event("/raw/a.md")
    event.dest_path = "/raw/.trash.md"
    handler.on_moved(event)
    handler._timer.cancel()
    assert handler._pending == set()
