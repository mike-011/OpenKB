"""An add of a folder skips hidden files and folders, by the rule of ``watch`` (#857)."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.agent.chat import _build_style, _run_add
from openkb.cli import cli
from openkb.watcher import _files_in

VISIBLE = ("a.md", "sub/b.md")
HIDDEN = (".draft.md", ".obsidian/note.md", "sub/.part/deep/c.md")


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    # The folders above the added one do not count.
    folder = tmp_path / ".config" / "docs"
    for name in (*VISIBLE, *HIDDEN):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {name}", encoding="utf-8")
    (folder / ".env").write_text("not a document", encoding="utf-8")
    return folder


def _cli_add(kb_dir: Path, *args: str) -> tuple[list[Path], str]:
    with patch("openkb.cli.add_single_file", return_value="added") as add:
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), *args])
    assert result.exit_code == 0, result.output
    return [call.args[0] for call in add.call_args_list], result.output


def _chat_add(kb_dir: Path, path: Path) -> tuple[list[Path], str]:
    printed: list[str] = []
    with (
        patch("openkb.cli.add_single_file", return_value="added") as add,
        patch("openkb.agent.chat._fmt", lambda _style, *parts: printed.extend(p[1] for p in parts)),
    ):
        asyncio.run(_run_add(str(path), kb_dir, _build_style(False)))
    return [call.args[0] for call in add.call_args_list], "".join(printed)


def test_folder_add_takes_what_watch_takes(kb_dir, docs):
    expected = [docs / name for name in VISIBLE]
    added, output = _cli_add(kb_dir, "add", str(docs))
    in_chat, chat_output = _chat_add(kb_dir, docs)

    assert added == in_chat == expected
    assert {str(path) for path in added} == _files_in(docs)
    for text in (output, chat_output):
        assert "Skipped 3 hidden file(s)" in text
        assert ".draft.md" not in text


def test_verbose_lists_the_hidden_files(kb_dir, docs):
    (docs / os.fsdecode(b".caf\xe9.md")).write_text("text", encoding="utf-8")  # not UTF-8 (#877)
    logger = logging.getLogger("openkb")
    level = logger.level
    try:
        _, output = _cli_add(kb_dir, "-v", "add", str(docs))
    finally:
        logger.setLevel(level)  # -v changes it for the whole process
    for name in HIDDEN:
        assert f"  - {docs / name}\n" in output
    assert f"  - {docs / '.caf'}\ufffd.md\n" in output
    assert ".env" not in output  # not a document, so nothing was skipped


def test_folder_with_hidden_files_only(kb_dir, docs):
    for name in VISIBLE:
        (docs / name).unlink()
    added, output = _cli_add(kb_dir, "add", str(docs))
    assert added == []
    assert "Skipped 3 hidden file(s)" in output
    assert "No supported files found" in output


def test_raw_without_a_path_follows_the_rule(kb_dir):
    for name in ("seen.md", ".unseen.md"):
        (kb_dir / "raw" / name).write_text("# x", encoding="utf-8")
    added, _ = _cli_add(kb_dir, "add")
    assert added == [kb_dir / "raw" / "seen.md"]


def test_no_message_without_hidden_files(kb_dir, docs):
    _, output = _cli_add(kb_dir, "add", str(docs / "sub" / ".part"))
    assert "hidden file" not in output


@pytest.mark.parametrize("add", [lambda kb, p: _cli_add(kb, "add", str(p)), _chat_add])
def test_hidden_file_named_directly_is_added(kb_dir, docs, add):
    assert add(kb_dir, docs / ".draft.md")[0] == [docs / ".draft.md"]
