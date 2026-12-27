"""What the user learns when an ``.xls`` file needs another reader (#958)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb import add_failure
from openkb.agent.compiler import CompileOutcome
from openkb.cli import _add_for_api, cli

LOCALES = Path(__file__).parent.parent / "frontend" / "src" / "locales"
ADVICE = "save it as .xlsx"


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    async def compile_short_doc(*args, **kwargs):
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)


def _web_page(folder: Path) -> Path:
    """A web page saved as ``.xls``: MarkItDown can read it."""
    path = folder / "page.xls"
    path.write_text("<html><body><p>Luna</p></body></html>", encoding="utf-8")
    return path


def _damaged(folder: Path) -> Path:
    """The first bytes of a real ``.xls`` file and nothing after them."""
    path = folder / "broken.xls"
    path.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 2000)
    return path


def test_the_result_of_the_api_has_the_warning(kb_dir, tmp_path):
    result = _add_for_api(_web_page(tmp_path), kb_dir)
    assert (result.status, result.reason_code) == ("added", None)
    assert result.warning_code == "xls_other_reader"
    assert result.message == f"Added: page.xls. {add_failure.WARNINGS['xls_other_reader']}."


def test_the_next_file_has_no_warning(kb_dir, tmp_path):
    _add_for_api(_web_page(tmp_path), kb_dir)
    note = tmp_path / "note.md"
    note.write_text("# Luna\n", encoding="utf-8")
    result = _add_for_api(note, kb_dir)
    assert (result.warning_code, result.message) == (None, "Added: note.md")


def test_a_file_that_nothing_can_read_gets_advice(kb_dir, tmp_path):
    result = _add_for_api(_damaged(tmp_path), kb_dir)
    assert (result.status, result.reason_code) == ("failed", "xls_unreadable")
    assert result.warning_code is None  # nothing was added, so nothing to check
    assert ADVICE in result.message and str(tmp_path) not in result.message


def test_the_command_line_gives_the_same_advice(kb_dir, tmp_path):
    path = _damaged(tmp_path)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", str(path)])
    assert result.exit_code == 1, result.output
    assert ADVICE in result.output


def test_other_damaged_files_keep_their_reason(kb_dir, tmp_path):
    path = tmp_path / "broken.docx"
    path.write_bytes(b"PK\x03\x04" + b"\0" * 2000)
    result = _add_for_api(path, kb_dir)
    assert (result.status, result.reason_code) == ("failed", "unreadable")


@pytest.mark.parametrize("language", ["en", "ru"])
def test_the_web_interface_has_a_text_for_every_code(language):
    text = (LOCALES / language / "kb.json").read_text(encoding="utf-8")
    upload = json.loads(text)["upload"]
    assert set(upload["warning"]) == set(add_failure.WARNINGS)
    assert set(upload["failReason"]) == set(add_failure.REASONS)
