"""What a rename in or out of raw/ adds (#731).

Real files and the real observer. Every wait ends as soon as the expected event
is there; the limit only stops a broken run.

"Nothing is added" is checked without a fixed sleep: a file written after the
move in question is reported after it, through the same queue.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from watchdog.version import VERSION_INFO as WATCHDOG

from openkb.watch_service import WatchRegistry
from openkb.watcher import start_watch

_LIMIT = 15
_DEBOUNCE = 0.2
_THERE = ["notes/old.md", "download/a.md", "single.md", "folder/a.md"]


class Reported:
    """The paths that the watcher of *raw* reported, relative to it."""

    def __init__(self, raw: Path) -> None:
        self.raw = raw
        self.paths: set[str] = set()
        self._changed = threading.Condition()

    def __call__(self, paths: list[str]) -> None:
        with self._changed:
            self.paths |= {Path(path).relative_to(self.raw).as_posix() for path in paths}
            self._changed.notify_all()

    def wait_for(self, *names: str) -> set[str]:
        """Wait until all *names* are reported; return all since the last call."""
        with self._changed:
            assert self._changed.wait_for(lambda: set(names) <= self.paths, _LIMIT), self.paths
            paths, self.paths = self.paths, set()
            return paths


@pytest.fixture
def watched(tmp_path):
    raw, outside = tmp_path / "raw", tmp_path / "outside"
    raw.mkdir()
    outside.mkdir()
    (tmp_path / ".openkb").mkdir()  # raw/ is in a knowledge base
    # Made before the start: a folder made later is watched only a moment after.
    for name in _THERE:
        _write(raw / name)
    reported = Reported(raw)
    observer = start_watch(raw, reported, debounce=_DEBOUNCE)
    reported.wait_for(*_THERE)
    yield raw, outside, reported
    observer.stop()
    observer.join()


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(path.as_posix(), encoding="utf-8")  # no two files are alike
    return path


def test_a_rename_in_a_subfolder_is_reported_under_the_new_name(watched):
    raw, _, reported = watched
    _write(raw / "notes" / ".report.tmp").rename(raw / "notes" / "report.md")
    assert reported.wait_for("notes/report.md") == {"notes/report.md"}


def test_the_files_of_a_renamed_folder_are_reported(watched):
    raw, _, reported = watched
    (raw / "download").rename(raw / "report")
    assert reported.wait_for("report/a.md") == {"report/a.md"}


def test_the_files_of_a_folder_moved_into_raw_are_reported(watched):
    raw, outside, reported = watched
    _write(outside / "new" / "a.md")
    _write(outside / "new" / "inner" / "b.md")
    (outside / "new").rename(raw / "new")
    expected = {"new/a.md", "new/inner/b.md"}
    assert reported.wait_for(*expected) == expected


@pytest.mark.skipif(
    WATCHDOG < (7, 1, 1), reason="watchdog 6 does not watch such a folder; #523 brings 7.1.1"
)
def test_a_file_put_later_into_a_folder_moved_into_raw_is_reported(watched):
    raw, outside, reported = watched
    _write(outside / "new" / "inner" / "a.md")
    (outside / "new").rename(raw / "new")
    reported.wait_for("new/inner/a.md")
    _write(raw / "new" / "b.md")
    _write(raw / "new" / "inner" / "c.md")
    assert reported.wait_for("new/b.md", "new/inner/c.md") == {"new/b.md", "new/inner/c.md"}


@pytest.mark.parametrize("moved", ["single.md", "folder"])
def test_a_move_out_of_raw_adds_nothing(watched, moved):
    raw, outside, reported = watched
    (raw / moved).rename(outside / moved)
    _write(raw / "after.md")
    assert reported.wait_for("after.md") == {"after.md"}


def test_the_files_of_a_new_folder_are_reported_when_raw_is_a_link(tmp_path):
    """The paths are reported below the link, as the rest of the program knows them (#877)."""
    (tmp_path / "real").mkdir()
    raw = tmp_path / "raw"
    raw.symlink_to("real")
    _write(tmp_path / "outside" / "a.md")
    reported = Reported(raw)
    observer = start_watch(raw, reported, debounce=_DEBOUNCE)
    try:
        (tmp_path / "outside").rename(raw / "new")
        assert reported.wait_for("new/a.md") == {"new/a.md"}
    finally:
        observer.stop()
        observer.join()


def test_only_a_supported_file_type_is_added_after_a_rename(kb_dir, monkeypatch):
    added: list[str] = []
    done = threading.Event()

    class Result:
        status, message = "added", ""

    def add(path, *args, **kwargs):
        added.append(path.name)
        if path.name == "report.md":
            done.set()
        return Result()

    monkeypatch.setattr("openkb.watch_service._add_for_api", add)
    registry = WatchRegistry()
    registry.start("kb", kb_dir, debounce=_DEBOUNCE)
    try:
        raw = kb_dir / "raw"
        # One batch, added in the order of the paths: report.md is the last.
        _write(raw / ".one.tmp").rename(raw / "data.bin")
        _write(raw / ".two.tmp").rename(raw / "report.md")
        assert done.wait(_LIMIT)
    finally:
        registry.stop("kb")
    assert added == ["report.md"]
