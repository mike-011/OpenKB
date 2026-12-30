"""An active journal is never left without its backup (#904).

The journal is written before the first change. When that fails after the file
is in place, the next command must not restore from a backup that is gone.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb import locks, mutation
from openkb.add_coordinator import DirtyRollbackError
from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file
from openkb.locks import kb_ingest_lock
from openkb.mutation import snapshot_paths

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _files(kb_dir: Path) -> dict[str, bytes]:
    found = {p.relative_to(kb_dir).as_posix(): p for p in kb_dir.rglob("*") if p.is_file()}
    return {name: p.read_bytes() for name, p in found.items() if not name.endswith(".lock")}


def _next_command(kb_dir: Path) -> None:
    with kb_ingest_lock(kb_dir / ".openkb"):
        pass


@pytest.fixture(params=["folder not synced", "never synced", "journal stays"])
def broken_journal(request, monkeypatch):
    """The journal is in place, then a step fails; ``param`` says what else does not work."""

    def fsync(path: Path) -> None:
        if path.name == "journal":
            raise OSError(5, "Input/output error")

    def use(patch: pytest.MonkeyPatch) -> None:
        patch.setattr(locks, "_fsync_directory", fsync)
        if request.param == "never synced":
            patch.setattr(mutation, "_fsync_directory", fsync)
        if request.param == "journal stays":
            real = Path.unlink

            def unlink(self, *args, **kwargs):
                if self.parent.name == "journal" and self.suffix == ".json":
                    raise OSError(5, "Input/output error")
                real(self, *args, **kwargs)

            patch.setattr(Path, "unlink", unlink)

    return use


@pytest.fixture
def source(kb_dir, tmp_path_factory, monkeypatch) -> Path:
    """A document with a picture that is in the knowledge base already."""

    async def compile_short_doc(*args, **kwargs):
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    folder = tmp_path_factory.mktemp("documents")
    (folder / "p.png").write_bytes(PNG)
    source = folder / "paper.md"
    source.write_text("# One\n\n![p](p.png)\n", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "added"
    return source


def test_failed_add_keeps_the_pictures(kb_dir, source, broken_journal, monkeypatch):
    before = _files(kb_dir)
    assert [name for name in before if name.startswith("wiki/sources/images/paper/")]
    source.write_text("# Two\n\n![p](p.png)\n", encoding="utf-8")
    with monkeypatch.context() as patch:
        broken_journal(patch)
        try:
            assert add_single_file(source, kb_dir) == "failed"
        except DirtyRollbackError:  # the journal stays, so nothing may be added on top (#913)
            assert list((kb_dir / ".openkb" / "journal").glob("*.json"))
    _next_command(kb_dir)
    assert _files(kb_dir) == before


@pytest.mark.parametrize("linked", [True, False])
def test_failed_snapshot_of_a_removal_keeps_the_pictures(
    kb_dir, source, broken_journal, monkeypatch, linked
):
    before = _files(kb_dir)
    images = kb_dir / "wiki" / "sources" / "images" / "paper"
    with monkeypatch.context() as patch:
        broken_journal(patch)
        with pytest.raises(OSError):
            snapshot_paths(
                kb_dir,
                [images, kb_dir / "wiki" / "concepts"],
                operation="remove",
                hardlink_dirs={images} if linked else None,
            )
    _next_command(kb_dir)
    assert _files(kb_dir) == before
