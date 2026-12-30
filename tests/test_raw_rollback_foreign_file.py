"""The rollback of an add touches the copy in raw/ only if the add wrote it (#741).

The user puts another file in place of the copy while the pages are compiled.
Only the compile step (the model calls) is a stand-in.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb.add_failure import failure_message
from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file
from openkb.mutation import recover_pending_journals
from openkb.state import HashRegistry

# (file that is added, name of its copy)
NAMES = [
    ("my paper.md", "my-paper.md"),
    ("мой отчёт.md", "мой-отчёт.md"),
    ("архів/мій звіт.md", "мій-звіт.md"),
]


class Crash(BaseException):
    """Stands for a process that is killed: nothing is rolled back."""


@pytest.fixture
def compile_step(monkeypatch):
    """``compile_step(action, error)``: what happens during the compile."""

    def use(action=lambda: None, error: BaseException | None = None):
        async def compile_short_doc(*args, **kwargs):
            action()
            if error is not None:
                raise error
            return CompileOutcome(True, [], [])

        monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)

    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    monkeypatch.setattr("openkb.cli.time.sleep", lambda seconds: None)
    return use


def _replace(path: Path, text: str, how: str) -> None:
    if how == "edited":  # same inode
        path.write_text(text, encoding="utf-8")
        return
    other = path.parent.parent / "other.md"
    other.write_text(text, encoding="utf-8")
    other.replace(path)


def _raw_files(kb_dir: Path) -> dict[str, str]:
    raw = kb_dir / "raw"
    return {
        p.relative_to(raw).as_posix(): p.read_text(encoding="utf-8")
        for p in raw.rglob("*")
        if p.is_file()
    }


def _source(kb_dir: Path, name: str, text: str) -> Path:
    source = kb_dir / "raw" / name
    source.parent.mkdir(exist_ok=True)
    source.write_text(text, encoding="utf-8")
    return source


@pytest.mark.parametrize("how", ["moved", "edited"])
@pytest.mark.parametrize(("name", "copy_name"), NAMES)
def test_foreign_file_stays_and_is_named(kb_dir, compile_step, capsys, name, copy_name, how):
    source = _source(kb_dir, name, "first")
    copy = kb_dir / "raw" / copy_name
    compile_step(lambda: _replace(copy, "FOREIGN", how), RuntimeError("no model"))

    assert add_single_file(source, kb_dir) == "failed"

    assert _raw_files(kb_dir) == {name: "first", copy_name: "FOREIGN"}
    note = f"Changed by someone else during the add, so it stays: raw/{copy_name}"
    assert f"[NOTE] {note}" in capsys.readouterr().out
    message = failure_message(source.name)
    assert message.endswith(note)
    assert str(kb_dir) not in message

    # The next add has nothing left of this in its message.
    compile_step(error=RuntimeError("no model"))
    assert add_single_file(source, kb_dir) == "failed"
    assert "so it stays" not in failure_message(source.name)


@pytest.mark.parametrize(("name", "copy_name"), NAMES)
def test_copy_of_the_add_is_removed(kb_dir, compile_step, capsys, name, copy_name):
    source = _source(kb_dir, name, "first")
    written: list[bool] = []
    copy = kb_dir / "raw" / copy_name
    compile_step(lambda: written.append(copy.is_file()), RuntimeError("no model"))

    assert add_single_file(source, kb_dir) == "failed"

    assert all(written) and written
    assert _raw_files(kb_dir) == {name: "first"}
    assert "so it stays" not in capsys.readouterr().out


@pytest.mark.parametrize("foreign", [True, False], ids=["foreign-file", "own-file"])
def test_failed_update(kb_dir, compile_step, foreign):
    """The old version comes back, unless the user has put another file there."""
    source = _source(kb_dir, "my paper.md", "first")
    copy = kb_dir / "raw" / "my-paper.md"
    compile_step()
    assert add_single_file(source, kb_dir) == "added"
    before = HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries()

    source.write_text("second", encoding="utf-8")

    def during():
        assert copy.read_text(encoding="utf-8") in ("second", "FOREIGN")
        if foreign:
            _replace(copy, "FOREIGN", "moved")

    compile_step(during, RuntimeError("no model"))
    assert add_single_file(source, kb_dir) == "failed"

    assert copy.read_text(encoding="utf-8") == ("FOREIGN" if foreign else "first")
    assert HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries() == before


@pytest.mark.parametrize("foreign", [True, False], ids=["foreign-file", "own-file"])
def test_recovery_after_a_crash(kb_dir, compile_step, monkeypatch, foreign):
    source = _source(kb_dir, "my paper.md", "first")
    copy = kb_dir / "raw" / "my-paper.md"
    compile_step(lambda: foreign and _replace(copy, "FOREIGN", "moved"), Crash())
    with monkeypatch.context() as patch:
        patch.setattr("openkb.add_coordinator._rollback_snapshot", lambda *args: None)
        with pytest.raises(Crash):
            add_single_file(source, kb_dir)
    assert copy.is_file()

    messages = recover_pending_journals(kb_dir)

    assert any("Rolled back" in message for message in messages)
    assert any("raw/my-paper.md" in message for message in messages) == foreign
    assert _raw_files(kb_dir) == {"my paper.md": "first"} | (
        {"my-paper.md": "FOREIGN"} if foreign else {}
    )


def test_link_in_place_of_the_copy_stays(kb_dir, compile_step, tmp_path_factory):
    target = tmp_path_factory.mktemp("home") / "notes.md"
    target.write_text("first", encoding="utf-8")
    source = _source(kb_dir, "my paper.md", "first")
    copy = kb_dir / "raw" / "my-paper.md"

    def during():
        if not copy.is_symlink():
            copy.unlink()
            copy.symlink_to(target)

    compile_step(during, RuntimeError("no model"))
    assert add_single_file(source, kb_dir) == "failed"
    assert copy.is_symlink()
    assert target.read_text(encoding="utf-8") == "first"
