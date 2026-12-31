"""Linked pages, folders on another disk and two disk errors in a row (#913)."""

from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb import config, locks, mutation, removed_text
from openkb.add_coordinator import AddMutationPlan, DirtyRollbackError, run_add_mutation
from openkb.cli import cli
from openkb.locks import atomic_write_text, kb_ingest_lock
from openkb.mutation import MutationSnapshot, recover_pending_journals, snapshot_paths
from openkb.state import HashRegistry


class Killed(BaseException):
    pass


def _tree(folder: Path) -> dict[str, str]:
    """Every file with its text and every link with the place it names."""
    found = [p for p in folder.rglob("*") if p.is_symlink() or p.is_file()]
    return {
        p.relative_to(folder).as_posix(): f"-> {os.readlink(p)}"
        if p.is_symlink()
        else p.read_text(encoding="utf-8")
        for p in found
    }


def _undo(snapshot: MutationSnapshot, how: str) -> None:
    if how == "rollback":
        snapshot.rollback()
        snapshot.discard()
    else:
        messages = recover_pending_journals(snapshot.kb_dir)
        assert any("Rolled back" in message for message in messages), messages


@pytest.fixture
def pages(kb_dir) -> Path:
    """A folder with a page, a linked page, a link without a target and a linked folder."""
    folder = kb_dir / "wiki" / "concepts"
    folder.mkdir(parents=True, exist_ok=True)
    shared = kb_dir / "shared"
    (shared / "empty").mkdir(parents=True)
    (shared / "page.md").write_text("shared", encoding="utf-8")
    (folder / "own.md").write_text("own", encoding="utf-8")
    (folder / "linked.md").symlink_to("../../shared/page.md")
    (folder / "dangling.md").symlink_to("../../shared/gone.md")
    (folder / "folder").symlink_to("../../shared/empty", target_is_directory=True)
    return folder


def _replace_link(folder: Path) -> None:
    atomic_write_text(folder / "linked.md", "changed")


def _delete_link(folder: Path) -> None:
    (folder / "linked.md").unlink()


def _change_other_page(folder: Path) -> None:
    atomic_write_text(folder / "own.md", "changed")
    (folder / "new.md").symlink_to("own.md")


CHANGES = [_replace_link, _delete_link, _change_other_page]


