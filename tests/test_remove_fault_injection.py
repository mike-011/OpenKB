"""Every file operation of ``openkb remove`` fails, is interrupted or is the last one (#894).

After the next command the knowledge base is in the complete old or the complete
new state, and the message says which. No process is killed: from the chosen
operation on nothing works any more, also no rollback.
"""

from __future__ import annotations

import errno
import io
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from openkb.cli import cli
from openkb.locks import kb_ingest_lock
from openkb.state import HashRegistry

DOC_ID = "0123abcd-1111-2222-3333-444455556666"
WRITES = {"open", "mkdir", "link", "write"}


class Killed(BaseException):
    pass


@pytest.fixture(scope="module")
def template(tmp_path_factory) -> Path:
    """A long PDF of an older version: raw file in a subfolder, a duplicate, nested pictures."""
    kb = tmp_path_factory.mktemp("template") / "kb"
    pages = {
        "wiki/summaries/paper.md": '---\nsources: ["raw/2024/q1/paper.pdf"]\n---\n# Paper\n',
        "wiki/sources/paper.json": "[]\n",
        "wiki/sources/images/paper/p1.png": "one",
        "wiki/sources/images/paper/more/p2.png": "two",
        "wiki/concepts/alone.md": '---\nsources: ["summaries/paper.md"]\n---\n# Alone\n',
        "wiki/concepts/both.md": '---\nsources: ["summaries/paper.md", "summaries/b.md"]\n---\n',
        "wiki/entities/both.md": '---\nsources: ["summaries/paper.md", "summaries/b.md"]\n---\n',
        "wiki/index.md": "# Index\n\n## Documents\n- [[summaries/paper]] (long) - x\n",
        "wiki/log.md": "# Log\n",
        "raw/2024/q1/paper.pdf": "the only copy of the user",
        "raw/2024/copy.pdf": "the only copy of the user",
        f".openkb/files/default/{DOC_ID}.pdf": "pdf",
        f".openkb/files/default/{DOC_ID}/images/1.png": "image",
        ".openkb/config.yaml": "model: x\n",
    }
    for name, text in pages.items():
        (kb / name).parent.mkdir(parents=True, exist_ok=True)
        (kb / name).write_text(text, encoding="utf-8")
    raw = "raw/2024/q1/paper.pdf"
    entry = {"name": "paper.pdf", "doc_name": "paper", "type": "long_pdf"}
    entry |= {"doc_id": DOC_ID, "path": raw, "raw_path": raw}
    registry = {HashRegistry.hash_file(kb / raw): entry}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(registry), encoding="utf-8")
    con = sqlite3.connect(kb / ".openkb" / "pageindex.db")
    con.execute("CREATE TABLE documents (doc_id TEXT)")
    con.commit()
    con.close()
    return kb


def _state(kb: Path) -> dict[str, bytes]:
    """All files but the log, the locks and what a kill leaves of an atomic write."""
    found = {p.relative_to(kb).as_posix(): p for p in kb.rglob("*") if p.is_file()}
    skipped = (".lock", ".tmp", "wiki/log.md", "pageindex.db")
    return {name: p.read_bytes() for name, p in found.items() if not name.endswith(skipped)}


def _remove(kb: Path):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", "paper", "--yes"])


class Faults:
    """Counts the file operations below ``kb`` and lets ``check`` stop one of them."""

    def __init__(self, kb: Path, patch: pytest.MonkeyPatch, check):
        self.count, self.kb, self.check = 0, f"{kb}{os.sep}", check
        for name in ("replace", "unlink", "rmdir", "mkdir", "link", "open"):
            self._wrap(patch, os, name)
        self._wrap(patch, io, "open")
        patch.setattr(os, "fsync", lambda fd: self._step("fsync", ""))  # and it is much faster

    def _wrap(self, patch: pytest.MonkeyPatch, module, name: str) -> None:
        real = getattr(module, name)

        def call(path, *args, **kwargs):
            inside = str(path).startswith(self.kb) or kwargs.get("dir_fd") is not None
            write = name != "open" or self._writes(module, args, kwargs)
            if inside and write and not str(path).endswith(".lock"):
                self._step(name, path)
            return real(path, *args, **kwargs)

        patch.setattr(module, name, call)

    @staticmethod
    def _writes(module, args, kwargs) -> bool:
        mode = args[0] if args else kwargs.get("mode", "r")
        return bool(mode & os.O_CREAT) if module is os else any(c in mode for c in "wax")

    def _step(self, name: str, path) -> None:
        self.count += 1
        self.check(self.count, name, path)


