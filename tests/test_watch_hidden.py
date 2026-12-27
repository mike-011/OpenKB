"""The watcher skips hidden files and hidden folders, at the start and later (#739).

Real files and the real observer. Every wait ends as soon as the expected file
is reported. "Not reported" is checked with a visible file written later: it
comes through the same queue after the hidden one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_watch_rename import _DEBOUNCE, Reported, _write

from openkb.watcher import start_watch

# Made before the start: a folder made later is watched only a moment after.
_THERE = ["seen.md", ".part/unfinished.md", ".part/inner/deep.md", "docs/.draft.md"]


def _watch(raw: Path):
    reported = Reported(raw)
    return reported, start_watch(raw, reported, debounce=_DEBOUNCE)


@pytest.fixture
def watched(tmp_path):
    # The folders above raw/ are hidden, as in ~/.config/openkb/kbs.
    raw = tmp_path / ".config" / "kb" / "raw"
    (tmp_path / ".config" / "kb" / ".openkb").mkdir(parents=True)
    for name in _THERE:
        _write(raw / name)
    reported, observer = _watch(raw)
    yield raw, reported
    observer.stop()
    observer.join()


def test_the_scan_at_start_skips_hidden_files_and_folders(watched):
    _, reported = watched
    assert reported.wait_for("seen.md") == {"seen.md"}


@pytest.mark.parametrize("name", [".part/new.md", ".part/inner/new.md", "docs/.new.md", ".new.md"])
def test_a_new_hidden_file_is_not_reported(watched, name):
    raw, reported = watched
    reported.wait_for("seen.md")
    _write(raw / name)
    _write(raw / "after.md")
    assert reported.wait_for("after.md") == {"after.md"}


def test_a_file_moved_into_a_hidden_folder_is_not_reported(watched):
    raw, reported = watched
    reported.wait_for("seen.md")
    (raw / "seen.md").rename(raw / ".part" / "seen.md")
    _write(raw / "after.md")
    assert reported.wait_for("after.md") == {"after.md"}


@pytest.mark.parametrize("hidden", [".part/unfinished.md", "docs/.draft.md"])
def test_a_file_moved_to_a_visible_place_is_reported(watched, hidden):
    raw, reported = watched
    reported.wait_for("seen.md")
    (raw / hidden).rename(raw / "docs" / "done.md")
    assert reported.wait_for("docs/done.md") == {"docs/done.md"}


def test_the_files_of_a_hidden_folder_that_gets_a_visible_name_are_reported(watched):
    raw, reported = watched
    reported.wait_for("seen.md")
    (raw / ".part").rename(raw / "done")
    expected = {"done/unfinished.md", "done/inner/deep.md"}
    assert reported.wait_for(*expected) == expected