@pytest.mark.parametrize("change", CHANGES, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.parametrize("how", ["rollback", "recovery"])
@pytest.mark.parametrize("hard_links", [True, False], ids=["hard links", "copies"])
def test_undone_change_leaves_links_as_they_were(kb_dir, pages, change, how, hard_links):
    before = _tree(kb_dir / "wiki"), _tree(kb_dir / "shared")
    snapshot = snapshot_paths(
        kb_dir, [pages], operation="add", hardlink_dirs={pages} if hard_links else None
    )
    change(pages)
    _undo(snapshot, how)
    assert (_tree(kb_dir / "wiki"), _tree(kb_dir / "shared")) == before


@pytest.mark.parametrize("code", ["EOPNOTSUPP", "ENOSYS", "EMLINK", "EINVAL", "EPERM", "EXDEV"])
@pytest.mark.parametrize("how", ["rollback", "recovery"])
def test_any_error_of_a_hard_link_is_answered_with_a_copy(kb_dir, monkeypatch, code, how):
    def link(*_args, **_kwargs):
        raise OSError(getattr(errno, code), "no hard link")

    monkeypatch.setattr(os, "link", link)
    page = kb_dir / "wiki" / "page.md"
    page.write_text("before", encoding="utf-8")
    snapshot = snapshot_paths(kb_dir, [page], operation="remove", hardlink_dirs={page})
    page.unlink()
    _undo(snapshot, how)
    assert page.read_text(encoding="utf-8") == "before"


def test_linked_backup_of_a_file_with_a_long_name_is_restored(kb_dir):
    page = kb_dir / "wiki" / f"{'n' * 245}.md"
    page.write_text("before", encoding="utf-8")
    snapshot = snapshot_paths(kb_dir, [page], operation="remove", hardlink_dirs={page})
    page.unlink()
    snapshot.rollback()
    assert page.read_text(encoding="utf-8") == "before"


@pytest.fixture
def mounted(pages, monkeypatch) -> Path:
    """``pages`` behaves as a mount: it has no new name, and nothing is moved into it."""
    root = f"{pages}{os.sep}"

    def wrap(real):
        def call(src, dst, *args, **kwargs):
            if str(pages) in (str(src), str(dst)):
                raise OSError(errno.EBUSY, "Device or resource busy")
            if str(src).startswith(root) != str(dst).startswith(root):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(src, dst, *args, **kwargs)

        return call

    monkeypatch.setattr(os, "replace", wrap(os.replace))
    monkeypatch.setattr(os, "link", wrap(os.link))
    return pages


@pytest.mark.parametrize("change", CHANGES, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.parametrize("how", ["rollback", "recovery"])
@pytest.mark.parametrize("hard_links", [True, False], ids=["hard links", "copies"])
def test_folder_that_is_a_mount_is_restored(kb_dir, mounted, change, how, hard_links):
    before = _tree(kb_dir / "wiki")
    snapshot = snapshot_paths(
        kb_dir, [mounted], operation="add", hardlink_dirs={mounted} if hard_links else None
    )
    change(mounted)
    _undo(snapshot, how)
    assert _tree(kb_dir / "wiki") == before
    assert not list(mounted.parent.glob(".*restore-*"))


def _linked_raw(kb: Path, outside: Path) -> Path:
    outside.write_text("the only copy", encoding="utf-8")
    (kb / "raw" / "paper.md").symlink_to(outside)
    return outside


def _raw_in_linked_folder(kb: Path, outside: Path) -> Path:
    outside.mkdir()
    (kb / "raw").rmdir()
    (kb / "raw").symlink_to(outside, target_is_directory=True)
    (outside / "paper.md").write_text("the only copy", encoding="utf-8")
    return outside / "paper.md"


def _document(kb: Path, outside: Path, make) -> Path:
    raw = make(kb, outside)
    entry = {"name": "paper.md", "doc_name": "paper", "type": "short", "path": "raw/paper.md"}
    entry["raw_path"] = "raw/paper.md"
    atomic_write_text(
        kb / ".openkb" / "hashes.json", json.dumps({HashRegistry.hash_file(raw): entry})
    )
    (kb / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
    return raw


def _stop_after_commit(patch: pytest.MonkeyPatch, step: str) -> None:
    def killed(*_args, **_kwargs):
        raise Killed

    if step == "commit":
        patch.setattr(removed_text, "finish_removal", killed)
    elif step == "late files":
        patch.setattr(removed_text, "append_log", killed)
    else:
        patch.setattr(MutationSnapshot, "discard", killed)


def _next_command(kb: Path) -> None:
    with kb_ingest_lock(kb / ".openkb"):
        pass


@pytest.mark.parametrize("step", ["commit", "late files", "log"])
@pytest.mark.parametrize("make", [_linked_raw, _raw_in_linked_folder], ids=["link", "folder"])
def test_next_command_finishes_a_removal_stopped_after(
    kb_dir, tmp_path_factory, monkeypatch, caplog, step, make
):
    outside = tmp_path_factory.mktemp("outside") / "place"
    raw = _document(kb_dir, outside, make)
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _stop_after_commit(patch, step)
        CliRunner().invoke(
            cli, ["--kb-dir", str(kb_dir), "remove", "paper", "--yes"], catch_exceptions=False
        )
    assert json.loads((kb_dir / ".openkb" / "hashes.json").read_text()) == {}
    _next_command(kb_dir)
    log = (kb_dir / "wiki" / "log.md").read_text(encoding="utf-8")
    assert log.count("remove | paper.md") == 1
    assert not list((kb_dir / ".openkb" / "journal").glob("*"))
    if make is _linked_raw:
        assert not (kb_dir / "raw" / "paper.md").is_symlink()
        assert raw.read_text(encoding="utf-8") == "the only copy"
    elif step == "commit":  # never deleted outside of the knowledge base, but named
        assert raw.exists() and "raw/paper.md is still there" in caplog.text


@pytest.mark.parametrize(
    "finish",
    [{"late": {"../outside": "y"}, "log_size": 0}, {"late": 1}, [1]],
    ids=["path outside", "wrong type inside", "wrong type"],
)
def test_damaged_note_of_a_removal_does_not_block_the_next_command(tmp_path, finish):
    kb_dir, outside = tmp_path / "kb", tmp_path / "outside"
    (kb_dir / ".openkb").mkdir(parents=True)
    (kb_dir / "wiki").mkdir()
    outside.symlink_to("y")
    snapshot = snapshot_paths(kb_dir, [], operation="remove", details={"name": "a"})
    snapshot.details["finish"] = finish
    snapshot.mark_committed()
    _next_command(kb_dir)
    assert outside.is_symlink()
    assert not list((kb_dir / ".openkb" / "journal").glob("*"))


def _broken_journal_folder(patch: pytest.MonkeyPatch, *, write: bool) -> None:
    """Journals cannot be deleted; with ``write`` the end of their write fails too."""
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.parent.name == "journal" and self.suffix == ".json":
            raise OSError(errno.EIO, "Input/output error")
        real(self, *args, **kwargs)

    def fsync(path: Path) -> None:
        if path.name == "journal":
            raise OSError(errno.EIO, "Input/output error")

    patch.setattr(Path, "unlink", unlink)
    if write:
        patch.setattr(locks, "_fsync_directory", fsync)
        patch.setattr(mutation, "_fsync_directory", fsync)


def _add(kb: Path, name: str) -> bool:
    registry = kb / ".openkb" / "hashes.json"

    def body(_snapshot) -> None:
        atomic_write_text(registry, json.dumps({**json.loads(registry.read_text()), name: {}}))

    return run_add_mutation(kb, AddMutationPlan("add", {"name": name}, [registry], body))


def test_folder_import_stops_when_a_journal_cannot_be_deleted(kb_dir, monkeypatch, capsys):
    registry = kb_dir / ".openkb" / "hashes.json"
    added = []
    with kb_ingest_lock(kb_dir / ".openkb"):
        assert _add(kb_dir, "first")
        with monkeypatch.context() as patch, pytest.raises(DirtyRollbackError):
            _broken_journal_folder(patch, write=True)
            _add(kb_dir, "second")
            added.append("second")
    assert "Input/output error" in capsys.readouterr().out
    _next_command(kb_dir)
    with kb_ingest_lock(kb_dir / ".openkb"):
        assert _add(kb_dir, "third")
    _next_command(kb_dir)
    assert not added and set(json.loads(registry.read_text())) == {"first", "third"}


def test_committed_journal_that_cannot_be_deleted_is_never_rolled_back(kb_dir, monkeypatch):
    new = kb_dir / "raw" / "new.md"
    snapshot = snapshot_paths(kb_dir, [new], operation="add")
    new.write_text("new", encoding="utf-8")
    snapshot.mark_committed()
    with monkeypatch.context() as patch:
        _broken_journal_folder(patch, write=False)
        _next_command(kb_dir)
    _next_command(kb_dir)
    assert new.read_text(encoding="utf-8") == "new"
    assert not list((kb_dir / ".openkb" / "journal").glob("*"))


def test_mount_with_a_full_disk_keeps_the_backup(kb_dir, mounted, monkeypatch):
    before = _tree(kb_dir / "wiki")
    snapshot = snapshot_paths(kb_dir, [mounted], operation="add", hardlink_dirs={mounted})
    _replace_link(mounted)
    atomic_write_text(mounted / "own.md", "changed")

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfileobj", full)
        assert snapshot.rollback_best_effort()
    _undo(snapshot, "recovery")
    assert _tree(kb_dir / "wiki") == before


def test_a_long_page_name_on_a_mount_is_restored(kb_dir, mounted):
    """The file of the atomic write next to it must not have a longer name (#1085)."""
    page = mounted / f"{'x' * 252}.md"
    page.write_text("old", encoding="utf-8")
    snapshot = snapshot_paths(kb_dir, [mounted], operation="add")
    page.unlink()
    atomic_write_text(page, "new")
    _undo(snapshot, "rollback")
    assert page.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize(
    "place",
    ["wiki/concepts", "wiki", "raw", "output/skills/a", ".openkb", ".openkb/journal", ".", "HOME"],
)
def test_next_command_removes_the_file_of_a_killed_write(kb_dir, monkeypatch, place):
    """Not one of the last minute, not a file of the user, and nothing behind a link."""
    folder = config.GLOBAL_CONFIG_DIR if place == "HOME" else kb_dir / place
    folder.mkdir(parents=True, exist_ok=True)
    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(locks, "_replace_with_retry", lambda *_: (_ for _ in ()).throw(Killed))
        patch.setattr(Path, "unlink", lambda *_args, **_kwargs: None)
        atomic_write_text(folder / "page.md", "half")
    (left,) = folder.glob(".openkb-write-*.tmp")
    others = [folder / ".page.md.abcd1234.tmp", folder / ".openkb-write-young.tmp"]
    for path in others:
        path.write_text("x", encoding="utf-8")
    for path in (left, others[0]):
        os.utime(path, (0, 0))
    _next_command(kb_dir)
    assert not left.exists()
    assert all(path.exists() for path in others)


def test_a_folder_that_goes_meanwhile_stops_no_command(kb_dir, monkeypatch):
    def gone(*_args):
        raise FileNotFoundError

    monkeypatch.setattr(Path, "glob", gone)
    locks._remove_unfinished_writes(kb_dir)


def test_a_folder_behind_a_link_is_not_searched(kb_dir, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    left = outside / ".openkb-write-abcd1234.tmp"
    left.write_text("x", encoding="utf-8")
    os.utime(left, (0, 0))
    (kb_dir / "wiki" / "linked").symlink_to(outside, target_is_directory=True)
    (kb_dir / "raw").rmdir()
    (kb_dir / "raw").symlink_to(outside, target_is_directory=True)
    _next_command(kb_dir)
    assert left.exists()


@pytest.mark.parametrize("make", [_linked_raw, _raw_in_linked_folder], ids=["link", "folder"])
def test_what_the_user_put_there_after_a_stop_is_kept(
    kb_dir, tmp_path_factory, monkeypatch, caplog, make
):
    """The same link made again, or a new file with the old name (#1085)."""
    outside = tmp_path_factory.mktemp("outside") / "place"
    _document(kb_dir, outside, make)
    path = kb_dir / "raw" / "paper.md"
    with monkeypatch.context() as patch, pytest.raises(Killed):
        _stop_after_commit(patch, "log")
        CliRunner().invoke(
            cli, ["--kb-dir", str(kb_dir), "remove", "paper", "--yes"], catch_exceptions=False
        )
    assert not os.path.lexists(path)
    if make is _linked_raw:
        path.symlink_to(outside)
    else:
        path.write_text("new", encoding="utf-8")
    _next_command(kb_dir)
    assert os.path.lexists(path)
    assert "there is a file raw/paper.md. Look at it first" in caplog.text
    assert "delete it." not in caplog.text