def _run(template: Path, kb: Path, monkeypatch, check):
    shutil.copytree(template, kb)
    with monkeypatch.context() as patch:
        faults = Faults(kb, patch, check)
        try:
            result = _remove(kb)
        except Killed:
            result = Result(CliRunner(), b"", b"", b"", None, 1, None)
    return faults.count, result


@pytest.fixture
def states(template, tmp_path, monkeypatch):
    """The old state, the new state and the number of operations of one removal."""
    count, result = _run(template, tmp_path / "whole", monkeypatch, lambda *args: None)
    assert result.exit_code == 0, result.output
    new = _state(tmp_path / "whole")
    assert not [name for name in new if "paper" in name or "copy.pdf" in name or DOC_ID in name]
    assert count > 50
    return _state(template), new, count


@pytest.mark.parametrize("how", ["failure", "interrupt", "kill", "all fail"])
def test_old_or_new_state_after_a_fault_at_each_step(template, tmp_path, monkeypatch, states, how):
    old, new, steps = states
    errors = {"failure": OSError(errno.EIO, "I/O"), "all fail": OSError(errno.EIO, "I/O")}
    error = errors.get(how) or (KeyboardInterrupt() if how == "interrupt" else Killed())
    from_here_on = how in ("kill", "all fail")
    seen = set()
    # Every step for the two main cases, every third one for the others: it takes seconds.
    for step in range(1, steps + 1, 1 if how in ("failure", "kill") else 3):
        kb = tmp_path / str(step)
        where = []

        def check(count, name, path):
            if count == step or (from_here_on and count > step):
                where.append((step, name, str(path)))
                raise error

        _, result = _run(template, kb, monkeypatch, check)
        at_once = _state(kb)
        with kb_ingest_lock(kb / ".openkb"):  # the next command
            pass
        after = _state(kb)
        if "registry entry kept" in result.output:  # the PageIndex step failed
            assert _remove(kb).exit_code == 0 and _state(kb) == new, where[0]
            continue
        seen.add("old" if after == old else "new")
        assert after in (old, new), (where[0], set(after) ^ set(old), result.output)
        if "Nothing was removed." in result.output:
            assert at_once.items() >= old.items() and after == old, where[0]
        if result.exit_code == 0:
            assert after == new, where[0]
        if after == old:
            assert result.exit_code == 1, where[0]
        if after == old and step % 5 == 0:  # each removal takes time
            assert _remove(kb).exit_code == 0, where[0]
            assert _state(kb) == new, where[0]
        shutil.rmtree(kb)
    assert seen == {"old", "new"}


@pytest.mark.parametrize("free", [0, 5, 20, 40, 60])
def test_full_disk_does_not_stop_the_removal(template, tmp_path, monkeypatch, states, free):
    """After ``free`` writes the disk is full until the last link of a file is deleted."""
    left = [free]

    def check(count, name, path):
        if name == "unlink" and os.path.isfile(path) and os.stat(path).st_nlink == 1:
            left[0] += 5
        if name in WRITES:
            if left[0] <= 0:
                raise OSError(errno.ENOSPC, "No space left on device")
            left[0] -= 1

    kb = tmp_path / "kb"
    _, result = _run(template, kb, monkeypatch, check)
    assert result.exit_code == 0, result.output
    assert _state(kb) == states[1]
    if free == 0:
        assert "[WARN] Not enough free space for a backup: removing without one." in result.output
