"""A failed rollback never costs the only copy (#605)."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from openkb.mutation import recover_pending_journals, snapshot_paths


def _kb_with_interrupted_concept_change(kb_dir: Path, name: str = "concepts") -> Path:
    (kb_dir / ".openkb").mkdir(parents=True)
    concepts = kb_dir / "wiki" / name
    concepts.mkdir(parents=True)
    (concepts / "a.md").write_text("before", encoding="utf-8")
    snapshot_paths(kb_dir, [concepts], operation="add", hardlink_dirs={concepts})
    # atomic_write_text gives the changed page a new inode, as the compiler does.
    from openkb.locks import atomic_write_text

    atomic_write_text(concepts / "a.md", "after")
    (concepts / "new.md").write_text("new", encoding="utf-8")
    return concepts


def _full_disk(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


def test_failed_folder_rollback_leaves_the_folder_in_place(tmp_path, monkeypatch):
    import shutil

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    monkeypatch.setattr(shutil, "copytree", _full_disk)

    messages = recover_pending_journals(tmp_path)

    assert any("retained for retry" in m for m in messages)
    assert (concepts / "a.md").read_text(encoding="utf-8") == "after"
    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]

    monkeypatch.undo()  # the disk has room again
    recover_pending_journals(tmp_path)

    assert (concepts / "a.md").read_text(encoding="utf-8") == "before"
    assert not (concepts / "new.md").exists()
    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]


def test_giving_up_keeps_the_backup_and_says_where_it_is(tmp_path, monkeypatch):
    import shutil

    import openkb.mutation as mut

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    monkeypatch.setattr(shutil, "copytree", _full_disk)

    messages: list[str] = []
    for _ in range(mut.MAX_ROLLBACK_ATTEMPTS):
        messages = recover_pending_journals(tmp_path)

    backups = list((tmp_path / ".openkb" / "staging").glob("rollback-*"))
    assert len(backups) == 1
    assert (backups[0] / "wiki" / "concepts" / "a.md").read_text(encoding="utf-8") == "before"
    assert any("GAVE UP" in m and str(backups[0]) in m for m in messages)
    assert (concepts / "a.md").exists()
    journal_dir = tmp_path / ".openkb" / "journal"
    assert not any(journal_dir.glob("*.json"))
    assert len(list(journal_dir.glob("*.gave-up"))) == 1
    monkeypatch.undo()
    assert recover_pending_journals(tmp_path) == []  # not tried on every command


def test_folder_rollback_removes_leftovers_of_a_stopped_try(tmp_path):
    concepts = _kb_with_interrupted_concept_change(tmp_path)
    leftover = concepts.parent / ".concepts.restore-new-deadbeef"
    leftover.mkdir()
    (leftover / "half.md").write_text("half", encoding="utf-8")

    recover_pending_journals(tmp_path)

    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]
    assert (concepts / "a.md").read_text(encoding="utf-8") == "before"


def test_kept_backup_still_works_after_giving_up(tmp_path, monkeypatch):
    """The copy fails five times and then works: the kept files are enough."""
    import shutil

    import openkb.mutation as mut

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    monkeypatch.setattr(shutil, "copytree", _full_disk)
    for _ in range(mut.MAX_ROLLBACK_ATTEMPTS):
        recover_pending_journals(tmp_path)
    monkeypatch.undo()
    (kept,) = (tmp_path / ".openkb" / "journal").glob("*.gave-up")
    kept.rename(kept.with_suffix(".json"))

    recover_pending_journals(tmp_path)

    assert (concepts / "a.md").read_text(encoding="utf-8") == "before"
    assert not (concepts / "new.md").exists()


class _Killed(BaseException):
    """Stands for a killed process: nothing in the code under test runs after it."""


def _kill_rollback(kb_dir: Path, monkeypatch, point: str) -> None:
    """Run the recovery and stop it at ``point`` of the folder swap."""
    import os
    import shutil

    real_copytree, real_replace, real_rmtree = shutil.copytree, os.replace, shutil.rmtree
    dead = False

    def die():
        nonlocal dead
        dead = True
        raise _Killed

    def copytree(src, dst, *args, **kwargs):
        if point == "during the copy":
            Path(dst).mkdir()
            (Path(dst) / "a.md").write_text("bef", encoding="utf-8")
            die()
        real_copytree(src, dst, *args, **kwargs)
        if point == "after the copy":
            die()

    def replace(src, dst):
        if dead:  # a dead process cleans nothing up
            raise _Killed
        real_replace(src, dst)
        if point == "after the first rename" and ".restore-old-" in str(dst):
            die()
        if point == "after the second rename" and ".restore-new-" in str(src):
            die()

    def rmtree(path, *args, **kwargs):
        if dead:
            raise _Killed
        if point == "during the clean-up" and ".restore-old-" in str(path):
            (Path(path) / "a.md").unlink()
            die()
        real_rmtree(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copytree", copytree)
        patched.setattr(os, "replace", replace)
        patched.setattr(shutil, "rmtree", rmtree)
        with pytest.raises(_Killed):
            recover_pending_journals(kb_dir)


CRASH_POINTS = {
    # point: content of the live page that must survive a failed next try
    "during the copy": "after",
    "after the copy": "after",
    "after the first rename": "after",
    "after the second rename": "before",
    "during the clean-up": "before",
}


@pytest.mark.parametrize(("point", "content"), CRASH_POINTS.items(), ids=list(CRASH_POINTS))
def test_killed_swap_loses_nothing(point, content, tmp_path, monkeypatch):
    import shutil

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    _kill_rollback(tmp_path, monkeypatch, point)

    with monkeypatch.context() as patched:  # the next try cannot copy
        patched.setattr(shutil, "copytree", _full_disk)
        recover_pending_journals(tmp_path)
    assert (concepts / "a.md").read_text(encoding="utf-8") == content
    assert (concepts / "new.md").exists() == (content == "after")

    recover_pending_journals(tmp_path)  # and the one after that can
    assert (concepts / "a.md").read_text(encoding="utf-8") == "before"
    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]


def test_kill_puts_back_the_folder_that_was_live_last(tmp_path, monkeypatch):
    """A leftover that could not be deleted is not taken for the live folder."""
    import shutil

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    _kill_rollback(tmp_path, monkeypatch, "after the first rename")
    leftover = concepts.parent / ".concepts.restore-old-00000000"
    leftover.mkdir()
    (leftover / "a.md").write_text("much older", encoding="utf-8")

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copytree", _full_disk)
        recover_pending_journals(tmp_path)

    assert (concepts / "a.md").read_text(encoding="utf-8") == "after"
    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]


def test_failed_try_leaves_no_old_pages_of_a_finished_swap(tmp_path, monkeypatch):
    """``openkb lint`` reads every ``*.md`` under ``wiki/``, hidden folders too."""
    import shutil

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    _kill_rollback(tmp_path, monkeypatch, "during the clean-up")
    assert list(concepts.parent.glob(".concepts.restore-old-*"))

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copytree", _full_disk)
        recover_pending_journals(tmp_path)

    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]


def test_unfinished_swap_is_kept_when_something_stands_in_its_place(tmp_path, monkeypatch):
    """The moved folder may be the only copy: a failed try does not delete it."""
    import shutil

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    _kill_rollback(tmp_path, monkeypatch, "after the first rename")
    concepts.mkdir()

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copytree", _full_disk)
        for _ in range(2):
            recover_pending_journals(tmp_path)
    (old,) = concepts.parent.glob(".concepts.restore-old-*")
    assert (old / "a.md").read_text(encoding="utf-8") == "after"

    recover_pending_journals(tmp_path)
    assert (concepts / "a.md").read_text(encoding="utf-8") == "before"
    assert sorted(p.name for p in concepts.parent.iterdir()) == ["concepts"]


# A folder name that is also a glob pattern, as in wiki/sources/images/.
BRACKETS = "Звіт [1]"


def test_name_with_brackets_leaves_nothing_behind(tmp_path):
    folder = _kb_with_interrupted_concept_change(tmp_path, BRACKETS)

    recover_pending_journals(tmp_path)

    assert (folder / "a.md").read_text(encoding="utf-8") == "before"
    assert [p.name for p in folder.parent.iterdir()] == [BRACKETS]


def test_name_with_brackets_survives_a_kill_and_a_failed_copy(tmp_path, monkeypatch):
    import shutil

    folder = _kb_with_interrupted_concept_change(tmp_path, BRACKETS)
    _kill_rollback(tmp_path, monkeypatch, "after the first rename")
    assert not folder.exists()

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copytree", _full_disk)
        recover_pending_journals(tmp_path)

    # The live folder is back, and the unused copy ("restore-new") is gone.
    assert (folder / "a.md").read_text(encoding="utf-8") == "after"
    assert [p.name for p in folder.parent.iterdir()] == [BRACKETS]


@pytest.mark.parametrize("name", ["я" * 117, "x" * 255], ids=["234 bytes", "255 bytes"])
def test_a_long_folder_name_is_rolled_back(name, tmp_path, monkeypatch):
    """The folders built next to it must not need a name the file system refuses (#877)."""
    folder = _kb_with_interrupted_concept_change(tmp_path, name)
    _kill_rollback(tmp_path, monkeypatch, "after the first rename")

    recover_pending_journals(tmp_path)

    assert (folder / "a.md").read_text(encoding="utf-8") == "before"
    assert [p.name for p in folder.parent.iterdir()] == [name]


def test_a_long_folder_name_is_rolled_back_by_the_running_process(tmp_path):
    folder = tmp_path / "wiki" / ("я" * 117)
    folder.mkdir(parents=True)
    (folder / "a.md").write_text("before", encoding="utf-8")
    snapshot = snapshot_paths(tmp_path, [folder], operation="add", hardlink_dirs={folder})
    (folder / "a.md").unlink()

    snapshot.rollback()

    assert (folder / "a.md").read_text(encoding="utf-8") == "before"


def test_a_long_page_name_is_restored_where_a_folder_stands(tmp_path):
    page = tmp_path / "wiki" / ("я" * 118 + ".md")
    page.parent.mkdir()
    page.write_text("before", encoding="utf-8")
    snapshot = snapshot_paths(tmp_path, [page], operation="add")
    page.unlink()
    page.mkdir()

    snapshot.rollback()

    assert page.read_text(encoding="utf-8") == "before"


def test_page_restored_first_does_not_hide_the_moved_folder(tmp_path, monkeypatch):
    """The journal names a page and its folder; the page is restored first."""
    import shutil

    concepts = tmp_path / "wiki" / "concepts"
    concepts.mkdir(parents=True)
    (tmp_path / ".openkb").mkdir()
    (concepts / "a.md").write_text("before", encoding="utf-8")
    snapshot_paths(tmp_path, [concepts, concepts / "a.md"], operation="add")
    (concepts / "new.md").write_text("new", encoding="utf-8")
    _kill_rollback(tmp_path, monkeypatch, "after the first rename")

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copytree", _full_disk)
        recover_pending_journals(tmp_path)

    assert (concepts / "new.md").read_text(encoding="utf-8") == "new"


def test_failed_second_rename_puts_the_folder_back(tmp_path, monkeypatch):
    import os

    concepts = _kb_with_interrupted_concept_change(tmp_path)
    real_replace = os.replace

    def replace(src, dst):
        if ".restore-new-" in str(src):
            raise PermissionError(errno.EACCES, "folder is in use")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    recover_pending_journals(tmp_path)

    assert (concepts / "a.md").read_text(encoding="utf-8") == "after"
