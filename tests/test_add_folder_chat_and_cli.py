"""``/add`` in the chat and ``openkb add`` treat a folder the same way (#561)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner
from prompt_toolkit.styles import Style

from openkb.agent.chat import _run_add
from openkb.cli import cli

_STYLE = Style.from_dict({})


@pytest.fixture
def kb(tmp_path: Path) -> Path:
    kb_dir = tmp_path / "kb"
    for name in ("raw", "wiki/concepts", "wiki/sources", ".openkb"):
        (kb_dir / name).mkdir(parents=True)
    (kb_dir / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb_dir / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    (kb_dir / ".openkb" / "note.md").write_text("# Internal", encoding="utf-8")
    (kb_dir / "wiki" / "index.md").write_text("# Index", encoding="utf-8")
    (kb_dir / "wiki" / "concepts" / "c.md").write_text("# C", encoding="utf-8")
    return kb_dir


def _enable_auto_delete(kb_dir: Path) -> None:
    (kb_dir / ".openkb" / "config.yaml").write_text(
        "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
    )


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {path.stem}\n\nBody", encoding="utf-8")
    return path


async def _chat_add(arg: str | Path, kb_dir: Path, add) -> tuple[str, list[Path], bool]:
    """Run ``/add``; return the printed text, the files given to the add, the result."""
    printed: list[str] = []
    seen: list[Path] = []

    def fake_add(path, _kb_dir):
        seen.append(path)
        return add(path)

    def fake_fmt(_style, *fragments):
        printed.extend(text for _cls, text in fragments)

    with (
        patch("openkb.cli.add_single_file", side_effect=fake_add),
        patch("openkb.agent.chat._fmt", fake_fmt),
    ):
        result = await _run_add(str(arg), kb_dir, _STYLE)
    return "".join(printed), seen, result


def _cli_add(arg: Path, kb_dir: Path, add) -> tuple[str, list[Path]]:
    seen: list[Path] = []

    def fake_add(path, _kb_dir):
        seen.append(path)
        return add(path)

    with patch("openkb.cli.add_single_file", side_effect=fake_add):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", str(arg)])
    return result.output, seen


@pytest.mark.asyncio
async def test_add_of_the_kb_folder_leaves_out_wiki_and_internals(kb, monkeypatch):
    raw_doc = _write(kb / "raw" / "r.md")
    monkeypatch.chdir(kb)
    printed, seen, _ = await _chat_add(".", kb, lambda _p: "added")
    assert seen == [raw_doc]
    assert "Found 1 supported file(s)" in printed


@pytest.mark.asyncio
async def test_add_of_a_parent_folder_leaves_out_wiki_and_internals(kb):
    other = _write(kb.parent / "other" / "o.md")
    raw_doc = _write(kb / "raw" / "r.md")
    _, seen, _ = await _chat_add(kb.parent, kb, lambda _p: "added")
    assert seen == [raw_doc, other]


@pytest.mark.asyncio
async def test_add_of_the_wiki_folder_adds_nothing(kb):
    printed, seen, result = await _chat_add(kb / "wiki", kb, lambda _p: "added")
    assert seen == []
    assert result is False
    assert "No supported files found" in printed


@pytest.mark.asyncio
async def test_chat_and_cli_choose_the_same_files_and_print_the_same_summary(kb):
    docs = kb.parent / "docs"
    outcomes = {"a": "added", "b": "skipped", "c": "failed", "d": "added_partial"}
    for name in outcomes:
        _write(docs / f"{name}.md")
    (docs / "x.xyz").write_text("no", encoding="utf-8")

    printed, chat_seen, _ = await _chat_add(kb.parent, kb, lambda p: outcomes[p.stem])
    output, cli_seen = _cli_add(kb.parent, kb, lambda p: outcomes[p.stem])

    assert [p.stem for p in chat_seen] == list(outcomes)
    assert chat_seen == cli_seen
    summary = "Summary: Added: 1, Skipped: 1, Failed: 2, Deleted: 0"
    assert summary in output
    assert summary in printed


@pytest.mark.asyncio
async def test_folder_add_in_chat_follows_auto_delete(kb):
    _enable_auto_delete(kb)
    done = _write(kb / "raw" / "sub" / "done.md")
    failed = _write(kb / "raw" / "bad" / "failed.md")
    outside = _write(kb.parent / "docs" / "outside.md")

    printed, _, _ = await _chat_add(
        kb.parent, kb, lambda p: "failed" if p.stem == "failed" else "added"
    )

    assert not done.exists()
    assert not done.parent.exists()
    assert failed.exists()
    assert outside.exists()
    assert "Added: 2, Skipped: 0, Failed: 1, Deleted: 1, Empty dirs cleaned: 1" in printed


@pytest.mark.asyncio
async def test_single_file_add_in_chat_follows_auto_delete(kb):
    _enable_auto_delete(kb)
    done = _write(kb / "raw" / "sub" / "done.md")
    await _chat_add(done, kb, lambda _p: "added")
    assert not done.exists()


@pytest.mark.asyncio
async def test_real_add_of_the_kb_folder_registers_only_the_document(kb):
    """No fake add here: only the compile step, which calls the model, is replaced."""
    raw_doc = _write(kb / "raw" / "r.md")
    with (
        patch("openkb.agent.compiler.compile_short_doc", new_callable=AsyncMock) as compile_doc,
        patch("openkb.cli._setup_llm_key"),
    ):
        await _run_add(str(kb), kb, _STYLE)
    entries = json.loads((kb / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in entries.values()] == ["r.md"]
    assert compile_doc.await_count == 1
    assert raw_doc.exists()
