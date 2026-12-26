"""A failed rollback never costs the only copy (#605)."""

from __future__ import annotations

import errno
from pathlib import Path

from openkb.mutation import recover_pending_journals, snapshot_paths


def _kb_with_interrupted_concept_change(kb_dir: Path) -> Path:
    (kb_dir / ".openkb").mkdir(parents=True)
    concepts = kb_dir / "wiki" / "concepts"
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
